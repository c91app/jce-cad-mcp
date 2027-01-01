# 0001: Monorepo of independent servers

**Status:** accepted · 2027-01-01

## Context
Several MCP servers are planned (CAD harness, catalog/BOM, DXF nesting, drawings). Separate repos multiply setup, CI, and install steps on every machine. One package would force every user to install every server.

## Decision
One repository, one folder per server under `servers/`. Each server is self-contained (own `pyproject.toml`, tests, `plugin.json`, installer) and shares nothing at import time. Shared rules live in `docs/`, shared tooling in `scripts/`.

## Consequences
- `git pull` updates every machine at once; installing one server never requires another.
- CI runs one script over every server.
- A server can be split into its own repository later without code changes, because it has no cross-server imports.
- Shared data (for example the steel catalog) is copied into each server until a shared-data decision is made (see `docs/ROADMAP.md`).
