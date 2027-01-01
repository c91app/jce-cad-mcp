# Fusion 3D CAD Harness (`cad-harness` v1.0.0)

Standalone, zero-dependency 3-stage CAD harness & MCP server for Autodesk Fusion (macOS & Windows).

## Prerequisites (Target PC)
1. **Python 3.10+** (pure stdlib for CLI; no `pip install` needed).
2. **`uv`** (only needed for the MCP server — auto-provisions `mcp` & `pydantic`).
3. **Autodesk Fusion** with the **Fusion MCP Add-in** running on `http://localhost:9100`.
4. Optional for PNG verification sheets: `rsvg-convert` (macOS Homebrew) or local Edge/Chrome (Windows & macOS automatic fallback).

## 3-Minute Setup

### 1. Run Preflight Check
*(On Windows PowerShell, use `python` or `py -3` instead of `python3`.)*
```bash
# Offline check (works without Fusion running)
python3 bin/fusion_harness.py doctor --offline

# Live check (with Fusion MCP Add-in running)
python3 bin/fusion_harness.py doctor
```

### 2. Validate & Build Sample Frame
```bash
python3 bin/fusion_harness.py validate examples/ferrus_parametric_frame.json
python3 bin/fusion_harness.py build examples/ferrus_parametric_frame.json --new-doc --sheet auto
python3 bin/fusion_harness.py verify
```

### 3. Install as an Antigravity Plugin (macOS & Windows)
```bash
python3 scripts/install_plugin.py
```
Then open **Customizations -> Plugins** in Antigravity and enable `cad-harness`.

### 4. Use with Claude Code / Cursor / Any MCP Client
Add to your MCP config (replace `<PATH_TO_BUNDLE>` with the unzipped folder path):
```json
{
  "mcpServers": {
    "cad-harness-fusion": {
      "command": "uv",
      "args": ["run", "<PATH_TO_BUNDLE>/bin/fusion_harness_mcp.py"]
    }
  }
}
```

### 5. Optional Environment Overrides
- `FUSION_MCP_URL` — Fusion add-in URL (default `http://localhost:9100`)
- `CAD_HARNESS_CATALOG` — custom Ferrus catalog JSON path (defaults to bundled `data/ferrus_index.json`)
- `CAD_HARNESS_EXPORT_DIR` — custom exports folder (defaults to `<bundle>/exports/cad_harness`)
- `FUSION_HARNESS_LOG` — custom JSONL log path (set empty string `""` to disable)

### 6. Run Offline Self-Tests
```bash
python3 -m unittest discover -s tests -v
```
