# 2D Drawing Harness (`drawing-harness`)

Code-enforced 2D manufacturing drawings, as a CLI and an MCP server:

- **Multi-sheet packs** from a `.step` / `.stp` / `.sc` file with SolidCraft: assembly, sub-assembly and part sheets on an A4 portrait template, parts tables, nesting BOM CSV and cut list.
- **Single sheets** from a JSON request, built with SolidCraft or Autodesk Fusion.
- **Gated release**: a PDF is promoted to its final name only if it passes the feature-completeness check (Gate A, when a report is available) and the layout rules in [`drawing_harness/pdfcheck/rules.toml`](drawing_harness/pdfcheck/rules.toml) (Gate B). Otherwise it is saved as `*_DRAFT.pdf`.

Sheet labels and captions are in Portuguese.

Fusion limitation: the backend creates views, the parts table and exports, but places no dimensions or balloons (no API for them), so add those by hand. `release_drawing` checks completeness only when given a Gate A report.

## Prerequisites

| Needed for | Requirement |
|---|---|
| Everything | Python 3.11+ |
| MCP server | [`uv`](https://docs.astral.sh/uv/) (provisions `mcp` and `pydantic`) |
| Verify and release PDFs, sheet PNGs | Poppler tools on `PATH`: `pdfinfo`, `pdftotext`, `pdftocairo`, `pdftoppm` |
| Multi-sheet packs, SolidCraft single sheets | SolidCraft with `solidcraft-cli` |
| Fusion single sheets | Autodesk Fusion with the Fusion MCP add-in on `http://localhost:9100`, and a saved design |

Planning, dry runs and the tests need neither CAD application. Live SolidCraft runs have been exercised on macOS only.

## 3-minute setup

Run the commands from this folder.

### macOS

```bash
brew install poppler uv
python3 bin/drawing_harness.py doctor
python3 bin/drawing_harness.py assembly-2d tests/fixtures/drawing_synth/ZZ1_CN013_CH_Aba.step
```

### Windows (PowerShell)

1. Install Python 3.11+ and `uv`.
2. Install a Poppler build for Windows and add its `bin` folder to `PATH`.
3. Put `solidcraft-cli` on `PATH`, or set `SOLIDCRAFT_CLI` to its full path.

```powershell
python bin/drawing_harness.py doctor
python bin/drawing_harness.py assembly-2d tests/fixtures/drawing_synth/ZZ1_CN013_CH_Aba.step
```

Without a CAD application, check the install with `doctor --offline` and plan a sample:

```bash
python3 bin/drawing_harness.py doctor --offline
python3 bin/drawing_harness.py plan drawing_harness/samples/assembly_request.json
```

### MCP client

```json
{
  "mcpServers": {
    "jce-drawing-harness": {
      "command": "uv",
      "args": ["run", "<PATH_TO_BUNDLE>/bin/drawing_harness_mcp.py"]
    }
  }
}
```

For Antigravity, `python3 scripts/install_plugin.py` copies this folder into the plugins directory and writes that config.

## Tools

| Tool | Purpose | Writes by default |
|---|---|---|
| `get_drawing_settings_schema` | Settings defaults, valid values and global rules | no |
| `plan_drawing` | Offline layout planning and backend routing | plan JSON |
| `build_drawing` | Single sheet via SolidCraft or Fusion | `dry_run=True`: script/recipe only |
| `build_assembly_drawings` | Multi-sheet pack from STEP/`.sc` (SolidCraft) | `dry_run=True`: preflight only |
| `verify_drawing` | Check a PDF against the layout rules | report and marked PNGs |
| `release_drawing` | Gated promotion to the final PDF | `dry_run=True`: gate check only |

Every tool returns `{ok, warnings, artifacts, timings}` plus its own fields, and each call is appended to a JSONL log. A real release copies an existing final PDF to `*_BACKUP.pdf` before replacing it; the `*_editable.pdf` copy is regenerated without a backup, so save filled-in forms under another name. `build_assembly_drawings` overwrites the other files of an earlier run in the same output folder.

## CLI

`python3 bin/drawing_harness.py <command> --help` lists the options.

`doctor`, `backends`, `settings-schema`, `plan`, `build`, `verify`, `release`, `bench-fusion`, `assembly-2d`.

Unlike the MCP tools, the CLI runs live unless you pass `--dry-run` (`build`, `bench-fusion`).

## Settings and part metadata

- Settings (decimals, BOM mode, sheet format, shaded DPI, title block) go in `--settings-json` or the MCP `settings` argument; see `settings-schema`.
- Part names of the form `JOB_ID_TYPE_Description` (type such as `CH`, `TU`, `BA`, `MONT`, `CMP`) drive classification; other names are classified from geometry. A `--sidecar` JSON file overrides description, material, rule type or skip per part.

## Environment variables

| Variable | Effect |
|---|---|
| `DRAWING_HARNESS_EXPORT_DIR` | Output folder (default `<bundle>/exports`) |
| `DRAWING_HARNESS_LOG` | JSONL log path (default `<exports>/runs.jsonl`; empty string disables) |
| `DRAWING_HARNESS_CREATED_BY` | Title-block author (default empty) |
| `DRAWING_HARNESS_BOM_DB` | Opt-in SQLite database with a `v_variant_flat_bom` view, opened read-only by `runner.load_bom_rows_readonly` (library use) |
| `SOLIDCRAFT_CLI` | Path to `solidcraft-cli` |
| `FUSION_MCP_URL` | Fusion add-in URL (default `http://localhost:9100`) |

## Tests

```bash
python3 -m unittest discover -s tests
```

Tests that need Poppler or the `mcp` package skip without them. Live SolidCraft tests run only with `DRAWING_HARNESS_LIVE_TESTS=1`.
