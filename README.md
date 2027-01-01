<div align="center">

# jce-cad-mcp

**Let your AI agent design in CAD, with the engineering rules enforced in code, not in prompts.**

MCP servers for Claude Code, Cursor, Antigravity and any other Model Context Protocol client.

[![CI](https://github.com/c91app/jce-cad-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/c91app/jce-cad-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Autodesk Fusion](https://img.shields.io/badge/Autodesk-Fusion-orange.svg)

[Quick start](#quick-start) · [How it works](#how-it-works) · [Servers](#servers) · [Roadmap](docs/ROADMAP.md)

</div>

---

The first server, [`cad-harness`](servers/cad-harness), turns a text description, a filled-in [questionnaire](servers/cad-harness/CAD-QUESTIONAIR.md) or a dimensioned drawing into a parametric **Autodesk Fusion** model.

The agent only writes a small JSON spec. Deterministic code does the rest: validation, building, auditing and export.

## How it works

```mermaid
flowchart LR
    A["Text, questionnaire<br/>or dimensioned PNG"] --> B["AI agent writes<br/>a JSON spec"]
    B --> C["Validate<br/>(offline)"]
    C --> D["1. Build<br/>parametric parts"]
    D --> E["2. Verify<br/>read-only audit"]
    E --> F["3. Detail<br/>STEP, F3D, DXF"]
```

| Tool | What it does | Needs Fusion |
| :--- | :--- | :---: |
| `validate_cad_spec` | Checks geometry, looks up steel profiles, returns expected volumes and masses | No |
| `build_design` | Builds all parts in one atomic transaction, with constrained sketches, materials and an optional engineering sheet | Yes |
| `verify_design` | Audits interference, sketch constraints, and mass against the catalog | Yes |
| `detail_design` | Adds optional chamfers and exports a release pack with `manifest.json` | Yes |

## Why a harness

- **Errors surface early.** A bad spec is rejected before it touches your design.
- **Real steel profiles.** A bundled catalog of 762 SKUs (tubes, IPE, UPN, angles, sheet and more) with kg/m.
- **Safe to re-run.** Parts have stable IDs, so a rebuild updates them in place.
- **Editable results.** Global and per-part parameters appear as native Fusion user parameters.
- **Small surface.** Four typed tools that return structured JSON.

## Example

A part is a few lines of JSON. Lengths can be expressions over shared parameters:

```json
{
  "name": "frame",
  "units": "mm",
  "parameters": { "beam_l": 220 },
  "parts": [
    { "name": "Longarina_RHS", "type": "ferrus_profile", "sku": "Tubo 60x40x3 mm", "finish": "Galv", "length": "beam_l" }
  ]
}
```

Validation answers before anything is built (excerpt):

```json
{
  "valid": true,
  "part_count": 1,
  "parts": [
    { "tag": "P1", "shape": "RHS", "expected_cm3": 124.08, "estimated_kg": 0.974, "catalog_kg_m": 4.25 }
  ]
}
```

## Quick start

You need Python 3.10+. The MCP server also needs [`uv`](https://docs.astral.sh/uv/). Building in CAD needs Autodesk Fusion with the Fusion MCP Add-in on `localhost:9100`.

**Try it without Fusion:**

```bash
git clone https://github.com/c91app/jce-cad-mcp.git
cd jce-cad-mcp/servers/cad-harness

python3 bin/fusion_harness.py doctor --offline
python3 bin/fusion_harness.py validate examples/ferrus_parametric_frame.json
```

On Windows PowerShell, use `python` instead of `python3`.

**Connect your agent** (from `servers/cad-harness`):

<details open>
<summary><b>Claude Code</b></summary>

```bash
claude mcp add cad-harness-fusion -- uv run "$(pwd)/bin/fusion_harness_mcp.py"
```
</details>

<details>
<summary><b>Antigravity</b></summary>

```bash
python3 scripts/install_plugin.py
```
Then enable it under **Customizations → Plugins**.
</details>

<details>
<summary><b>Cursor and other MCP clients</b></summary>

Use [`mcp_config.json`](servers/cad-harness/mcp_config.json) as the template and replace the relative script path with an absolute one.
</details>

To update, run `git pull`. Antigravity users also re-run `install_plugin.py`.

## Servers

Each server lives in its own folder under `servers/`, installs on its own, and follows the same [standards](docs/MCP_SERVER_STANDARDS.md): 3–6 typed tools, structured JSON results, offline tests and a `doctor` preflight command.

| Server | Purpose | Status |
| :--- | :--- | :--- |
| [`cad-harness`](servers/cad-harness) | Fusion 3D build, verify and detail pipeline | ✅ `v1.0.0` |
| [`drawing-harness`](servers/drawing-harness) | 2D manufacturing drawings with gated PDF release (SolidCraft, Fusion; Python 3.11+) | ✅ `v1.0.0` |
| `catalog-bom` | BOM, where-used and steel profile lookup | Planned |
| `dxf-nesting` | Flat-pattern DXF and nesting plans | Planned |
| `headless-cad` | Build123d / CadQuery runner and format conversion | Planned |

Details are in the [roadmap](docs/ROADMAP.md).

## Contributing

```bash
python3 scripts/new_server.py my-server "One-line description"
python3 scripts/check_all.py    # the same check CI runs
```

A new server must pass the [standards checklist](docs/MCP_SERVER_STANDARDS.md) before it is listed here.

## License

[MIT](LICENSE)
