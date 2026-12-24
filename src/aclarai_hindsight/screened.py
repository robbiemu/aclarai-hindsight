"""Dedicated screened read capability. No stock reads, no writes or Page fallback."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import isfinite

from aclarai_contracts import Answer, Evidence, Inventory, Ref, Status

from . import campaign
from .coverage import REASONS
from .native import Unverified, check, evidence, pin
from .sources import HEX, fingerprint, sha


@dataclass(frozen=True)
class Proof:
    """Digest-only input to host revision planning. Not an occurrence grant."""

    key: str
    family: str
    historical_id: str
    received: float
    equivalent: str
    ambiguous: str
    physical: str
    copies: tuple[str, ...]
    dependencies: tuple[str, ...]
    observations: tuple[str, ...]
    turn: str = ""
    earlier: bool = False
    turn_conflict: bool = False
    # Each tuple identifies the exact part revision(s) of one campaign job.
    campaign_members: tuple[tuple[str, ...], ...] = ()
    joined: bool = False


def _timestamp(n):
    return type(n) in (float, int) and isfinite(n)


class ScreenedProvider:
    def __init__(self, scope, transport, policy, coverage):
        self.scope, self.transport, self.policy, self.coverage = (
            scope,
            transport,
            policy,
            coverage,
        )
        self.current = None

    def _read(self, name, **params):
        reply = self.transport.request(
            name,
            body=dict(authority=self.scope, policy=self.policy, **params),
            extension=True,
        )

        if name == "screened_facts" and reply.keys() == {"stale"}:
            self.current = None
            self._observe(reply["stale"])
            raise Unverified(Status.STALE, "screening changed before text")
        return reply

    def _observe(self, projection):
        meta = projection.copy()
        token = meta.pop("token")
        check(
            meta["bank"] == self.scope.workspace
            and meta["policy"] == self.policy
            and fingerprint(meta) == token,
            "invalid screening snapshot",
        )
        allowed, counts = self.coverage.observe(meta)
        return meta, token, allowed, counts

    def inventory(self):
        self.current = None
        try:
            meta, token, allowed, counts = self._observe(
                self._read("screening_inventory")
            )
            self.metrics, self.counts = dict(meta["metrics"]), counts
            self.metrics["sessions_without_receipts"] = sum(
                d["family"] == "hermes"
                and not d["turn"]
                and k not in self.coverage.state["receipts"]
                for k, d in meta["documents"].items()
            )
            self.meta = meta
            check(meta["bound"], "no bound evidence")
            if allowed:
                reply = self._read(
                    "screened_facts", token=token, documents=sorted(allowed)
                )
                check(reply["token"] == token, "stale screened facts")
            else:
                reply = {
                    "documents": {},
                    "aliases": {},
                    "alias_jobs": {},
                    "alias_links": {},
                    "blocked": {},
                    "disputes": [],
                    "oversized": 0,
                    "supports": dict.fromkeys(meta["observations"]),
                }
            self._assemble(reply, allowed, token)
            return self.current
        except (
            Unverified,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
            RecursionError,
            OverflowError,
        ):
            return Inventory(self.scope, (), complete=False)

    def _assemble(self, reply, allowed, token):
        info = self.meta["documents"]
        records, aliases, blocked = (
            reply[k] for k in ("documents", "aliases", "blocked")
        )
        check(
            records.keys() | aliases.keys() | blocked.keys() == allowed
            and len(records) + len(aliases) + len(blocked) == len(allowed),
            "short screened response",
        )
        check(reply["supports"].keys() == set(self.meta["observations"]))
        check(type(reply["oversized"]) is int and reply["oversized"] >= 0)
        self.counts["blocked"]["cross_size"] += reply["oversized"]
        check(set(blocked.values()) <= REASONS)
        self.counts["blocked"].update(blocked.values())
        denied_groups = {info[k]["group"] for k in blocked}
        check(set(reply["disputes"]) <= denied_groups)
        self.coverage.dispute(reply["disputes"])
        self.selected = records.keys() | aliases.keys()
        check(not any(info[k]["group"] in denied_groups for k in self.selected))
        self.coverage.verify(self.meta, self.selected)

        self.units, self.documents, self.originals = {}, {}, {}
        self.sources, self.content, self.relationships = {}, {}, defaultdict(list)
        self.received = {}
        by_key = {}
        for k, rows in records.items():
            d = info[k]
            check(
                d["key"] not in by_key
                and sorted(sha(r["id"]) for r in rows) == d["units"]
            )
            by_key[d["key"]] = k
            rows = sorted(rows, key=lambda r: r["id"])
            doc = rows[0]["document_id"]
            check(
                fingerprint([self.scope.workspace, "physical", doc]) == k
                and doc not in self.documents
            )
            self.documents[doc] = k
            comparisons = Counter(r["comparison"] for r in rows)
            citations = []
            for r in rows:
                unit = r["id"]
                check(
                    unit not in self.units
                    and r["document_id"] == doc
                    and HEX.fullmatch(r["comparison"])
                    and HEX.fullmatch(r["legacy"])
                    and _timestamp(r["received"])
                )
                item = evidence(self.scope, r)
                check(item.kind == "fact")
                self.units[unit] = item
                self.originals[unit] = campaign.original(self.scope, r)
                # Equal prose with no one-to-one mapping must retain its exact UUID.
                comparison = r["comparison"]
                citation = [
                    comparison,
                    "" if d["turn"] and comparisons[comparison] == 1 else unit,
                ]
                self.content[unit] = citation
                citations.append(citation)
            ids = [r["id"] for r in rows]
            binding = d["claims"][k]
            self.sources[k] = {
                "key": d["key"],
                "family": d["family"],
                "units": ids,
                "received": max(r["received"] for r in rows),
                "copies": [k],
                "legacy": campaign.revision([self.originals[i] for i in ids]),
                "equivalent": fingerprint([binding, sorted(citations)]),
                "ambiguous": fingerprint([binding, sorted(comparisons.elements())])
                if not d["turn"] or len(comparisons) != len(rows)
                else "",
            }
        self.alias_jobs = reply["alias_jobs"]
        self.alias_links = reply["alias_links"]
        check(
            self.alias_jobs.keys() == aliases.keys()
            and self.alias_links.keys() <= reply["supports"].keys()
            and all(HEX.fullmatch(v) for v in self.alias_jobs.values())
            and all(HEX.fullmatch(v) for v in self.alias_links.values())
        )
        for other, mapping in aliases.items():
            primary = by_key[info[other]["key"]]
            source = self.sources[primary]
            check(
                sorted(sha(i) for i in mapping) == info[other]["units"]
                and sorted(mapping.values()) == source["units"]
            )
            source["copies"].append(other)
        self.counts["excluded"]["duplicate_copy"] += len(aliases)
        for marker, link in reply["supports"].items():
            if link is None:
                continue
            unit_ids, when = link
            check(
                _timestamp(when)
                and 2 <= len(unit_ids) <= 24
                and unit_ids == sorted(set(unit_ids))
            )
            check(len({self.units[i].ref.source_id for i in unit_ids}) >= 2)
            self.relationships[tuple(unit_ids)].append(marker)
            self.received[marker] = when
        items = list(self.units.values())
        for ids in sorted(self.relationships):
            # Structural marker only. work() resolves its original leaves.
            refs = tuple(self.units[i].ref for i in ids)
            key = fingerprint(ids)
            items.append(
                Evidence(
                    Ref(self.scope, "support/" + key, "support/" + key, key),
                    "Immediate support",
                    kind="observation",
                    sources=refs,
                )
            )
        self.current = Inventory(
            self.scope, tuple(items), cursor=fingerprint([token, reply, self.counts])
        )

    def verify_selection(self, checkpoint=None):
        check(self.current is not None)
        if checkpoint is not None:
            check(checkpoint == self.coverage.state, "stale journal selection")
        self.coverage.verify(self.meta, self.selected)

    def synthesis_groups(self, payloads, jobs, history):
        from .turns import plan

        return plan(self, payloads, jobs, history)

    def proof(self, items):
        """Derive campaign and replacement keys for a validated workflow payload."""
        ids = tuple(sorted(i.ref.unit_id for i in items))
        check(
            self.current is not None
            and all(self.units[i.ref.unit_id] == i for i in items)
        )
        docs = {self.documents[e.ref.source_id] for e in items}
        sources = [self.sources[k] for k in sorted(docs)]
        historical = campaign.request_id(
            [self.originals[i] for i in ids], [s["legacy"] for s in sources]
        )
        received = max(s["received"] for s in sources)
        if len(sources) == 1:
            s = sources[0]
            check(list(ids) == s["units"])
            return Proof(
                s["key"],
                s["family"],
                historical,
                received,
                s["equivalent"],
                s["ambiguous"],
                next(iter(docs)),
                tuple(sorted(s["copies"])),
                (),
                (),
                self.meta["documents"][next(iter(docs))]["turn"],
                self.meta["documents"][next(iter(docs))]["earlier"],
            )
        markers = tuple(sorted(self.relationships[ids]))
        check(markers)
        support = sorted(
            (
                self.sources[self.documents[self.units[i].ref.source_id]]["equivalent"],
                self.content[i],
            )
            for i in ids
        )
        key = fingerprint(["support", self.scope.workspace, ids])
        return Proof(
            key,
            "cross",
            historical,
            max(received, min(self.received[m] for m in markers)),
            fingerprint(support),
            "",
            "",
            (),
            tuple(sorted(s["key"] for s in sources)),
            markers,
        )

    def resolve_snapshot(self, refs):
        """Pin within a screened batch. Visibility also requires a fresh final inventory."""
        if self.current is None:
            return Answer(Status.INCOMPLETE)
        try:
            self.verify_selection()
            return Answer(
                Status.COMPLETE, tuple(pin(self.units[r.unit_id], r) for r in refs)
            )
        except (Unverified, KeyError):
            return Answer(Status.STALE)

    def resolve_evidence(self, refs):
        self.inventory()
        return self.resolve_snapshot(refs)
