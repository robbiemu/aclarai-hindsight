"""Optional turn synthesis after validating and deduplicating physical sources."""

from collections import defaultdict
from dataclasses import replace

from .native import check
from .sources import fingerprint


def plan(reader, payloads, jobs, history):
    """Return direct and joint proofs, retaining the original evidence references.

    A turn never absorbs a previous per-document decision, an imported
    campaign request, or an existing joint decision within that turn.
    """
    actions = []
    for items in payloads:
        proof = reader.proof(items)
        if proof.historical_id not in jobs:
            # The winning copy may differ from the one in the campaign.
            prior = (
                {reader.alias_jobs.get(k) for k in proof.copies}
                | {reader.alias_links.get(k) for k in proof.observations}
            ) & jobs
            if prior:
                proof = replace(proof, historical_id=min(prior))
        actions.append((proof, items))
    docs = reader.meta["documents"]
    turns = defaultdict(list)
    for proof, items in actions:
        if proof.dependencies:
            continue
        doc = docs[proof.physical]
        if doc.get("synthesis") == "turn":
            turns[doc.get("turn_group", doc["group"])].append((proof, items))

    if not turns:
        return actions
    previous = {row["key"] for row in history.values()}
    equivalents = {row["equivalent"] for row in history.values()}

    def retained(proof):
        return (
            proof.historical_id in jobs
            or proof.key in previous
            or proof.equivalent in equivalents
        )

    destinations = {}
    joined = []
    membership = {
        proof.key: turn for turn, parts in turns.items() for proof, _ in parts
    }
    # Historical protection belongs to the matched part revision, not the
    # currently winning physical copy or the digest of all its siblings.
    guarded = defaultdict(set)
    legacy = set()
    for row in history.values():
        for members in row.get("campaign_members", ()):
            guarded[row["key"]].add(tuple(members))
        if row.get("hold_reason") == "turn_conflict":
            # An earlier preview recorded no distinguishing member. Do not
            # guess which sibling can be released when its copy disappears.
            legacy.add(row["key"])
    direct = {p.key: p.equivalent for p, _ in actions if not p.dependencies}
    internal = defaultdict(set)
    preserve = set()
    for proof, _ in actions:
        if proof.dependencies and retained(proof):
            owners = {membership.get(k) for k in proof.dependencies}
            if len(owners) == 1:
                preserve.update(owners)
                if proof.historical_id in jobs:
                    internal[next(iter(owners))].add(
                        tuple(sorted(direct[k] for k in proof.dependencies))
                    )
    for turn, parts in turns.items():
        if len(parts) == 1:
            continue
        key = fingerprint(["turn-synthesis-v1", turn])
        members = {p.equivalent for p, _ in parts}
        campaign = internal[turn] | {
            (p.equivalent,) for p, _ in parts if p.historical_id in jobs
        }
        campaign.update(g for g in guarded[key] if members.issuperset(g))
        # A live sibling cannot grant catch-up to a pre-cutoff import.
        protected = (
            bool(campaign)
            or key in legacy
            or turn in preserve
            or any(retained(proof) for proof, _ in parts)
            or len({proof.family for proof, _ in parts}) != 1
        )
        if protected and key not in previous:
            continue
        parts.sort(key=lambda pair: docs[pair[0].physical]["part"])
        proofs = [proof for proof, _ in parts]
        check(len({p.turn for p in proofs}) == 1 and proofs[0].turn, "invalid turn")
        payload = tuple(e for _, items in parts for e in items)
        # A change of physical occurrence still needs confirmation even if
        # the logical turn and all its statements are unchanged.
        occurrence = fingerprint([p.physical for p in proofs])
        parent = replace(
            proofs[0],
            key=key,
            historical_id="",
            turn_conflict=protected,
            campaign_members=tuple(sorted(campaign)),
            joined=True,
            received=min(p.received for p in proofs),
            physical=occurrence,
            copies=(occurrence, *(k for p in proofs for k in p.copies)),
            equivalent=fingerprint(["turn", [p.equivalent for p in proofs]]),
            ambiguous=fingerprint(
                ["turn", [p.ambiguous or p.equivalent for p in proofs]]
            )
            if any(p.ambiguous for p in proofs)
            else "",
        )
        joined.append((parent, payload))
        destinations.update((p.key, key) for p in proofs)

    for proof, items in actions:
        if proof.key in destinations:
            continue
        if proof.dependencies:
            parents = tuple(
                sorted({destinations.get(k, k) for k in proof.dependencies})
            )
            if len(parents) < 2:
                # Already synthesized together. No independent joint evidence.
                continue
            proof = replace(proof, dependencies=parents)
        joined.append((proof, items))
    return joined
