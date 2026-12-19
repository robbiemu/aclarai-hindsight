# aclarai-hindsight changelog

## 0.2.0 · Coordinated beta

- Added a reader for scoped facts, observations and validated Pages, plus read-only diagnostic probes.
- Doctor accepts a fixed list limit for restricted readers. Contradictory Page scopes or impossible backing-model counts fail the check.
- Preserved exact revision history and human review of replacement identities. Matching text alone cannot carry a citation forward.
- The separately packaged aclarai-hindsight-server 0.2.0 adds opt-in scoped relationship operations for compatible Hindsight API slim 1.3.1 installations. The client never installs it.

The package version is independent of the shared interface level, which remains at 1. Use the matching [coordinated release](https://github.com/robbiemu/aclarai/releases) and its exact dependency set in a fresh environment.
