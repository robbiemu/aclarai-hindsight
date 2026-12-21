# aclarai-hindsight-server

This optional extension exposes private, bank-scoped relationship operations. An administrator installs and enables it separately. The optional Hindsight reader works without it. The offline client kit excludes this package.

The coordinated 0.4.0 beta targets Hindsight API slim **1.3.1** with PostgreSQL. Use a disposable environment for evaluation. Never install a new dependency into a running service. Confirm authentication, grants, backup and recovery with the service owner first.

## Administrator guide

1. Install `aclarai-hindsight-server==0.4.0` in a fresh, isolated **server** environment using the approved server wheelhouse with the matching client, contracts and server dependencies. Keep the existing tenant authentication and operation validator. Define a thin subclass in the deployment's extension module. Replace the example tenant class and module paths with the existing authenticated implementation.

   ```python
   from aclarai_hindsight_server import BankTables
   from site_policy import ExistingAuthenticatedTenant

   class Tenant(BankTables, ExistingAuthenticatedTenant):
       pass
   ```

2. Set `HINDSIGHT_API_TENANT_EXTENSION=site_extensions:Tenant` for both API and admin processes. Set `HINDSIGHT_API_HTTP_EXTENSION=aclarai_hindsight_server:Relationships`. If HTTP routes are already installed, compose the router with the existing extension and retain its startup and shutdown hooks. Keep the endpoint private.
3. Set `HINDSIGHT_API_HTTP_GRANTS` to a protected local JSON file. Each array item has `sha256` (hex fingerprint of a high-entropy bearer token), `schema`, `bank`, `tags` (sorted exact authority tags) and boolean `write`. Supply distinct read and write identities. Grants only narrow existing permissions. The server authenticates the tenant, checks the schema, bank, read operation, tag rules and each cited record. Writes additionally require the explicit write grant, native update permission and writable tags. No default unauthenticated tenant or missing operation validator is accepted.
4. Take a pre-change backup. With owner-supplied server configuration, run `hindsight-admin run-db-migration --schema SCHEMA` for each intended schema before enabling requests. Repeating the migration is safe. Back up with `hindsight-admin backup backup.zip --schema SCHEMA`. Test restoration into an isolated migrated schema with matching extensions using `hindsight-admin restore backup.zip --schema SCHEMA`. Restore replaces the target data. Verify expected answers and isolation before cutover.

The private POST routes are `/ext/aclarai/v1/banks/{bank}/query`, `approve` and `retract`. Only a separately constructed `RelationshipWriter` has approval and retraction methods. Local review never grants write access. The server stores scoped subjects, assertions and ordered revision references, leaving native memory and link semantics unchanged. It verifies the entire assertion digest and every citation under one snapshot. Missing citations withhold the whole result. Queries over 500 matching assertions return INCOMPLETE. Approvals accept up to 128 citations. A repeated identical approval is idempotent. Changed or retracted assertions require a new ID. A pending proposed test is distinct from a rerun with a new ID and a reviewed `derived_from` assertion.

For rollback, disable relationship reads and writes, keep the table declarations for backup and deletion, and remove the added HTTP routes. Retain an extension-aware backup. A full schema rollback requires owner review, a verified restore and a plan for intervening writes. Never use a restore to merge two authorities.

See the [provider repository](https://github.com/robbiemu/aclarai-hindsight) for disposable tests, upgrade checks and the client connection policy.
