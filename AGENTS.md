# AGENTS.md

**Created:** 2027-01-01 16:38 +0000
**Last updated:** 2027-01-01 16:38 +0000

Monorepo of MCP servers. Each server is a self-contained folder under `servers/`.

## Navigation
- Standards every server must meet: `docs/MCP_SERVER_STANDARDS.md`
- Planned servers: `docs/ROADMAP.md`
- Layout decision: `docs/adr/0001-monorepo-of-independent-servers.md`
- `cad-harness` architecture: `servers/cad-harness/docs/FUSION_MCP_HARNESS.md`
- `drawing-harness` setup and tools: `servers/drawing-harness/README.md`

## Checks
Run `python3 scripts/check_all.py` before committing. CI runs the same script.

## Working agreements
- Public repo: never commit secrets, customer or business data, heavy binaries or machine-specific paths. Ask if unsure.
- Make minimal changes and follow the style of the surrounding code.
- Keep code and scripts cross-platform: CI runs on macOS, Windows and Linux.
- Write commit messages that say what changed and why.
- Ask before destructive or external actions (delete, push, publish).
- Before live tests, confirm the host application is running (for example Autodesk Fusion with its MCP add-in).

## DEVLOG
- Add an entry to `DEVLOG.md` at the end of each session and after each major milestone. Newest first.
- Use the entry format at the top of that file.
- Take the time from `date "+%Y-%m-%d %H:%M %z"` (or the local equivalent). Never invent it.

## Markdown stamps
- Agent and working docs (not READMEs) start with `**Created:**` and `**Last updated:**`.
- Update `**Last updated:**` with the real time on every edit.

## Agent skills

### Issue tracker

Issues live in GitHub Issues for `c91app/jce-cad-mcp` (uses the `gh` CLI). See `docs/agents/issue-tracker.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
