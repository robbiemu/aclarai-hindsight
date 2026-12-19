"""Exact reads use one PostgreSQL snapshot, preserving missing citations as failures."""

import json
from dataclasses import dataclass
from uuid import UUID

from aclarai_contracts import Assertion, Ref, Scope, Status, from_dict, to_dict
from hindsight_api.engine.memories import get_memories
from hindsight_api.engine.schema import fq_table
from hindsight_api.engine.search.tags import tags_satisfy_groups, tags_writable

from aclarai_hindsight.native import check, digest, evidence, lineage, pin


@dataclass
class Store:
    scope: Scope
    conn: object
    ops: object
    read_tags: list | None
    write_tags: list | None
    writing: bool

    @property
    def authority(self):
        return self.scope.workspace, digest(self.scope)

    async def native(self, uid, *, source=False):
        check(str(UUID(uid)) == uid)
        if self.writing:
            # Hold the cited rows against concurrent edits until approval commits.
            present = await get_memories().lock_live_memory_ids(
                conn=self.conn,
                fq_table=fq_table,
                bank_id=self.scope.workspace,
                unit_ids=[UUID(uid)],
            )
            check(present, "unavailable citation")
        row = await get_memories().get_memory_unit(
            conn=self.conn,
            ops=self.ops,
            fq_table=fq_table,
            bank_id=self.scope.workspace,
            unit_id=uid,
        )
        check(
            row
            and row["id"] == uid
            and tags_satisfy_groups(row["tags"], self.read_tags)
            and set(self.scope.tags) <= set(row["tags"]),
            "unavailable citation",
        )
        if self.writing:
            check(tags_writable(row["tags"], self.write_tags), "denied", Status.DENIED)
        ids = lineage(self.scope, row)
        check(not source or not ids, "unsupported nested observation")
        return evidence(
            self.scope, row, tuple([await self.native(i, source=True) for i in ids])
        )

    async def validate(self, a: Assertion):
        check(
            a.predicate
            in ("related_to", "proposed_test", "favors", "derived_from", "opposes")
            and a.status
            == ("pending" if a.predicate == "proposed_test" else "reviewed")
        )
        check(a.predicate not in ("related_to", "proposed_test") or a.scope == a.object)
        check(0 < len(a.citations) <= 128)
        for ref in a.citations:
            check(ref.scope == self.scope, "denied", Status.DENIED)
            pin(await self.native(ref.unit_id), ref)

    async def read(self, row):
        # Read the assertion first. An inner join to memories or even to
        # citations would turn a completely missing set into an empty answer.
        citations = await self.conn.fetch(
            f"""SELECT ref FROM {fq_table("aclarai_citations")}
                WHERE bank_id=$1 AND authority=$2 AND assertion_id=$3 ORDER BY ordinal""",
            *self.authority,
            row["id"],
        )
        refs = tuple(from_dict(Ref, self.conn.parse_json(r["ref"])) for r in citations)
        assertion = Assertion(
            row["id"],
            row["subject"],
            row["predicate"],
            row["target"],
            row["scope"],
            refs,
            row["rationale"],
            row["status"],
            row["conditions"],
        )
        check(digest(assertion) == row["expected"], "missing or changed citation set")
        await self.validate(assertion)
        return assertion

    async def query(self, predicate, target, scope):
        check(predicate in ("related_to", "proposed_test", "favors", "derived_from"))
        check(all(isinstance(s, str) and s.strip() for s in (target, scope)))
        rows = await self.conn.fetch(
            f"""SELECT * FROM {fq_table("aclarai_assertions")}
                WHERE bank_id=$1 AND authority=$2 AND predicate=$3 AND target=$4 AND scope=$5
                AND retracted_at IS NULL ORDER BY id LIMIT 501""",
            *self.authority,
            predicate,
            target,
            scope,
        )
        check(len(rows) <= 500, "coverage exceeded")
        return tuple([await self.read(row) for row in rows])

    async def approve(self, assertion):
        a = from_dict(Assertion, assertion)
        await self.validate(a)
        for value in (a.subject, a.object):
            await self.conn.execute(
                f"""INSERT INTO {fq_table("aclarai_subjects")} (bank_id,authority,id)
                    VALUES ($1,$2,$3) ON CONFLICT DO NOTHING""",
                *self.authority,
                value,
            )
        inserted = await self.conn.fetchval(
            f"""INSERT INTO {fq_table("aclarai_assertions")}
                (bank_id,authority,id,subject,predicate,target,scope,rationale,conditions,status,expected)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                ON CONFLICT DO NOTHING RETURNING id""",
            *self.authority,
            a.id,
            a.subject,
            a.predicate,
            a.object,
            a.scope,
            a.rationale,
            a.conditions,
            a.status,
            digest(a),
        )
        if inserted:
            await self.conn.executemany(
                f"""INSERT INTO {fq_table("aclarai_citations")}
                    (bank_id,authority,assertion_id,ordinal,ref) VALUES ($1,$2,$3,$4,$5::jsonb)""",
                [
                    (*self.authority, a.id, n, json.dumps(to_dict(r)))
                    for n, r in enumerate(a.citations)
                ],
            )
        else:
            row = await self.conn.fetchrow(
                f"""SELECT * FROM {fq_table("aclarai_assertions")}
                    WHERE bank_id=$1 AND authority=$2 AND id=$3""",
                *self.authority,
                a.id,
            )
            check(
                row and row["retracted_at"] is None and await self.read(row) == a,
                "assertion id already used",
                Status.STALE,
            )
        return (a,)

    async def retract(self, id):
        # A missing native fact must never prevent withdrawing a judgment.
        check(isinstance(id, str) and id.strip())
        await self.conn.execute(
            f"""UPDATE {fq_table("aclarai_assertions")} SET retracted_at=now()
                WHERE bank_id=$1 AND authority=$2 AND id=$3 AND retracted_at IS NULL""",
            *self.authority,
            id,
        )
        return ()
