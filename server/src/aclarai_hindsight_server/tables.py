"""Cooperative tenant mixin. It never replaces a site's authentication methods."""

import re

from hindsight_api.extensions.bank_tables import BankScopedTable

TABLES = ("aclarai_subjects", "aclarai_assertions", "aclarai_citations")


def valid_schema(name):
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name):
        raise ValueError("unsupported tenant schema")
    return name


class BankTables:
    """Place before the existing tenant extension in the MRO."""

    def extra_bank_tables(self):
        return [*super().extra_bank_tables(), *(BankScopedTable(n) for n in TABLES)]

    async def provision_bank_tables(self, conn, schema):
        valid_schema(schema)
        await super().provision_bank_tables(conn, schema)
        # Untrusted data never selects a table. Only the server's validated tenant
        # schema and fixed extension names are interpolated into SQL.
        async with conn.transaction():
            await conn.execute(f"""
                CREATE TABLE IF NOT EXISTS "{schema}".aclarai_subjects (
                    bank_id text NOT NULL REFERENCES "{schema}".banks(bank_id) ON DELETE CASCADE,
                    authority text NOT NULL,
                    id text NOT NULL,
                    PRIMARY KEY (bank_id,authority,id)
                );
                CREATE TABLE IF NOT EXISTS "{schema}".aclarai_assertions (
                    bank_id text NOT NULL REFERENCES "{schema}".banks(bank_id) ON DELETE CASCADE,
                    authority text NOT NULL,
                    id text NOT NULL,
                    subject text NOT NULL,
                    predicate text NOT NULL,
                    target text NOT NULL,
                    scope text NOT NULL,
                    rationale text NOT NULL,
                    conditions text NOT NULL,
                    status text NOT NULL,
                    expected text NOT NULL,
                    approved_at timestamptz NOT NULL DEFAULT now(),
                    PRIMARY KEY (bank_id,authority,id),
                    FOREIGN KEY (bank_id,authority,subject)
                        REFERENCES "{schema}".aclarai_subjects ON DELETE CASCADE,
                    FOREIGN KEY (bank_id,authority,target)
                        REFERENCES "{schema}".aclarai_subjects ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS "{schema}".aclarai_citations (
                    bank_id text NOT NULL,
                    authority text NOT NULL,
                    assertion_id text NOT NULL,
                    ordinal integer NOT NULL,
                    ref jsonb NOT NULL,
                    PRIMARY KEY (bank_id,authority,assertion_id,ordinal),
                    FOREIGN KEY (bank_id,authority,assertion_id)
                        REFERENCES "{schema}".aclarai_assertions ON DELETE CASCADE
                );
                ALTER TABLE "{schema}".aclarai_assertions
                    ADD COLUMN IF NOT EXISTS retracted_at timestamptz;
                CREATE INDEX IF NOT EXISTS aclarai_lookup
                    ON "{schema}".aclarai_assertions(bank_id,authority,predicate,target,scope)
                    WHERE retracted_at IS NULL;
            """)
