"""Health checks disclose only capability names and statuses."""

import pytest
from aclarai_contracts import Scope, Status, to_dict

from aclarai_hindsight import HindsightProvider
from aclarai_hindsight.native import Unverified


def reader(**options):
    return HindsightProvider(
        Scope("hindsight", "example", ("test",)),
        base_url="http://127.0.0.1:1",
        token_file="/unused",
        **options,
    )


def test_bounded_bank_reads(monkeypatch):
    provider = reader(extension=True)
    calls = []

    def request(path, params=None, *, body=None, extension=False):
        calls.append((path, params))
        if path == "query":
            assert extension and body["target"] == "aclarai-diagnostic"
            return {
                "authority": to_dict(provider.scope),
                "status": "complete",
                "items": [],
            }
        assert params["tags"] == ("test",)
        if path == "pages/tree":
            return {"roots": []}
        assert params["offset"] == 0 and params["limit"] == 1
        return {
            "items": [{"id": "sample", "tags": ["test"], "text": "sentinel"}],
            "total": 5000,
            "offset": 0,
            "limit": 1,
        }

    monkeypatch.setattr(provider._transport, "request", request)
    assert provider.check_connection() == {
        "memories": Status.COMPLETE,
        "pages": Status.COMPLETE,
        "relationships": Status.COMPLETE,
    }
    assert [p for p, _ in calls] == [
        "memories/list",
        "pages/tree",
        "mental-models",
        "query",
    ]


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ({"id": "one", "tags": []}, Status.DENIED),
        ({"id": "one", "tags": ["test"], "bank_id": "other"}, Status.DENIED),
        ({"id": "one", "tags": "test"}, Status.INCOMPLETE),
        ({"id": "one"}, Status.INCOMPLETE),
    ],
)
def test_invalid_rows_stop_before_other_endpoints(monkeypatch, row, expected):
    provider = reader(extension=True)

    def bad(path, **_opts):
        assert path == "memories/list"
        return {"items": [row], "total": 1, "limit": 1, "offset": 0}

    monkeypatch.setattr(provider, "_get", bad)
    assert provider.check_connection() == {"memories": expected}


def test_unsupported_routes_and_denials(monkeypatch):
    provider = reader(extension=True)

    def probe(path, *_args, **_kwargs):
        if path == "memories/list":
            return {"items": [], "offset": 0, "limit": 1, "total": 0}
        if path == "query":
            raise Unverified(Status.UNSUPPORTED, "server detail")
        raise Unverified(Status.DENIED, "private details")

    monkeypatch.setattr(provider._transport, "request", probe)
    assert provider.check_connection() == {
        "memories": Status.COMPLETE,
        "pages": Status.DENIED,
        "relationships": Status.UNSUPPORTED,
    }


def test_stock_page_probe_checks_refresh_read_authority(monkeypatch):
    provider = reader()

    def fetch(path, **params):
        if path == "pages/tree":
            return {
                "roots": [
                    {
                        "id": "p",
                        "parent_id": None,
                        "kind": "page",
                        "mental_model_id": "m",
                        "children": [],
                    }
                ]
            }
        if path == "operations":
            assert params == {"type": "refresh_mental_model", "offset": 0, "limit": 1}
            raise Unverified(Status.DENIED, "restricted")
        return {"items": [], "offset": 0, "limit": 1, "total": 0}

    monkeypatch.setattr(provider, "_get", fetch)
    assert provider.check_connection() == {
        "memories": Status.COMPLETE,
        "pages": Status.DENIED,
    }


@pytest.mark.parametrize(
    ("envelope", "node", "expected"),
    [
        ({"bank_id": "other"}, {}, Status.DENIED),
        ({}, {"bank_id": "other"}, Status.DENIED),
        ({}, {"tags": ["other"]}, Status.DENIED),
        ({}, {}, Status.INCOMPLETE),
    ],
)
def test_contradictory_page_scope_and_absent_backing_model(
    monkeypatch, envelope, node, expected
):
    provider = reader()

    def read(path, **params):
        if path == "pages/tree":
            page = {
                "id": "page",
                "parent_id": None,
                "kind": "page",
                "mental_model_id": "m",
                "children": [],
                "tags": ["test"],
                **node,
            }
            return {"roots": [page], **envelope}
        key = "operations" if path == "operations" else "items"
        return {key: [], "offset": 0, "limit": 1, "total": 0}

    monkeypatch.setattr(provider, "_get", read)
    assert provider.check_connection() == {
        "memories": Status.COMPLETE,
        "pages": expected,
    }


def test_fixed_limit_reader_probes_each_enabled_list_once(monkeypatch):
    provider = reader(diagnostic_limit=100)
    seen = []

    def broker(path, **params):
        if path == "pages/tree":
            return {
                "roots": [
                    {
                        "id": "p",
                        "parent_id": None,
                        "kind": "page",
                        "mental_model_id": "m",
                        "children": [],
                    }
                ]
            }
        seen.append(path)
        assert params["offset"] == 0 and params["limit"] == 100
        key = "operations" if path == "operations" else "items"
        rows = [{"id": str(i), "tags": ["test"]} for i in range(100)]
        return {key: rows, "total": 120, "offset": 0, "limit": 100}

    monkeypatch.setattr(provider, "_get", broker)
    assert provider.check_connection() == {
        "pages": Status.COMPLETE,
        "memories": Status.COMPLETE,
    }
    assert seen == ["memories/list", "mental-models", "operations"]


@pytest.mark.parametrize("value", [0, 101, True, "1"])
def test_diagnostic_limit_bound(value):
    with pytest.raises(ValueError):
        reader(diagnostic_limit=value)
