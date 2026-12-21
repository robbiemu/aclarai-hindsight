"""Build a real, isolated Hindsight server. Invoked only by disposable()."""

import asyncio
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from aclarai_hindsight_server import BankTables, ScreeningContext
from hindsight_api import MemoryEngine
from hindsight_api.admin.cli import _run_backup, _run_migration, _run_restore
from hindsight_api.api.http import create_app
from hindsight_api.engine.embeddings import Embeddings
from hindsight_api.engine.search.tags import TagGroupLeaf
from hindsight_api.extensions.operation_validator import (
    OperationValidatorExtension,
    ValidationResult,
)
from hindsight_api.extensions.tenant import (
    AuthenticationError,
    Tenant,
    TenantContext,
    TenantExtension,
)


class SyntheticTenant(BankTables, TenantExtension):
    async def list_tenants(self):
        return [Tenant("public")]

    async def authenticate(self, context):
        if "SCREEN" in os.environ and context.api_key == os.environ["SCREEN"]:
            if not isinstance(context, ScreeningContext):
                raise AuthenticationError("screening only")
            context.screening_only = True
            return TenantContext("public")
        if (
            isinstance(context, ScreeningContext)
            and context.api_key == os.environ["NARROW"]
        ):
            context.screening_only = True
        if context.api_key not in {
            os.environ[key] for key in ("READ", "WRITE", "NARROW", "OWNER")
        }:
            raise AuthenticationError("unauthorized")
        return TenantContext("public")


class SyntheticAccess(OperationValidatorExtension):
    async def validate_bank_read(self, ctx):
        return ValidationResult(ctx.bank_id == "research")

    async def validate_bank_write(self, ctx):
        return ValidationResult(
            ctx.request_context.api_key in {os.environ["WRITE"], os.environ["OWNER"]}
            and ctx.bank_id == "research"
        )

    async def resolve_tag_scope(self, ctx):
        if ctx.request_context.api_key == os.environ["NARROW"]:
            return [TagGroupLeaf(tags=["narrow"])]
        return None

    async def resolve_write_tag_scope(self, ctx):
        return ["trial"] if ctx.request_context.api_key == os.environ["WRITE"] else None

    async def validate_retain(self, ctx):
        return ValidationResult(False)

    async def validate_recall(self, ctx):
        return ValidationResult(ctx.bank_id == "research")

    async def validate_reflect(self, ctx):
        return ValidationResult(False)


class SyntheticEmbedding(Embeddings):
    provider_name = "synthetic"
    dimension = 384

    async def initialize(self):
        pass

    async def encode(self, texts):
        return [[1.0] * 384 for _ in texts]


def main():
    url = os.environ["HINDSIGHT_API_DATABASE_URL"]
    dsn = urlsplit(url)
    root = Path.cwd()
    if (
        root != Path.home().resolve()
        or not root.name.startswith("hs-")
        or dsn.hostname != "127.0.0.1"
        or dsn.query
        or (root / "data" / "postmaster.pid").read_text().splitlines()[3]
        != str(dsn.port)
    ):
        raise RuntimeError("expected test-owned local cluster")
    if sys.argv[1] == "backup":
        return asyncio.run(_run_backup(url, Path("snapshot.zip")))
    if sys.argv[1] == "restore":
        return asyncio.run(_run_restore(url, Path("snapshot.zip")))
    asyncio.run(_run_migration(url, embedding_dimension=384))
    if sys.argv[1] == "migrate":
        return
    memory = MemoryEngine(
        db_url=url,
        embeddings=SyntheticEmbedding(),
        pool_min_size=1,
        pool_max_size=6,
        operation_validator=SyntheticAccess({}),
        tenant_extension=SyntheticTenant({}),
        run_migrations=False,
        skip_llm_verification=True,
    )
    app = create_app(memory)

    @app.middleware("http")
    async def record(request, call_next):
        def append(line):
            with open("capture", "ab") as sink:
                sink.write(line)

        await asyncio.to_thread(
            append, str(request.url).encode() + b" " + await request.body() + b"\n"
        )
        return await call_next(request)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", proxy_headers=False)
        )
        Path("port").write_text(str(listener.getsockname()[1]))
        server.run(sockets=[listener])


if __name__ == "__main__":
    main()
