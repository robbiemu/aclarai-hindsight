"""Two separately authenticated, read-only operations on the pinned PostgreSQL store."""

import json
import os
from datetime import UTC
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from uuid import UUID

from aclarai_contracts import Scope, to_dict
from fastapi import APIRouter, HTTPException, Request, Response
from hindsight_api.api.passthrough_headers import collect_passthrough_headers
from hindsight_api.config import get_config
from hindsight_api.engine.memories import get_memories
from hindsight_api.engine.memories.postgres import PostgresMemories
from hindsight_api.engine.schema import fq_store_table, fq_table
from hindsight_api.extensions import HttpExtension, OperationValidationError
from hindsight_api.extensions.builtin.tenant import DefaultTenantExtension
from hindsight_api.extensions.operation_validator import BankReadOperation
from hindsight_api.extensions.tenant import AuthenticationError
from hindsight_api.models import RequestContext

from aclarai_hindsight.native import Unverified, check
from aclarai_hindsight.screening import (
    MAX_BYTES,
    MAX_DIRECT,
    MAX_LINKS,
    MAX_RESPONSE,
    MAX_WRITES,
    Policy,
    Snapshot,
)
from aclarai_hindsight.sources import CODEX, HEX, IGNORED, NATIVE
from aclarai_hindsight.transport import private

from .tables import valid_schema


class ScreeningContext(RequestContext):
    """An authenticated site must explicitly attest a dedicated, screened-only identity."""

    screening_only = False


def _unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), "duplicate field")
    return result


def _file(path):
    path = Path(path)
    private(path)
    check(path.resolve() == path and path.stat().st_nlink == 1)
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        check(
            os.path.samestat(path.lstat(), os.fstat(stream.fileno()))
            and path.stat().st_size <= 1024**2
        )
        return json.load(stream, object_pairs_hook=_unique)


def _veto_fields(obj):
    """Empty and invalid records only supply bounded contradictions."""
    return f"""jsonb_strip_nulls(jsonb_build_object(
            'invalid',true,
            'session_digest',CASE WHEN jsonb_typeof({obj}->'session')='string'
                AND length({obj}->>'session') BETWEEN 1 AND 1024
                THEN encode(sha256(convert_to({obj}->>'session','UTF8')),'hex') END,
            'session_id_digest',CASE WHEN jsonb_typeof({obj}->'session_id')='string'
                AND length({obj}->>'session_id') BETWEEN 1 AND 1024
                THEN encode(sha256(convert_to({obj}->>'session_id','UTF8')),'hex') END,
            'turn',CASE WHEN {obj}->>'turn' ~ '^[a-f0-9]{{64}}$' THEN {obj}->>'turn' END,
            'part',CASE WHEN {obj}->>'part' ~ '^0{{0,12}}[1-9][0-9]{{0,3}}$' THEN {obj}->>'part' END,
            'turn_index',CASE WHEN {obj} ? 'turn_index' THEN
                CASE WHEN jsonb_typeof({obj}->'turn_index')='string' AND {obj}->>'turn_index' ~ '^(0|[1-9][0-9]{{0,9}})$'
                    THEN {obj}->>'turn_index' ELSE '' END END,
            'backfill_part',CASE WHEN {obj} ?| ARRAY['backfill_part','backfill_parts','backfill_sha256'] THEN true END))"""


def _fields(obj):
    # Known keys only. Even with a malformed sibling, keep bounded veto clues
    # for the local screen. No free-form or nested values on that path.
    kept = ",".join("'" + k + "'" for k in sorted(CODEX | NATIVE))
    ignored = ",".join("'" + k + "'" for k in sorted(IGNORED))
    filtered = f"({obj} - ARRAY[{ignored}]::text[])"
    return f"""CASE WHEN {obj} IS NULL THEN '{{}}'::jsonb
        WHEN jsonb_typeof({obj}) <> 'object' THEN '{{"invalid":true}}'::jsonb
        WHEN EXISTS (SELECT 1 FROM jsonb_each({filtered}) f
            WHERE f.key NOT IN ({kept}) OR jsonb_typeof(f.value)<>'string'
               OR length(f.value #>> '{{}}') NOT BETWEEN 1 AND 1024)
        THEN {_veto_fields(obj)}
        ELSE {filtered} END"""


def _outcome_fields():
    """Project bounded scalars only. An absent or malformed field remains unknown."""
    fields = []
    for key, guard in (
        (
            "document_id",
            "jsonb_typeof({v})='string' AND length({text}) BETWEEN 1 AND 128",
        ),
        (
            "parent_operation_id",
            "jsonb_typeof({v})='string' AND length({text}) BETWEEN 1 AND 128",
        ),
        ("is_parent", "jsonb_typeof({v})='boolean'"),
        *[
            (k, "jsonb_typeof({v})='number' AND {text} ~ '^(0|[1-9][0-9]{{0,8}})$'")
            for k in (
                "items_count",
                "unit_ids_count",
                "extraction_errors_count",
                "num_sub_batches",
                "sub_batch_index",
                "total_sub_batches",
            )
        ],
    ):
        value = f"result_metadata->'{key}'"
        condition = guard.format(v=value, text=f"(result_metadata->>'{key}')")
        fields.append(f"'{key}', CASE WHEN {condition} THEN {value} END")
    return "jsonb_build_object(" + ",".join(fields) + ")"


def _tags(field):
    return f"""CASE WHEN cardinality({field})>128 OR EXISTS
        (SELECT 1 FROM unnest({field}::text[]) t WHERE length(t)>1024 OR t IS NULL)
        THEN ARRAY['#restricted'] ELSE {field}::text[] END"""


def _time(value):
    if value is None:
        return None
    check(value.tzinfo is not None)
    return value.astimezone(UTC).isoformat(timespec="microseconds")


class ScreeningStore(PostgresMemories):
    """Extend the SQL store so store-owned projection stays inside it."""

    async def screening_snapshot(self, conn, policy):
        units = fq_store_table("memory_units")
        documents = fq_store_table("documents")
        ops = fq_table("async_operations")
        bank = policy.bank
        direct = await conn.fetch(
            f"""
            SELECT m.id::text, d.id AS document_id, m.fact_type AS type,
                   {_tags("m.tags")} AS tags, {_tags("d.tags")} AS parent_tags,
                   {_fields("(m.metadata::jsonb)")} AS metadata,
                   {_fields("(d.retain_params::jsonb->'metadata')")} AS parent_metadata,
                   m.created_at, greatest(m.created_at,m.edited_at) AS updated_at,
                   m.consolidated_at IS NOT NULL AS settled, m.consolidation_failed_at IS NOT NULL AS failed,
                   coalesce(cardinality(m.source_memory_ids),0) AS parents, m.chunk_id::text,
                   m.event_date AS date,m.mentioned_at,m.occurred_start,m.occurred_end,m.edited_at,
                   d.updated_at AS document_updated_at, m.updated_at AS modified
            FROM {units} m LEFT JOIN {documents} d
                ON d.bank_id=m.bank_id AND d.id=m.document_id
            WHERE m.bank_id=$1 AND m.fact_type IN ('world','experience') LIMIT $2""",
            bank,
            MAX_DIRECT + 1,
        )
        check(len(direct) <= MAX_DIRECT, "direct inventory limit")
        rows = []
        for record in direct:
            row = dict(record)
            for field in (
                "date",
                "mentioned_at",
                "occurred_start",
                "occurred_end",
                "edited_at",
                "document_updated_at",
                "modified",
            ):
                row[field] = _time(row[field])
            for field in ("metadata", "parent_metadata"):
                row[field] = conn.parse_json(row[field])
            for field in ("created_at", "updated_at"):
                check(row[field].tzinfo is not None)
                row[field] = row[field].timestamp()
            rows.append(row)
        ns = sorted(policy.clients.keys() | policy.profiles.keys())
        empty = await conn.fetch(
            f"""
            SELECT d.id AS document_id, {_veto_fields("(d.retain_params::jsonb->'metadata')")} AS parent_metadata,
              ARRAY(SELECT encode(sha256(convert_to(substr(t,9),'UTF8')),'hex')
                    FROM unnest(d.tags::text[]) t WHERE left(t,8)='session:' AND length(t) BETWEEN 9 AND 1032) AS session_digests
            FROM {documents} d WHERE d.bank_id=$1
              AND (d.id ~ '^codex-[a-f0-9]{{64}}$' OR
                   (left(d.id,7)='hermes-' AND substr(d.id,8,32)=ANY($2::text[])))
              AND NOT EXISTS (SELECT 1 FROM {units} m WHERE m.bank_id=d.bank_id AND m.document_id=d.id
                              AND m.fact_type IN ('world','experience')) LIMIT $3""",
            bank,
            ns,
            MAX_DIRECT + 1,
        )
        check(len(empty) <= MAX_DIRECT, "empty parent limit")
        ghosts = [
            dict(r, parent_metadata=conn.parse_json(r["parent_metadata"]))
            for r in empty
        ]
        # A missing/contradictory child document must still invalidate its
        # parent's outcome. Project only typed outcome fields, never payloads.
        attempts = await conn.fetch(
            f"""
            WITH enrolled AS (
                SELECT operation_id::text AS id FROM {ops}
                WHERE bank_id=$1 AND operation_type='batch_retain'
                  AND left(result_metadata->>'document_id',7)='hermes-'
                  AND substr(result_metadata->>'document_id',8,32)=ANY($2::text[])
            )
            SELECT operation_id::text AS id,operation_type AS kind,status,
                {_outcome_fields()} AS outcome
            FROM {ops} WHERE bank_id=$1 AND
                  ((operation_type IN ('batch_retain','retain') AND left(result_metadata->>'document_id',7)='hermes-'
                     AND substr(result_metadata->>'document_id',8,32)=ANY($2::text[]))
                   OR result_metadata->>'parent_operation_id' IN (SELECT id FROM enrolled))
            LIMIT $3""",
            bank,
            ns,
            MAX_WRITES + 1,
        )
        check(len(attempts) <= MAX_WRITES, "incomplete write inventory")
        receipts = [
            dict(
                id=r["id"],
                kind=r["kind"],
                status=r["status"],
                **conn.parse_json(r["outcome"]),
            )
            for r in attempts
        ]
        links = await conn.fetch(
            f"""
            SELECT id::text,CASE WHEN array_ndims(source_memory_ids)=1 AND cardinality(source_memory_ids) BETWEEN 2 AND 24
                                 THEN source_memory_ids::text[] END AS parents,created_at
            FROM {units} WHERE bank_id=$1 AND fact_type='observation' LIMIT $2""",
            bank,
            MAX_LINKS + 1,
        )
        return Snapshot(
            policy,
            rows,
            ghosts,
            receipts,
            [(r[0], r[1], r[2].timestamp()) for r in links],
        )

    async def screened_facts(self, conn, snapshot, token, documents):
        if snapshot.token != token:
            # A new failed attempt can arrive between the metadata and text
            # calls, then expire before a retry. Return veto material only.
            return {"stale": snapshot.metadata()}
        selected = sorted(snapshot.requested(token, documents))
        units = fq_store_table("memory_units")
        values = {}
        size = 0
        for start in range(0, len(selected), 2048):
            rows = await conn.fetch(
                f"""
                SELECT id::text,too_large,CASE WHEN NOT too_large THEN text END,
                    CASE WHEN NOT too_large THEN context END FROM (
                    SELECT id,text,context,coalesce(octet_length(text),0)+coalesce(octet_length(context),0)>$3 AS too_large
                    FROM {units} WHERE bank_id=$1 AND id=ANY($2::uuid[]) AND fact_type IN ('world','experience')
                ) limited""",
                snapshot.bank,
                [UUID(i) for i in selected[start : start + 2048]],
                MAX_BYTES,
            )
            for uid, oversize, text, context in rows:
                size += len((text or "").encode()) + len((context or "").encode())
                check(uid not in values and size <= 96 * 1024**2, "oversize evidence")
                values[uid] = None if oversize else (text, context)
        return snapshot.facts(selected, values)


class Screening(HttpExtension):
    """No routes for detail, arbitrary SQL, mutation, relationship or Page access."""

    async def authorize(self, memory, request, bank):
        auth = request.headers.getlist("authorization")
        if len(auth) != 1 or not auth[0].startswith("Bearer ") or not auth[0][7:]:
            raise HTTPException(401)
        ctx = ScreeningContext(
            api_key=auth[0][7:],
            extra_headers=collect_passthrough_headers(
                request.headers.raw, get_config().extension_passthrough_headers
            ),
        )
        check(
            memory._operation_validator is not None
            and not isinstance(memory.tenant_extension, DefaultTenantExtension)
        )
        schema = valid_schema(await memory._authenticate_tenant(ctx))
        check(ctx.screening_only is True)
        policy = Policy.load(_file(self.config["policy"]))
        grants = _file(self.config["grants"])
        expected = sha256(ctx.api_key.encode()).hexdigest()
        check(
            policy.bank == bank
            and type(grants) is list
            and any(
                set(g) == {"bank", "schema", "sha256", "policy_sha256", "read"}
                and g["schema"] == schema
                and g["bank"] == bank
                and g["policy_sha256"] == policy.sha256
                and g["read"] == "screened"
                and HEX.fullmatch(g["sha256"])
                and compare_digest(g["sha256"], expected)
                for g in grants
            )
        )
        for operation in (
            BankReadOperation.LIST_MEMORY_UNITS,
            BankReadOperation.GET_MEMORY_UNIT,
            BankReadOperation.LIST_DOCUMENTS,
            BankReadOperation.LIST_OPERATIONS,
        ):
            check(await memory._authorize_bank_read(bank, operation, ctx) is None)
        return policy

    def get_router(self, memory):
        router = APIRouter(prefix="/aclarai/v1")

        @router.post("/banks/{bank}/screening_inventory")
        @router.post("/banks/{bank}/screened_facts")
        async def handle(bank: str, request: Request):
            try:
                policy = await self.authorize(memory, request, bank)
            except (
                AuthenticationError,
                OperationValidationError,
                Unverified,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                OSError,
            ):
                raise HTTPException(403) from None
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > 6 * 1024**2:
                    raise HTTPException(413)
                body.extend(chunk)
            try:
                args = json.loads(body, object_pairs_hook=_unique)
                check(
                    args.pop("authority") == to_dict(Scope("hindsight", bank))
                    and args.pop("policy") == policy.sha256
                )
                detail = request.url.path.endswith("/screened_facts")
                check(set(args) == ({"token", "documents"} if detail else set()))
                store = get_memories()
                check(
                    get_config().database_backend == "postgresql"
                    and isinstance(store, ScreeningStore)
                    and not store.store_owned_for(bank)
                )
                backend = await memory._get_backend()
                async with backend.transaction() as conn:
                    await conn.execute(
                        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                    )
                    await conn.execute("SET LOCAL statement_timeout = '15s'")
                    check(
                        await conn.fetchval(
                            f"SELECT 1 FROM {fq_table('banks')} WHERE bank_id=$1", bank
                        )
                        == 1
                    )
                    snapshot = await store.screening_snapshot(conn, policy)
                    result = (
                        await store.screened_facts(conn, snapshot, **args)
                        if detail
                        else snapshot.metadata()
                    )
                raw = json.dumps(
                    result, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                ).encode()
                check(len(raw) <= MAX_RESPONSE)
                return Response(
                    raw,
                    media_type="application/json",
                    headers={"Cache-Control": "no-store"},
                )
            except (
                Unverified,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                RecursionError,
                OverflowError,
            ):
                raise HTTPException(409) from None

        return router
