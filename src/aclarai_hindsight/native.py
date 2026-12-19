"""One interpretation of native memory details on both sides of the API."""

import json
from dataclasses import replace
from hashlib import sha256

from aclarai_contracts import Evidence, Ref, Scope, Status, to_dict


class Unverified(Exception):
    def __init__(self, status: Status, reason: str):
        self.status, self.reason = status, reason
        super().__init__(reason)


def check(condition, reason="incomplete response", status=Status.INCOMPLETE):
    if not condition:
        raise Unverified(status, reason)


def digest(data):
    return sha256(
        json.dumps(
            to_dict(data), sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def tags(row):
    raw = row["tags"]
    check(isinstance(raw, list) and all(isinstance(t, str) and t.strip() for t in raw))
    return tuple(sorted(set(raw)))


def lineage(scope: Scope, row: dict) -> tuple[str, ...]:
    check(set(scope.tags).issubset(tags(row)), "scope denied", Status.DENIED)
    check(
        row.get("bank_id", scope.workspace) == scope.workspace,
        "scope denied",
        Status.DENIED,
    )
    check(
        row["state"] == "valid" and not row.get("invalidated_at"),
        "inactive citation",
        Status.STALE,
    )
    check(
        isinstance(row["text"], str) and row["text"].strip(), "empty fact", Status.STALE
    )
    check(row["type"] in ("observation", "world", "experience"), "unknown fact type")
    ids = row.get("source_memory_ids", [])
    check(isinstance(ids, list) and all(isinstance(id, str) and id for id in ids))
    check(
        len(set(ids)) == len(ids) and bool(ids) == (row["type"] == "observation"),
        "missing observation lineage",
    )
    check(row["id"] not in ids, "circular observation lineage")
    return tuple(sorted(ids))


def evidence(scope: Scope, row: dict, sources: tuple[Evidence, ...] = ()) -> Evidence:
    expected = lineage(scope, row)
    check(
        tuple(s.ref.unit_id for s in sources) == expected
        and all(s.kind == "fact" and s.ref.scope == scope for s in sources),
        "invalid observation lineage",
    )
    original = row.get("source_memories")
    if original is not None:
        check(
            len(original) == len(sources)
            and sorted((r["id"], r["text"]) for r in original)
            == [(s.ref.unit_id, s.text) for s in sources],
            "source memory changed",
            Status.STALE,
        )
    source_id = row.get("document_id") or row["id"]
    meta = {
        k: row.get(k)
        for k in (
            "type",
            "chunk_id",
            "occurred_start",
            "occurred_end",
            "mentioned_at",
            "date",
            "metadata",
            "edited_at",
            "consolidated_at",
            "consolidation_failed_at",
        )
    }
    # Bind the observed content, source, attribution and the full underlying revisions.
    # A bookkeeping-only consolidation timestamp cannot change a fact's meaning.
    revision = digest(
        [
            row["id"],
            source_id,
            row["text"],
            row.get("context") or "",
            tags(row),
            {
                k: v
                for k, v in meta.items()
                if k not in ("consolidated_at", "consolidation_failed_at")
            },
            [s.ref for s in sources],
        ]
    )
    return Evidence(
        Ref(scope, source_id, row["id"], revision),
        row["text"],
        row.get("context") or "",
        row.get("occurred_start") or row.get("date") or row.get("mentioned_at") or "",
        tags(row),
        "observation" if expected else "fact",
        tuple(s.ref for s in sources),
        metadata={"hindsight": meta},
    )


def pin(item: Evidence, ref: Ref) -> Evidence:
    check(
        ref == replace(item.ref, start=ref.start, end=ref.end)
        and (ref.end is None or ref.end <= len(item.text)),
        "citation changed",
        Status.STALE,
    )
    return replace(item, ref=ref)
