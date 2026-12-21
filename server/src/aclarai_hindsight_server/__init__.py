"""Opt-in HTTP extension for Hindsight API slim 1.3.1."""

import json
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path

from aclarai_contracts import Answer, Scope, Status, from_dict, to_dict
from fastapi import APIRouter, HTTPException, Request
from hindsight_api.api.passthrough_headers import collect_passthrough_headers
from hindsight_api.config import get_config
from hindsight_api.engine.memories import get_memories
from hindsight_api.engine.schema import fq_table
from hindsight_api.engine.search.tags import tags_satisfy_groups, tags_writable
from hindsight_api.extensions import HttpExtension, OperationValidationError
from hindsight_api.extensions.builtin.tenant import DefaultTenantExtension
from hindsight_api.extensions.operation_validator import (
    BankReadOperation,
    BankWriteContext,
    BankWriteOperation,
)
from hindsight_api.extensions.tenant import AuthenticationError
from hindsight_api.models import RequestContext

from aclarai_hindsight.native import Unverified, check

from .screening import Screening, ScreeningContext, ScreeningStore
from .store import Store
from .tables import BankTables, valid_schema

__all__ = [
    "BankTables",
    "Relationships",
    "Screening",
    "ScreeningContext",
    "ScreeningStore",
]


class Relationships(HttpExtension):
    async def authorize(self, memory, request, scope, writing):
        # Reproduce 1.3.1's RequestContext, including only explicitly allowed
        # site headers. Authenticate through the installed tenant on every call.
        auth = request.headers.getlist("authorization")
        if len(auth) != 1 or not auth[0].startswith("Bearer ") or not auth[0][7:]:
            raise HTTPException(401)
        token = auth[0][7:]
        ctx = RequestContext(
            api_key=token,
            extra_headers=collect_passthrough_headers(
                request.headers.raw, get_config().extension_passthrough_headers
            ),
        )
        schema = valid_schema(await memory._authenticate_tenant(ctx))
        bank = scope.workspace
        fingerprint = sha256(token.encode()).hexdigest()
        grants = json.loads(Path(self.config["grants"]).read_text())
        if not any(
            compare_digest(g["sha256"], fingerprint)
            and g["schema"] == schema
            and g["bank"] == bank
            and g["tags"] == list(scope.tags)
            and (not writing or g["write"] is True)
            for g in grants
        ):
            raise HTTPException(403)
        # A grant narrows the site's native policy. Never grant access the
        # operation validator denied or run with the default no-auth tenant.
        validator = memory._operation_validator
        if (
            validator is None
            or not isinstance(memory.tenant_extension, BankTables)
            or isinstance(memory.tenant_extension, DefaultTenantExtension)
        ):
            raise HTTPException(403)
        read_tags = await memory._authorize_bank_read(
            bank, BankReadOperation.GET_MEMORY_UNIT, ctx
        )
        write_tags = None
        if not tags_satisfy_groups(list(scope.tags), read_tags):
            raise HTTPException(403)
        if writing:
            await memory._validate_operation(
                validator.validate_bank_write(
                    BankWriteContext(bank, BankWriteOperation.UPDATE_MEMORY_UNIT, ctx)
                )
            )
            write_tags = await memory._write_tag_scope(bank, ctx)
            if not tags_writable(list(scope.tags), write_tags):
                raise HTTPException(403)
        return read_tags, write_tags

    def get_router(self, memory):
        router = APIRouter(prefix="/aclarai/v1")

        @router.post("/banks/{bank_id}/{operation}")
        async def operation_handler(bank_id: str, operation: str, request: Request):
            if operation not in ("query", "approve", "retract"):
                raise HTTPException(404)
            body = await request.body()
            if len(body) > 262144:
                raise HTTPException(413)
            try:
                data = json.loads(body)
                authority = from_dict(Scope, data.pop("authority"))
                if authority.provider != "hindsight" or authority.workspace != bank_id:
                    raise HTTPException(403)
                writing = operation != "query"
                read_tags, write_tags = await self.authorize(
                    memory, request, authority, writing
                )
            except AuthenticationError:
                raise HTTPException(401) from None
            except (
                OperationValidationError,
                KeyError,
                ValueError,
                TypeError,
                AttributeError,
                OSError,
            ):
                raise HTTPException(403) from None

            result = Answer(Status.INCOMPLETE)
            try:
                check(
                    get_config().database_backend == "postgresql"
                    and not get_memories().store_owned_for(bank_id),
                    "unsupported memory store",
                    Status.UNSUPPORTED,
                )
                backend = await memory._get_backend()
                async with backend.transaction() as conn:
                    await conn.execute(
                        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
                    )
                    check(
                        await conn.fetchval(
                            f"SELECT 1 FROM {fq_table('banks')} WHERE bank_id=$1",
                            bank_id,
                        ),
                        "bank unavailable",
                    )
                    store = Store(
                        authority, conn, backend.ops, read_tags, write_tags, writing
                    )
                    items = await {
                        "query": store.query,
                        "approve": store.approve,
                        "retract": store.retract,
                    }[operation](**data)
                    result = Answer(Status.COMPLETE, items)
            except Unverified as problem:
                result = Answer(problem.status)
            except (KeyError, TypeError, ValueError, AttributeError):
                result = Answer(Status.INCOMPLETE)
            return {"authority": to_dict(authority), **to_dict(result)}

        return router
