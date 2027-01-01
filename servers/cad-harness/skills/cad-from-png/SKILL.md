---
name: cad-from-png
description: Convert a dimensioned 2D technical drawing or sketch PNG into a validated, parametric 3D Autodesk Fusion assembly via the code-enforced CAD harness (`validate_cad_spec` -> `build_design --sheet auto` -> `verify_design` -> visual diff -> optional `detail_design`).
---

# `/cad-from-png` — Dimensioned Drawing PNG to Verified 3D CAD

Use this workflow whenever the user provides a **PNG / PDF technical drawing or dimensioned sketch** and wants it built in Autodesk Fusion using `tools/cad_harness/`.

## Hard Rules

1. **Never write raw Fusion API scripts from scratch** for parts covered by the harness (`ferrus_profile`, `extrude_profile`, `plate`, `block`, `sheet_metal_bend`).
2. **Never guess missing or unreadable dimensions by eye.** Always stop at Step 2 and ask the user if any critical number is missing or ambiguous.
3. **Prefer shared global `"parameters"`** for repeated assembly dimensions (e.g., `frame_l`, `pitch_x`, `plate_t`) so the resulting Fusion model is cleanly editable.
4. **Mandatory Balloon Tags (`tag`) + Stable `uid` on every part:**
   - Every part in the JSON spec MUST carry a short uppercase human tag (`^[A-Z][A-Z0-9_-]{0,11}$`, e.g. `B1..B4` Baseplates, `C1..C4` Columns, `R1..R2` Rafters, `H1..H2` Headers, `P1..P3` Purlins, `S1` Roof/Sheet, `G1` Gussets).
   - If the input PNG already has circled balloon tags, copy them verbatim into `"tag"`. If omitted, the harness validator automatically assigns deterministic unique tags (`B1`, `P1`, `S1`, `G1`, `K1`) and a stable 12-char internal `"uid"` stamped on every Fusion occurrence (`part_tag`, `part_uid`) so follow-up edits like *"change `R1` and `R2` to IPE 100"* update components in-place even if renamed.
5. **Always finish with an annotated Engineering Sheet PNG (`--sheet auto`)** (which renders the `TAG` balloon column automatically) and visually compare it against the input PNG before declaring done.

---

## Mandatory 4-Step Procedure

### Step 1 — Inspect Input PNG & Extract Draft Spec
1. Inspect the user's PNG at high resolution via `read_file`.
2. Extract every explicit engineering detail into a checklist:
   - **Units:** confirm `mm` (default) or `cm`.
   - **Metal finish per part:** Carbon Steel (`""`), Stainless (`"Inox"`), Galvanized (`"Galv"`), or Aluminum (`"Aluminio"`).
   - **Standard stock profiles:** look up matching Ferrus SKUs read-only via:
     ```bash
     python3 bin/fusion_harness.py catalog-search "<profile query>"
     ```
   - **Custom plates / brackets / gussets:** extract closed 2D outer vertices `outer: [[u, v], ...]` and circular/polygonal `cutouts` (`extrude_profile`), or bent bracket `l1`, `l2`, `t`, `r_in`, `width` (`sheet_metal_bend`).
   - **Balloon Tags (`tag`):** extract any circled balloon IDs (`B1`, `C1`, `R1`, `H1`, `P1`, `S1`, `G1`, etc.) verbatim into each part's `"tag"` field (or assign semantic group+index tags if none appear on the drawing).
   - **Shared parameters & floor coordinates:** map repeated lengths/spacings into top-level `"parameters": {...}` and `(x, y, z)` positions.

### Step 2 — Mandatory Ambiguity Gate
Before touching Fusion, check if ANY of the following is missing or unreadable in the PNG:
- Overall length / width / thickness / wall thickness
- Hole center coordinates `(x, y)` or diameters `Ø`
- Bend inner radius `r_in` or flange leg lengths
- Material / metal finish

If anything is missing, **STOP** and ask the user concisely for the missing numbers (or confirm explicit proposed defaults) before proceeding to Step 3.

### Step 3 — Code-Enforced Build & Audit
Save the draft spec (e.g., `exports/cad_harness/<job_name>.json`) and run:

1. **Offline validate** (zero Fusion calls):
   ```bash
   python3 bin/fusion_harness.py validate exports/cad_harness/<job_name>.json
   ```
   *(Or call MCP tool `validate_cad_spec`.)*
2. **Stage 1 Build + Annotated Engineering Sheet PNG** (single atomic transaction):
   ```bash
   python3 bin/fusion_harness.py build exports/cad_harness/<job_name>.json --sheet auto
   ```
   *(Or call MCP tool `build_design(spec, sheet_path="auto")` — this automatically runs Stage 2 `verify_design` and embeds the 3D render, BOM, SKUs, metals, masses, parameters, and PASS/FAIL badge into `exports/cad_harness/<job_name>_sheet.png`.)*

### Step 4 — Side-by-Side Visual Diff & Optional Release Pack
1. Open the generated `exports/cad_harness/<job_name>_sheet.png` with `read_file` and compare it side-by-side with the input PNG:
   - Check part count, relative layout, orientation (`Y-up XZ floor`), hole placements, bend direction, metal appearances, and BOM masses.
   - If anything differs, patch ONLY the affected JSON fields and re-run Step 3 (idempotent in-place update).
2. Once visually confirmed, ask if the user wants Stage 3 fabrication exports (`STEP`, `F3D`, K-factor `DXF`):
   ```bash
   python3 bin/fusion_harness.py detail --name <job_name>_v1 --formats step,f3d,dxf --chamfer-mm 0.5
   ```
   *(Or call MCP tool `detail_design`.)*
