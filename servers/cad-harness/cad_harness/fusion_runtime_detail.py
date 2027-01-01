"""Stage 3 Fusion Runtime (`detail_design`): post-build detailing & fabrication release exports.

Injected with `SPEC_JSON` by `tools/cad_harness/compiler.py` before execution inside Fusion.
Performs:
1. Optional idempotent equal-distance edge chamfers on eligible solid bodies (skipping thin walls & already-chamfered occurrences).
2. Assembly + optional per-part `.step` exports (`ExportManager.createSTEPExportOptions`).
3. Assembly `.f3d` export (`ExportManager.createFusionArchiveExportOptions`).
4. Native `isSheetMetal` flat-pattern unfolding + DXF export via stable `createFlatPattern` + `createDXFFlatPatternExportOptions`.
5. Returns stored harness DXF geometry specs so host-side `dxf_writer.py` writes R12 `CUT`/`BEND` flat-pattern DXFs safely.
"""
import json
import os
import time
import adsk.core
import adsk.fusion

SPEC_JSON = None
DETAIL_BEGIN = "===FUSION_DETAIL_REPORT_BEGIN==="
DETAIL_END = "===FUSION_DETAIL_REPORT_END==="
ATTR_GROUP = "cad_harness"


def _get_attr(occ, key):
    attr = occ.attributes.itemByName(ATTR_GROUP, key)
    return attr.value if attr else None


def _safe_filename(name):
    return "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in (name or "part")).strip("_") or "part"


def _apply_safe_chamfer(occ, comp, chamfer_mm, warnings):
    if _get_attr(occ, "detailed_chamfer_mm"):
        return {"component": comp.name, "status": "already_chamfered"}
    shape = (_get_attr(occ, "shape") or "").upper()
    # Skip thin-walled/rolled profiles & curved sheet-metal bends where tangent fillets collide with equal chamfers
    if shape in ("CHS", "RHS", "SHS", "SHEET", "SHEET_METAL_BEND", "CHANNEL_U", "ROUND_BAR", "BEAM", "UPN", "ANGLE", "TEE"):
        return {"component": comp.name, "status": "skipped_shape", "shape": shape}

    chamfer_cm = float(chamfer_mm) / 10.0
    if comp.bRepBodies.count == 0:
        return {"component": comp.name, "status": "skipped_no_body"}
    body = comp.bRepBodies.item(0)
    bb = body.boundingBox
    min_span_cm = min(
        bb.maxPoint.x - bb.minPoint.x,
        bb.maxPoint.y - bb.minPoint.y,
        bb.maxPoint.z - bb.minPoint.z,
    )
    if chamfer_cm >= min_span_cm / 3.0:
        warnings.append(f"chamfer_too_large:{comp.name}:chamfer={chamfer_mm}mm,min_span={round(min_span_cm*10,2)}mm")
        return {"component": comp.name, "status": "skipped_too_thin"}

    # Chamfer straight outer edges only (avoid circular hole edges)
    edges = adsk.core.ObjectCollection.create()
    for i in range(body.edges.count):
        e = body.edges.item(i)
        if e.geometry.curveType == adsk.core.Curve3DTypes.Line3DCurveType and e.length > chamfer_cm * 3.0:
            edges.add(e)
    if edges.count == 0:
        return {"component": comp.name, "status": "skipped_no_eligible_edges"}

    ch_feats = comp.features.chamferFeatures
    ch_in = ch_feats.createInput2()
    ch_in.chamferEdgeSets.addEqualDistanceChamferEdgeSet(
        edges, adsk.core.ValueInput.createByString(f"{round(float(chamfer_mm), 4)} mm"), False
    )
    ch_feats.add(ch_in)
    occ.attributes.add(ATTR_GROUP, "detailed_chamfer_mm", str(chamfer_mm))
    return {"component": comp.name, "status": "chamfered", "edge_count": edges.count, "chamfer_mm": chamfer_mm}


def run(context):
    t_start = time.perf_counter()
    cfg = json.loads(SPEC_JSON) if SPEC_JSON else {}
    release_name = cfg.get("release_name", "release")
    out_dir = cfg["out_dir"]
    formats = set(cfg.get("formats") or ["step", "f3d", "dxf"])
    per_part_step = bool(cfg.get("per_part_step", False))
    chamfer_mm = float(cfg.get("chamfer_mm") or 0.0)
    parts_filter = set(cfg.get("parts_filter") or [])

    os.makedirs(out_dir, exist_ok=True)

    app = adsk.core.Application.get()
    doc = app.activeDocument
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        print(DETAIL_BEGIN)
        print(json.dumps({"ok": False, "errors": ["No active Fusion Design"]}, indent=2))
        print(DETAIL_END)
        return

    root = design.rootComponent
    em = design.exportManager
    exported_files = []
    chamfer_results = []
    dxf_specs = []
    warnings = []
    errors = []

    # 1. Optional idempotent edge breaks / chamfers on targeted occurrences
    if chamfer_mm > 0:
        for i in range(root.occurrences.count):
            occ = root.occurrences.item(i)
            comp = occ.component
            if parts_filter and comp.name not in parts_filter:
                continue
            try:
                chamfer_results.append(_apply_safe_chamfer(occ, comp, chamfer_mm, warnings))
            except Exception as exc:
                warnings.append(f"chamfer_failed:{comp.name}:{exc}")
                chamfer_results.append({"component": comp.name, "status": "error", "error": str(exc)})

    # 2. Assembly STEP export
    if "step" in formats:
        step_path = os.path.join(out_dir, f"{_safe_filename(release_name)}.step")
        opts = em.createSTEPExportOptions(step_path, root)
        ok = em.execute(opts)
        if ok and os.path.isfile(step_path):
            exported_files.append({"type": "step_assembly", "path": step_path, "size_bytes": os.path.getsize(step_path)})
        else:
            errors.append(f"step_export_failed:{step_path}")

        if per_part_step:
            parts_dir = os.path.join(out_dir, "step")
            os.makedirs(parts_dir, exist_ok=True)
            for i in range(root.occurrences.count):
                occ = root.occurrences.item(i)
                comp = occ.component
                if parts_filter and comp.name not in parts_filter:
                    continue
                p_path = os.path.join(parts_dir, f"{_safe_filename(comp.name)}.step")
                p_opts = em.createSTEPExportOptions(p_path, comp)
                if em.execute(p_opts) and os.path.isfile(p_path):
                    exported_files.append({
                        "type": "step_part",
                        "component": comp.name,
                        "path": p_path,
                        "size_bytes": os.path.getsize(p_path),
                    })

    # 3. Assembly F3D archive export
    if "f3d" in formats:
        f3d_path = os.path.join(out_dir, f"{_safe_filename(release_name)}.f3d")
        f3d_opts = em.createFusionArchiveExportOptions(f3d_path, root)
        ok = em.execute(f3d_opts)
        if ok and os.path.isfile(f3d_path):
            exported_files.append({"type": "f3d_assembly", "path": f3d_path, "size_bytes": os.path.getsize(f3d_path)})
        else:
            errors.append(f"f3d_export_failed:{f3d_path}")

    # 4. DXF flat patterns: native isSheetMetal bodies via stable createFlatPattern + harness dxf_spec harvest
    if "dxf" in formats:
        dxf_dir = os.path.join(out_dir, "dxf")
        os.makedirs(dxf_dir, exist_ok=True)
        for i in range(root.occurrences.count):
            occ = root.occurrences.item(i)
            comp = occ.component
            if parts_filter and comp.name not in parts_filter:
                continue

            # Native Fusion Sheet Metal body (if user created one in Fusion)
            sm_body = None
            for j in range(comp.bRepBodies.count):
                b = comp.bRepBodies.item(j)
                if getattr(b, "isSheetMetal", False):
                    sm_body = b
                    break
            if sm_body is not None:
                try:
                    fp = comp.flatPattern
                    if fp is None:
                        # Pick largest planar face as stationary face
                        best_face = None
                        best_area = -1.0
                        for fi in range(sm_body.faces.count):
                            face = sm_body.faces.item(fi)
                            if face.geometry.surfaceType == adsk.core.SurfaceTypes.PlaneSurfaceType and face.area > best_area:
                                best_area = face.area
                                best_face = face
                        if best_face:
                            fp = comp.createFlatPattern(best_face)
                    if fp is not None:
                        dxf_path = os.path.join(dxf_dir, f"{_safe_filename(comp.name)}_flat.dxf")
                        dxf_opts = em.createDXFFlatPatternExportOptions(dxf_path, fp)
                        if em.execute(dxf_opts) and os.path.isfile(dxf_path):
                            exported_files.append({
                                "type": "dxf_native_flat_pattern",
                                "component": comp.name,
                                "path": dxf_path,
                                "size_bytes": os.path.getsize(dxf_path),
                            })
                        continue
                except Exception as exc:
                    warnings.append(f"native_flat_pattern_failed:{comp.name}:{exc}")

            # Harvest harness-stamped dxf_spec for pure-Python R12 CUT/BEND DXF export
            raw_dxf = _get_attr(occ, "dxf_spec")
            if raw_dxf:
                try:
                    dxf_specs.append({"component": comp.name, "dxf_spec": json.loads(raw_dxf)})
                except Exception:
                    pass

    report = {
        "ok": len(errors) == 0,
        "document": doc.name if doc else "",
        "release_name": release_name,
        "out_dir": out_dir,
        "fusion_elapsed_s": round(time.perf_counter() - t_start, 4),
        "chamfers": chamfer_results,
        "exported_files": exported_files,
        "dxf_specs": dxf_specs,
        "warnings": warnings,
        "errors": errors,
    }
    print(DETAIL_BEGIN)
    print(json.dumps(report, indent=2))
    print(DETAIL_END)
