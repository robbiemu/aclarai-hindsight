# aclarai-hindsight-server changelog

## 0.6.3 · Verify numbering by source

- Verify bounded Hermes backfill across a session. Keep turn-based checks for Codex. Hold incomplete groups, ambiguous origins and conflicting copies before returning any evidence.
- Match optional named rules against verified metadata. Choose completeness independently of document or turn synthesis.
- Upgrade both sides of screened reads together. Existing enrollment files and physical citation IDs stay valid. The screened inventory now uses schema 2.

## 0.6.2 · Screen complete long documents

- Allow multiple inference batches in one source. Keep individual fact size limits, whole-turn exclusions, copy checks, observation limits and aggregate resource bounds.
- Upgrade reader and administrator package together. Existing policy files, routes and receipts remain valid.

## 0.6.0 · Reader dependency update

- Pin the 0.6.0 reader. Keep the existing HTTP routes, screening decisions, schema, contracts 0.4.0 and Hindsight API slim 1.3.1. The host manages the optional webhook listener.

## 0.5.0 · Optional screening routes

- Offer a separate, read-only projection for a dedicated screened identity. Verify the policy, grants and complete selection before returning eligible facts.
- Retain the existing relationship extension. Pin the 0.5.0 reader, 0.4.0 contracts and Hindsight API slim 1.3.1. Enabling screening requires a separate deployment decision.

## 0.4.0 · Administrator package alignment

- Pin the 0.4.0 reader and contracts. Keep Hindsight API slim 1.3.1, the existing authorization checks and schema. No automatic installation or activation.

## 0.2.0 · Coordinated beta

- Administrator-managed scoped relationship routes and bank-scoped storage for Hindsight API slim 1.3.1 with PostgreSQL.
- Checks tenant, native read authorization, exact grants and all citations. Writes require a distinct grant and native write access.
- Test migrations, restore and deletion against a disposable installation first. This extension has no automatic activation.

The package version is independent of the shared interface level, which remains at 1. Use the matching [coordinated release](https://github.com/robbiemu/aclarai/releases) and its exact dependency set in a fresh environment.
