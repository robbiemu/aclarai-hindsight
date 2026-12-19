"""Conservative Page validation for Hindsight 1.3.1 (no refresh or mutations)."""

import re
from datetime import datetime
from hashlib import sha256

from aclarai_contracts import Hold, Page, Status

from .native import Unverified, check, tags
from .transport import segment

_REFRESH = "refresh_mental_model"
_OUTCOMES = {"content_written", "content_unchanged", "content_preserved_no_new_facts"}
_PURPOSES = {"synthesis", "concept", "topic", "subject"}


def _when(text):
    dt = datetime.fromisoformat(text)
    check(dt.tzinfo is not None, "missing offset")
    return dt


def _tree(provider):
    response = provider._get("pages/tree", detail="metadata", **provider._filters())
    bank = provider.scope.workspace
    check(response.get("bank_id", bank) == bank, "unexpected tree bank", Status.DENIED)
    nodes = response["roots"]
    seen = set()
    pages = {}

    def visit(rows, parent=None):
        check(isinstance(rows, list), "partial Page tree")
        for row in rows:
            check(
                row.get("bank_id", bank) == bank, "unexpected tree bank", Status.DENIED
            )
            uid = segment(row["id"])
            check(uid not in seen and row["parent_id"] == parent, "invalid Page tree")
            seen.add(uid)
            if row["kind"] == "page":
                check(
                    "tags" not in row or set(provider.scope.tags).issubset(tags(row)),
                    "unexpected Page scope",
                    Status.DENIED,
                )
                model = segment(row["mental_model_id"])
                check(model not in pages, "duplicate backing model")
                pages[model] = row
            else:
                check(
                    row["kind"] == "folder" and not row.get("mental_model_id"),
                    "unexpected tree node",
                )
            visit(row["children"], uid)

    visit(nodes)
    return pages


def _refresh(provider, model, ops):
    mid = model["id"]
    relevant = [o for o in ops if o["mental_model_id"] == mid]
    check(
        relevant
        and not any(o["status"] in ("pending", "processing") for o in relevant),
        "missing or pending refresh",
    )
    relevant.sort(key=lambda o: _when(o["created_at"]), reverse=True)
    latest = relevant[0]
    check(
        len(relevant) == 1
        or _when(latest["created_at"]) > _when(relevant[1]["created_at"]),
        "ambiguous refresh order",
    )
    check(
        latest["status"] == "completed"
        and latest["operation_type"] == _REFRESH
        and not latest.get("error_message")
        and latest["details"]["outcome"] in _OUTCOMES
        and not latest["details"].get("failure_reason"),
        "failed refresh",
    )
    status = provider._get("operations/" + segment(latest["id"]))
    check(
        all(
            status[key] == latest[key]
            for key in (
                "operation_id",
                "operation_type",
                "mental_model_id",
                "status",
                "details",
                "created_at",
                "completed_at",
            )
        )
        and status["operation_id"] == latest["id"]
        and not status.get("error_message"),
        "inconsistent refresh operation",
    )
    refreshed = _when(model["last_refreshed_at"])
    check(
        _when(latest["created_at"]) <= refreshed <= _when(latest["completed_at"]),
        "model does not match refresh window",
    )
    check(
        all(
            _when(op.get("completed_at") or op["updated_at"]) <= refreshed
            for op in relevant[1:]
        ),
        "overlapping or unresolved refresh",
    )
    history = provider._get("mental-models/" + mid + "/history")
    check(isinstance(history, list), "invalid history")
    for entry in history:
        changed = _when(entry["changed_at"])
        check(
            changed <= refreshed
            and (
                entry.get("kind") is None
                or entry["kind"] == "refresh_failed"
                and changed < refreshed
            ),
            "unresolved Page history",
        )


def _citations(response, items, watermark):
    based = response["based_on"]
    check(
        isinstance(based, dict) and not response.get("refresh_skipped"),
        "incomplete grounding",
    )
    refs = {}
    for kind, rows in based.items():
        check(
            isinstance(rows, list)
            and (not rows or kind in ("world", "experience", "observation")),
            "unverified grounding type",
        )
        for row in rows:
            unit = segment(row["id"])
            item = items.get(unit)
            check(
                item
                and item.metadata["hindsight"]["type"] == kind
                and row.get("type", kind) == kind
                and row["text"] == item.text
                and (row["context"] or "") == item.conditions,
                "missing or changed Page citation",
            )
            for current in (item, *(items[r.unit_id] for r in item.sources)):
                edited = current.metadata["hindsight"].get("edited_at")
                check(
                    not edited or _when(edited) <= watermark,
                    "citation edited after refresh",
                )
            refs[unit] = item.ref
    check(refs, "ungrounded Page")
    return tuple(refs[k] for k in sorted(refs))


def _page(provider, node, listed, ops, items):
    uid = node["id"]
    mid = node["mental_model_id"]
    page = provider._get("pages/" + uid)
    model = provider._get("mental-models/" + mid, detail="full")
    check(
        page["id"] == uid
        and model["id"] == mid
        and model["bank_id"] == provider.scope.workspace
        and model["is_page"] is True,
        "inconsistent Page identities",
    )
    original = tags(model)
    check(
        original == tags(node) == tags(listed)
        and set(provider.scope.tags) <= set(original)
        and tags(page) == tuple(t for t in original if not t.startswith("type:")),
        "inconsistent Page scope",
    )
    purpose = [t[5:].strip() for t in original if t.startswith("type:")]
    check(
        len(purpose) <= 1 and page["type"] == (purpose[0] if purpose else "page"),
        "inconsistent Page purpose",
    )
    kind = page["type"].lower()
    check(kind in _PURPOSES, "outside publication purposes")
    check(
        all(
            row["is_stale"] is False and row["last_refresh_failed_at"] is None
            for row in (node, listed, model)
        ),
        "stale or failed Page",
    )
    check(
        model["last_memory_seen_at"]
        and page["timestamp"]
        == node["timestamp"]
        == listed["last_refreshed_at"]
        == model["last_refreshed_at"],
        "unverified Page watermark",
    )
    watermark = _when(model["last_memory_seen_at"])
    body = page["body"]
    check(
        isinstance(body, str)
        and body.strip()
        and body == model["content"]
        and not re.fullmatch(
            r"[\W_]*(?:no (?:content|data|information|answer|facts)(?: available| yet)?|"
            r"tbd|todo|placeholder|pending|n/a)?[\W_]*",
            body.strip(),
            re.IGNORECASE,
        ),
        "empty, placeholder or inconsistent Page",
    )
    _refresh(provider, model, ops)
    refs = _citations(model["reflect_response"], items, watermark)
    return Page(
        uid,
        page["name"],
        body,
        kind,
        refs,
        original,
        "stock",
        sha256(body.encode()).hexdigest(),
    )


def validated_pages(provider, items, holds):
    tree = _tree(provider)
    models = provider._list(
        "mental-models", detail="metadata", **provider._filters("all")
    )
    check(
        all(
            m["bank_id"] == provider.scope.workspace
            and type(m["is_page"]) is bool
            and set(provider.scope.tags) <= set(tags(m))
            for m in models.values()
        ),
        "incomplete model scope",
    )
    check(
        set(tree) == {mid for mid, m in models.items() if m["is_page"]},
        "incomplete Page inventory",
    )
    if not tree:
        return ()
    operations = provider._list("operations", key="operations", type=_REFRESH)
    pages = []
    for mid, node in sorted(tree.items()):
        try:
            pages.append(_page(provider, node, models[mid], operations.values(), items))
        except Unverified as problem:
            holds.append(Hold(node["id"], problem.reason))
        except (KeyError, IndexError, ValueError, TypeError, AttributeError):
            holds.append(Hold(node["id"], "malformed Page evidence"))
    return tuple(pages)
