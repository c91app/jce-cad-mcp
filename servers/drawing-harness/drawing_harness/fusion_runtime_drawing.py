"""Atomic Autodesk Fusion 2D Drawing Runtime (`adsk.drawing`).

Injected with `PLAN_JSON` by `drawing_harness/backends/fusion.py` before live execution.
NEVER calls Document.save() inside command handlers.
"""
import json
import os
import time
import adsk.core
import adsk.drawing
import adsk.fusion

PLAN_JSON = None
DRAWING_BEGIN = "===FUSION_DRAWING_REPORT_BEGIN==="
DRAWING_END = "===FUSION_DRAWING_REPORT_END==="


def _scale_float(scale_str):
    num, den = scale_str.split(":", 1)
    return float(num) / float(den)


def _orientation_for_kind(kind):
    vo = adsk.drawing.ViewOrientationTypes
    mapping = {
        "front": vo.FrontViewOrientationType,
        "side": vo.RightViewOrientationType,
        "top": vo.TopViewOrientationType,
        "iso": vo.IsoTopRightViewOrientationType,
        "flat": vo.FrontViewOrientationType,
    }
    return mapping.get(kind, vo.FrontViewOrientationType)


def _style_for_name(style_name):
    vs = adsk.drawing.DrawingViewStyleTypes
    if style_name == "shaded_visible":
        return vs.ShadedVisibleEdgesDrawingViewStyleType
    if style_name == "hidden_edges":
        return vs.VisibleAndHiddenEdgesDrawingViewStyleType
    return vs.VisibleEdgesDrawingViewStyleType


def _find_target_data_file(app, doc_ref):
    doc = app.activeDocument
    if doc and doc.dataFile:
        if not doc_ref or doc_ref in (doc.name, doc.dataFile.name, doc.dataFile.id):
            return doc.dataFile
    for i in range(app.documents.count):
        d = app.documents.item(i)
        if d.dataFile and (not doc_ref or doc_ref in (d.name, d.dataFile.name, d.dataFile.id)):
            return d.dataFile
    return None


def _open_drawing_document(app, drawing_df):
    """Return the DrawingDocument for `drawing_df`, opening it if not already open."""
    if drawing_df is None:
        return None
    for i in range(app.documents.count):
        d = app.documents.item(i)
        if d.dataFile and d.dataFile.id == drawing_df.id:
            return d
    # Check active document first in case createDrawing already opened it
    act = app.activeDocument
    if act:
        try:
            if act.products.itemByProductType("DrawingProductType") is not None:
                return act
        except Exception:
            pass
    return app.documents.open(drawing_df, True)


def _populate_jce_table(sheet, table_spec, job_name):
    rows = table_spec.get("rows") or []
    if not rows:
        return False
    anchor = table_spec.get("anchor_mm") or [20.0, 49.0]
    pt = adsk.core.Point2D.create(float(anchor[0]) / 10.0, float(anchor[1]) / 10.0)
    headers = ["ITEM", "QTD", "DESCRIÇÃO", "MATERIAL", "DIMENSÕES"]
    num_rows = 2 + len(rows)
    num_cols = len(headers)
    t_in = sheet.customTables.createInput()
    t_in.placementPoint = pt
    t_in.rowCount = num_rows
    t_in.columnCount = num_cols
    tbl = sheet.customTables.add(t_in)
    # Row 0: title bar, Row 1: column headers, Row 2..N+1: BOM rows (canonical 5-col JCE schema)
    tbl.setCellData(0, 0, f"LISTA DE PEÇAS — {job_name}")
    for c_idx, h_txt in enumerate(headers):
        tbl.setCellData(1, c_idx, h_txt)
    for idx, r in enumerate(rows, start=1):
        r_idx = idx + 1
        vals = [
            str(r.get("tag") or r.get("id") or idx),
            str(r.get("qtd") or 1),
            str(r.get("descricao") or ""),
            str(r.get("material") or ""),
            str(r.get("dimensoes") or ""),
        ]
        for c_idx, val in enumerate(vals):
            tbl.setCellData(r_idx, c_idx, val)
    return True


def _make_logger(out_dir, job_name):
    log_path = os.path.join(out_dir, f"{job_name}_trace.log")
    t_origin = time.perf_counter()

    def log(step, detail=""):
        dt = time.perf_counter() - t_origin
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        line = f"[{ts}] (+{dt:7.3f}s) {step}" + (f" | {detail}" if detail else "") + "\n"
        with open(log_path, "a", encoding="utf-8") as lf:
            lf.write(line)
            lf.flush()

    return log_path, log


def _extract_fusion_topology_facts(app, plan):
    """Read-only B-Rep topology facts from active Fusion Design (ZERO Document.save())."""
    facts = {
        "part_id": plan.get("job_name", "FUSION_PART"),
        "component_name": (plan.get("source") or {}).get("name", "FUSION_PART"),
        "rule_type": "T13" if plan.get("family") == "assembly" else ("T9" if (plan.get("source") or {}).get("is_bent_sheet") else "T1"),
        "length_mm": 0.0,
        "width_mm": 0.0,
        "thickness_mm": 0.0,
        "is_bent_sheet": bool((plan.get("source") or {}).get("is_bent_sheet", False)),
        "body_count": 0,
        "plane_count": 0,
        "cylinder_count": 0,
        "assembly_bom_rows": len((plan.get("table_spec") or {}).get("rows") or []),
    }
    try:
        design = adsk.fusion.Design.cast(app.activeProduct)
        if not design:
            return facts
        root = design.rootComponent
        bb = root.boundingBox
        if bb:
            dims = sorted(
                [
                    abs(bb.maxPoint.x - bb.minPoint.x) * 10.0,
                    abs(bb.maxPoint.y - bb.minPoint.y) * 10.0,
                    abs(bb.maxPoint.z - bb.minPoint.z) * 10.0,
                ],
                reverse=True,
            )
            facts["length_mm"], facts["width_mm"], facts["thickness_mm"] = (round(d, 2) for d in dims)
        bodies = list(root.bRepBodies)
        for i in range(root.allOccurrences.count):
            occ = root.allOccurrences.item(i)
            for j in range(occ.bRepBodies.count):
                bodies.append(occ.bRepBodies.item(j))
        facts["body_count"] = len(bodies)
        for body in bodies[:32]:
            for fi in range(body.faces.count):
                geo = body.faces.item(fi).geometry
                if isinstance(geo, adsk.core.Plane):
                    facts["plane_count"] += 1
                elif isinstance(geo, adsk.core.Cylinder):
                    facts["cylinder_count"] += 1
    except Exception:
        pass
    return facts


def run(context):
    t0 = time.perf_counter()
    plan = json.loads(PLAN_JSON)
    out_dir = plan["out_dir"]
    os.makedirs(out_dir, exist_ok=True)
    job_name = plan["job_name"]
    trace_log_path, log = _make_logger(out_dir, job_name)
    warnings = list(plan.get("capability_warnings") or [])
    exported_files = []
    staged_pdf = None
    log("START", f"job={job_name} sheet={plan.get('sheet_format')} views={len(plan.get('views') or [])}")

    try:
        app = adsk.core.Application.get()
        geometry_facts = _extract_fusion_topology_facts(app, plan)
        src = plan.get("source") or {}
        doc_ref = src.get("fusion_doc_ref")
        log("FIND_DATAFILE", f"doc_ref={doc_ref!r} open_docs={app.documents.count}")
        data_file = _find_target_data_file(app, doc_ref)
        if data_file is None:
            log("ERROR", "No saved DataFile found")
            report = {
                "ok": False,
                "error": (
                    "Active Fusion design must be saved to a Fusion DataFile before "
                    "DrawingManager.createDrawing() can run (no saved DataFile found)."
                ),
                "warnings": warnings,
                "exported_files": [],
                "staged_pdf": None,
                "trace_log": trace_log_path,
                "elapsed_s": round(time.perf_counter() - t0, 4),
            }
            print(DRAWING_BEGIN)
            print(json.dumps(report, indent=2))
            print(DRAWING_END)
            return

        log("DATAFILE_OK", f"name={data_file.name!r} id={data_file.id}")
        dm = adsk.drawing.DrawingManager.get()
        t_create0 = time.perf_counter()
        c_in = dm.createDrawingInput(data_file, adsk.drawing.DrawingCreationModes.AutomaticDrawingCreationMode)
        c_in.standard = adsk.drawing.DrawingStandardTypes.ISODrawingStandardType
        c_in.units = adsk.drawing.DrawingUnitTypes.MillimeterDrawingUnitType
        if hasattr(c_in, "sheetCreationType"):
            c_in.sheetCreationType = adsk.drawing.SheetCreationTypes.FirstLevelOnlySheetCreationType
        if plan.get("sheet_format") == "A3_LANDSCAPE":
            c_in.sheetSize = adsk.drawing.SheetSizes.A3ISOSheetSize
            c_in.orientationType = adsk.drawing.SheetOrientationTypes.LandscapeSheetOrientationType
        else:
            c_in.sheetSize = adsk.drawing.SheetSizes.A4ISOSheetSize
            c_in.orientationType = adsk.drawing.SheetOrientationTypes.PortraitSheetOrientationType

        log("CREATE_DRAWING_BEGIN", f"mode=Automatic sheet={plan.get('sheet_format')}")
        drawing_df = dm.createDrawing(c_in)
        log("CREATE_DRAWING_DONE", f"returned_df={drawing_df.name if drawing_df else None}")
        drawing_doc = _open_drawing_document(app, drawing_df)
        t_create_s = round(time.perf_counter() - t_create0, 4)
        log("OPEN_DRAWING_DONE", f"doc={drawing_doc.name if drawing_doc else None} create_s={t_create_s}")
        if drawing_doc is None:
            report = {
                "ok": False,
                "error": "DrawingManager.createDrawing() returned null DataFile (ensure source design is saved in a cloud project).",
                "warnings": warnings,
                "exported_files": [],
                "staged_pdf": None,
                "trace_log": trace_log_path,
                "timings_s": {"create_s": t_create_s},
                "elapsed_s": round(time.perf_counter() - t0, 4),
            }
            print(DRAWING_BEGIN)
            print(json.dumps(report, indent=2))
            print(DRAWING_END)
            return

        drawing = adsk.drawing.Drawing.cast(drawing_doc.products.itemByProductType("DrawingProductType"))
        sheet = drawing.sheets.item(0)
        log("DRAWING_READY", f"sheets={drawing.sheets.count} sheet0_views={sheet.views.count}")

        t_views0 = time.perf_counter()
        created_views = []
        if sheet.views.count == 0:
            for v in plan.get("views") or []:
                kind = v.get("kind")
                if kind in ("section", "detail"):
                    warnings.append(f"Skipped unsupported Fusion API view '{v['view_id']}' ({kind})")
                    continue
                cx_cm = float(v["center_mm"][0]) / 10.0
                cy_cm = float(v["center_mm"][1]) / 10.0
                b_in = sheet.views.createBaseViewInput()
                b_in.placementPoint = adsk.core.Point2D.create(cx_cm, cy_cm)
                b_in.viewParameters.scaleValue = _scale_float(v["scale"])
                b_in.viewParameters.orientation = _orientation_for_kind(kind)
                b_in.viewParameters.style = _style_for_name(v.get("style", "visible_edges"))
                sheet.views.addBaseView(b_in)
                created_views.append(v["view_id"])
                log("VIEW_ADDED", f"{v['view_id']} kind={kind} scale={v['scale']}")
        else:
            for i in range(sheet.views.count):
                created_views.append(f"AUTO_VIEW_{i + 1}")
        t_views_s = round(time.perf_counter() - t_views0, 4)
        log("VIEWS_DONE", f"count={len(created_views)} views_s={t_views_s}")

        t_table0 = time.perf_counter()
        table_created = False
        ts = plan.get("table_spec") or {}
        if ts.get("enabled") and sheet.customTables.count == 0:
            try:
                table_created = _populate_jce_table(sheet, ts, job_name)
                log("TABLE_DONE", f"created={table_created} rows={len(ts.get('rows') or [])}")
            except Exception as exc:
                warnings.append(f"CustomTable population warning: {exc}")
                log("TABLE_WARN", str(exc))
        t_table_s = round(time.perf_counter() - t_table0, 4)

        t_exp0 = time.perf_counter()
        exp_mgr = drawing.exportManager
        fmts = plan.get("export_formats") or ["pdf"]
        if "pdf" in fmts:
            staged_pdf = os.path.join(out_dir, f"{job_name}_staged.pdf")
            log("EXPORT_PDF_BEGIN", staged_pdf)
            pdf_opts = exp_mgr.createPDFExportOptions(staged_pdf)
            exp_mgr.execute(pdf_opts)
            exported_files.append(staged_pdf)
            log("EXPORT_PDF_DONE", f"exists={os.path.exists(staged_pdf)}")
        if "dwg" in fmts:
            dwg_path = os.path.join(out_dir, f"{job_name}.dwg")
            dwg_opts = exp_mgr.createDWGExportOptions(dwg_path)
            exp_mgr.execute(dwg_opts)
            exported_files.append(dwg_path)
        if "dxf" in fmts:
            dxf_path = os.path.join(out_dir, f"{job_name}.dxf")
            dxf_opts = exp_mgr.createDXFExportOptions(dxf_path)
            exp_mgr.execute(dxf_opts)
            exported_files.append(dxf_path)
        t_export_s = round(time.perf_counter() - t_exp0, 4)

        emitted_ledger = {
            "sheet_index": 1,
            "sheet_name": sheet.name if hasattr(sheet, "name") else "Sheet1",
            "part_id": job_name,
            "rule_type": geometry_facts["rule_type"],
            "backend": "fusion",
            "sheet_format": plan.get("sheet_format", "A4_PORTRAIT"),
            "views_created": created_views,
            "has_flat_pattern": False,
            "bend_lines_dimensioned": 0,
            "bend_note_present": False,
            "miter_angles_dimensioned": 0,
            "inner_length_dimensioned": False,
            "hole_diameter_dimensioned": False,
            "hole_u_positions_dimensioned": 0,
            "hole_v_positions_dimensioned": 0,
            "cutouts_dimensioned_count": 0,
            "overall_dims_count": 0,  # Fusion 2707 adsk.drawing has no dimension placement API yet
            "section_dims_count": 0,
            "balloons_count": 0,  # Fusion 2707 adsk.drawing has no balloon create API yet
            "table_row_count": len((plan.get("table_spec") or {}).get("rows") or []) if table_created else 0,
            "material_text": "",
            "title_block_text": job_name,
            "notes": ["Fusion adsk.drawing honest ledger: unplaced dims/balloons flagged by Gate A"],
        }

        report = {
            "ok": True,
            "drawing_doc_name": drawing_doc.name,
            "drawing_datafile_id": drawing_df.id if drawing_df else None,
            "sheet_count": drawing.sheets.count,
            "created_views": created_views,
            "table_created": table_created,
            "geometry_facts": geometry_facts,
            "emitted_ledger": emitted_ledger,
            "staged_pdf": staged_pdf,
            "exported_files": exported_files,
            "warnings": warnings,
            "trace_log": trace_log_path,
            "timings_s": {
                "create_s": t_create_s,
                "views_s": t_views_s,
                "table_s": t_table_s,
                "export_s": t_export_s,
            },
            "elapsed_s": round(time.perf_counter() - t0, 4),
        }
        log("DONE", f"ok=True total_s={report['elapsed_s']}")
        print(DRAWING_BEGIN)
        print(json.dumps(report, indent=2))
        print(DRAWING_END)
    except Exception as exc:
        import traceback
        tb = traceback.format_exc()
        log("EXCEPTION", tb.strip())
        report = {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": tb,
            "warnings": warnings,
            "exported_files": exported_files,
            "staged_pdf": staged_pdf,
            "trace_log": trace_log_path,
            "elapsed_s": round(time.perf_counter() - t0, 4),
        }
        print(DRAWING_BEGIN)
        print(json.dumps(report, indent=2))
        print(DRAWING_END)
