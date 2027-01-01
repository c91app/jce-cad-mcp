# cad-mcp-server

A monorepo of small, bounded, code-enforced **MCP servers** (Model Context Protocol) that work with Antigravity, Claude Code, Cursor, and any other MCP client.

Each server lives in its own folder under `servers/`, installs on its own, and follows the same [standards](docs/MCP_SERVER_STANDARDS.md): 3–6 typed tools, structured JSON results, offline tests, and a preflight `doctor` command.

## Servers

| Server | What it does | Status |
| :--- | :--- | :--- |
| [`cad-harness`](servers/cad-harness) | 3-stage Autodesk Fusion 3D CAD harness: offline spec validation, atomic parametric build, clash/sketch/mass audit, STEP/F3D/DXF release pack, annotated engineering sheet. Ships a 762-SKU steel profile catalog. | `v1.0.0` |

More servers are planned (catalog/BOM database, DXF nesting, 2D drawings). See [docs/ROADMAP.md](docs/ROADMAP.md).

## Install a server

Prerequisites: Python 3.10+ and [`uv`](https://docs.astral.sh/uv/). Each server's README lists anything extra (for `cad-harness`: Autodesk Fusion with the Fusion MCP Add-in on `localhost:9100`).

```bash
git clone https://github.com/c91app/cad-mcp-server.git
cd cad-mcp-server/servers/cad-harness

python3 bin/fusion_harness.py doctor            # Windows PowerShell: python bin\fusion_harness.py doctor
```

### Antigravity
```bash
python3 scripts/install_plugin.py               # copies the server as a local plugin
```
Then enable it under **Customizations → Plugins**.

### Claude Code
```bash
claude mcp add cad-harness-fusion -- uv run "$(pwd)/bin/fusion_harness_mcp.py"
```

### Cursor / other MCP clients
Use the server's `mcp_config.json` as the template and replace the relative script path with an absolute one.

## Update on other machines
```bash
git pull
```
Re-run the server's install step (`install_plugin.py` for Antigravity) to refresh the installed copy.

## Add a new server
```bash
python3 scripts/new_server.py my-server "One-line description"
python3 scripts/check_all.py
```
See [docs/MCP_SERVER_STANDARDS.md](docs/MCP_SERVER_STANDARDS.md) for the checklist every server must pass before it is listed here.

## License
[MIT](LICENSE)
