# aclarai-hindsight-server

This optional package provides two independent capabilities, reviewed relationships and screened incremental reads. An administrator installs and enables it separately. The optional Hindsight reader works without it. The offline client kit excludes this package.

The coordinated 0.6.2 beta targets Hindsight API slim **1.3.1** with PostgreSQL. Use a disposable environment for evaluation. Never install a new dependency into a running service. Confirm authentication, grants, backup and recovery with the service owner first.

The 0.6.2 administrator package updates the pinned reader. Its routes, grants and schema are unchanged. The [event listener](https://github.com/robbiemu/aclarai/blob/main/components/SYNC.md#refresh-after-hindsight-finishes) runs in the client. Ordinary event-driven reads use Hindsight's built-in signed webhooks and require no administrator extension.

## Reviewed relationships

1. Install `aclarai-hindsight-server==0.6.2` in a fresh, isolated **server** environment using the approved server wheelhouse with the matching client, contracts and server dependencies. Keep the existing tenant authentication and operation validator. Define a thin subclass in the deployment's extension module. Replace the example tenant class and module paths with the existing authenticated implementation.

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

## Screened reads

A site can enable the read-only interface independently of the relationship extension. It adds no table or migration. Use matching 0.6.2 client and server packages against Hindsight API slim 1.3.1 and its native PostgreSQL backend. Keep the listener private. The following settings assume a dedicated endpoint in an isolated test deployment.

```text
HINDSIGHT_API_MEMORIES_EXTENSION=aclarai_hindsight_server:ScreeningStore
HINDSIGHT_API_HTTP_EXTENSION=aclarai_hindsight_server:Screening
HINDSIGHT_API_HTTP_POLICY=/absolute/private/policy.json
HINDSIGHT_API_HTTP_GRANTS=/absolute/private/screening-grants.json
```

The service owner must provide authenticated tenancy and an operation validator. A dedicated principal can be accepted **only** for the `ScreeningContext` request type. After successful authentication, the site marks that request with `context.screening_only = True`. Deny the same principal on stock endpoints, relationship routes and all writes. Within this special context, allow unfiltered native bank reads for `LIST_MEMORY_UNITS`, `GET_MEMORY_UNIT`, `LIST_DOCUMENTS` and `LIST_OPERATIONS`. The server needs these reads to screen the entire bank, including conflicting siblings. A missing validator, the default tenant, a tag-limited read or an ordinary credential cannot authorize this route. The consumer receives no database credentials.

Store both JSON inputs as physical, owner-only files under a private directory. Keep them outside version control. This synthetic policy illustrates the schema.

```json
{
  "schema": 1,
  "bank": "research",
  "projects": {"desk": ["trial"]},
  "profiles": [
    {"machine": "desk", "user": "tester", "profile": "default", "import": "role"}
  ]
}
```

`projects` maps machines to permitted Codex workspaces. Each native profile binds a machine, a user and a profile. Set `import` to `never`, `role` for an explicitly matching role tag, or `allowed` when a role tag is optional. All other identity checks still apply. The default profile uses the system role. Compute the policy SHA-256 over UTF-8 `json.dumps(policy, ensure_ascii=False, sort_keys=True, separators=(",", ":"))`. Preserve array order.

The screening grant file is a JSON array. Each entry has exactly five keys. The following placeholders deliberately grant no access.

```json
[{
  "sha256": "<digest of a fresh screened bearer>",
  "schema": "<authenticated tenant schema>",
  "bank": "research",
  "policy_sha256": "<policy digest>",
  "read": "screened"
}]
```

The two POST routes end in `screening_inventory` and `screened_facts` under `/ext/aclarai/v1/banks/{bank}`. The latter repeats the entire eligibility projection before selecting direct text. Both use read-only repeatable-read transactions. Parent documents and observations never supply prose. A rejected or incomplete selection cannot fall back to another API. Each pass is bounded to 80,000 direct facts, 80,000 empty parents, 160,000 observations and 1,000,000 attempts. Each direct fact must fit 12,000 serialized input bytes. A document can contain many such facts. All its parts must pass together. Cross-document observation support remains limited to 2–24 parents and 12,000 serialized input bytes. The server still limits selected text and context to 96 MiB. The response limit is 192 MiB. Allow for repeated complete scans when sizing the deployment.

Verify these settings in isolation using the [disposable tests](https://github.com/robbiemu/aclarai-hindsight/blob/main/README.md#verification-for-contributors) before approving any rollout. If composing HTTP extensions, mount these exact paths before a wildcard bank route. Use separate grants and preserve lifecycle hooks. For rollback, stop the client passes, remove the screened grant and routes, and restore the previous store configuration. Preserve the private checkpoint for review.
