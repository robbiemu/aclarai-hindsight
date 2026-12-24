"""Persistent denial constraints for a screened inventory.

An observation is not a successful retain or an occurrence proof. These sets
only subtract from the server's currently permissible documents.
"""

from collections import Counter, defaultdict

from .native import check
from .sources import HEX, fingerprint

REASONS = frozenset(
    {
        "provenance",
        "source_rule",
        "incomplete_session",
        "inconsistent_group",
        "tags",
        "note",
        "restricted",
        "workspace",
        "metadata",
        "undated",
        "unbound_fact",
        "empty",
        "unverified_native",
        "failed_write",
        "unverified_write",
        "pending_write",
        "missing_codex_receipt",
        "consolidation",
        "consolidating",
        "size",
        "ambiguous_backfill",
        "empty_part",
        "excluded_copy",
        "excluded_session_part",
        "incomplete_turn",
        "changed_origin",
        "missing_receipts",
        "conflicting_copy",
        "earlier_answers",
        "cross_size",
        "duplicate_copy",
    }
)


def _hex(value):
    return type(value) is str and HEX.fullmatch(value)


def _ids(seq):
    return (
        isinstance(seq, list)
        and all(_hex(k) for k in seq)
        and len(set(seq)) == len(seq)
    )


def _natural(n):
    return type(n) is int and n >= 0


def validate(meta):
    """Do not allow arbitrary native fields to enter status or the checkpoint."""
    check(
        meta["schema"] == 2 and meta["complete"] is True and type(meta["bound"]) is bool
    )
    check(_ids(meta["observations"]) and _hex(meta["source"]))
    check(set(meta["counts"]) == {"excluded", "deferred", "blocked"})
    for counts in meta["counts"].values():
        check(counts.keys() <= REASONS and all(_natural(i) for i in counts.values()))
    check(
        set(meta["metrics"]) == {"parents_without_facts", "unlinked_empty_parents"}
        and all(_natural(i) for i in meta["metrics"].values())
    )
    check(meta["receipts"].keys() == meta["outcomes"].keys())
    for k, v in meta["receipts"].items():
        check(
            _hex(k)
            and _ids(v)
            and v
            and meta["outcomes"][k]
            in ("verified", "failed_write", "pending_write", "unverified_write")
        )
    for k, d in meta["documents"].items():
        check(_hex(k) and k in d["claims"] and _ids(d["units"]) and d["units"])
        check(all(_hex(a) and _hex(b) for a, b in d["claims"].items()))
        check(
            d["family"] in ("hermes", "codex_live", "codex_import")
            and _hex(d["group"])
            and _hex(d["key"])
            and (d["turn"] == "" or _hex(d["turn"]))
            and type(d["earlier"]) is bool
            and _natural(d["part"])
            and _natural(d["total"])
            and 1 <= d["part"] <= d["total"]
        )
        check(
            d["synthesis"] in ("turn", "document")
            and (d["synthesis"] != "turn" or d["turn"])
        )
        if "turn_group" in d:
            check(d["family"] == "hermes" and _hex(d["turn_group"]) and _hex(d["turn"]))
        if d["family"] == "hermes":
            session, index, marked = d["native"]
            check(
                _hex(session)
                and marked == bool(d["turn"])
                and (not marked or index is not None)
                and type(marked) is bool
                and (
                    index is None
                    or isinstance(index, str)
                    and index.isascii()
                    and index.isdigit()
                    and len(index) <= 10
                )
            )

            if "turn_group" in d:
                check(
                    d["group"] == fingerprint([session, "session-parts-v1"])
                    and d["turn_group"]
                    == fingerprint([meta["bank"], "slice", d["turn"], False])
                    and d["turn_group"] in d["claims"]
                )


def _sequence(docs, keys):
    # Part numbers are global, turn indices are local. Do not accept a
    # splice with reversed or skipped turns, even with all ordinals present.
    indexes = [
        int(docs[k]["native"][1]) for k in sorted(keys, key=lambda k: docs[k]["part"])
    ]
    return (
        len(set(indexes)) == 1
        or indexes[0] in (0, 1)
        and all(a <= b <= a + 1 for a, b in zip(indexes, indexes[1:], strict=False))
    )


def admit(meta, previous):
    """Evaluate live eligibility with historical vetoes, before a text call."""
    validate(meta)
    docs = meta["documents"]
    counts = {k: Counter(v) for k, v in meta["counts"].items()}
    receipts = previous.get("receipts", {}).copy()
    for doc, observed in meta["receipts"].items():
        receipts[doc] = sorted(set(receipts.get(doc, ())) | set(observed))

    bindings = previous.get("bindings", {}).copy()
    earlier = set(previous.get("earlier", ()))
    disputes = set(previous.get("disputes", ()))
    native = {
        s: {i: set(kinds) for i, kinds in indexes.items()}
        for s, indexes in previous.get("native", {}).items()
    }
    ordinals = set()
    new = defaultdict(set)
    incompatible = set()
    for doc, d in docs.items():
        if d["family"] == "hermes" and d["turn"]:
            if d.get("turn_group") in disputes:
                disputes.add(d["group"])
            ordinal = d["group"], d["part"]
            if ordinal in ordinals:
                disputes.add(d["group"])
            ordinals.add(ordinal)
        if any(bindings.get(k, b) != b for k, b in d["claims"].items()):
            incompatible.add(doc)
            continue
        for k, b in d["claims"].items():
            new[k].add(b)
        if d["earlier"]:
            earlier.add(d["turn"])
        if "native" in d:
            s, i, marked = d["native"]
            native.setdefault(s, {}).setdefault(i or "*", set()).add(marked)
    for k, values in new.items():
        bindings[k] = next(iter(values)) if len(values) == 1 else ""
    negative = {
        "receipts": receipts,
        "bindings": bindings,
        "earlier": sorted(earlier),
        "disputes": sorted(disputes),
        "native": {
            s: {i: sorted(flags) for i, flags in indexes.items()}
            for s, indexes in native.items()
        },
    }

    withheld = set()
    groups = defaultdict(list)
    current_earlier = {d["turn"] for d in docs.values() if d["earlier"]}
    for doc, d in docs.items():
        issue = None
        if d.get("withheld"):
            withheld.add(d["group"])
            continue
        if d["group"] in disputes:
            issue = "conflicting_copy"
        elif doc in incompatible or any(
            bindings.get(k) != b for k, b in d["claims"].items()
        ):
            issue = "changed_origin"
        elif not set(receipts.get(doc, ())).issubset(meta["receipts"].get(doc, ())):
            issue = "missing_receipts"
        elif d["family"] == "codex_live" and doc not in meta["outcomes"]:
            issue = "missing_codex_receipt"
        elif meta["outcomes"].get(doc, "verified") != "verified":
            issue = "unverified_write"
        elif d["family"] == "codex_live" and d["turn"] in earlier:
            counts["blocked"]["earlier_answers"] += 1
            if d["turn"] not in current_earlier:
                withheld.add(d["group"])
            continue
        elif "native" in d:
            session, index, marked = d["native"]
            indexes = native[session]
            if (
                (not marked) in indexes.get("*", set())
                or (
                    index is None
                    and any((not marked) in flags for flags in indexes.values())
                )
                or (not marked) in indexes.get(index, set())
            ):
                issue = "ambiguous_backfill"
        if issue:
            counts["blocked"][issue] += 1
            withheld.add(d["group"])
        else:
            groups[d["group"]].append(doc)
    permitted = set()
    for key, keys in groups.items():
        parts = {docs[k]["part"] for k in keys}
        session = "turn_group" in docs[keys[0]]
        if len({docs[k].get("synthesis", "document") for k in keys}) != 1:
            counts["blocked"]["inconsistent_group"] += len(keys)
        elif (
            key in withheld
            or any(docs[k]["total"] != len(parts) for k in keys)
            or session
            and not _sequence(docs, keys)
        ):
            counts["deferred"][
                "incomplete_session" if session else "incomplete_turn"
            ] += len(keys)
        else:
            permitted.update(keys)
    return permitted, negative, counts


class Coverage:
    """One journal scope. Save vetoes independently of successful discovery."""

    def __init__(self, scope, policy, initial, persist):
        check(not scope.tags and _hex(policy))
        self.binding = fingerprint([scope.workspace, policy, "coverage-v1"])
        check(
            not initial or initial.get("scope") == self.binding,
            "wrong screening authority",
        )
        self.state = dict(initial)
        self.persist = persist

    def observe(self, meta):
        allowed, negative, counts = admit(meta, self.state)
        negative["scope"] = self.binding
        if negative != self.state:
            self.persist(negative)
            self.state = negative
        return allowed, counts

    def dispute(self, groups):
        check(_ids(groups))
        union = sorted(set(self.state["disputes"]) | set(groups))
        if union != self.state["disputes"]:
            updated = dict(self.state, disputes=union)
            self.persist(updated)
            self.state = updated

    def verify(self, meta, selected):
        allowed, _, _ = admit(meta, self.state)
        check(selected <= allowed, "coverage changed before discovery")
        docs = meta["documents"]
        groups = {docs[k]["group"] for k in selected}
        check(
            all(k in selected or docs[k]["group"] not in groups for k in allowed),
            "partial coverage group",
        )
