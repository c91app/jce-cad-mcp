# Fusion 3D CAD Harness Routing Rules

- Route all Autodesk Fusion 3D structural, frame, plate, bracket, and sheet-metal modeling jobs through the `cad-harness-fusion` MCP tools (`validate_cad_spec` -> `build_design` -> `verify_design` -> `detail_design`) or `bin/fusion_harness.py`.
- Never write ad-hoc per-part Fusion API scripts when the geometry is covered by `ferrus_profile`, `plate`, `extrude_profile`, `sheet_metal_bend`, or `block`.
- Always validate offline first (`validate_cad_spec`) and request an annotated Engineering Verification Sheet (`sheet_path="auto"`) before declaring a build complete.
- Never guess missing dimensions from a drawing or sketch; stop and ask the user (see `CAD-QUESTIONAIR.md` and `skills/cad-from-png/SKILL.md`).
