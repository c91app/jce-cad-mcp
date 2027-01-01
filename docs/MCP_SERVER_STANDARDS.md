# MCP Server Standards

Every server under `servers/` must meet these rules before it is listed in the root README.

1. **Official SDK + Pydantic.** Use the `mcp` Python SDK (`MCPServer` / `FastMCP`) with `pydantic>=2`. Declare dependencies inline (PEP 723) so `uv run` provisions them.
2. **Bounded tool surface (3–6 tools).** Atomic workflow tools only. Never expose raw SQL or a shell. Mutating tools default to `dry_run=True` and take a backup first.
3. **Structured results and telemetry.** Return `{ok, warnings, artifacts, timings}` and append every call to a JSONL log.
4. **Pure-stdlib core.** Keep the engine importable without the MCP SDK so the CLI, tests, and CI run with zero installs. The MCP file is a thin adapter.
5. **Offline tests.** Put every rule that can be checked without the host application behind a test that runs with `python3 -m unittest`. Host-bound code (for example Fusion scripts) stays thin and returns raw facts.
6. **`doctor` command.** A preflight that reports Python, `uv`, data files, and host-application reachability, with `--offline` and `--json`.
7. **Portable paths.** No absolute paths in shipped files. Resolve data and output locations from environment variables with bundle-relative defaults.
8. **Secrets stay out of the repo.** Read keys from environment variables or the client's secret store. `.env` is git-ignored.
9. **Inspector gate.** Verify `tools/list` and one `tools/call` with `npx @modelcontextprotocol/inspector` before release.
10. **README per server.** Prerequisites, 3-minute setup for macOS and Windows, tool list, and environment variables.

## Server folder layout

```text
servers/<name>/
├── README.md
├── pyproject.toml
├── plugin.json            # Antigravity plugin manifest
├── mcp_config.json        # relative script path
├── bin/                   # CLI and MCP entrypoints
├── <package>/             # pure-stdlib engine
├── skills/ rules/         # optional agent skills and routing rules
├── scripts/install_plugin.py
└── tests/
```

`scripts/new_server.py` generates this layout.
