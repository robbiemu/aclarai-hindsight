# aclarai-hindsight changelog

## 0.6.3 · Verify numbering by source

- Identify joined parts for interpretation and retain the exact member revisions of late campaign conflicts independently of transient route changes.
- Verify bounded Hermes backfill across a session. Keep turn-based checks for Codex. Hold incomplete groups, ambiguous origins and conflicting copies before returning any evidence.
- Match optional named rules against verified metadata. Choose completeness independently of document or turn synthesis.
- Upgrade both sides of screened reads together. Existing enrollment files and physical citation IDs stay valid. The screened inventory now uses schema 2.

## 0.6.2 · Screen complete long documents

- Allow multiple inference batches in one source. Keep individual fact size limits, whole-turn exclusions, copy checks, observation limits and aggregate resource bounds.
- Upgrade reader and administrator package together. Existing policy files, routes and receipts remain valid.

## 0.6.0 · Verify completion events

- Verify Hindsight's timestamped signature, bank and completion type before returning a stable event receipt. Retried deliveries keep their identity. Separate documents in one operation have distinct receipts.
- Keep evidence reads and screening independent of webhook data. The client remains optional and has no new dependency.
- Pin this reader in the separately packaged administrator extension. Its routes and Hindsight API slim 1.3.1 dependency stay unchanged.

## 0.5.0 · Screened incremental reads

- Add a separate metadata-first reader for an approved historical campaign. Check enrollment, supporting records, receipt outcomes and source identity before accepting a revision. Persist exclusions across interrupted scans.
- Use the matching administrator extension for screened reads. Ordinary readers can use the host's maintained vault folder without that extension.
- Keep ordinary citations, evidence history and reviewed relationship operations compatible. Pin contracts 0.4.0 and keep the administrator package on Hindsight API slim 1.3.1.

## 0.4.0 · Explicit reader installation

- Install `aclarai[hindsight]` for an existing bank. New reader workspaces require `init --backend hindsight`. Keep earlier explicit profiles and their original paths.
- Coordinate the reader and the separate administrator extension with contracts 0.4.0. Preserve scope checks, evidence history, Page validation and existing relationship semantics.
- Keep the extension on Hindsight API slim 1.3.1. No client installation activates a service or migrates a database.

## 0.2.0 · Coordinated beta

- Added a reader for scoped facts, observations and validated Pages, plus read-only diagnostic probes.
- Doctor accepts a fixed list limit for restricted readers. Contradictory Page scopes or impossible backing-model counts fail the check.
- Preserved exact revision history and human review of replacement identities. Matching text alone cannot carry a citation forward.
- The separately packaged aclarai-hindsight-server 0.2.0 adds opt-in scoped relationship operations for compatible Hindsight API slim 1.3.1 installations. The client never installs it.

The package version is independent of the shared interface level, which remains at 1. Use the matching [coordinated release](https://github.com/robbiemu/aclarai/releases) and its exact dependency set in a fresh environment.
