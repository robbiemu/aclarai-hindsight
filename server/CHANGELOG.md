# aclarai-hindsight-server changelog

## 0.4.0 · Administrator package alignment

- Pin the 0.4.0 reader and contracts. Keep Hindsight API slim 1.3.1, the existing authorization checks and schema. No automatic installation or activation.

## 0.2.0 · Coordinated beta

- Administrator-managed scoped relationship routes and bank-scoped storage for Hindsight API slim 1.3.1 with PostgreSQL.
- Checks tenant, native read authorization, exact grants and all citations. Writes require a distinct grant and native write access.
- Test migrations, restore and deletion against a disposable installation first. This extension has no automatic activation.

The package version is independent of the shared interface level, which remains at 1. Use the matching [coordinated release](https://github.com/robbiemu/aclarai/releases) and its exact dependency set in a fresh environment.
