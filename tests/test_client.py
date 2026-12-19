"""Offline contract and negative checks. No provider dependencies."""

import json
import socket
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from aclarai_contracts import Ref, Scope, Status

from aclarai_hindsight import HindsightProvider
from aclarai_hindsight.native import Unverified

SCOPE = Scope("hindsight", "research", ("trial",))
STAMP = "2026-02-01T12:30:00+00:00"


def client(**kwargs):
    return HindsightProvider(
        SCOPE, base_url="http://127.0.0.1:1", token_file="/unused", **kwargs
    )


def rows(items):
    return {"items": items, "total": len(items), "offset": 0, "limit": 100}


def memory(id="fact", **kwargs):
    return {
        "id": id,
        "type": "world",
        "state": "valid",
        "text": "An observation.",
        "document_id": "doc",
        "context": "During a test.",
        "tags": ["trial"],
        **kwargs,
    }


def listing(*items):
    return rows([dict(r, fact_type=r["type"]) for r in items])


def endpoint():
    item = memory()
    model = {
        "id": "model",
        "bank_id": "research",
        "name": "Name",
        "tags": ["trial", "type:synthesis"],
        "last_refreshed_at": STAMP,
        "last_memory_seen_at": STAMP,
        "is_page": True,
        "is_stale": False,
        "last_refresh_failed_at": None,
        "content": "Observed in this limited case.",
        "reflect_response": {
            "based_on": {
                "world": [
                    {"id": "fact", "text": item["text"], "context": item["context"]}
                ]
            }
        },
    }
    node = {
        "id": "page",
        "kind": "page",
        "mental_model_id": "model",
        "parent_id": "folder",
        "tags": model["tags"],
        "children": [],
        "timestamp": STAMP,
        "is_stale": False,
        "last_refresh_failed_at": None,
    }
    op = {
        "id": "op",
        "operation_id": "op",
        "operation_type": "refresh_mental_model",
        "mental_model_id": "model",
        "status": "completed",
        "details": {"outcome": "content_written"},
        "created_at": STAMP,
        "completed_at": STAMP,
    }
    return {
        "memories/list": listing(item),
        "memories/fact": item,
        "mental-models": rows([model.copy()]),
        "mental-models/model": model,
        "mental-models/model/history": [],
        "pages/tree": {
            "roots": [
                {
                    "id": "folder",
                    "kind": "folder",
                    "children": [node],
                    "parent_id": None,
                }
            ]
        },
        "pages/page": {
            "id": "page",
            "name": "Name",
            "body": model["content"],
            "type": "synthesis",
            "tags": ["trial"],
            "timestamp": STAMP,
        },
        "operations": {
            "operations": [op],
            "total": 1,
            "limit": 100,
            "offset": 0,
            "bank_id": "research",
        },
        "operations/op": op.copy(),
    }


def with_routes(data, **options):
    provider = client(**options)
    calls = []

    def request(path, params, **kwargs):
        calls.append((path, params, kwargs))
        return data[path]

    provider._transport.request = request
    return provider, calls


def test_local_ranking_does_not_disclose_matches_or_queries():
    data = endpoint()
    second = memory("different", text="A separate test.")
    data.update(
        {
            "memories/different": second,
            "memories/list": listing(second, data["memories/fact"]),
        }
    )
    provider, calls = with_routes(data)
    assert len(provider.find_candidates("test", 3).items) == 1
    requests = calls.copy()
    calls.clear()
    assert provider.find_candidates("private sentinel", 3).items == ()
    assert calls == requests and "private sentinel" not in str(calls)
    assert provider.related_to("G").status == Status.UNSUPPORTED
    assert not hasattr(provider, "approve")
    assert provider.inventory().pages[0].kind == "synthesis"


@pytest.mark.parametrize(
    "fault",
    [
        "short",
        "duplicate",
        "offset",
        "foreign",
        "tag",
        "orphan",
        "tree",
        "opbank",
        "modelbank",
        "badid",
    ],
)
def test_incomplete_scan_is_not_an_empty_result(fault):
    data = endpoint()
    listing = data["memories/list"]
    if fault == "short":
        listing["total"] = 2
    elif fault == "duplicate":
        listing["total"] = 2
        listing["items"] *= 2
    elif fault == "offset":
        listing["offset"] = 1
    elif fault == "foreign":
        data["memories/fact"]["bank_id"] = "another"
    elif fault == "tag":
        data["memories/fact"]["tags"] = []
    elif fault == "orphan":
        data["pages/tree"]["roots"] = []
    elif fault == "tree":
        data["pages/tree"]["roots"][0]["parent_id"] = "unknown"
    elif fault == "opbank":
        data["operations"]["bank_id"] = "another"
    elif fault == "modelbank":
        data["mental-models"]["items"][0]["bank_id"] = "another"
    elif fault == "badid":
        listing["items"][0]["id"] = "../other"
    provider, _ = with_routes(data)
    inv = provider.inventory()
    assert not inv.complete and not inv.pages and not inv.evidence and inv.holds


@pytest.mark.parametrize(
    "fault",
    [
        "body",
        "placeholder",
        "stale",
        "pending",
        "missing",
        "history",
        "outcome",
        "opid",
        "context",
        "text",
        "replaced",
        "edited",
        "invalidated",
        "retracted",
        "tags",
        "purpose",
    ],
)
def test_hold_damaged_page(fault):
    data = endpoint()
    page = data["pages/page"]
    model = data["mental-models/model"]
    link = model["reflect_response"]["based_on"]["world"][0]
    if fault == "body":
        page["body"] = "Unrelated"
    elif fault == "placeholder":
        page["body"] = model["content"] = "No content yet."
    elif fault == "stale":
        model["is_stale"] = True
    elif fault == "pending":
        data["operations"]["operations"][0]["status"] = "pending"
    elif fault == "missing":
        del data["operations/op"]
    elif fault == "history":
        data["mental-models/model/history"].append(
            {"changed_at": STAMP, "kind": "refresh_failed"}
        )
    elif fault == "outcome":
        data["operations/op"]["details"]["outcome"] = "refresh_failed_empty_candidate"
    elif fault == "opid":
        data["operations/op"]["operation_id"] = "unknown"
    elif fault in ("context", "text"):
        del link[fault]
    elif fault == "replaced":
        link["text"] = "Changed original"
    elif fault == "edited":
        data["memories/fact"]["edited_at"] = "2026-02-01T12:30:01+00:00"
    elif fault == "invalidated":
        data["memories/fact"]["state"] = "invalidated"
    elif fault == "retracted":
        link["id"] = "missing"
    elif fault == "tags":
        page["tags"] = []
    elif fault == "purpose":
        page["type"] = "source"
    provider, _ = with_routes(data)
    inv = provider.inventory()
    assert inv.complete and not inv.pages and any(h.id == "page" for h in inv.holds)


def test_citation_revision_state_and_partial_observation():
    data = endpoint()
    p, calls = with_routes(data)
    ref = p.detail("fact").ref
    assert p.resolve_evidence((replace(ref, start=0, end=200),)).status == Status.STALE
    assert p.resolve_evidence((replace(ref, start=0, end=3),)).status == Status.COMPLETE
    assert (
        p.resolve_evidence((replace(ref, source_id="renamed"),)).status == Status.STALE
    )
    data["memories/fact"]["state"] = "invalidated"
    assert p.resolve_evidence((ref,)).status == Status.STALE
    data["memories/obs"] = memory("obs", type="observation", source_memory_ids=[])
    assert (
        p.resolve_evidence((Ref(SCOPE, "doc", "obs", "old"),)).status
        == Status.INCOMPLETE
    )
    calls.clear()
    other = Scope("hindsight", "other")
    assert p.resolve_evidence((replace(ref, scope=other),)).status == Status.DENIED
    assert not calls


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org",
        "http://example.org",
        "http://127.0.0.1:5000/path",
        "http://127.0.0.1:80@host",
        "unix://external/path",
    ],
)
def test_reject_nonlocal_transport(url):
    with pytest.raises(ValueError):
        HindsightProvider(SCOPE, base_url=url, token_file="/unused")


@pytest.mark.parametrize("code", [200, 302, 403, 429])
def test_socket_and_local_reference_permissions(code):
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "s"
        token = Path(tmp) / "read"
        token.write_text("synthetic-only")
        token.chmod(0o600)
        provider = HindsightProvider(
            SCOPE, base_url=f"unix://{path}", token_file=str(token), pages=False
        )
        with (
            socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener,
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            listener.bind(str(path))
            path.chmod(0o600)
            listener.listen()
            listener.settimeout(2)

            def serve():
                conn, _ = listener.accept()
                with conn:
                    request = conn.recv(8192)
                    assert b"GET /v1/default/banks/research/memories/list?" in request
                    assert b"Authorization: Bearer synthetic-only" in request
                    assert b"tags=trial&tags_match=all_strict" in request
                    reply = json.dumps(rows([])).encode()
                    conn.sendall(
                        f"HTTP/1.1 {code} Status\r\nLocation: http://invalid.invalid\r\nContent-Length: {len(reply)}\r\n\r\n".encode()
                        + reply
                    )

            server = pool.submit(serve)
            assert provider.inventory().complete == (code == 200)
            server.result()
            token.chmod(0o644)
            with pytest.raises(Unverified) as caught:
                provider.detail("fact")
            assert caught.value.status == Status.DENIED
            token.chmod(0o600)
            path.chmod(0o666)
            assert not provider.inventory().complete
