"""Exercise the installed extension in process with a synthetic tenant and store."""

import asyncio
import json
from contextlib import asynccontextmanager
from hashlib import sha256
from types import SimpleNamespace

import pytest
from aclarai_contracts import Scope, to_dict
from aclarai_hindsight_server import (
    Screening,
    ScreeningContext,
    ScreeningStore,
    screening,
)
from fastapi import HTTPException, Request

from aclarai_hindsight.screening import Policy


class Memory:
    _operation_validator = object()
    tenant_extension = object()

    def __init__(self, scope):
        self.scope = scope
        self.operations = []
        self.statements = []

    async def _authenticate_tenant(self, context):
        assert isinstance(context, ScreeningContext)
        context.screening_only = True
        return "test_tenant"

    async def _authorize_bank_read(self, bank, operation, context):
        assert context.screening_only and bank == self.scope.workspace
        self.operations.append(operation)

    async def _get_backend(self):
        return self

    @asynccontextmanager
    async def transaction(self):
        yield self

    async def execute(self, statement):
        self.statements.append(statement)

    async def fetchval(self, statement, bank):
        assert statement.startswith("SELECT 1 FROM ") and bank == self.scope.workspace
        return 1


class Store(ScreeningStore):
    def __init__(self):
        self.reads = 0

    def store_owned_for(self, _bank):
        return False

    async def screening_snapshot(self, conn, policy):
        assert conn.statements[0].endswith("REPEATABLE READ, READ ONLY")
        assert policy.bank == conn.scope.workspace
        self.reads += 1
        return SimpleNamespace(metadata=lambda: {"token": "synthetic"})

    async def screened_facts(self, conn, snapshot, token, documents):
        assert conn.statements and token == snapshot.metadata()["token"]
        return {"token": token, "count": len(documents)}


@pytest.mark.parametrize("detail", [False, True])
def test_read_only_projection_routes(tmp_path, monkeypatch, detail):
    policy = {
        "schema": 1,
        "bank": "tests",
        "projects": {"demo": ["garden"]},
        "profiles": [],
    }
    pin = Policy.load(policy).sha256
    key = "synthetic_test_only"
    grant = {
        "bank": "tests",
        "schema": "test_tenant",
        "policy_sha256": pin,
        "read": "screened",
        "sha256": sha256(key.encode()).hexdigest(),
    }
    config = {}
    for name, data in (("policy", policy), ("grants", [grant])):
        path = tmp_path.resolve() / name
        path.write_text(json.dumps(data))
        path.chmod(0o600)
        config[name] = str(path)
    source = Scope("hindsight", "tests")
    memory, store = Memory(source), Store()
    monkeypatch.setattr(screening, "get_memories", lambda: store)
    monkeypatch.setattr(screening, "fq_table", lambda _: "banks")
    monkeypatch.setattr(
        screening,
        "get_config",
        lambda: SimpleNamespace(
            database_backend="postgresql", extension_passthrough_headers=[]
        ),
    )
    router = Screening(config).get_router(memory)
    route = "screened_facts" if detail else "screening_inventory"
    (handler,) = (r for r in router.routes if r.path.endswith("/" + route))
    assert handler.methods == {"POST"}
    body = {"authority": to_dict(source), "policy": pin}
    if detail:
        body.update(token="synthetic", documents=["one"])

    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode()}

    def call():
        request = Request(
            {
                "type": "http",
                "scheme": "http",
                "path": handler.path,
                "headers": [(b"authorization", ("Bearer " + key).encode())],
            },
            receive=receive,
        )
        return asyncio.run(handler.endpoint("tests", request))

    response = call()
    assert response.headers["cache-control"] == "no-store"
    assert json.loads(response.body)["token"] == "synthetic"
    assert store.reads == 1 and len(set(memory.operations)) == 4
    body["policy"] = "different"
    with pytest.raises(HTTPException) as problem:
        call()
    assert problem.value.status_code == 409 and store.reads == 1
