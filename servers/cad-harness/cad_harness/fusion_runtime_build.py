"""Stage 1 Fusion Runtime (`build_design`): real py_compile-checked Fusion Python script.

Injected with `SPEC_JSON` by `tools/cad_harness/compiler.py` before execution inside Fusion.
Implements:
- All 11 standard Ferrus shapes (CHS, RHS, SHS, FLAT_BAR, ROUND_BAR, SQUARE_BAR, ANGLE, TEE,
  BEAM, UPN, CHANNEL_U, SHEET) + open `extrude_profile` + legacy `plate`/`block`/`sheet_metal_bend`
- Scoped native Fusion `UserParameters` (`p_<part>_<dim>`)
- Deferred-compute (`sk.isComputeDeferred = True`) properly constrained 2D sketches (0 FixConstraint)
- Alloy-isolated `Material` (assigned first) + distinct `Appearance` (assigned second)
- Grounded occurrences (`isGroundToParent` / `isGrounded`)
- Attribute-tagged safe idempotent re-runs (in-place param update or scoped harness-only replace)
- World-space proxy body verification with relative+floor volume tolerance
"""
import json
import math
import time
import adsk.core
import adsk.fusion

SPEC_JSON = None
REPORT_BEGIN = "===FUSION_JOB_REPORT_BEGIN==="
REPORT_END = "===FUSION_JOB_REPORT_END==="
ATTR_GROUP = "cad_harness"


def _set_param(design, name, val_mm, enabled, expr_override=None):
    if not enabled:
        return None
    expr = expr_override if expr_override else f"{round(float(val_mm), 4)} mm"
    existing = design.userParameters.itemByName(name)
    if existing:
        existing.expression = expr
    else:
        design.userParameters.add(name, adsk.core.ValueInput.createByString(expr), "mm", "")
    return name


def _register_global_params(design, global_params, enabled):
    if not enabled:
        return []
    names = []
    for gp in global_params or []:
        name = gp["name"]
        expr = gp["expression"]
        unit = gp.get("units", "mm")
        existing = design.userParameters.itemByName(name)
        if existing:
            existing.expression = expr
        else:
            design.userParameters.add(name, adsk.core.ValueInput.createByString(expr), unit, "cad_harness global")
        names.append(name)
    return names


def _bind_dim(dim, expr):
    if expr:
        dim.parameter.expression = expr


def _val_input(val_mm, expr=None):
    if expr:
        return adsk.core.ValueInput.createByString(expr)
    return adsk.core.ValueInput.createByReal(float(val_mm) / 10.0)


def _find_material(app, candidates):
    """Alloy-isolated lookup: outer loop candidates, inner loop libraries."""
    for name in candidates:
        for i in range(app.materialLibraries.count):
            lib = app.materialLibraries.item(i)
            try:
                mat = lib.materials.itemByName(name)
            except Exception:
                mat = None
            if mat:
                return mat
    return None


def _find_or_copy_appearance(app, design, candidates):
    """Resolve appearance into design.appearances (copying from library if needed)."""
    for name in candidates:
        try:
            local = design.appearances.itemByName(name)
        except Exception:
            local = None
        if local:
            return local
        for i in range(app.materialLibraries.count):
            lib = app.materialLibraries.item(i)
            try:
                found = lib.appearances.itemByName(name)
            except Exception:
                found = None
            if found:
                try:
                    return design.appearances.addByCopy(found, name)
                except Exception:
                    return found
    return None


def _apply_finish(app, design, body, finish_key, finish_profiles, cache):
    if finish_key not in cache:
        prof = finish_profiles.get(finish_key, finish_profiles[""])
        mat = _find_material(app, prof["material_candidates"])
        appr = _find_or_copy_appearance(app, design, prof["appearance_candidates"])
        cache[finish_key] = (mat, appr)
    mat, appr = cache[finish_key]
    # IMPORTANT: assign material FIRST (it resets appearance), then appearance SECOND.
    if mat:
        body.material = mat
    if appr:
        body.appearance = appr


def _ground_occurrence(occ):
    if hasattr(occ, "isGroundToParent"):
        occ.isGroundToParent = True
    elif hasattr(occ, "isGrounded"):
        occ.isGrounded = True


def _get_attr(occ, key):
    attr = occ.attributes.itemByName(ATTR_GROUP, key)
    return attr.value if attr else None


def _stamp_attrs(occ, job_name, part):
    attrs = occ.attributes
    dims = part.get("dims") or {}
    pairs = {
        "job_name": job_name,
        "part_name": part["name"],
        "part_tag": part.get("tag") or "",
        "part_uid": part.get("uid") or "",
        "topology_hash": part["topology_hash"],
        "shape": part.get("shape", ""),
        "sku": part.get("sku") or "",
        "finish": part.get("finish", ""),
        "kg_m": str(part["catalog_kg_m"]) if part.get("catalog_kg_m") is not None else "",
        "length_mm": str(dims.get("length_mm", "")),
        "width_mm": str(dims.get("width_mm", "")),
        "param_prefix": part["param_prefix"],
        "detail_level": part.get("detail_level", "simplified"),
    }
    if part.get("dxf_spec"):
        pairs["dxf_spec"] = json.dumps(part["dxf_spec"])
    for k, v in pairs.items():
        attrs.add(ATTR_GROUP, k, str(v))


def _cleanup_orphan_params(design, prefix):
    """Safely delete unused user parameters belonging to a replaced harness part."""
    tag = prefix + "_"
    to_del = []
    for i in range(design.userParameters.count):
        up = design.userParameters.item(i)
        if up.name.startswith(tag):
            to_del.append(up)
    for up in to_del:
        try:
            up.deleteMe()
        except Exception:
            pass


def _plane_for_axis(comp, axis):
    if axis == "y":
        return comp.xZConstructionPlane
    if axis == "x":
        return comp.yZConstructionPlane
    return comp.xYConstructionPlane


def _pt_on_plane(u_cm, v_cm, axis):
    # On xZConstructionPlane, sketch +Y maps to model -Z, so negate v_cm to place in +Z
    if axis == "y":
        return adsk.core.Point3D.create(u_cm, -v_cm, 0.0)
    return adsk.core.Point3D.create(u_cm, v_cm, 0.0)


def _constrain_point_to_origin(sk, vpt, u_mm, v_mm, p_u=None, p_v=None, axis="z"):
    """Anchor a sketch point relative to sk.originPoint without zero-distance dimension crashes."""
    gc = sk.geometricConstraints
    dims = sk.sketchDimensions
    u_cm = float(u_mm) / 10.0
    v_cm = (-float(v_mm) / 10.0) if axis == "y" else (float(v_mm) / 10.0)
    u_zero = abs(u_mm) < 1e-6
    v_zero = abs(v_mm) < 1e-6
    if u_zero and v_zero:
        gc.addCoincident(vpt, sk.originPoint)
        return
    if u_zero:
        gc.addVerticalPoints(sk.originPoint, vpt)
    else:
        d_u = dims.addDistanceDimension(
            sk.originPoint,
            vpt,
            adsk.fusion.DimensionOrientations.HorizontalDimensionOrientation,
            adsk.core.Point3D.create(u_cm / 2.0, v_cm - 0.3, 0.0),
        )
        _bind_dim(d_u, p_u or f"{abs(round(float(u_mm), 4))} mm")
    if v_zero:
        gc.addHorizontalPoints(sk.originPoint, vpt)
    else:
        d_v = dims.addDistanceDimension(
            sk.originPoint,
            vpt,
            adsk.fusion.DimensionOrientations.VerticalDimensionOrientation,
            adsk.core.Point3D.create(u_cm + 0.3, v_cm / 2.0, 0.0),
        )
        _bind_dim(d_v, p_v or f"{abs(round(float(v_mm), 4))} mm")


def _select_hollow_profile(sk):
    for i in range(sk.profiles.count):
        prof = sk.profiles.item(i)
        if prof.profileLoops.count >= 2:
            return prof
    return sk.profiles.item(0)


def _extrude_new(comp, prof, dist_mm, p_dist):
    ext_in = comp.features.extrudeFeatures.createInput(
        prof, adsk.fusion.FeatureOperations.NewBodyFeatureOperation
    )
    ext_in.setDistanceExtent(False, _val_input(dist_mm, p_dist))
    return comp.features.extrudeFeatures.add(ext_in).bodies.item(0)


def _register_part_params(design, p, parametric):
    """Register or update all scoped UserParameters for a part; returns param-name dict."""
    pref = p["param_prefix"]
    kind = p["type"]
    d = p.get("dims") or {}
    expr_overrides = p.get("param_exprs") or {}
    pm = {}

    def reg(suffix, val_mm):
        pm[suffix] = _set_param(design, f"{pref}_{suffix}", val_mm, parametric, expr_override=expr_overrides.get(suffix))

    if kind == "ferrus_profile":
        shp = p["shape"]
        reg("L", d["length_mm"])
        if shp == "SHEET":
            reg("W", d["width_mm"])
            reg("T", d["t_mm"])
        elif shp == "CHS":
            reg("OD", d["h_mm"])
            reg("T", d["t_mm"])
        elif shp == "RHS":
            reg("H", d["h_mm"])
            reg("W", d["w_mm"])
            reg("T", d["t_mm"])
            if p.get("detail_level") == "detailed":
                reg("Rout", d["r_out_mm"])
                reg("Rin", d["r_in_mm"])
        elif shp == "SHS":
            reg("H", d["h_mm"])
            reg("T", d["t_mm"])
            if p.get("detail_level") == "detailed":
                reg("Rout", d["r_out_mm"])
                reg("Rin", d["r_in_mm"])
        elif shp in ("ROUND_BAR", "SQUARE_BAR"):
            reg("H", d["h_mm"])
        elif shp == "FLAT_BAR":
            reg("H", d["h_mm"])
            reg("T", d["t_mm"])
        elif shp in ("ANGLE", "TEE"):
            reg("H", d["h_mm"])
            reg("W", d["w_mm"])
            reg("T", d["t_mm"])
            if p.get("detail_level") == "detailed":
                reg("Rroot", d["r_root_mm"])
        elif shp in ("BEAM", "UPN"):
            reg("H", d["h_mm"])
            reg("W", d["w_mm"])
            reg("T", d["t_mm"])
            reg("Tw", d["tw_mm"])
            if p.get("detail_level") == "detailed":
                reg("Rroot", d["r_root_mm"])
        elif shp == "CHANNEL_U":
            reg("Web", d["web_mm"])
            reg("F1", d["flange1_mm"])
            reg("F2", d["flange2_mm"])
            reg("T", d["t_mm"])
    elif kind == "extrude_profile":
        reg("H", p["height_mm"])
        for idx, (u_mm, v_mm) in enumerate(p["outer_mm"]):
            if abs(u_mm) >= 1e-6:
                reg(f"u{idx}", abs(u_mm))
            if abs(v_mm) >= 1e-6:
                reg(f"v{idx}", abs(v_mm))
        for cidx, c in enumerate(p.get("cutouts_mm") or []):
            if c["type"] == "circle":
                if abs(c["cx_mm"]) >= 1e-6:
                    reg(f"c{cidx}_x", abs(c["cx_mm"]))
                if abs(c["cy_mm"]) >= 1e-6:
                    reg(f"c{cidx}_y", abs(c["cy_mm"]))
                reg(f"c{cidx}_dia", c["dia_mm"])
            elif c["type"] == "polygon":
                for pidx, (cu, cv) in enumerate(c["points_mm"]):
                    if abs(cu) >= 1e-6:
                        reg(f"p{cidx}_{pidx}_u", abs(cu))
                    if abs(cv) >= 1e-6:
                        reg(f"p{cidx}_{pidx}_v", abs(cv))
    elif kind in ("plate", "block"):
        reg("W", d["w_mm"])
        reg("D", d["d_mm"])
        reg("H", d["h_mm"])
        if p.get("holes"):
            reg("Inset", p["holes"]["inset_mm"])
            reg("HoleDia", p["holes"]["dia_mm"])
    elif kind == "sheet_metal_bend":
        reg("L1", d["l1_mm"])
        reg("L2", d["l2_mm"])
        reg("T", d["t_mm"])
        reg("Rin", d["r_in_mm"])
        reg("W", d["width_mm"])
    return pm


def _draw_rect_constrained(sk, w_mm, h_mm, p_w, p_h, axis="z", equal_sides=False):
    gc = sk.geometricConstraints
    dims = sk.sketchDimensions
    w_cm = w_mm / 10.0
    h_cm = (-h_mm / 10.0) if axis == "y" else (h_mm / 10.0)
    lns = _draw_ortho_closed_loop(sk, [(0.0, 0.0), (w_cm, 0.0), (w_cm, h_cm), (0.0, h_cm)])
    gc.addCoincident(lns[0].startSketchPoint, sk.originPoint)
    dw = dims.addDistanceDimension(
        lns[0].startSketchPoint,
        lns[0].endSketchPoint,
        adsk.fusion.DimensionOrientations.HorizontalDimensionOrientation,
        adsk.core.Point3D.create(w_cm / 2.0, -0.4 if axis != "y" else 0.4, 0.0),
    )
    _bind_dim(dw, p_w)
    if equal_sides:
        gc.addEqual(lns[0], lns[1])
    else:
        dh = dims.addDistanceDimension(
            lns[1].startSketchPoint,
            lns[1].endSketchPoint,
            adsk.fusion.DimensionOrientations.VerticalDimensionOrientation,
            adsk.core.Point3D.create(w_cm + 0.4, h_cm / 2.0, 0.0),
        )
        _bind_dim(dh, p_h)
    return lns


def _draw_ortho_closed_loop(sk, pts_cm):
    lines_coll = sk.sketchCurves.sketchLines
    gc = sk.geometricConstraints
    pt = adsk.core.Point3D.create
    created = []
    n = len(pts_cm)
    first_pt = pt(pts_cm[0][0], pts_cm[0][1], 0.0)
    prev_sp = None
    for i in range(n):
        x1, y1 = pts_cm[i]
        x2, y2 = pts_cm[(i + 1) % n]
        if i == 0:
            ln = lines_coll.addByTwoPoints(first_pt, pt(x2, y2, 0.0))
        elif i == n - 1:
            ln = lines_coll.addByTwoPoints(prev_sp, created[0].startSketchPoint)
        else:
            ln = lines_coll.addByTwoPoints(prev_sp, pt(x2, y2, 0.0))
        prev_sp = ln.endSketchPoint
        if abs(y2 - y1) < 1e-6:
            gc.addHorizontal(ln)
        elif abs(x2 - x1) < 1e-6:
            gc.addVertical(ln)
        created.append(ln)
    return created


def _build_ferrus_profile(comp, p, pm):
    shp = p["shape"]
    d = p["dims"]
    axis = p["axis"]
    plane = _plane_for_axis(comp, axis)
    sk = comp.sketches.add(plane)
    sk.isComputeDeferred = True
    gc = sk.geometricConstraints
    dims = sk.sketchDimensions
    pt = adsk.core.Point3D.create
    H_ORI = adsk.fusion.DimensionOrientations.HorizontalDimensionOrientation
    V_ORI = adsk.fusion.DimensionOrientations.VerticalDimensionOrientation

    if shp == "SHEET":
        _draw_rect_constrained(sk, d["length_mm"], d["width_mm"], pm["L"], pm["W"], axis="y")
        sk.isComputeDeferred = False
        return _extrude_new(comp, sk.profiles.item(0), d["t_mm"], pm["T"])

    if shp == "SQUARE_BAR":
        _draw_rect_constrained(sk, d["h_mm"], d["h_mm"], pm["H"], pm["H"], axis=axis, equal_sides=True)
        sk.isComputeDeferred = False
        return _extrude_new(comp, sk.profiles.item(0), d["length_mm"], pm["L"])

    if shp == "FLAT_BAR":
        # Rest flat on floor (wide face horizontal: width = h_mm, thickness = t_mm upward)
        _draw_rect_constrained(sk, d["h_mm"], d["t_mm"], pm["H"], pm["T"], axis=axis)
        sk.isComputeDeferred = False
        return _extrude_new(comp, sk.profiles.item(0), d["length_mm"], pm["L"])

    if shp in ("ROUND_BAR", "CHS"):
        r_cm = (d["h_mm"] / 2.0) / 10.0
        c_out = sk.sketchCurves.sketchCircles.addByCenterRadius(_pt_on_plane(r_cm, r_cm, axis), r_cm)
        p_half = f"({pm['OD'] if shp == 'CHS' else pm['H']}) / 2" if (pm.get("OD") or pm.get("H")) else None
        _constrain_point_to_origin(sk, c_out.centerSketchPoint, d["h_mm"] / 2.0, d["h_mm"] / 2.0, p_half, p_half, axis=axis)
        dd = dims.addDiameterDimension(c_out, _pt_on_plane(r_cm * 2.2, r_cm * 1.2, axis))
        _bind_dim(dd, pm["OD"] if shp == "CHS" else pm["H"])
        if shp == "CHS":
            ri_cm = ((d["h_mm"] / 2.0) - d["t_mm"]) / 10.0
            c_in = sk.sketchCurves.sketchCircles.addByCenterRadius(_pt_on_plane(r_cm, r_cm, axis), ri_cm)
            gc.addConcentric(c_out, c_in)
            di = dims.addDiameterDimension(c_in, _pt_on_plane(r_cm * 0.4, r_cm * 0.4, axis))
            _bind_dim(di, f"{pm['OD']} - 2 * {pm['T']}" if pm.get("OD") else None)
            sk.isComputeDeferred = False
            return _extrude_new(comp, _select_hollow_profile(sk), d["length_mm"], pm["L"])
        sk.isComputeDeferred = False
        return _extrude_new(comp, sk.profiles.item(0), d["length_mm"], pm["L"])

    if shp in ("RHS", "SHS"):
        w_mm = d["h_mm"] if shp == "SHS" else d["w_mm"]
        h_mm = d["h_mm"]
        t_mm = d["t_mm"]
        p_w = pm["H"] if shp == "SHS" else pm["W"]
        p_h = pm["H"]
        p_t = pm["T"]
        t_cm = t_mm / 10.0
        w_cm = w_mm / 10.0
        h_cm = h_mm / 10.0
        sgn = -1.0 if axis == "y" else 1.0
        detailed = p.get("detail_level") == "detailed"

        if not detailed:
            outer = _draw_rect_constrained(sk, w_mm, h_mm, p_w, p_h, axis=axis, equal_sides=(shp == "SHS"))
            inner = _draw_ortho_closed_loop(sk, [
                (t_cm, sgn * t_cm),
                (w_cm - t_cm, sgn * t_cm),
                (w_cm - t_cm, sgn * (h_cm - t_cm)),
                (t_cm, sgn * (h_cm - t_cm)),
            ])
            dt_x = dims.addDistanceDimension(
                outer[0].startSketchPoint, inner[0].startSketchPoint, H_ORI, _pt_on_plane(t_cm / 2.0, t_cm / 2.0, axis)
            )
            _bind_dim(dt_x, p_t)
            dt_y = dims.addDistanceDimension(
                outer[0].startSketchPoint, inner[0].startSketchPoint, V_ORI, _pt_on_plane(-0.3, t_cm / 2.0, axis)
            )
            _bind_dim(dt_y, p_t)
            di_w = dims.addDistanceDimension(
                inner[0].startSketchPoint, inner[0].endSketchPoint, H_ORI, _pt_on_plane(w_cm / 2.0, t_cm + 0.3, axis)
            )
            _bind_dim(di_w, f"{p_w} - 2 * {p_t}" if p_w and p_t else None)
            if shp == "SHS":
                gc.addEqual(inner[0], inner[1])
            else:
                di_h = dims.addDistanceDimension(
                    inner[1].startSketchPoint, inner[1].endSketchPoint, V_ORI, _pt_on_plane(w_cm - t_cm - 0.3, h_cm / 2.0, axis)
                )
                _bind_dim(di_h, f"{p_h} - 2 * {p_t}" if p_h and p_t else None)
        else:
            # EN 10219 detailed RHS/SHS with outer (r_out) & inner (r_in) corner fillets, 100% constrained
            r_out_cm = d["r_out_mm"] / 10.0
            r_in_cm = d["r_in_mm"] / 10.0
            outer = _draw_ortho_closed_loop(sk, [(0.0, 0.0), (w_cm, 0.0), (w_cm, sgn * h_cm), (0.0, sgn * h_cm)])
            gc.addCoincident(sk.originPoint, outer[0])
            gc.addCoincident(sk.originPoint, outer[3])
            arcs = sk.sketchCurves.sketchArcs
            o_arcs = [
                arcs.addFillet(outer[0], pt(w_cm * 0.5, 0.0, 0.0), outer[1], pt(w_cm, sgn * h_cm * 0.5, 0.0), r_out_cm),
                arcs.addFillet(outer[1], pt(w_cm, sgn * h_cm * 0.5, 0.0), outer[2], pt(w_cm * 0.5, sgn * h_cm, 0.0), r_out_cm),
                arcs.addFillet(outer[2], pt(w_cm * 0.5, sgn * h_cm, 0.0), outer[3], pt(0.0, sgn * h_cm * 0.5, 0.0), r_out_cm),
                arcs.addFillet(outer[3], pt(0.0, sgn * h_cm * 0.5, 0.0), outer[0], pt(w_cm * 0.5, 0.0, 0.0), r_out_cm),
            ]
            _bind_dim(dims.addDistanceDimension(outer[3].startSketchPoint, outer[1].startSketchPoint, H_ORI, pt(w_cm / 2.0, -0.4 * sgn, 0.0)), p_w)
            _bind_dim(dims.addDistanceDimension(outer[0].startSketchPoint, outer[2].startSketchPoint, V_ORI, pt(w_cm + 0.4, sgn * h_cm / 2.0, 0.0)), p_h)
            _bind_dim(dims.addRadialDimension(o_arcs[0], pt(w_cm + 0.3, -0.3 * sgn, 0.0)), pm["Rout"])
            for oa in o_arcs[1:]:
                gc.addEqual(o_arcs[0], oa)

            inner = _draw_ortho_closed_loop(sk, [
                (t_cm, sgn * t_cm),
                (w_cm - t_cm, sgn * t_cm),
                (w_cm - t_cm, sgn * (h_cm - t_cm)),
                (t_cm, sgn * (h_cm - t_cm)),
            ])
            i_arcs = [
                arcs.addFillet(inner[0], pt(w_cm * 0.5, sgn * t_cm, 0.0), inner[1], pt(w_cm - t_cm, sgn * h_cm * 0.5, 0.0), r_in_cm),
                arcs.addFillet(inner[1], pt(w_cm - t_cm, sgn * h_cm * 0.5, 0.0), inner[2], pt(w_cm * 0.5, sgn * (h_cm - t_cm), 0.0), r_in_cm),
                arcs.addFillet(inner[2], pt(w_cm * 0.5, sgn * (h_cm - t_cm), 0.0), inner[3], pt(t_cm, sgn * h_cm * 0.5, 0.0), r_in_cm),
                arcs.addFillet(inner[3], pt(t_cm, sgn * h_cm * 0.5, 0.0), inner[0], pt(w_cm * 0.5, sgn * t_cm, 0.0), r_in_cm),
            ]
            _bind_dim(dims.addDistanceDimension(outer[3].startSketchPoint, inner[3].startSketchPoint, H_ORI, pt(t_cm / 2.0, sgn * h_cm * 0.5, 0.0)), p_t)
            _bind_dim(dims.addDistanceDimension(outer[0].startSketchPoint, inner[0].startSketchPoint, V_ORI, pt(w_cm * 0.5, sgn * t_cm / 2.0, 0.0)), p_t)
            _bind_dim(dims.addDistanceDimension(inner[3].startSketchPoint, inner[1].startSketchPoint, H_ORI, pt(w_cm / 2.0, sgn * (t_cm + 0.3), 0.0)),
                      f"{p_w} - 2 * {p_t}" if p_w and p_t else None)
            _bind_dim(dims.addDistanceDimension(inner[0].startSketchPoint, inner[2].startSketchPoint, V_ORI, pt(w_cm - t_cm - 0.3, sgn * h_cm / 2.0, 0.0)),
                      f"{p_h} - 2 * {p_t}" if p_h and p_t else None)
            _bind_dim(dims.addRadialDimension(i_arcs[0], pt(w_cm - t_cm - r_in_cm - 0.4, sgn * (t_cm + r_in_cm + 0.2), 0.0)), pm["Rin"])
            for ia in i_arcs[1:]:
                gc.addEqual(i_arcs[0], ia)

        sk.isComputeDeferred = False
        return _extrude_new(comp, _select_hollow_profile(sk), d["length_mm"], pm["L"])

    if shp == "ANGLE":
        w, h, t = d["w_mm"] / 10.0, d["h_mm"] / 10.0, d["t_mm"] / 10.0
        sgn = -1.0 if axis == "y" else 1.0
        pts = [(0, 0), (w, 0), (w, sgn * t), (t, sgn * t), (t, sgn * h), (0, sgn * h)]
        lns = _draw_ortho_closed_loop(sk, pts)
        gc.addCoincident(lns[0].startSketchPoint, sk.originPoint)
        _bind_dim(dims.addDistanceDimension(lns[0].startSketchPoint, lns[0].endSketchPoint, H_ORI, pt(w / 2, -0.3 * sgn, 0)), pm["W"])
        _bind_dim(dims.addDistanceDimension(lns[5].startSketchPoint, lns[5].endSketchPoint, V_ORI, pt(-0.3, sgn * h / 2, 0)), pm["H"])
        _bind_dim(dims.addDistanceDimension(lns[1].startSketchPoint, lns[1].endSketchPoint, V_ORI, pt(w + 0.3, sgn * t / 2, 0)), pm["T"])
        _bind_dim(dims.addDistanceDimension(lns[4].startSketchPoint, lns[4].endSketchPoint, H_ORI, pt(t / 2, sgn * (h + 0.3), 0)), pm["T"])
        if p.get("detail_level") == "detailed":
            rr = d["r_root_mm"] / 10.0
            fa = sk.sketchCurves.sketchArcs.addFillet(lns[2], pt((w + t) / 2, sgn * t, 0), lns[3], pt(t, sgn * (h + t) / 2, 0), rr)
            _bind_dim(dims.addRadialDimension(fa, pt(t + rr + 0.4, sgn * (t + rr + 0.2), 0)), pm["Rroot"])
        sk.isComputeDeferred = False
        return _extrude_new(comp, sk.profiles.item(0), d["length_mm"], pm["L"])

    if shp == "TEE":
        w, h, t = d["w_mm"] / 10.0, d["h_mm"] / 10.0, d["t_mm"] / 10.0
        sgn = -1.0 if axis == "y" else 1.0
        xL, xR = (w - t) / 2.0, (w + t) / 2.0
        pts = [(0, 0), (w, 0), (w, sgn * t), (xR, sgn * t), (xR, sgn * h), (xL, sgn * h), (xL, sgn * t), (0, sgn * t)]
        lns = _draw_ortho_closed_loop(sk, pts)
        gc.addCoincident(lns[0].startSketchPoint, sk.originPoint)
        gc.addCollinear(lns[2], lns[6])
        _bind_dim(dims.addDistanceDimension(lns[0].startSketchPoint, lns[0].endSketchPoint, H_ORI, pt(w / 2, -0.3 * sgn, 0)), pm["W"])
        _bind_dim(dims.addDistanceDimension(lns[7].startSketchPoint, lns[7].endSketchPoint, V_ORI, pt(-0.3, sgn * t / 2, 0)), pm["T"])
        _bind_dim(dims.addDistanceDimension(lns[7].startSketchPoint, lns[5].startSketchPoint, H_ORI, pt(xL / 2, sgn * (t + 0.3), 0)),
                  f"({pm['W']} - {pm['T']}) / 2" if pm.get("W") and pm.get("T") else None)
        _bind_dim(dims.addDistanceDimension(lns[4].startSketchPoint, lns[4].endSketchPoint, H_ORI, pt(w / 2, sgn * (h + 0.3), 0)), pm["T"])
        _bind_dim(dims.addDistanceDimension(lns[0].startSketchPoint, lns[4].startSketchPoint, V_ORI, pt(w + 0.3, sgn * h / 2, 0)), pm["H"])
        if p.get("detail_level") == "detailed":
            rr = d["r_root_mm"] / 10.0
            arcs = sk.sketchCurves.sketchArcs
            f1 = arcs.addFillet(lns[2], pt((w + xR) / 2, sgn * t, 0), lns[3], pt(xR, sgn * (h + t) / 2, 0), rr)
            f2 = arcs.addFillet(lns[5], pt(xL, sgn * (h + t) / 2, 0), lns[6], pt(xL / 2, sgn * t, 0), rr)
            _bind_dim(dims.addRadialDimension(f1, pt(xR + rr + 0.4, sgn * (t + rr + 0.2), 0)), pm["Rroot"])
            gc.addEqual(f1, f2)
        sk.isComputeDeferred = False
        return _extrude_new(comp, sk.profiles.item(0), d["length_mm"], pm["L"])

    if shp in ("UPN", "CHANNEL_U"):
        if shp == "CHANNEL_U":
            f1, web, f2, t, tw = d["flange1_mm"] / 10.0, d["web_mm"] / 10.0, d["flange2_mm"] / 10.0, d["t_mm"] / 10.0, d["t_mm"] / 10.0
            p_f1, p_f2, p_web, p_t, p_tw = pm["F1"], pm["F2"], pm["Web"], pm["T"], pm["T"]
        else:
            f1, web, f2, t, tw = d["w_mm"] / 10.0, d["h_mm"] / 10.0, d["w_mm"] / 10.0, d["t_mm"] / 10.0, d["tw_mm"] / 10.0
            p_f1, p_f2, p_web, p_t, p_tw = pm["W"], pm["W"], pm["H"], pm["T"], pm["Tw"]
        sgn = -1.0 if axis == "y" else 1.0
        pts = [(0, 0), (f1, 0), (f1, sgn * t), (tw, sgn * t), (tw, sgn * (web - t)), (f2, sgn * (web - t)), (f2, sgn * web), (0, sgn * web)]
        lns = _draw_ortho_closed_loop(sk, pts)
        gc.addCoincident(lns[0].startSketchPoint, sk.originPoint)
        _bind_dim(dims.addDistanceDimension(lns[0].startSketchPoint, lns[0].endSketchPoint, H_ORI, pt(f1 / 2, -0.3 * sgn, 0)), p_f1)
        _bind_dim(dims.addDistanceDimension(lns[6].startSketchPoint, lns[6].endSketchPoint, H_ORI, pt(f2 / 2, sgn * (web + 0.3), 0)), p_f2)
        _bind_dim(dims.addDistanceDimension(lns[7].startSketchPoint, lns[7].endSketchPoint, V_ORI, pt(-0.3, sgn * web / 2, 0)), p_web)
        _bind_dim(dims.addDistanceDimension(lns[1].startSketchPoint, lns[1].endSketchPoint, V_ORI, pt(f1 + 0.3, sgn * t / 2, 0)), p_t)
        _bind_dim(dims.addDistanceDimension(lns[5].startSketchPoint, lns[5].endSketchPoint, V_ORI, pt(f2 + 0.3, sgn * (web - t / 2), 0)), p_t)
        if shp == "UPN" and p.get("detail_level") == "detailed":
            rr = d["r_root_mm"] / 10.0
            arcs = sk.sketchCurves.sketchArcs
            fa1 = arcs.addFillet(lns[2], pt((f1 + tw) / 2, sgn * t, 0), lns[3], pt(tw, sgn * web / 2, 0), rr)
            fa2 = arcs.addFillet(lns[3], pt(tw, sgn * web / 2, 0), lns[4], pt((f2 + tw) / 2, sgn * (web - t), 0), rr)
            _bind_dim(dims.addDistanceDimension(lns[0].startSketchPoint, lns[3].startSketchPoint, H_ORI, pt(tw / 2, sgn * web / 2, 0)), p_tw)
            _bind_dim(dims.addRadialDimension(fa1, pt(tw + rr + 0.4, sgn * (t + rr + 0.2), 0)), pm["Rroot"])
            gc.addEqual(fa1, fa2)
        else:
            _bind_dim(dims.addDistanceDimension(lns[0].startSketchPoint, lns[3].startSketchPoint, H_ORI, pt(tw / 2, sgn * web / 2, 0)), p_tw)
        sk.isComputeDeferred = False
        return _extrude_new(comp, sk.profiles.item(0), d["length_mm"], pm["L"])

    if shp == "BEAM":
        w, h, t, tw = d["w_mm"] / 10.0, d["h_mm"] / 10.0, d["t_mm"] / 10.0, d["tw_mm"] / 10.0
        sgn = -1.0 if axis == "y" else 1.0
        xL, xR = (w - tw) / 2.0, (w + tw) / 2.0
        pts = [
            (0, 0), (w, 0), (w, sgn * t), (xR, sgn * t), (xR, sgn * (h - t)), (w, sgn * (h - t)),
            (w, sgn * h), (0, sgn * h), (0, sgn * (h - t)), (xL, sgn * (h - t)), (xL, sgn * t), (0, sgn * t),
        ]
        lns = _draw_ortho_closed_loop(sk, pts)
        gc.addCoincident(lns[0].startSketchPoint, sk.originPoint)
        gc.addCollinear(lns[11], lns[7])
        gc.addCollinear(lns[1], lns[5])
        gc.addCollinear(lns[2], lns[10])
        gc.addCollinear(lns[4], lns[8])
        _bind_dim(dims.addDistanceDimension(lns[0].startSketchPoint, lns[0].endSketchPoint, H_ORI, pt(w / 2, -0.3 * sgn, 0)), pm["W"])
        _bind_dim(dims.addDistanceDimension(lns[0].startSketchPoint, lns[6].endSketchPoint, V_ORI, pt(-0.4, sgn * h / 2, 0)), pm["H"])
        _bind_dim(dims.addDistanceDimension(lns[11].startSketchPoint, lns[11].endSketchPoint, V_ORI, pt(-0.2, sgn * t / 2, 0)), pm["T"])
        _bind_dim(dims.addDistanceDimension(lns[7].startSketchPoint, lns[7].endSketchPoint, V_ORI, pt(-0.2, sgn * (h - t / 2), 0)), pm["T"])
        if p.get("detail_level") == "detailed":
            rr = d["r_root_mm"] / 10.0
            arcs = sk.sketchCurves.sketchArcs
            fb1 = arcs.addFillet(lns[2], pt((w + xR) / 2, sgn * t, 0), lns[3], pt(xR, sgn * h / 2, 0), rr)
            fb2 = arcs.addFillet(lns[3], pt(xR, sgn * h / 2, 0), lns[4], pt((w + xR) / 2, sgn * (h - t), 0), rr)
            fb3 = arcs.addFillet(lns[8], pt(xL / 2, sgn * (h - t), 0), lns[9], pt(xL, sgn * h / 2, 0), rr)
            fb4 = arcs.addFillet(lns[9], pt(xL, sgn * h / 2, 0), lns[10], pt(xL / 2, sgn * t, 0), rr)
            _bind_dim(dims.addDistanceDimension(lns[11].startSketchPoint, lns[9].startSketchPoint, H_ORI, pt(xL / 2, sgn * h / 2, 0)),
                      f"({pm['W']} - {pm['Tw']}) / 2" if pm.get("W") and pm.get("Tw") else None)
            _bind_dim(dims.addDistanceDimension(lns[9].startSketchPoint, lns[3].startSketchPoint, H_ORI, pt(w / 2, sgn * h / 2, 0)), pm["Tw"])
            _bind_dim(dims.addRadialDimension(fb1, pt(xR + rr + 0.4, sgn * (t + rr + 0.2), 0)), pm["Rroot"])
            for fb in (fb2, fb3, fb4):
                gc.addEqual(fb1, fb)
        else:
            _bind_dim(dims.addDistanceDimension(lns[10].startSketchPoint, lns[10].endSketchPoint, H_ORI, pt(xL / 2, sgn * (t + 0.3), 0)),
                      f"({pm['W']} - {pm['Tw']}) / 2" if pm.get("W") and pm.get("Tw") else None)
            _bind_dim(dims.addDistanceDimension(lns[9].endSketchPoint, lns[3].startSketchPoint, H_ORI, pt(w / 2, sgn * h / 2, 0)), pm["Tw"])
        sk.isComputeDeferred = False
        return _extrude_new(comp, sk.profiles.item(0), d["length_mm"], pm["L"])

    raise RuntimeError(f"Unsupported Ferrus shape in runtime: {shp}")


def _build_extrude_profile(comp, p, pm):
    sk = comp.sketches.add(comp.xZConstructionPlane)
    sk.isComputeDeferred = True
    lines_coll = sk.sketchCurves.sketchLines
    dims = sk.sketchDimensions
    outer_mm = p["outer_mm"]
    n = len(outer_mm)
    created = []
    def _jittered_pt(u_mm, v_mm, idx):
        # Tiny initial offset (0.1-0.2 mm) prevents Fusion's invisible H/V snap on addByTwoPoints;
        # _constrain_point_to_origin immediately locks every vertex to exact (u_mm, v_mm) params.
        du = (0.013 * (idx + 1)) * (1.0 if u_mm >= 0 else -1.0)
        dv = (0.017 * (idx + 1)) * (1.0 if v_mm >= 0 else -1.0)
        return _pt_on_plane(u_mm / 10.0 + (0.0 if abs(u_mm) < 1e-6 and abs(v_mm) < 1e-6 else du),
                            v_mm / 10.0 + (0.0 if abs(u_mm) < 1e-6 and abs(v_mm) < 1e-6 else dv), "y")

    prev_sp = None
    for i in range(n):
        u1, v1 = outer_mm[i]
        u2, v2 = outer_mm[(i + 1) % n]
        p1 = _jittered_pt(u1, v1, i)
        p2 = _jittered_pt(u2, v2, (i + 1) % n)
        if i == 0:
            ln = lines_coll.addByTwoPoints(p1, p2)
        elif i == n - 1:
            ln = lines_coll.addByTwoPoints(prev_sp, created[0].startSketchPoint)
        else:
            ln = lines_coll.addByTwoPoints(prev_sp, p2)
        prev_sp = ln.endSketchPoint
        created.append(ln)
    for i, (u_mm, v_mm) in enumerate(outer_mm):
        _constrain_point_to_origin(sk, created[i].startSketchPoint, u_mm, v_mm, pm.get(f"u{i}"), pm.get(f"v{i}"), axis="y")

    cutouts = p.get("cutouts_mm") or []
    for cidx, c in enumerate(cutouts):
        if c["type"] == "circle":
            cx, cy, dia = c["cx_mm"], c["cy_mm"], c["dia_mm"]
            circ = sk.sketchCurves.sketchCircles.addByCenterRadius(_pt_on_plane(cx / 10.0, cy / 10.0, "y"), (dia / 2.0) / 10.0)
            _constrain_point_to_origin(sk, circ.centerSketchPoint, cx, cy, pm.get(f"c{cidx}_x"), pm.get(f"c{cidx}_y"), axis="y")
            dd = dims.addDiameterDimension(circ, _pt_on_plane((cx + dia) / 10.0, cy / 10.0, "y"))
            _bind_dim(dd, pm.get(f"c{cidx}_dia"))
        elif c["type"] == "polygon":
            cpts = c["points_mm"]
            m = len(cpts)
            clns = []
            cprev = None
            for j in range(m):
                u1, v1 = cpts[j]
                u2, v2 = cpts[(j + 1) % m]
                if j == 0:
                    ln = lines_coll.addByTwoPoints(_pt_on_plane(u1 / 10.0, v1 / 10.0, "y"), _pt_on_plane(u2 / 10.0, v2 / 10.0, "y"))
                elif j == m - 1:
                    ln = lines_coll.addByTwoPoints(cprev, clns[0].startSketchPoint)
                else:
                    ln = lines_coll.addByTwoPoints(cprev, _pt_on_plane(u2 / 10.0, v2 / 10.0, "y"))
                cprev = ln.endSketchPoint
                clns.append(ln)
            for j, (cu, cv) in enumerate(cpts):
                _constrain_point_to_origin(sk, clns[j].startSketchPoint, cu, cv, pm.get(f"p{cidx}_{j}_u"), pm.get(f"p{cidx}_{j}_v"), axis="y")

    sk.isComputeDeferred = False
    prof = _select_hollow_profile(sk) if cutouts else sk.profiles.item(0)
    return _extrude_new(comp, prof, p["height_mm"], pm["H"])


def _build_plate_or_block(comp, p, pm):
    d = p["dims"]
    sk = comp.sketches.add(comp.xZConstructionPlane)
    sk.isComputeDeferred = True
    _draw_rect_constrained(sk, d["w_mm"], d["d_mm"], pm["W"], pm["D"], axis="y")
    sk.isComputeDeferred = False
    body = _extrude_new(comp, sk.profiles.item(0), d["h_mm"], pm["H"])
    body.name = p["body_name"]

    holes = p.get("holes")
    if holes:
        inset = holes["inset_mm"]
        dia = holes["dia_mm"]
        w, dep, h = d["w_mm"], d["d_mm"], d["h_mm"]
        hsk = comp.sketches.add(comp.xZConstructionPlane)
        hsk.isComputeDeferred = True
        gc = hsk.geometricConstraints
        dims = hsk.sketchDimensions
        coords = [
            (inset, inset, pm["Inset"], pm["Inset"]),
            (w - inset, inset, f"{pm['W']} - {pm['Inset']}" if pm.get("W") else None, pm["Inset"]),
            (inset, dep - inset, pm["Inset"], f"{pm['D']} - {pm['Inset']}" if pm.get("D") else None),
            (w - inset, dep - inset, f"{pm['W']} - {pm['Inset']}" if pm.get("W") else None,
             f"{pm['D']} - {pm['Inset']}" if pm.get("D") else None),
        ]
        circles = []
        for idx, (cx, cy, px, py) in enumerate(coords):
            # Tiny non-collinear initial offset prevents Fusion's invisible H/V auto-snap between hole centers
            jx = 0.013 * (idx + 1)
            jy = 0.019 * (idx + 1)
            c = hsk.sketchCurves.sketchCircles.addByCenterRadius(
                _pt_on_plane(cx / 10.0 + jx, cy / 10.0 + jy, "y"),
                (dia / 2.0) / 10.0,
            )
            _constrain_point_to_origin(hsk, c.centerSketchPoint, cx, cy, px, py, axis="y")
            circles.append(c)
        dd = dims.addDiameterDimension(circles[0], _pt_on_plane((inset + dia) / 10.0, inset / 10.0, "y"))
        _bind_dim(dd, pm["HoleDia"])
        for c_other in circles[1:]:
            gc.addEqual(circles[0], c_other)
        hsk.isComputeDeferred = False

        profs = adsk.core.ObjectCollection.create()
        for i in range(hsk.profiles.count):
            profs.add(hsk.profiles.item(i))
        cut_in = comp.features.extrudeFeatures.createInput(profs, adsk.fusion.FeatureOperations.CutFeatureOperation)
        cut_in.setDistanceExtent(False, _val_input(h, pm["H"]))
        cut_in.participantBodies = [body]
        comp.features.extrudeFeatures.add(cut_in)
    return body


def _build_sheet_metal_bend(comp, p, pm):
    d = p["dims"]
    l1, l2, t, r_in, width = d["l1_mm"] / 10.0, d["l2_mm"] / 10.0, d["t_mm"] / 10.0, d["r_in_mm"] / 10.0, d["width_mm"] / 10.0
    r_out = r_in + t
    sk = comp.sketches.add(comp.xYConstructionPlane)
    sk.isComputeDeferred = True
    gc = sk.geometricConstraints
    dims = sk.sketchDimensions
    pt = adsk.core.Point3D.create
    H_ORI = adsk.fusion.DimensionOrientations.HorizontalDimensionOrientation
    V_ORI = adsk.fusion.DimensionOrientations.VerticalDimensionOrientation

    pts = [(0, 0), (l1, 0), (l1, t), (t, t), (t, l2), (0, l2)]
    lns = _draw_ortho_closed_loop(sk, pts)
    # Constrain base line to Y=0 and outer vertical to X=0 via infinite-line coincidence with origin
    gc.addCoincident(sk.originPoint, lns[0])
    gc.addCoincident(sk.originPoint, lns[5])

    arc_out = sk.sketchCurves.sketchArcs.addFillet(lns[0], pt(l1 * 0.5, 0.0, 0.0), lns[5], pt(0.0, l2 * 0.5, 0.0), r_out)
    arc_in = sk.sketchCurves.sketchArcs.addFillet(lns[2], pt(l1 * 0.5, t, 0.0), lns[3], pt(t, l2 * 0.5, 0.0), r_in)

    _bind_dim(dims.addDistanceDimension(sk.originPoint, lns[1].startSketchPoint, H_ORI, pt(l1 / 2.0, -0.3, 0.0)), pm["L1"])
    _bind_dim(dims.addDistanceDimension(sk.originPoint, lns[4].endSketchPoint, V_ORI, pt(-0.3, l2 / 2.0, 0.0)), pm["L2"])
    _bind_dim(dims.addDistanceDimension(lns[1].startSketchPoint, lns[1].endSketchPoint, V_ORI, pt(l1 + 0.3, t / 2.0, 0.0)), pm["T"])
    _bind_dim(dims.addDistanceDimension(lns[4].startSketchPoint, lns[4].endSketchPoint, H_ORI, pt(t / 2.0, l2 + 0.3, 0.0)), pm["T"])
    _bind_dim(dims.addRadialDimension(arc_in, pt(t + r_in + 0.4, t + r_in + 0.2, 0.0)), pm["Rin"])
    _bind_dim(dims.addRadialDimension(arc_out, pt(-0.3, -0.3, 0.0)), f"{pm['Rin']} + {pm['T']}" if pm.get("Rin") and pm.get("T") else None)
    sk.isComputeDeferred = False
    return _extrude_new(comp, sk.profiles.item(0), d["width_mm"], pm["W"])


def run(context):
    t_start = time.perf_counter()
    spec = json.loads(SPEC_JSON)
    app = adsk.core.Application.get()
    if spec.get("new_doc"):
        app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)
    design = adsk.fusion.Design.cast(app.activeProduct)
    root = design.rootComponent

    job_name = spec["job_name"]
    parametric = bool(spec.get("parametric", True))
    finish_profiles = spec["finish_profiles"]
    global_param_names = _register_global_params(design, spec.get("global_parameters"), parametric)
    finish_cache = {}
    part_timings = {}
    actions = {}

    # 1. Index existing harness-owned occurrences for THIS job (never touch manual user parts!)
    existing_by_uid = {}
    existing_by_part = {}
    for occ in list(root.occurrences):
        if _get_attr(occ, "job_name") == job_name:
            puid = _get_attr(occ, "part_uid")
            pname = _get_attr(occ, "part_name")
            if puid:
                existing_by_uid[puid] = occ
            if pname:
                existing_by_part[pname] = occ

    wanted_uids = {p["uid"] for p in spec["parts"] if p.get("uid")}
    wanted_names = {p["name"] for p in spec["parts"]}
    # Remove stale harness-owned occurrences that were removed from this job spec
    seen_deleted = set()
    for occ in list(root.occurrences):
        if _get_attr(occ, "job_name") != job_name:
            continue
        puid = _get_attr(occ, "part_uid")
        pname = _get_attr(occ, "part_name") or occ.component.name
        if (puid and puid in wanted_uids) or (pname in wanted_names):
            continue
        if occ.entityToken in seen_deleted:
            continue
        seen_deleted.add(occ.entityToken)
        pref = _get_attr(occ, "param_prefix")
        occ.deleteMe()
        if pref:
            _cleanup_orphan_params(design, pref)
        actions[pname] = "deleted_stale"
        existing_by_uid.pop(puid, None)
        existing_by_part.pop(pname, None)

    # 2. Build or idempotently update each part (match by stable part_uid first, then part_name)
    for p in spec["parts"]:
        t0 = time.perf_counter()
        pname = p["name"]
        puid = p.get("uid")
        existing_occ = (existing_by_uid.get(puid) if puid else None) or existing_by_part.get(pname)

        if existing_occ and _get_attr(existing_occ, "topology_hash") == p["topology_hash"] and parametric:
            # In-place parameter-only update (preserves timeline/joints/drawings!)
            if existing_occ.component.name != pname:
                existing_occ.component.name = pname
            _register_part_params(design, p, True)
            _stamp_attrs(existing_occ, job_name, p)
            actions[pname] = "updated_in_place"
            part_timings[pname] = round(time.perf_counter() - t0, 4)
            continue

        if existing_occ:
            pref = _get_attr(existing_occ, "param_prefix")
            existing_occ.deleteMe()
            if pref:
                _cleanup_orphan_params(design, pref)
            action_label = "replaced"
        else:
            action_label = "created"

        pm = _register_part_params(design, p, parametric)
        xform = adsk.core.Matrix3D.create()
        rx, ry, rz = p.get("rot_deg") or (0.0, 0.0, 0.0)
        origin_pt = adsk.core.Point3D.create(0.0, 0.0, 0.0)
        if abs(rx) > 1e-9:
            m = adsk.core.Matrix3D.create()
            m.setToRotation(math.radians(rx), adsk.core.Vector3D.create(1.0, 0.0, 0.0), origin_pt)
            xform.transformBy(m)
        if abs(ry) > 1e-9:
            m = adsk.core.Matrix3D.create()
            m.setToRotation(math.radians(ry), adsk.core.Vector3D.create(0.0, 1.0, 0.0), origin_pt)
            xform.transformBy(m)
        if abs(rz) > 1e-9:
            m = adsk.core.Matrix3D.create()
            m.setToRotation(math.radians(rz), adsk.core.Vector3D.create(0.0, 0.0, 1.0), origin_pt)
            xform.transformBy(m)
        xform.translation = adsk.core.Vector3D.create(
            p["x_mm"] / 10.0, p["y_mm"] / 10.0, p["z_mm"] / 10.0
        )
        occ = root.occurrences.addNewComponent(xform)
        comp = occ.component
        comp.name = pname

        if p["type"] == "ferrus_profile":
            body = _build_ferrus_profile(comp, p, pm)
        elif p["type"] == "extrude_profile":
            body = _build_extrude_profile(comp, p, pm)
        elif p["type"] in ("plate", "block"):
            body = _build_plate_or_block(comp, p, pm)
        elif p["type"] == "sheet_metal_bend":
            body = _build_sheet_metal_bend(comp, p, pm)
        else:
            raise RuntimeError(f"Unknown part type: {p['type']}")

        body.name = p["body_name"]
        _apply_finish(app, design, body, p["finish"], finish_profiles, finish_cache)
        _ground_occurrence(occ)
        _stamp_attrs(occ, job_name, p)

        actions[pname] = action_label
        part_timings[pname] = round(time.perf_counter() - t0, 4)

    # 3. World-space proxy body verification (root.allOccurrences)
    bodies = {}
    errors = []
    for i in range(root.allOccurrences.count):
        occ = root.allOccurrences.item(i)
        for j in range(occ.bRepBodies.count):
            b = occ.bRepBodies.item(j)
            bb = b.boundingBox
            mname = b.material.name if b.material else ""
            aname = b.appearance.name if b.appearance else ""
            key = b.name if b.name not in bodies else occ.fullPathName + "/" + b.name
            if not b.name or b.name.startswith("Body"):
                errors.append(f"unnamed_body:{occ.fullPathName}/{b.name}")
            if not mname:
                errors.append(f"missing_material:{occ.fullPathName}/{b.name}")
            bodies[key] = {
                "occurrence": occ.fullPathName,
                "component": occ.component.name,
                "volume_cm3": round(b.volume, 4),
                "mass_kg": round(b.physicalProperties.mass, 4),
                "material": mname,
                "appearance": aname,
                "world_bbox_min_cm": [round(bb.minPoint.x, 3), round(bb.minPoint.y, 3), round(bb.minPoint.z, 3)],
                "world_bbox_max_cm": [round(bb.maxPoint.x, 3), round(bb.maxPoint.y, 3), round(bb.maxPoint.z, 3)],
            }

    tol_override = spec.get("volume_tolerance_cm3")
    checks = {}
    expected_cm3 = {}
    for p in spec["parts"]:
        bname = p["body_name"]
        exp_vol = float(p["expected_cm3"])
        expected_cm3[bname] = exp_vol
        if bname not in bodies:
            checks[bname] = False
            errors.append(f"missing_body:{bname}")
            continue
        tol = float(tol_override) if tol_override is not None else max(0.1, 0.005 * exp_vol)
        diff = abs(bodies[bname]["volume_cm3"] - exp_vol)
        ok = diff <= tol
        checks[bname] = ok
        if not ok:
            errors.append(
                f"volume_mismatch:{bname}:got={bodies[bname]['volume_cm3']} expected={exp_vol} tol={round(tol, 4)}"
            )

    report = {
        "job_name": job_name,
        "ok": len(errors) == 0,
        "fusion_elapsed_s": round(time.perf_counter() - t_start, 4),
        "actions": actions,
        "part_timings_s": part_timings,
        "parameter_count": design.userParameters.count,
        "global_parameters": global_param_names,
        "body_count": len(bodies),
        "expected_cm3": expected_cm3,
        "checks": checks,
        "bodies": bodies,
        "errors": errors,
    }
    print(REPORT_BEGIN)
    print(json.dumps(report, indent=2))
    print(REPORT_END)
