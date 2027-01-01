# Glossary

**Server** — a folder under `servers/` that exposes one bounded set of MCP tools and installs on its own.

**Engine** — the pure-stdlib Python package inside a server that holds all rules. The MCP file is only an adapter over it.

**Adapter** — the thin MCP (or CLI) entrypoint that validates input and calls the engine.

**Host-bound** — code that must run inside another application (for example a Fusion script). Kept thin; it returns raw facts and the engine audits them offline.

**Doctor** — the preflight command every server provides (`doctor [--offline] [--json]`).

**Bundle** — a server folder packaged for copying to another machine, with no dependency on the rest of the repo.
