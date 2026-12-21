"""Pure Hindsight policy for document replacement and fact continuity.

A document may be republished without establishing *any* fact identities.
Only the caller can supply trusted occurrence proofs, keyed by exact revision.
Neither native metadata, tags, chunk IDs nor text constitute such a proof.
"""

from collections import Counter, defaultdict

from aclarai_contracts import Evidence, Inventory, Ref, to_dict

from .native import digest


def _document_fact(item: Evidence) -> bool:
    ref = item.ref
    native = item.metadata.get("hindsight")
    return (
        ref.scope.provider == "hindsight"
        and ref.source_id != ref.unit_id
        and ref.start is None
        and ref.end is None
        and item.valid is True
        and item.kind == "fact"
        and not item.sources
        and bool(item.text.strip())
        and set(ref.scope.tags).issubset(item.tags)
        and isinstance(native, dict)
        and native.get("type") in ("world", "experience")
    )


def can_supersede(
    source_id: str,
    old: frozenset[tuple[str, str]],
    current: tuple[Evidence, ...],
    inventory: Inventory,
) -> bool:
    """Allow only whole-document re-extraction with no surviving prior units.

    The host groups all facts of this source from the validated inventory and
    separately protects applied reviews. A hold anywhere blocks replacement.
    """
    return (
        inventory.complete
        and not inventory.holds
        and bool(old)
        and bool(current)
        and all(source == source_id != unit for source, unit in old)
        and all(
            _document_fact(item)
            and item.ref.scope == inventory.scope
            and item.ref.source_id == source_id
            and (source_id, item.ref.unit_id) not in old
            for item in current
        )
    )


def _support(item: Evidence) -> str:
    # Compare canonical JSON, including nested metadata where Python equality
    # would otherwise equate Boolean and numeric values. Only strip bookkeeping
    # at the native level, mirroring native.evidence's revision policy.
    snapshot = to_dict(item)
    del snapshot["ref"]["unit_id"], snapshot["ref"]["revision"]
    native = snapshot["metadata"]["hindsight"]
    native.pop("consolidated_at", None)
    native.pop("consolidation_failed_at", None)
    return digest(snapshot)


def equivalent(before: Evidence, after: Evidence) -> bool:
    """Check unchanged support for a possible human confirmation, without proof."""
    return (
        _document_fact(before)
        and _document_fact(after)
        and _support(before) == _support(after)
    )


class _Changes:
    """Index changed units, counting possible collisions across *all* units."""

    def __init__(self, items, other_ids, proofs):
        self.text_count = Counter()
        self.proof_count = Counter()
        self.by_text = defaultdict(list)
        self.by_proof = defaultdict(list)
        for item in items:
            changed = item.ref.unit_id not in other_ids
            self.text_count[item.text] += 1
            if changed:
                self.by_text[item.text].append(item)
            proof = proofs.get(item.ref)
            if isinstance(proof, str) and proof.strip():
                self.proof_count[proof] += 1
                if changed:
                    self.by_proof[proof].append(item)


def _pairs(removed, added):
    for key, before in removed.items():
        after = added.get(key, ())
        if len(before) == len(after) == 1:
            yield key, before[0], after[0]


def classify(
    previous: tuple[Evidence, ...],
    current: tuple[Evidence, ...],
    previous_proofs: dict[Ref, str],
    current_proofs: dict[Ref, str],
) -> dict[tuple[Ref, Ref], str]:
    """Compare full active fact sets for one scoped document, including survivors.

    Pair unique occurrences first, then suggest exact-text matches for review.
    Never guess among multiple removals or additions, infer a split or merge,
    or treat a surviving UUID with a new revision as a replacement. Hash indexes
    keep work and space linear in the number of facts, plus support comparisons
    for distinct pairs. Repeated text never generates a Cartesian product.
    """
    if not previous or not current:
        return {}
    ref = previous[0].ref
    if any(
        not _document_fact(item)
        or item.ref.scope != ref.scope
        or item.ref.source_id != ref.source_id
        for group in (previous, current)
        for item in group
    ):
        return {}
    old_ids = {item.ref.unit_id for item in previous}
    new_ids = {item.ref.unit_id for item in current}
    if len(old_ids) != len(previous) or len(new_ids) != len(current):
        return {}

    removed = _Changes(previous, new_ids, previous_proofs)
    added = _Changes(current, old_ids, current_proofs)
    result = {}
    paired = set()
    for proof, before, after in _pairs(removed.by_proof, added.by_proof):
        same = (
            removed.proof_count[proof] == added.proof_count[proof] == 1
            and removed.text_count[before.text] == added.text_count[after.text] == 1
            and equivalent(before, after)
        )
        result[before.ref, after.ref] = "same" if same else "candidate"
        paired.update((before.ref, after.ref))
    for _, before, after in _pairs(removed.by_text, added.by_text):
        if before.ref not in paired and after.ref not in paired:
            result[before.ref, after.ref] = "candidate"
    return result


def screened_replacement(proof, prior, aliases, confirmed, live_turns):
    """Carry historical decisions, never a staged citation, across storage IDs.

    The host supplies prior digest-only decisions. This comparison cannot
    resolve a native fact identity for the ordinary evidence journal.
    """
    if proof.earlier and proof.turn in live_turns:
        return "hold"
    if "frozen" in aliases:
        return "frozen"
    if aliases & {"staged", "hold"}:
        return "hold"
    if "historical" in aliases:
        return "historical"
    if aliases:
        return "pending"
    if proof.ambiguous and any(row["ambiguous"] == proof.ambiguous for row in prior):
        return "hold"
    if prior and proof.physical and proof.physical not in confirmed:
        return "hold"
    return None
