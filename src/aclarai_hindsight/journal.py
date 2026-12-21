"""Append-only, scoped evidence history. Never resolves a live citation.

The host stages immutable objects and commits only their heads with the scan
checkpoint. A failed scan or a crash can leave an unreachable object, never a
partially updated mapping. Each object describes one changed document.
"""

from collections import defaultdict

from aclarai_contracts import (
    Evidence,
    EvidenceIdentity,
    EvidenceRevision,
    Succession,
    from_dict,
    to_dict,
)

from .continuity import can_supersede, classify, equivalent, screened_replacement
from .native import digest


def _revision(item, logical_id):
    ref = item.ref
    return EvidenceRevision(EvidenceIdentity(ref.scope, ref.source_id, logical_id), ref)


def _index(record):
    return {
        row["evidence"]["ref"]["unit_id"]: (
            from_dict(Evidence, row["evidence"]),
            row["id"],
        )
        for row in record["facts"]
    }


def _proofs(provider, inventory):
    # This optional, provider-owned capability must attest the exact supporting
    # occurrence for each revision. The stock broker has no such capability.
    verify = getattr(provider, "verified_occurrences", None)
    if verify is None:
        return {}
    result = verify(inventory)
    refs = {item.ref for item in inventory.evidence}
    if not isinstance(result, dict) or any(
        ref not in refs or not isinstance(value, str) or not value.strip()
        for ref, value in result.items()
    ):
        raise ValueError("invalid occurrence proof")
    return {ref: digest(["occurrence-v1", value]) for ref, value in result.items()}


class EvidenceJournal:
    """Hindsight policy and mappings with host-supplied private blob storage."""

    can_supersede = staticmethod(can_supersede)
    screened_replacement = staticmethod(screened_replacement)

    def __init__(self, scope, read, write):
        if scope.provider != "hindsight":
            raise ValueError("wrong evidence authority")
        self.scope = scope
        self.read, self.write = read, write

    def screening_coverage(self, policy_sha256, previous, persist):
        """Digest-only denial history. Never advance evidence or grant a read."""
        from .coverage import Coverage

        return Coverage(self.scope, policy_sha256, previous, persist)

    def _load(self, source, head):
        record = self.read(head)
        if (
            digest(record) != head
            or record["schema"] != 1
            or record["scope"] != to_dict(self.scope)
            or record["source_id"] != source
        ):
            raise ValueError("evidence history mismatch")
        return record

    def _store(self, record):
        head = digest(record)
        self.write(head, record)
        batches = record["open"].values()
        return {
            "head": head,
            "pending": sum(len(b["before"]) for b in batches),
            "without_target": sum(len(b["before"]) for b in batches if not b["after"]),
        }

    def _checked(self, source, head, inventory, provider):
        current = self._load(source, head)
        proofs = _proofs(provider, inventory)
        live = {
            e.ref.unit_id: e
            for e in inventory.evidence
            if e.kind == "fact" and not e.sources and e.ref.source_id == source
        }
        if (
            inventory.scope != self.scope
            or not inventory.complete
            or inventory.holds
            or {k: e.ref for k, e in live.items()}
            != {k: e.ref for k, (e, _) in _index(current).items()}
            or current["proofs"]
            != {k: proofs[e.ref] for k, e in live.items() if e.ref in proofs}
        ):
            raise ValueError("reconcile changed evidence or occurrence proofs")
        return current

    def resolve(self, source, head, logical_id, inventory, provider):
        record = self._checked(source, head, inventory, provider)
        matches = [row for row in record["facts"] if row["id"] == logical_id]
        if len(matches) == 1:
            ref = matches[0]["evidence"]["ref"]
            for item in inventory.evidence:
                if to_dict(item.ref) == ref:
                    return {"id": logical_id, "evidence": to_dict(item)}
        return None

    def advance(self, heads, inventory, provider, *, unchanged=False):
        """Derive new heads only from a complete, stable, authorized scan."""
        if inventory.scope != self.scope or not inventory.complete or inventory.holds:
            raise ValueError("unverified inventory")
        # The host compares complete checkpoint fingerprints. A proof source
        # can change independently and therefore always requires a fresh read.
        if unchanged and getattr(provider, "verified_occurrences", None) is None:
            return heads
        proofs = _proofs(provider, inventory)
        groups = defaultdict(dict)
        for item in inventory.evidence:
            ref = item.ref
            if (
                ref.scope != self.scope
                or not item.valid
                or not set(self.scope.tags).issubset(item.tags)
            ):
                raise ValueError("invalid evidence scope")
            if item.kind != "fact" or item.sources:
                continue
            if ref.start is not None or ref.unit_id in groups[ref.source_id]:
                raise ValueError("ambiguous evidence")
            groups[ref.source_id][ref.unit_id] = item

        updated = dict(heads)
        for source in sorted(heads.keys() | groups.keys()):
            head = heads.get(source, {}).get("head")
            previous = (
                self._load(source, head)
                if head
                else {
                    "facts": [],
                    "proofs": {},
                    "anchors": {},
                    "open": {},
                    "relations": [],
                }
            )
            now = groups[source]
            old = _index(previous)
            current_proofs = {
                unit: proofs[item.ref]
                for unit, item in now.items()
                if item.ref in proofs
            }
            pinned = {k for k in old.keys() & now.keys() if old[k][0].ref == now[k].ref}
            for k in pinned:
                if old[k][0] != now[k] and not equivalent(old[k][0], now[k]):
                    raise ValueError("conflicting evidence for a pinned revision")
                if k in previous["proofs"] and previous["proofs"][
                    k
                ] != current_proofs.get(k):
                    raise ValueError("changed proof for a pinned revision")
                if (
                    k in previous["anchors"]
                    and k in current_proofs
                    and previous["anchors"][k] != current_proofs[k]
                ):
                    raise ValueError("occurrence contradicts reviewed lineage")
            if (
                len(pinned) == len(old) == len(now)
                and current_proofs == previous["proofs"]
            ):
                continue

            pairs = classify(
                tuple(e for e, _ in old.values()),
                tuple(now.values()),
                {old[k][0].ref: value for k, value in previous["proofs"].items()},
                proofs,
            )
            # A correction can change the evidence even under a surviving UUID.
            kept = pinned | {
                k
                for k in (old.keys() & now.keys()) - pinned
                if equivalent(old[k][0], now[k])
                and previous["proofs"].get(k) == current_proofs.get(k)
            }
            ids = {
                k: old[k][1] if k in kept else digest(["evidence-v1", e.ref, head])
                for k, e in now.items()
            }
            # An unrelated append must not silently settle an earlier review.
            # Retain the original before snapshot and only still-pinned targets.
            batches = {
                base: {
                    "before": batch["before"],
                    "after": sorted(pinned.intersection(batch["after"])),
                }
                for base, batch in previous["open"].items()
            }
            pending = old.keys() - kept
            added = now.keys() - kept
            relations = [
                link
                for link in previous["relations"]
                if link["relation"] == "candidate"
                and link["successors"][0]["ref"]["unit_id"] in pinned
            ]
            for (before, after), relation in pairs.items():
                left = _revision(*old[before.unit_id])
                if relation == "same":
                    ids[after.unit_id] = left.identity.id
                    pending.remove(before.unit_id)
                    added.remove(after.unit_id)
                right = _revision(now[after.unit_id], ids[after.unit_id])
                relations.append(to_dict(Succession((left,), (right,), relation)))

            if pending:
                batches[head] = {"before": sorted(pending), "after": sorted(added)}
            updated[source] = self._store(
                {
                    "schema": 1,
                    "scope": to_dict(self.scope),
                    "source_id": source,
                    "previous": head,
                    "origin": "scan",
                    "facts": [
                        {"id": ids[k], "evidence": to_dict(now[k])} for k in sorted(now)
                    ],
                    "proofs": current_proofs,
                    "anchors": {
                        k: v for k, v in previous["anchors"].items() if k in kept
                    },
                    "relations": sorted(relations, key=digest),
                    "open": batches,
                }
            )
        return updated

    def describe(self, source, head):
        """Read the chain pinned by the workspace, including superseded proposals."""
        records = []
        cursor = head
        while cursor:
            entry = self._load(source, cursor)
            # No raw occurrence proofs are exposed to the editor or CLI.
            records.append(
                {
                    "head": cursor,
                    **{
                        k: v for k, v in entry.items() if k not in ("proofs", "anchors")
                    },
                }
            )
            cursor = entry["previous"]
        return {
            "head": head,
            "source_id": source,
            "current": records[0]["facts"],
            "pending": sorted(
                k for b in records[0]["open"].values() for k in b["before"]
            ),
            "history": records[::-1],
        }

    def decide(
        self,
        source,
        head,
        inventory,
        provider,
        relation,
        before,
        after,
        confirm_occurrence=False,
        base=None,
    ):
        """Record one reviewed decision against an exact old and new document."""
        current = self._checked(source, head, inventory, provider)
        options = [
            key
            for key, batch in current["open"].items()
            if (base is None or key == base)
            and set(before) <= set(batch["before"])
            and set(after) <= set(batch["after"])
        ]
        if (
            len(options) != 1
            or not before
            or relation not in {"same", "merge", "split", "correction", "withdrawn"}
        ):
            raise ValueError("not an open evidence decision")
        key = options[0]
        prior = self._load(source, key)
        old, new = _index(prior), _index(current)
        chosen = set(after)
        left = tuple(_revision(*old[u]) for u in sorted(before))
        anchors = current["anchors"].copy()
        if relation == "same":
            if (
                confirm_occurrence is not True
                or len(before) != 1
                or len(after) != 1
                or not equivalent(old[before[0]][0], new[after[0]][0])
            ):
                raise ValueError("cannot confirm this occurrence")
            previous_proof = prior["proofs"].get(before[0]) or prior["anchors"].get(
                before[0]
            )
            new_proof = current["proofs"].get(after[0])
            if previous_proof and new_proof and previous_proof != new_proof:
                raise ValueError("conflicting occurrence proofs")
            # A reviewer can attest continuity across a gap in provider proof.
            # Keep the last known proof for conflict checks only. It can never
            # substitute for a fresh provider attestation in automatic matching.
            if previous_proof and not new_proof:
                anchors[after[0]] = previous_proof
            item, _ = new[after[0]]
            new[after[0]] = item, left[0].identity.id
        right = tuple(_revision(*new[u]) for u in sorted(after))
        decision = Succession(left, right, relation)
        retired = to_dict(left)
        remaining = [
            link
            for link in current["relations"]
            if link["relation"] != "candidate"
            or (
                link["predecessors"][0] not in retired
                and link["successors"][0]["ref"]["unit_id"] not in chosen
            )
        ]
        batches = current["open"].copy()
        batch = batches.pop(key)
        unresolved = set(batch["before"]) - set(before)
        if unresolved:
            batches[key] = {
                "before": sorted(unresolved),
                "after": sorted(set(batch["after"]) - chosen),
            }
        return self._store(
            {
                **current,
                "previous": head,
                "origin": "review",
                "open": batches,
                "anchors": anchors,
                "relations": [*remaining, to_dict(decision)],
                "facts": [
                    {"id": logical_id, "evidence": to_dict(item)}
                    for item, logical_id in new.values()
                ],
            }
        )
