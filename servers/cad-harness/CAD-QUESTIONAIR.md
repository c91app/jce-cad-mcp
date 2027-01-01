# CAD-QUESTIONAIR.md — Generic Metal & Structural CAD Intake (`feat/cad-harness`)

**Criado:** 2026-12-31 19:09 (+0000)
**Ultima atualizacao:** 2027-01-01 02:08 (+0000)

Generic intake checklist for designing **any metal structure, frame, skid, guard, bracket, or sheet-metal assembly** in Autodesk Fusion via `tools/fusion_harness.py`.
Copy the form below, fill only what applies, and leave the rest blank to use defaults or let the agent ask.

---

## 1. Generic CAD Intake Form (Copy & Fill)

```markdown
### 1. Project & Intent
- **Job name:** (e.g. `frame_skid_2000x1200`)
- **What is it / purpose:** (e.g. roof canopy, machine frame, platform, guard, bracket, hopper, conveyor support)
- **Support / mounting:** freestanding | wall-mounted | floor-bolted | bolted to existing machine/steel
- **Environment:** indoor | outdoor inland | outdoor coastal / corrosive
- **Open fresh Fusion tab (`--new-doc`):** yes (default) | no (update active doc)

### 2. Overall Dimensions & Datum (`mm` default)
- **Units:** mm (default)
- **Overall envelope (X width × Z depth × Y height):** ____ × ____ × ____ mm
- **Height reference:** clear headroom / inside clearance | overall outside height | working surface height
- **Slopes, angles, or overhangs (if any):** none (or specify degrees / % / side)
- **Critical interfaces / keep-out zones:** (e.g. equipment footprint, doorways, bolt patterns, pipe clearances)

### 3. Material, Finish & Fabrication Method
- **Default material / finish:** Galv | Steel | Inox | Aluminio
- **Per-part material overrides (optional):** (e.g. `S1: Inox`, `B1-B4: Steel`)
- **Assembly method:** shop-welded | bolted on-site (end plates / flanges) | mixed
- **Detail level:** detailed (EN 10219 tube radii & beam root fillets) | simplified (fast draft)

### 4. Members, Profiles & Plates (Ferrus SKUs or H × W × t mm)
- **Primary structure (columns / main beams / rails):** (e.g. `Tubo 80x80x3 mm`, `IPE 120`, `UPN 100`)
- **Secondary structure (crossbars / purlins / sub-frame):** (e.g. `Tubo 60x40x3 mm`, `C-purlin`) + count or max spacing
- **Bracing / stiffeners (knee braces, gussets, diagonals):** none | specify type & profile
- **Plates / baseplates / brackets (`W × D × t` + holes):** (e.g. `200×200×12 mm`, `4×Ø18` for M16, inset `30 mm`)
- **Sheet metal / cladding / covers (if any):** frame only | flat sheet (`Chapa 2mm/3mm`) | bent sheet (`L1, L2, W, t, r_in`) | panel/trapezoidal (placeholder thickness)

### 5. Loads & Practical Constraints (Optional)
- **Expected loads / use:** light duty / equipment weight (kg) / outdoor wind & rain / walkable
- **Drainage / gutter / openings / access:** (if applicable)

### 6. Outputs & Verification
- **Engineering Verification Sheet PNG (`--sheet auto`):** yes (default) | no
- **Stage 2 Audit (`verify` — 3D clashes, 100% constrained sketches, Ferrus mass):** yes (default) | no
- **Stage 3 Release Pack (`detail`):** no | yes (`step,f3d,dxf`, chamfer `0.5 mm`)
- **JCE WBS naming (`--wbs`):** no (default) | yes (provide `<Maquina>_<Zona>`)
```

---

## 2. Common Ferrus Profile Reference (762 SKUs)

Search the catalog anytime:
```bash
python3 bin/fusion_harness.py catalog-search "Tubo 80x80"
```

| Role | Common Ferrus SKUs |
| :--- | :--- |
| **Posts / Columns / Frame Legs** | `Tubo 60x60x3 mm`, `Tubo 80x80x3 mm`, `Tubo 100x100x4 mm`, `HEA 100` |
| **Main Beams / Rails / Rafters** | `Tubo 100x50x3 mm`, `Tubo 120x60x4 mm`, `IPE 100`, `IPE 120`, `IPE 140`, `UPN 100` |
| **Crossbars / Purlins / Sub-frames** | `Tubo 50x30x2 mm`, `Tubo 60x40x2 mm`, `Tubo 60x40x3 mm`, `Tubo 80x40x3 mm` |
| **Bracing / Clips / Trims** | `Cantoneira 40x40x4`, `Cantoneira 50x50x5`, `Barra Chata 50x6` |
| **Plates / Gussets / Sheets** | `Chapa 2mm`, `Chapa 3mm`, `Chapa 10mm`, `Chapa 12mm` (or `type: "plate"` / `extrude_profile` / `sheet_metal_bend`) |

---

## 3. Standard Part Balloon Tags

Consistent tags enable surgical in-place edits in chat (e.g. *"change `R1`, `R2` to `IPE 120`"*, *"raise `C3`, `C4` +150 mm"*):

| Prefix | Component Group |
| :--- | :--- |
| `B1..Bn` | Baseplates / mounting plates |
| `C1..Cn` | Columns / legs / vertical posts |
| `R1..Rn` | Main beams / rails / rafters |
| `H1..Hn` | Headers / perimeter tie beams |
| `P1..Pn` | Secondary bars / purlins / crossbars |
| `G1..Gn` | Gussets / brackets / bracing (`extrude_profile`) |
| `S1..Sn` | Sheets / covers / bent sheet-metal parts (`sheet_metal_bend`) |

---

## 4. Harness Capabilities & Pipeline

- **Coordinate system:** `Y-up`, `XZ` floor at `y = 0`.
- **Supported part types:** `ferrus_profile` (all 11 Ferrus shapes), `plate` (with hole patterns), `extrude_profile` (custom 2D polygons/gussets), `sheet_metal_bend`, `block`.
- **Supported finishes:** `Galv`, `Steel` (`Aco`), `Inox`, `Aluminio`.
- **Drawing PNG input guide:** `docs/PNG_INPUT_GUIDE.md`
- **CLI pipeline:**
  ```bash
  python3 bin/fusion_harness.py validate exports/cad_harness/<job>.json
  python3 bin/fusion_harness.py build exports/cad_harness/<job>.json --new-doc --sheet auto
  python3 bin/fusion_harness.py verify
  python3 bin/fusion_harness.py detail --name <job>_v1 --formats step,f3d,dxf --chamfer-mm 0.5
  ```
