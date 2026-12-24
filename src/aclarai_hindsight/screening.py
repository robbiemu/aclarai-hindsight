"""Read-only projection protocol shared by the extension and the scoped client.

The first reply contains opaque identities, admission constraints and counts.
Requesting text requires a fresh, identical server projection and the client's
persistent veto checks. No document bodies or observation prose are involved.
"""

import json
import re
from collections import Counter, defaultdict

from aclarai_contracts import Scope

from . import campaign
from .grouping import select
from .native import check
from .sources import (
    EDGE,
    Denied,
    Policy,
    fingerprint,
    identify,
    require,
    safe,
    session_claims,
    sha,
    veto_turns,
)

__all__ = ["Policy", "Snapshot"]

MAX_DIRECT = 80_000
MAX_LINKS = 160_000
MAX_WRITES = 1_000_000
MAX_BYTES = 12_000
MAX_SUPPORT_FACTS = 24
MAX_RESPONSE = 192 * 1024 * 1024


def _count(value):
    return type(value) is int and 0 <= value < 10**9


def _outcome(attempts):
    """Return an operation only for an unambiguous complete pair.

    Count agreement across a session is insufficient. Check every relationship,
    including dangling children and children contradicting the parent's target.
    """
    if any(
        a["status"] in ("failed", "cancelled")
        or (
            type(a.get("extraction_errors_count")) is int
            and a["extraction_errors_count"] > 0
        )
        for a in attempts
    ):
        return "failed_write", None
    if any(a["status"] in ("pending", "processing") for a in attempts):
        return "pending_write", None
    parents = {}
    children = defaultdict(list)
    for a in attempts:
        if (
            a["status"] != "completed"
            or not _count(a.get("unit_ids_count"))
            or not _count(a.get("extraction_errors_count"))
            or a["extraction_errors_count"] != 0
            or type(a.get("items_count")) is not int
            or a["items_count"] != 1
        ):
            return "unverified_write", None
        if (
            a["kind"] == "batch_retain"
            and a.get("is_parent") is True
            and type(a.get("num_sub_batches")) is int
            and a["num_sub_batches"] == 1
        ):
            parents[a["id"]] = a
        elif (
            a["kind"] == "retain"
            and all(
                type(a.get(k)) is int and a[k] == 1
                for k in ("sub_batch_index", "total_sub_batches")
            )
            and isinstance(a.get("parent_operation_id"), str)
        ):
            children[a["parent_operation_id"]].append(a)
        else:
            return "unverified_write", None
    if not parents or parents.keys() != children.keys():
        return "unverified_write", None
    for key, parent in parents.items():
        if len(children[key]) != 1 or any(
            children[key][0].get(k) != parent.get(k)
            for k in ("document_id", "unit_ids_count")
        ):
            return "unverified_write", None
    return "verified", next(iter(parents.values())) if len(parents) == 1 else None


def _receipts(policy, attempts, counts):
    check(len(attempts) <= MAX_WRITES, "incomplete write inventory")
    docs = {}
    by_doc = defaultdict(list)
    for a in attempts:
        key = a["id"]
        check(isinstance(key, str) and key and key not in docs, "duplicate receipt")
        docs[key] = a.get("document_id")
    for a in attempts:
        parent = a.get("parent_operation_id")
        targets = {docs[a["id"]]}
        if isinstance(parent, str):
            targets.add(docs.get(parent))
        for doc in targets:
            if isinstance(doc, str) and policy.managed(doc):
                by_doc[doc].append(a)
    history, outcomes, operations = {}, {}, {}
    # Do this before any restriction, metadata, settlement or empty-parent
    # decision. Digests are negative coverage only, including for failed rows.
    for doc, rows in by_doc.items():
        physical = fingerprint([policy.bank, "physical", doc])
        seen = {fingerprint(["attempt", a["kind"], a["id"]]) for a in rows}
        seen.update(
            fingerprint(["edge", a["parent_operation_id"], a["id"]])
            for a in rows
            if a["kind"] == "retain" and isinstance(a.get("parent_operation_id"), str)
        )
        history[physical] = sorted(seen)
        status, parent = _outcome(rows)
        edge = EDGE.fullmatch(doc)
        if status == "verified" and (edge[2] or edge[1] in policy.clients):
            if not parent:
                status = "unverified_write"
            elif parent["unit_ids_count"] != counts.get(doc):
                status = "failed_write"
            else:
                operations[doc] = parent["id"]
        outcomes[physical] = status
    return history, outcomes, operations


def _check_group(rows, policy, operation):
    labels, denials = set(), set()
    for r in rows:
        try:
            labels.add(identify(policy, r, operation))
        except Denied as e:
            denials.add(str(e))
    if denials:
        raise Denied(min(denials, key=lambda s: (s not in ("restricted", "note"), s)))
    require(len(labels) == 1)
    return labels.pop()


def _collisions(sessions, rejected, empty):
    """Detect overlap before selecting a copy, even when a sibling is denied."""
    conflicts = set()
    for entries in sessions.values():
        if not any(marked for doc, idx, marked in entries):
            continue
        indexed = defaultdict(set)
        for doc, idx, marked in entries:
            indexed[idx].add((doc, marked))
        if None in indexed:
            conflicts.update(doc for doc, _, _ in entries)
            continue
        for siblings in indexed.values():
            if any(marked for _, marked in siblings) and any(
                not marked or doc in rejected or doc in empty
                for doc, marked in siblings
            ):
                conflicts.update(doc for doc, _ in siblings)
    return conflicts


def session_boundary(info, physical):
    session = info["native"][0]
    # Only the admission boundary changes. Leave all physical,
    # logical, turn and historical campaign identities intact.
    info["turn_group"] = info["group"]
    info["group"] = fingerprint([session, "session-parts-v1"])
    info["claims"][info["group"]] = fingerprint(["total", info["total"]])
    slot = fingerprint([info["group"], info["part"]])
    info["claims"][slot] = info["claims"][physical]


def _projection(policy, documents, empty, attempts):
    bank = policy.bank
    history, outcomes, operations = _receipts(
        policy, attempts, {d: len(rows) for d, rows in documents.items()}
    )
    counts = {k: Counter() for k in ("blocked", "excluded", "deferred")}
    sessions = defaultdict(set)
    denied_turns = defaultdict(set)
    rejected, unavailable, labels, descriptors = set(), set(), {}, {}
    empty_ids = set(empty)
    session_docs = set()
    related = set()
    for doc in sorted(documents.keys() | empty_ids):
        current = documents.get(doc)
        rows = current or [empty[doc]]
        for row in rows:
            for session, index, marked in session_claims(policy, doc, row):
                sessions[session].add((doc, index, marked))
        try:
            if not current:
                raise Denied("empty")
            label = _check_group(rows, policy, operations.get(doc))
            rule = select(policy.sources, label)
            require(rule is not None, "source_rule")
        except Denied as e:
            reason = str(e)
            if current:
                if reason == "unverified_native":
                    key = fingerprint([bank, "physical", doc])
                    outcome = outcomes.get(key)
                    reason = outcome if outcome and outcome != "verified" else reason
                    counts["deferred" if reason == "pending_write" else "blocked"][
                        reason
                    ] += 1
                else:
                    counts["excluded"][reason] += 1
            rejected.add(doc)
            for row in rows:
                for turn in veto_turns(
                    policy, doc, row.get("metadata"), row.get("parent_metadata")
                ):
                    denied_turns[turn].add(doc)
            continue
        labels[doc] = label
        info = label.opaque(bank, doc)
        info["synthesis"] = rule.synthesis
        # A replacement copy cannot silently split a previously joined turn
        # (or join already processed documents) by changing its writer route.
        if label.turn:
            info["claims"][fingerprint(["synthesis", info["group"]])] = fingerprint(
                rule.synthesis
            )
        physical = fingerprint([bank, "physical", doc])
        descriptors[physical] = info
        info["units"] = sorted(sha(r["id"]) for r in rows)
        if label.family == "hermes":
            session = fingerprint(
                [bank, label.machine, label.project, sha(label.session)]
            )
            info["native"] = [session, label.index, bool(label.turn)]
            if label.turn:
                # The legacy session key intentionally catches ambiguous
                # overlap across profiles. Require ONE actual enrolled writer
                # as well, without changing any old citation or denial key.
                namespace = EDGE.fullmatch(doc)[1]
                info["claims"][fingerprint(["writer", session])] = fingerprint(
                    namespace
                )
            if rule.completeness == "session":
                session_boundary(info, physical)
                session_docs.add(doc)
        # A synchronous import may have no receipt. Once an operation is
        # observed, even a historical turn must have a verified outcome.
        status = outcomes.get(physical)
        issue = status if status != "verified" else None
        if status is None and label.family == "codex_live":
            issue = "missing_codex_receipt"
        if not issue:
            if any(r["failed"] is not False for r in rows):
                issue = "consolidation"
            elif not all(r["settled"] is True for r in rows):
                issue = "consolidating"
        if issue:
            counts[
                "deferred" if issue in ("consolidating", "pending_write") else "blocked"
            ][issue] += 1
            unavailable.add(doc)
    overlaps = _collisions(sessions, rejected | unavailable, empty_ids)
    related.update(overlaps & empty_ids)
    # A rejected backfill part might be a duplicate of an otherwise complete
    # sequence. A count alone cannot establish a safe selection.
    unsafe_sessions = {}
    for session, entries in sessions.items():
        denied = {doc for doc, _, marked in entries if marked and doc in rejected}
        if not denied:
            continue
        # A part without facts is not evidence of a duplicate. Count each
        # affected sibling once and distinguish it from a physical alias.
        blanks = denied & empty_ids
        unsafe_sessions[session] = "empty_part" if blanks else "excluded_session_part"
        if any(doc in session_docs for doc, _, _ in entries):
            related.update(blanks)
    for doc, label in labels.items():
        info = descriptors[fingerprint([bank, "physical", doc])]
        if doc in unavailable:
            info["withheld"] = True
            continue
        reason = None
        if doc in session_docs:
            reason = unsafe_sessions.get(info["native"][0])
        if reason is None and doc in overlaps:
            reason = "ambiguous_backfill"
        if label.family != "hermes":
            raw = "codex-" + sha(f"{label.turn}/{label.part}")
            matches = denied_turns[label.turn] | (
                rejected
                & {
                    raw,
                    "codex-" + sha(f"{label.turn}/delivered/{label.part}"),
                    "hermes-" + sha("codex-" + label.machine)[:32] + ":" + sha(raw),
                }
            )
            if matches:
                related.update(matches & empty_ids)
                reason = "empty_part" if matches & empty_ids else "excluded_copy"
        if reason:
            counts["blocked"][reason] += 1
            info["withheld"] = True
    metrics = {
        "parents_without_facts": len(empty_ids),
        "unlinked_empty_parents": len(empty_ids - related),
    }
    return {
        "documents": descriptors,
        "receipts": history,
        "outcomes": outcomes,
        "counts": counts,
        "metrics": metrics,
    }, labels


def _bounded(rows):
    body = [
        {"index": i, "text": row["text"], "conditions": row["context"] or ""}
        for i, row in enumerate(rows)
    ]
    return (
        len(rows) <= MAX_SUPPORT_FACTS
        and len(json.dumps(body, ensure_ascii=False).encode()) <= MAX_BYTES
    )


def _caption(label, context):
    if label.family == "hermes" or label.earlier:
        return context
    warning = " Do not infer completion of requested work."
    if label.family == "codex_live":
        allowed = {
            f"Codex {label.status} on {label.machine}. Assistant reports are not statements by the user."
            + (warning if label.status != "completed" else "")
        }
    else:
        allowed = {
            f"Historical {speaker} on {label.machine}. A Codex report is not a statement by the user."
            + (
                f" The turn was {label.status}." + warning
                if label.status != "completed"
                else ""
            )
            for speaker in ("local Codex report", "user conversation with Codex")
        }
    return [label.machine, label.status] if context in allowed else context


def _fact(row, label, value, bank):
    require(value is not None, "size")
    text, context = value
    require(
        type(text) is str
        and not re.fullmatch(
            r"\W*(?:todo|tbd|placeholder|pending|unknown|n/?a|none)?\W*",
            text,
            re.IGNORECASE,
        )
        and (context is None or isinstance(context, str)),
        "empty",
    )
    require(safe(text) and safe(context or ""), "restricted")
    dates = [
        row[k]
        for k in (
            "date",
            "mentioned_at",
            "occurred_start",
            "occurred_end",
            "edited_at",
            "document_updated_at",
        )
    ]
    legacy = fingerprint(
        [
            "owner-active-fact-v1",
            bank,
            [
                row["id"],
                row["document_id"],
                row["type"],
                text,
                context,
                row["tags"],
                0,
                True,
                False,
                row["chunk_id"],
                *dates,
                row["parent_tags"],
            ],
        ]
    )
    comparison = fingerprint(
        [row["type"], text, _caption(label, context), sorted(row["tags"]), dates[:4]]
    )
    # Preserve native citation identity without exporting parent metadata.
    result = {
        k: row[k]
        for k in (
            "id",
            "document_id",
            "type",
            "tags",
            "date",
            "mentioned_at",
            "occurred_start",
            "occurred_end",
            "edited_at",
            "chunk_id",
        )
    }
    result.update(
        text=text,
        context=context,
        state="valid",
        bank_id=bank,
        metadata={
            "provenance": fingerprint(
                [
                    row["metadata"],
                    row["parent_metadata"],
                    sorted(row["parent_tags"] or []),
                ]
            )
        },
        received=max(row["created_at"], row["updated_at"])
        if row["edited_at"]
        else row["created_at"],
        legacy=legacy,
        comparison=comparison,
    )
    return result


class _CopyRequests:
    """Reconstruct only actual requests, never a product of alternate copies."""

    def __init__(self, bank, accepted, alternatives):
        self.jobs, self.links = {}, {}
        self.units, self.revisions = {}, {}
        if not alternatives:
            return
        scope = Scope("hindsight", bank)
        for docs in (accepted, alternatives):
            for key, rows in docs.items():
                facts = [campaign.original(scope, r) for r in rows]
                rev = campaign.revision(facts)
                self.revisions[facts[0].ref.source_id] = rev
                self.units.update((f.ref.unit_id, f) for f in facts)
                if key in alternatives:
                    self.jobs[key] = campaign.request_id(facts, [rev])

    def link(self, marker, ids):
        facts = [self.units[i] for i in ids]
        documents = {f.ref.source_id for f in facts}
        self.links[marker] = campaign.request_id(
            facts, [self.revisions[d] for d in documents]
        )


class Snapshot:
    """A bounded metadata read. The caller owns one repeatable-read transaction."""

    def __init__(self, policy, rows, empty, attempts, links):
        check(
            len(rows) <= MAX_DIRECT
            and len(empty) <= MAX_DIRECT
            and len(links) <= MAX_LINKS,
            "inventory limit",
        )
        self.bank = policy.bank
        self.documents = defaultdict(list)
        self.ids = {}
        self.links = sorted(links, key=lambda r: r[0])
        for row in rows:
            check(row["id"] not in self.ids, "duplicate fact")
            self.ids[row["id"]] = row
            if row["document_id"]:
                self.documents[row["document_id"]].append(row)
        ghosts = {r["document_id"]: r for r in empty}
        check(
            len(ghosts) == len(empty) and not ghosts.keys() & self.documents.keys(),
            "invalid document coverage",
        )
        check(
            len({r[0] for r in links}) == len(links)
            and sum(len(r[1] or ()) for r in links) <= 1_000_000,
            "invalid support coverage",
        )
        info, self.labels = _projection(policy, self.documents, ghosts, attempts)
        info["counts"]["excluded"]["unbound_fact"] += sum(
            not r["document_id"] for r in rows
        )
        self.mapping = {fingerprint([self.bank, "physical", d]): d for d in self.labels}
        self.meta = dict(
            info,
            schema=2,
            bank=self.bank,
            policy=policy.sha256,
            complete=True,
            bound=bool(self.documents),
            observations=sorted(sha(r[0]) for r in links),
            source=fingerprint([self.ids, ghosts, self.links]),
        )
        self.token = fingerprint(self.meta)

    def metadata(self):
        return dict(self.meta, token=self.token)

    def requested(self, token, documents):
        from .coverage import admit

        check(
            self.token == token
            and type(documents) is list
            and len(set(documents)) == len(documents),
            "stale selection",
        )
        permitted, _, _ = admit(self.meta, {})
        wanted = set(documents)
        check(wanted <= permitted, "denied selection")
        # No request can use one member to bypass a copy or multipart veto.
        groups = {self.meta["documents"][key]["group"] for key in wanted}
        check(
            all(
                k in wanted or self.meta["documents"][k]["group"] not in groups
                for k in permitted
            ),
            "partial turn",
        )
        return {r["id"] for k in wanted for r in self.documents[self.mapping[k]]}

    def facts(self, selected, values):
        check(set(values) == set(selected), "short text response")
        groups = defaultdict(list)
        info = self.meta["documents"]
        for k, d in info.items():
            if self.documents[self.mapping[k]][0]["id"] in selected:
                groups[d["group"]].append(k)
        accepted, aliases, blocked, disputed = {}, {}, {}, []
        alternatives = {}
        for group, keys in groups.items():
            copies = defaultdict(list)
            results = {}
            try:
                for k in keys:
                    doc = self.mapping[k]
                    rows = sorted(self.documents[doc], key=lambda r: r["id"])
                    evidence = [
                        _fact(r, self.labels[doc], values[r["id"]], self.bank)
                        for r in rows
                    ]
                    # Model call sizes are a host scheduling concern. Keep the
                    # single-record bound and reject the entire group on any
                    # unsafe member, including a later part or alternate copy.
                    require(all(_bounded([item]) for item in evidence), "size")
                    copies[info[k]["key"]].append((k, evidence))
                local = {}
                for same in copies.values():
                    same.sort(
                        key=lambda item: (
                            info[item[0]]["family"] != "codex_import",
                            item[0],
                        )
                    )
                    winner, records = same[0]
                    results[winner] = records
                    for other, alternative in same[1:]:
                        index = {r["comparison"]: r["id"] for r in records}
                        require(
                            len(index) == len(records) == len(alternative)
                            and set(index) == {r["comparison"] for r in alternative},
                            "conflicting_copy",
                        )
                        local[other] = {
                            r["id"]: index[r["comparison"]] for r in alternative
                        }
                accepted.update(results)
                aliases.update(local)
                alternatives.update(
                    (k, rows) for same in copies.values() for k, rows in same[1:]
                )
            except Denied as e:
                if str(e) == "conflicting_copy":
                    disputed.append(group)
                blocked.update({key: str(e) for key in keys})
        units = {r["id"]: r for records in accepted.values() for r in records}
        remap = {k: v for matched in aliases.values() for k, v in matched.items()}
        # Retain the exact historical request digests for nonwinning copies.
        # No rejected rows, extra text or alternate document IDs leave the gate.
        prior = _CopyRequests(self.bank, accepted, alternatives)
        supports = {}
        oversized = set()
        for uid, parents, created in self.links:
            marker = sha(uid)
            supports[marker] = None
            if (
                not parents
                or not 2 <= len(parents) <= MAX_SUPPORT_FACTS
                or len(set(parents)) != len(parents)
                or not all(isinstance(i, str) and i for i in parents)
            ):
                continue
            group = sorted({remap.get(i, i) for i in parents})
            if (
                not all(i in units for i in group)
                or len({units[i]["document_id"] for i in group}) < 2
            ):
                continue
            if not _bounded([units[i] for i in group]):
                oversized.add(tuple(group))
                continue
            supports[marker] = [group, created]
            if any(i in remap for i in parents):
                prior.link(marker, parents)
        return {
            "token": self.token,
            "documents": accepted,
            "aliases": aliases,
            "alias_jobs": prior.jobs,
            "alias_links": prior.links,
            "blocked": blocked,
            "disputes": sorted(disputed),
            "supports": supports,
            "oversized": len(oversized),
        }
