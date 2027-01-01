# DEVLOG

**Created:** 2027-01-01 16:38 +0000
**Last updated:** 2027-01-01 16:38 +0000

Work log, newest entry first.

Entry format:

```markdown
## YYYY-MM-DD HH:MM (+ZZZZ): Title
- **WHAT:**
- **WHY:**
- **HOW:**
- **FILES:**
- **NEXT:**
```

## 2027-01-01 17:00 (+0000): drawing-harness added and reviewed before publishing
- **WHAT:** Added `servers/drawing-harness`; listed it in the root README and roadmap.
- **WHY:** Publish the 2D drawing MCP server.
- **HOW:** Leak audit, offline tests, `python3 scripts/check_all.py`, MCP Inspector `tools/list` and `tools/call`.
- **FILES:** `servers/drawing-harness/`, `scripts/check_all.py`, `README.md`, `docs/ROADMAP.md`
- **NEXT:** Commit and push; confirm CI on Windows and Linux.

## 2027-01-01 16:38 (+0000): Repository renamed to jce-cad-mcp, agent files added
- **WHAT:** Renamed the repository to `jce-cad-mcp`; added agent instructions and this log.
- **WHY:** Give the repository its new name and give every agent the same working rules.
- **HOW:** Updated name references; merged working agreements into `AGENTS.md`; imported it from `CLAUDE.md`.
- **FILES:** `README.md`, `AGENTS.md`, `CLAUDE.md`, `DEVLOG.md`
- **NEXT:** Add `drawing-harness` under `servers/`.
