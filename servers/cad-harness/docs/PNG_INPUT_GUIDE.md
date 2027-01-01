# PNG Input Guide — Preparing Drawings for `/cad-from-png`

**Criado:** 2026-12-31 03:18 +00:00
**Ultima atualizacao:** 2026-12-31 03:18 +00:00

To get a **100% accurate, first-pass 3D build** when running `/cad-from-png` on a 2D drawing or hand sketch PNG, include these 6 items clearly on the PNG:

## Checklist for Your Input PNG
1. **Units** — label `mm` clearly (default for the harness).
2. **Metal / Finish** — write `Steel` (or `Aco`), `Inox`, `Galv`, or `Aluminio` next to each part or in the title block.
3. **Profile Callout (Ferrus SKU or Raw Dims):**
   - Preferred: write the Ferrus SKU directly (e.g. `Tubo 60x40x3`, `Tubo Ø48.3x3.2`, `IPE 100`, `UPN 100`, `Cantoneira 50x50x5`, `Chapa 3mm`).
   - Custom / non-catalog: write exact `H × W × t` (and `tw` for beams).
4. **Lengths & Layout:**
   - Give exact cut length `L` for every linear profile.
   - Give center-to-center spacing or clearances between parts (or mark shared master parameters like `L_TOTAL = 600 mm`).
5. **Holes, Cutouts & Bends:**
   - Plates/gussets: outer vertex dimensions + hole center `(x, y)` from a clear `(0, 0)` datum corner + diameter `Ø`.
   - Bent sheet metal: outer leg lengths `L1`, `L2`, width `W`, thickness `t`, and inner bend radius `r_in` (default `r_in = t` if marked "standard bend").
6. **Detail Level:**
   - Mark `detail_level: detailed` if you want EN 10219 tube corner radii and structural root fillets in 3D, or leave blank for fast simplified profiles.
7. **Balloon Tags (Recommended — Enforced in Code):**
   - Put short circled balloon tags on parts (`B1–B4` Baseplates, `C1–C4` Columns, `R1–R2` Rafters, `H1–H2` Headers, `P1–P3` Purlins, `S1` Sheet/Roof, `G1` Gussets) so you can reference any single component or group effortlessly in chat (e.g. *"change `R1`, `R2` to `IPE 100`"*, *"raise `C3` +100 mm"*).
   - The harness validates uniqueness (`^[A-Z][A-Z0-9_-]{0,11}$`), auto-assigns deterministic tags if omitted, stamps a stable internal `uid` onto each Fusion occurrence, and prints every `TAG` balloon pill in Column 1 of the Verification Sheet BOM.

## What You Get Back Automatically
Running `/cad-from-png` produces:
- A verified, **parametric Fusion 3D assembly** (`UserParameters` + `100%` constrained 2D sketches + grounded parts + Material & Appearance).
- An **Annotated Engineering Verification Sheet PNG** (`exports/cad_harness/<job>_sheet.png`) containing:
  - 3D isometric render
  - Full BOM table (Part Name, Ferrus SKU, Finish, Dimensions, Volume, Mass)
  - Shared global parameters & total Fusion parameter count
  - `PASS / FAIL` stamp with 3D interference & sketch constraint audit summary
- Optional Stage 3 release pack (`STEP`, `F3D`, and K-factor `CUT`/`BEND` `DXF` + `manifest.json`).
