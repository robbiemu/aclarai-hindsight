# aclarai-hindsight

Use this optional reader to turn a bank you already maintain into linked Markdown with verified citations. It reads scoped facts, observations and supported Pages, and preserves evidence history locally. [aclarai](https://github.com/robbiemu/aclarai) can import exported chats without this package.

## Set up a reader

Use standard CPython 3.11–3.14 on macOS or Linux. From a fresh virtual environment in the verified 0.6.3 kit, install the Hindsight profile. The example initializes a separate workspace for reviewed delivery of facts and observations without stock Pages. Substitute the bank, tags and physical file paths approved by your administrator before connecting.

```sh
python -m pip install --no-index --find-links ./wheels --only-binary=:all: --require-hashes -r requirements/hindsight.txt
mkdir ../memory-trial
cd ../memory-trial
aclarai init --backend hindsight --non-interactive --bank synthetic-study \
  --tag trial --base-url "unix://$HOME/.config/aclarai/reader.sock" \
  --token-file "$HOME/.config/aclarai/reader.token" \
  --no-pages --no-incorporation
aclarai doctor --offline --require hindsight
```

The offline check leaves reader readiness false. Once authorized, run `aclarai doctor`, `aclarai preview` and `aclarai backfill --batch 10 --cycles 1`. Inspect `aclarai status`. One pass can leave work pending. Check any holds and use `aclarai resume --batch 10 --cycles 1` to continue in small steps. After a complete, settled scan with evidence, open `.aclarai/scratch/Aclarai Generated/` in this new workspace. With proposals disabled, `aclarai review` normally returns an empty list. The ordinary `follow` command maintains scratch.

For a collection that changes with the bank, use the [client sync guide](https://github.com/robbiemu/aclarai/blob/main/components/README.md#keep-a-hindsight-folder-current). Preview with `aclarai sync --vault "$VAULT"` and inspect the proposed folder in private state. Approval covers future refreshes of this source in this destination. For a live collection, [connect signed completion events](https://github.com/robbiemu/aclarai/blob/main/components/SYNC.md#refresh-after-hindsight-finishes) or choose foreground polling with `sync --run --follow`. Keep personal notes outside `Aclarai Updates/`. For a fixed snapshot use the separate one-time delivery commands.

For an existing Hindsight workspace, retain the original profile, scratch path, state and journals. Install the matching reader extra in a fresh environment and skip initialization. The client never copies a bank into a graph, ingests notes, replays conversations or refreshes Pages.

## Library and access policy

For library use alone, install `aclarai-hindsight==0.6.3` from the kit's wheel directory. Its only runtime dependency is `aclarai-contracts==0.4.0`. The following example reads an existing bank when given authorized paths. It enables Page verification by default.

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

The standard Hindsight reader uses only bank-relative GETs under `/v1/default/banks/{bank}`. It paginates `memories/list`, checks individual `memories/{id}` even on HTTP 200, and resolves every observation's `source_memory_ids`. The reference revision hashes native content, attribution, conditions, dates, tags and underlying revisions. Unit identity survives a revision. A replacement unit gets a new identity. Verification never redirects an old citation. Empty scope tags mean the whole authorized bank. Otherwise all specified tags must be present.

`check_connection()` reports statuses only. By default it samples one scoped row per list, checks Page metadata and probes refresh permissions for a nonempty tree. With the extension enabled it makes one read-only relationship query. A restricted reader can require a fixed page size. Set `diagnostic_limit` in the connection or use `aclarai init --backend hindsight --diagnostic-limit 100` if explicitly required. The probe never increases the limit on a denial. Use an inventory scan for complete evidence, history and citation checks.

A scan is one pass over current memory units, including facts without a Page. The host compares successive complete passes and reconciles again after writes. This catches late extraction and deletion without trusting timestamps as event cursors. Pending inputs that have no memory units yet are outside the evidence inventory. Each pass uses bounded HTTP requests, with full-scope time and memory costs. A partial or inconsistent inventory is incomplete. Preserve last-good output and reconcile before using it.

With `pages=True` (default), `pages/tree` and the independent `mental-models` listing must agree. The client checks `pages/{id}`, the full backing model, its history, paginated refresh operations and the matching operation detail. It requires successful, current grounding with original text and context for each citation. Only explicit `type:synthesis`, `type:topic`, `type:subject` and `type:concept` Pages are eligible. Ambiguous refreshes, unverifiable citations, other purposes and placeholders become holds. Stock revisions are SHA-256 over the body. Hindsight 1.3.1 denies operation listings to tag-restricted principals. Use a dedicated authorized scope with those reads supported, or choose `pages=False` to read facts and observations without stock Pages.

Candidate matching stays local by default. `recall=True` opts a trusted bank-side caller into native Recall for an existing authorized unit ID or exact fact text. The transmitted query is the resolved native text. Keep this off for private note comparisons. Relationship questions return UNSUPPORTED unless `extension=True`. A COMPLETE answer with zero items is distinct from STALE, INCOMPLETE, DENIED and FAILED. The host must re-resolve evidence before applying any edit.

## Completion events

When Hindsight finishes processing a batch, it can ask an approved aclarai workspace to check for changes. The host runs the optional listener and records deliveries. This reader checks the signature and bank. It opens no port and registers no subscription.

`verify_completion(body, signature, secret=key, bank=bank)` takes the original request bytes, the `X-Hindsight-Signature-V2` header, a dedicated secret in bytes and the exact bank name. It verifies the delivery time within five minutes and returns a digest of the signed event ID for a successful `consolidation.completed`. A retry gets the same digest even when the signature changes. Separate documents can share an operation ID, so keep their event IDs distinct.

A valid but unrelated delivery returns `None`. An invalid signature raises `PermissionError`. Invalid envelopes raise `ValueError`. Set `trigger="retain.completed"` for direct facts when consolidation is unavailable. Set `pages=True` to include successful `mental_model.refreshed` events. A receipt only requests a new authorized read. Never use a webhook payload as evidence.

## Screened incremental reads

The [source grouping rules](server/README.md#source-grouping) validate Hermes backfill by session and Codex by turn. Existing enrollments use document synthesis. Install the matching client and server together.

The 0.6.3 screen checks every fact in a long document before returning any of it. One unsafe or oversized fact still withholds the complete group. Install the matching server to reconsider sources previously withheld for total size.

Use the separate `aclarai incremental` profile with the matching 0.6.3 [server package](https://github.com/robbiemu/aclarai-hindsight/blob/main/server/README.md#screened-reads). This capability requires a private endpoint, a dedicated screened identity, one bank and a pinned enrollment policy. The ordinary reader, optional relationship writer and built-in Page checks retain their existing behavior. This profile disables Pages, Recall and relationship access. It has no database driver, stock API fallback or write route.

The host calls `HindsightProvider.screened(policy_sha256, journal, previous, persist)` with an untagged scope, `pages=False` and a matching `EvidenceJournal`. Each pass uses two bank-relative POST operations under `/ext/aclarai/v1/banks/{bank}`. Both require the exact serialized authority and policy digest.

1. `screening_inventory` returns a snapshot token, completeness, opaque identities, part positions and totals, receipt and association digests, outcomes, consolidation decisions, observation markers and counts. Source enrollment, privacy markings, failed writes, incomplete turns, empty siblings and malformed metadata can all prevent access before any fact text is selected.
2. The journal records exclusions before requesting text. The callback must durably and atomically replace the prior coverage or raise. This includes observed attempts for excluded and temporarily absent documents. Disappearance or replacement of a parent or child blocks recovery even with unchanged totals. Only an intact set of currently verified results and a fresh eligibility decision can permit a previously asynchronous document. An ordinary session without observed receipts is counted separately. A wrapped Codex part requires an exact successful pair.
3. `screened_facts` accepts the token and a list of permitted opaque document IDs. The server repeats the metadata checks inside the text transaction and rejects stale or partial selections. Only eligible direct facts are requested. The server checks their text and context before returning them. Observations contribute immediate original references only. A missing leaf drops the group. The client rechecks native revisions and resolves citations from this exact snapshot.

Historical and wrapped Codex documents require matching turn, part, attribution, status and content. Earlier delivered answers have a separate part sequence and can veto an overlapping live exchange. Duplicate native backfill ordinals remain disputed across restarts. Equivalent storage copies can preserve a frozen campaign decision. They never redirect a staged citation or prove an occurrence for the ordinary history journal. The isolated `campaign.py` module reconstructs the historical digest locally and has no submission path.

The client keeps a private record of earlier exclusions and the host owns the checkpoint and immutable review bundles. Treat both as private. Every pass rechecks eligibility and direct support. A missing or refused route leaves the read incomplete. See the [host workflow](https://github.com/robbiemu/aclarai/blob/main/components/README.md#screened-incremental-handoff) for limits, recovery and aggregate status.

With the screened profile, `incremental --mode track` only records changes. `incremental --mode drafts` also stages private files. With a separate preview and approval, `sync --screened` builds the maintained view from eligible staged revisions. A frozen historical match can support a new comparison. Its original delivery stays untouched. Keep the profile, locator files and complete checkpoint private.

## Evidence continuity

The optional `EvidenceJournal` implements the contracts v1 `Continuity` interface. It runs locally, with immutable storage supplied by the workspace. It requires no server extension or write grant. Each document has its own chain of fact snapshots within a single authorized scope. The first scan starts a history from currently visible evidence. Older revisions already absent from Hindsight cannot be reconstructed.

* A live `Ref` still addresses exactly one native unit and revision. A logical ID is a workspace handle for looking up that evidence. Historical mappings never authorize reading, redirecting a citation or applying an edit.
* A changed native UUID starts a distinct ID by default. A unique text match may be proposed for review. Duplicates, changed context and ambiguous groups cannot transfer identity automatically. A significant correction to a surviving UUID also gets a distinct ID.
* A provider with independently verified source occurrences may implement `verified_occurrences(inventory) -> dict[Ref, str]` in Python. Each opaque value must bind a unique original occurrence to the exact revision after checking source provenance, scope, permissions and relevant dependencies. The journal hashes the value, checks uniqueness across both complete document revisions and compares all available support except native ID, revision and consolidation bookkeeping. **The stock 1.3.1 client has no such proof.** Never derive it from text, a chunk ID, user metadata or tags.
* Reviewers can affirm an unchanged supporting occurrence after inspecting both revisions, or record a correction, merge, split or withdrawal. Proof conflicts block continuity. A target that has since changed is ineligible. Earlier proposals and decisions stay in the chain.
* Full replacement of a verified document can justify rebuilding a synthesis even if no individual facts match. A partial withdrawal, an inventory hold or an applied edit citing the old units still prevents automatic replacement.

Use the workspace's `lineage` and `relate` commands for local inspection and review. Keep its private history alongside the matching progress checkpoint. Logical IDs are scoped to that history. A fresh backfill can reproduce current published evidence but cannot reproduce earlier decisions from the current inventory alone.

## Optional server package

The [administrator guide](https://github.com/robbiemu/aclarai-hindsight/tree/main/server) covers the independent `aclarai-hindsight-server` distribution for Hindsight API slim 1.3.1 with PostgreSQL. Only the server owner manages grants, migrations and rollback. No client profile includes it. It offers separate opt-in routes for reviewed relationships and screened reads. Ordinary fact reads and local evidence history need no extension.

## Verification for contributors

From this repository, using separate temporary environments, run the following commands. Use a source checkout with access to coordinated contracts and test dependencies. Run the server portion only with permission to start a disposable service. The integration test loads the host's shared five-answer fixture.

```sh
root="$PWD"
# Set HOST_TESTS to the coordinated host tests directory containing scenarios.py
work="$(mktemp -d)"
python3.12 -m venv "$work/client"
"$work/client/bin/python" -m pip install '.[test]'
python3.12 -m venv "$work/server"
"$work/server/bin/python" -m pip install . './server[test]'
cd "$work"
HOME="$work" TMPDIR="$work" "$work/client/bin/python" -m pytest -q "$root/tests/test_client.py" "$root/tests/test_events.py" "$root/tests/test_continuity.py" "$root/tests/test_screening.py"
HOME="$work" TMPDIR="$work" ACLARAI_TEST_DISPOSABLE=1 \
  PYTHONPATH="$HOST_TESTS" \
  "$work/server/bin/python" -m pytest -q "$root/tests/test_disposable.py" "$root/server/tests/test_routes.py"
```

The test creates fresh loopback listeners and a temporary pg0 PostgreSQL cluster. It seeds synthetic native rows, uses in-process test embeddings and mock inference, and exercises Hindsight's HTTP API, migrations, admin backup, restore and bank deletion. It does not demonstrate live service attachment or model quality. No externally supplied database, server, vault or API key is used.
