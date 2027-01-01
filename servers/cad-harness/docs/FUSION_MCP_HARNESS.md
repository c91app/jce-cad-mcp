# Fusion 3D CAD Harness — Architecture & Reference (Specs 013–016)

**Criado:** 2026-12-31 00:05 (+0000)
**Ultima atualizacao:** 2027-01-01 15:34 (+0000)

Code-enforced 3-stage 3D CAD harness and MCP server in `feat/cad-harness` (`tools/cad_harness/`).

## Core Principle

**Enforce engineering quality in deterministic code, not in prompts.**
- **AI Agent's job:** translate text, `CAD-QUESTIONAIR.md`, or a dimensioned PNG into a small declarative JSON spec (`CadJobSpec`).
- **Harness's job:** validate offline, resolve Ferrus SKUs, compile 1 atomic Fusion transaction, audit 3D clashes/sketches/mass, render an offline Engineering Verification Sheet PNG, and export fabrication files (`STEP`, `F3D`, `DXF`, `manifest.json`).

---

## Architecture & Data Flow (Code-Verified)

```mermaid
flowchart TD
    U["User Input<br/>(Text / CAD-QUESTIONAIR.md / Dimensioned PNG)"] --> LLM["Any AI Agent<br/>(Antigravity, Claude Code, Cursor)"]

    subgraph ENTRY["Entrypoints (Agent-Agnostic)"]
        MCP["tools/fusion_harness_mcp.py<br/>MCPServer (stdio via uv + Pydantic)<br/>validate_cad_spec | build_design<br/>verify_design | detail_design"]
        CLI["tools/fusion_harness.py<br/>CLI wrapper"]
    end

    LLM -->|"JSON CadJobSpec"| MCP
    LLM -.->|"or shell"| CLI

    subgraph ORCH["Host Orchestrator & CAD-Agnostic Core (tools/cad_harness/)"]
        RUN["runner.py<br/>Orchestrator, HTTP JSON-RPC client,<br/>health_check, manifest.json, runs.jsonl"]
        VAL["validator.py<br/>Units, AST params, tags, UIDs,<br/>analytical volume & mass"]
        CAT["catalog.py<br/>catalogo/ferrus_index.json<br/>(762 Ferrus SKUs, read-only)"]
        WBS["wbs.py<br/>Optional JCE WBS check"]
        SH["sheet_renderer.py<br/>Offline SVG + PNG sheet"]
        DXF["dxf_writer.py<br/>Pure-Python R12 DXF (CUT + BEND)<br/>for plate / bend / extrude_profile"]
    end

    MCP -->|"validate_cad_spec"| VAL
    MCP -->|"build / verify / detail"| RUN
    CLI --> RUN
    RUN --> VAL
    VAL <--> CAT
    VAL -.-> WBS

    subgraph COMP["Fusion Payload Compiler (Swappable Backend)"]
        CMP["compiler.py<br/>Injects JSON payload into runtime templates<br/>& parses marked JSON reports"]
        RT1["fusion_runtime_build.py<br/>Stage 1: 1 atomic PTransaction"]
        RT2["fusion_runtime_verify.py<br/>Stage 2: Read-only audit"]
        RT3["fusion_runtime_detail.py<br/>Stage 3: Chamfers + native exports"]
        CMP --- RT1
        CMP --- RT2
        CMP --- RT3
    end

    RUN <-->|"compile_*_script / parse_*_report"| CMP

    subgraph FUSION["Target PC: Autodesk Fusion"]
        ADDIN["Fusion MCP Add-in<br/>http://localhost:9100<br/>(health, run_script, get_screenshot)"]
        DOC["Live 3D Fusion Design<br/>UserParameters + 100% Constrained Sketches<br/>EN 10219 Radii + Material/Appearance + UIDs"]
        ADDIN <--> DOC
    end

    RUN <-->|"JSON-RPC over HTTP<br/>(1 compiled script per stage + get_screenshot)"| ADDIN

    subgraph OUT["Outputs (exports/cad_harness/)"]
        O1["<job>.png + <job>_sheet.svg/.png<br/>(3D ISO + BOM + Verify Audit)"]
        O2["<release_name>/<br/>STEP, F3D, DXF + manifest.json"]
        O3["runs.jsonl<br/>Timing & Audit Log"]
    end

    RUN -->|"build + verify + shot"| SH --> O1
    RUN -->|"Stage 3 metadata"| DXF --> O2
    ADDIN -->|"Native STEP / F3D / SheetMetal DXF"| O2
    RUN -->|"manifest.json"| O2
    RUN -->|"append_log()"| O3
```

---

## The 3-Stage Pipeline

1. **Stage 1 — `build` / `build_design`:**
   - Offline validation (`validator.py`) → `health_check` on `localhost:9100` → **1 atomic Fusion transaction** (`PTransaction`).
   - Supports all **11 standard Ferrus shapes** (762 SKUs read-only) + custom `extrude_profile`, `plate` (with hole patterns), `sheet_metal_bend`, and `block`.
   - `detail_level`: `"simplified"` or `"detailed"` (EN 10219 tube corner radii & structural root fillets).
   - 4 alloy-isolated finishes: `Steel`, `Inox`, `Galv`, `Aluminio` (both physical Material and visual Appearance).
   - Native `UserParameters` (global + per-part scoped `p_<part>_*`), `100%` constrained 2D sketches (`0 FixConstraint`), grounded occurrences (`isGroundToParent`), Euler `rot_deg`, balloon `tag`s, and deterministic `uid`s for idempotent in-place updates.
   - Optional `--new-doc` / `new_doc=True` to open a fresh blank Fusion tab.
   - Optional `--shot auto` (bare 3D ISO PNG) or `--sheet auto` (3D ISO + automatic Stage 2 verify + offline Annotated Engineering Verification Sheet SVG/PNG).
2. **Stage 2 — `verify` / `verify_design`:**
   - Read-only engineering audit inside Fusion: 3D interference (`analyzeInterference`), `sketch.isFullyConstrained` + `0 FixConstraint`, real mass (kg) vs. Ferrus `kg_m` scaled by alloy density, world bounding boxes, and optional JCE WBS validation (`--wbs`).
3. **Stage 3 — `detail` / `detail_design`:**
   - Optional idempotent deburring chamfers (`--chamfer-mm`), K-factor (`K=0.44`) pure-Python R12 DXF (`CUT`/`BEND`) for plates/bends/extrusions, native Fusion Sheet Metal flat-pattern DXF, plus `.step`, `.f3d`, and `manifest.json` under `exports/cad_harness/<release_name>/`.

---

## Module Inventory & Agnosticism

| Module | Layer | Dependencies | Agnostic? |
| :--- | :--- | :--- | :--- |
| `tools/fusion_harness_mcp.py` | MCP stdio server (`BasePart`, 4 tools) | `uv`, `mcp>=1.9.0`, `pydantic>=2` | Agent-agnostic (any MCP client) |
| `tools/fusion_harness.py` | CLI entrypoint | Python 3.10+ stdlib | OS & agent-agnostic |
| `tools/cad_harness/runner.py` | Thin CLI adapter | Python stdlib | OS & agent-agnostic |
| `tools/cad_harness/transport.py` | Fusion transport seam (`HttpFusionAdapter` + `FakeFusionAdapter`) | Python stdlib | Swappable transport seam |
| `tools/cad_harness/pipeline.py` | 3-stage orchestrator (`build`/`verify`/`detail`/`doctor`) | Python stdlib | Transport-agnostic |
| `tools/cad_harness/validator.py` | Spec validation & analytical volumes/masses | Python stdlib | CAD-agnostic |
| `tools/cad_harness/expr_eval.py` | Safe AST arithmetic & global param topological sort | Python stdlib | CAD-agnostic |
| `tools/cad_harness/geometry2d.py` | 2D polygon area, self-intersection & containment kernel | Python stdlib | CAD-agnostic |
| `tools/cad_harness/audit.py` | Host Stage 2 audit (WBS, Ferrus/SHEET mass, floor alignment) | Python stdlib | CAD-agnostic |
| `tools/cad_harness/catalog.py` | Ferrus 762-SKU lookup (`CAD_HARNESS_CATALOG` + bundle root) | Python stdlib + `ferrus_index.json` | CAD-agnostic (optional JCE catalog) |
| `tools/cad_harness/wbs.py` | Optional JCE WBS naming grammar | Python stdlib | CAD-agnostic (optional JCE rule) |
| `tools/cad_harness/dxf_writer.py` | Unified R12 DXF writer (`write_dxf_for_spec`, `CUT`/`BEND`) | Python stdlib | CAD-agnostic |
| `tools/cad_harness/sheet_renderer.py` | Offline Engineering Sheet (`rsvg-convert` / headless Edge & Chrome / SVG) | Python stdlib | CAD-agnostic |
| `tools/cad_harness/packager.py` | Standalone cross-PC bundle & Antigravity plugin builder (`--zip`) | Python stdlib | Cross-PC (macOS & Windows) |
| `tools/cad_harness/compiler.py` | Payload injector & marked-report parser | Python stdlib | Fusion runtime templates |
| `tools/cad_harness/fusion_runtime_{build,verify,detail}.py` | Thin in-Fusion geometry & fact-extraction adapters | `adsk.core`, `adsk.fusion` | **Fusion-specific backend** |

Zero imports from the rest of `fusion-db` (`ops_db.py`, `naming_db.py`, `dashboard_server.py`).

---

## CLI Quick Reference

```bash
# Preflight environment diagnostics (offline or live against Fusion)
python3 bin/fusion_harness.py doctor --offline
python3 bin/fusion_harness.py doctor

# Search Ferrus 762-SKU catalog (read-only)
python3 bin/fusion_harness.py catalog-search "Tubo 60x40"

# Offline validation + analytical volume/mass check
python3 bin/fusion_harness.py validate tools/fusion_smoke_test/ferrus_parametric_frame.json

# Stage 1: build in a fresh Fusion tab + Engineering Sheet PNG
python3 bin/fusion_harness.py build tools/fusion_smoke_test/ferrus_parametric_frame.json --new-doc --sheet auto

# Stage 2: read-only engineering audit (clashes, sketches, mass, floor alignment, optional --wbs)
python3 bin/fusion_harness.py verify

# Stage 3: chamfers + STEP / F3D / DXF release pack + manifest.json
python3 bin/fusion_harness.py detail --name frame_v1 --formats step,f3d,dxf --chamfer-mm 0.5

# Package standalone cross-PC bundle & .zip archive (gitignored under exports/cad_harness_dist/)
python3 bin/fusion_harness.py package --zip --json
```

## Official MCP Server Config (`stdio` via `uv`)

Exposes 4 tools: `validate_cad_spec`, `build_design`, `verify_design`, `detail_design`.

```json
{
  "mcpServers": {
    "fusion-cad-harness": {
      "command": "uv",
      "args": ["run", "/path/to/tools/fusion_harness_mcp.py"]
    }
  }
}
```

## Related Guides & Tests

- Visual Architecture Review (HTML): [CAD_HARNESS_ARCHITECTURE_REVIEW.html](CAD_HARNESS_ARCHITECTURE_REVIEW.html)
- Standalone cross-PC shipping plan: [CAD_HARNESS_SHIPPING_PLAN.md](CAD_HARNESS_SHIPPING_PLAN.md)
- Generic intake form: [CAD-QUESTIONAIR.md](../CAD-QUESTIONAIR.md)
- Drawing PNG intake guide: [PNG_INPUT_GUIDE.md](PNG_INPUT_GUIDE.md)
- `/cad-from-png` workflow skill: [.agents/skills/cad-from-png/SKILL.md](../.agents/skills/cad-from-png/SKILL.md)
- Offline test suite (`56` offline tests + `3` official MCP SDK tests):
  ```bash
  python3 -m unittest tests/test_cad_architecture_v7.py tests/test_cad_packager_v6.py tests/test_cad_portability_v5.py tests/test_cad_sheet_and_params_v4.py tests/test_cad_detail_v3.py tests/test_cad_harness_v2.py tests/test_fusion_harness.py -v
  uv run --with "mcp>=1.9.0" --with "pydantic>=2" python3 -m unittest tests/test_fusion_mcp_server.py -v
  ```
