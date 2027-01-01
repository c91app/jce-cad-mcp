# AGENTS.md

Monorepo of MCP servers. Each server is a self-contained folder under `servers/`.

## Navigation
- Standards every server must meet: `docs/MCP_SERVER_STANDARDS.md`
- Planned servers: `docs/ROADMAP.md`
- Layout decision: `docs/adr/0001-monorepo-of-independent-servers.md`
- `cad-harness` architecture: `servers/cad-harness/docs/FUSION_MCP_HARNESS.md`

## Checks
Run `python3 scripts/check_all.py` before committing. CI runs the same script.

## Agent skills

### Issue tracker

Issues live in GitHub Issues for `c91app/cad-mcp-server` (uses the `gh` CLI). See `docs/agents/issue-tracker.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
