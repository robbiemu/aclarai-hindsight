# aclarai-hindsight

The 1.1.0 read-only Python 3.11+ client includes evidence history. The separately installed server extension for reviewed relationships still targets Hindsight 1.3.1. A workspace selects one authority. This package never copies a bank into a graph, ingests notes, replays conversations or refreshes Pages.

## Client

With adjacent repositories, run `python -m pip install ../aclarai-contracts .`. The only client dependency is `aclarai-contracts>=1,<2`. No database driver, Hindsight server, embedding runtime or extractor is needed by the client.

```python
from aclarai_contracts import Scope
from aclarai_hindsight import HindsightProvider

scope = Scope("hindsight", "research", ("trial",))
reader = HindsightProvider(
    scope,
    base_url="unix:///path/to/restricted.sock",
    token_file="/path/to/read-only-token",
    batch_size=100,
)
inventory = reader.inventory()
```

Use a dedicated bank or authenticated broker that independently enforces the selected bank, allowed records and routes. Use a local, owner-only Unix socket and regular bearer token file. An explicit `http://127.0.0.1:PORT` is also supported for isolated environments. No redirects, proxies or admin credentials. The CLI profile's `scope` is the serialized Scope. Its `connection` contains the constructor keywords, never the credential itself.

The default profile uses only bank-relative GETs under `/v1/default/banks/{bank}`. It paginates `memories/list`, checks individual `memories/{id}` even on HTTP 200, and resolves every observation's `source_memory_ids`. The reference revision hashes native content, attribution, conditions, dates, tags and underlying revisions. Unit identity survives a revision. A replacement unit gets a new identity. Verification never redirects an old citation. Empty scope tags mean the whole authorized bank. Otherwise all specified tags must be present.

A scan is one pass over current memory units, including facts without a Page. The host compares successive complete passes and reconciles again after writes. This catches late extraction and deletion without trusting timestamps as event cursors. Pending inputs that have no memory units yet are outside the evidence inventory. Each pass uses bounded HTTP requests, with full-scope time and memory costs. A partial or inconsistent inventory is incomplete. Preserve last-good output and reconcile before using it.

With `pages=True` (default), `pages/tree` and the independent `mental-models` listing must agree. The client checks `pages/{id}`, the full backing model, its history, paginated refresh operations and the matching operation detail. It requires successful, current grounding with original text and context for each citation. Only explicit `type:synthesis`, `type:topic`, `type:subject` and `type:concept` Pages are eligible. Ambiguous refreshes, unverifiable citations, other purposes and placeholders become holds. Stock revisions are SHA-256 over the body. Hindsight 1.3.1 denies operation listings to tag-restricted principals. Use a dedicated authorized scope with those reads supported, or choose `pages=False` for a facts-only workspace.

Candidate matching stays local by default. `recall=True` opts a trusted bank-side caller into native Recall for an existing authorized unit ID or exact fact text. The transmitted query is the resolved native text. Keep this off for private note comparisons. Relationship questions return UNSUPPORTED unless `extension=True`. A COMPLETE answer with zero items is distinct from STALE, INCOMPLETE, DENIED and FAILED. The host must re-resolve evidence before applying any edit.

## Evidence continuity

The optional `EvidenceJournal` implements the contracts 1.1 `Continuity` interface. It runs locally, with immutable storage supplied by the workspace. It requires no server extension or write grant. Each document has its own chain of fact snapshots within a single authorized scope. The first scan starts a history from currently visible evidence. Older revisions already absent from Hindsight cannot be reconstructed.

* A live `Ref` still addresses exactly one native unit and revision. A logical ID is a workspace handle for looking up that evidence. Historical mappings never authorize reading, redirecting a citation or applying an edit.
* A changed native UUID starts a distinct ID by default. A unique text match may be proposed for review. Duplicates, changed context and ambiguous groups cannot transfer identity automatically. A significant correction to a surviving UUID also gets a distinct ID.
* A provider with independently verified source occurrences may implement `verified_occurrences(inventory) -> dict[Ref, str]` in Python. Each opaque value must bind a unique original occurrence to the exact revision after checking source provenance, scope, permissions and relevant dependencies. The journal hashes the value, checks uniqueness across both complete document revisions and compares all available support except native ID, revision and consolidation bookkeeping. **The stock 1.3.1 client has no such proof.** Never derive it from text, a chunk ID, user metadata or tags.
* Reviewers can affirm an unchanged supporting occurrence after inspecting both revisions, or record a correction, merge, split or withdrawal. Proof conflicts block continuity. A target that has since changed is ineligible. Earlier proposals and decisions stay in the chain.
* Full replacement of a verified document can justify rebuilding a synthesis even if no individual facts match. A partial withdrawal, an inventory hold or an applied edit citing the old units still prevents automatic replacement.

Use the workspace's `lineage` and `relate` commands for local inspection and review. Keep its private history alongside the matching progress checkpoint. Logical IDs are scoped to that history. A fresh backfill can reproduce current published evidence but cannot reproduce earlier decisions from the current inventory alone.

## Optional server package

Installation, migrations, token allocation and service lifecycle belong to the service owner. Run the following only in a disposable or explicitly approved maintenance environment. The extension targets Hindsight API slim 1.3.1 with its native PostgreSQL store. It uses that release's internal validator and store interfaces. Revalidate before upgrading.

1. Install `python -m pip install ../aclarai-contracts . ./server` in the **server** environment. Keep the existing tenant authentication and operation validator. Define a thin subclass in the deployment's extension module.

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

## Verification

From this repository, using separate temporary environments, run the following commands. Keep the two sibling checkouts at matching v1 revisions. The integration test loads the host's shared five-answer fixture.

```sh
root="$PWD"
work="$(mktemp -d)"
python3.12 -m venv "$work/client"
"$work/client/bin/python" -m pip install ../aclarai-contracts '.[test]'
python3.12 -m venv "$work/server"
"$work/server/bin/python" -m pip install ../aclarai-contracts . './server[test]'
cd "$work"
HOME="$work" TMPDIR="$work" "$work/client/bin/python" -m pytest -q "$root/tests/test_client.py"
HOME="$work" TMPDIR="$work" ACLARAI_TEST_DISPOSABLE=1 \
  PYTHONPATH="$root/../aclarai/components/tests" \
  "$work/server/bin/python" -m pytest -q "$root/tests/test_disposable.py"
```

The test creates fresh loopback listeners and a temporary pg0 PostgreSQL cluster. It seeds synthetic native rows, uses in-process test embeddings and mock inference, and exercises Hindsight's HTTP API, migrations, admin backup, restore and bank deletion. It does not demonstrate live service attachment or model quality. No externally supplied database, server, vault or API key is used.
