"""Deterministic JCE 2D drawing planner: family classifier, ISO scale solver & backend router.

100% pure Python 3 stdlib; executes offline in < 5 ms with zero CAD runtime calls.
"""
from __future__ import annotations

import math
import re
from typing import Any

from .backends import get_backend, list_backend_capabilities
from .models import (
    APPROVED_SCALES,
    DEFAULT_ROW_HEIGHT_MM,
    MAX_VIEW_BREAKS,
    MIN_TABLE_CLEARANCE_MM,
    SHEET_FORMATS,
    compute_plan_id,
    parse_scale_ratio,
    sanitize_job_name,
    validate_drawing_plan,
    validate_drawing_request,
)

# WBS token -> layout family
_WBS_FAMILY_MAP: dict[str, str] = {
    "MONT": "assembly",
    "TU": "long",
    "BA": "long",
    "CN": "long",
    "PU": "long",
    "PI": "long",
    "CH": "plate",
    "CMP": "none",
}
_WBS_TOKEN_RE = re.compile(r"^[A-Za-z0-9]{1,12}_[A-Za-z0-9]{1,8}_([A-Za-z]{2,5})(?:_|$)")


def _extract_wbs_type(name: str, explicit_code: str | None) -> str | None:
    if explicit_code:
        return explicit_code.strip().upper()
    m = _WBS_TOKEN_RE.match((name or "").strip())
    return m.group(1).upper() if m else None


def classify_family(source: dict[str, Any], override: str | None = None) -> str:
    """Classify part/assembly into one of ('assembly', 'long', 'plate', 'compact', 'none')."""
    if override:
        return override
    code = _extract_wbs_type(source.get("name", ""), source.get("part_type_code"))
    size = source.get("size_mm")
    dims_sorted = sorted(float(x) for x in size) if size else None  # [min, mid, max]

    if code in _WBS_FAMILY_MAP:
        return _WBS_FAMILY_MAP[code]
    if code in ("VC", "VR") and dims_sorted:
        return "long" if (dims_sorted[2] / max(dims_sorted[1], 1e-6)) >= 4.0 else "compact"

    if len(source.get("bom_rows") or []) > 1:
        return "assembly"
    if dims_sorted:
        d_min, d_mid, d_max = dims_sorted
        if d_min <= 25.0 and (d_max / max(d_min, 1e-6)) >= 6.0 and (d_mid / max(d_min, 1e-6)) >= 2.0:
            return "plate"
        if (d_max / max(d_mid, 1e-6)) >= 4.0:
            return "long"
    return "compact"


def _step_smaller_scale(scale: str) -> str:
    idx = APPROVED_SCALES.index(scale)
    return APPROVED_SCALES[min(idx + 1, len(APPROVED_SCALES) - 1)]


def _compute_table_spec(sheet_format: str, bom_rows: list[dict[str, Any]]) -> dict[str, Any]:
    s = SHEET_FORMATS[sheet_format]
    enabled = len(bom_rows) > 0
    total_h = round((2 + len(bom_rows)) * DEFAULT_ROW_HEIGHT_MM, 2) if enabled else 0.0
    return {
        "enabled": enabled,
        "anchor_mm": [s["table_anchor_x"], s["table_anchor_y"]],
        "width_mm": s["table_width"],
        "row_height_mm": DEFAULT_ROW_HEIGHT_MM,
        "total_height_mm": total_h,
        "clearance_to_views_mm": 0.0,
        "rows": bom_rows,
    }


def _view_dims_for_family(family: str, size_mm: list[float], up_axis: str, is_bent: bool) -> list[tuple[str, str, float, float, str]]:
    """Return list of (view_id, kind, model_w_mm, model_h_mm, style) in model mm before scaling."""
    dx, dy, dz = size_mm
    if up_axis == "z":
        # Z-up: Front looks at (X, Z), Side looks at (Y, Z), Top looks at (X, Y)
        fw, fh = dx, dz
        sw, sh = dy, dz
        tw, th = dx, dy
    else:
        # Y-up: Front looks at (X, Y), Side looks at (Z, Y), Top looks at (X, Z)
        fw, fh = dx, dy
        sw, sh = dz, dy
        tw, th = dx, dz

    iso_span = round(math.sqrt(dx * dx + dy * dy + dz * dz) * 0.78, 2)
    iso_h = round(max(fh, iso_span * 0.68), 2)
    iso_w = round(max(fw, iso_span * 0.72), 2)

    if family == "assembly":
        return [
            ("V1_FRONT", "front", fw, fh, "visible_edges"),
            ("V2_SIDE", "side", sw, sh, "visible_edges"),
            ("V3_TOP", "top", tw, th, "visible_edges"),
            ("V4_ISO", "iso", iso_w, iso_h, "shaded_visible"),
        ]
    if family == "long":
        d_sorted = sorted((dx, dy, dz))
        return [
            ("V1_FRONT", "front", d_sorted[2], d_sorted[1], "visible_edges"),
            ("V2_SIDE", "side", d_sorted[0], d_sorted[1], "visible_edges"),
            ("V3_ISO", "iso", d_sorted[2] * 0.65, d_sorted[1] * 1.4, "shaded_visible"),
        ]
    if family == "plate":
        d_sorted = sorted((dx, dy, dz))
        out = [
            ("V1_FRONT", "front", d_sorted[2], d_sorted[1], "visible_edges"),
            ("V2_SIDE", "side", d_sorted[2], max(d_sorted[0], 10.0), "visible_edges"),
        ]
        if is_bent:
            out.append(("V3_FLAT", "flat", d_sorted[2] * 1.15, d_sorted[1] * 1.15, "visible_edges"))
            out.append(("V4_ISO", "iso", iso_w * 0.7, iso_h * 0.7, "shaded_visible"))
        else:
            out.append(("V3_ISO", "iso", iso_w * 0.7, iso_h * 0.7, "shaded_visible"))
        return out
    return [
        ("V1_FRONT", "front", fw, fh, "visible_edges"),
        ("V2_SIDE", "side", sw, sh, "visible_edges"),
        ("V3_ISO", "iso", iso_w, iso_h, "shaded_visible"),
    ]


def _layout_views_on_sheet(
    sheet_format: str,
    raw_views: list[tuple[str, str, float, float, str]],
    table_spec: dict[str, Any],
    primary_scale_override: str | None,
    family: str,
) -> tuple[str, str, list[dict[str, Any]], float] | None:
    """Solve largest approved scale and 2-row grid centers that keep >= 5 mm table clearance."""
    s = SHEET_FORMATS[sheet_format]
    x_min, x_max = s["frame_x_min"] + 6.0, s["frame_x_max"] - 6.0
    y_max = s["frame_y_max"] - 8.0
    table_top = (table_spec["anchor_mm"][1] + table_spec["total_height_mm"]) if table_spec["enabled"] else (s["frame_y_min"] + s["title_block_h"])
    y_min = table_top + MIN_TABLE_CLEARANCE_MM + 4.0
    avail_w = x_max - x_min
    avail_h = y_max - y_min
    if avail_w <= 20.0 or avail_h <= 30.0:
        return None

    gap = 14.0
    candidates = [primary_scale_override] if primary_scale_override else list(APPROVED_SCALES)

    for scale in candidates:
        r_main = parse_scale_ratio(scale)
        iso_scale = _step_smaller_scale(scale) if family == "assembly" else scale
        r_iso = parse_scale_ratio(iso_scale)

        # Compute scaled box per view
        scaled: list[tuple[str, str, float, float, str, str, bool, int]] = []
        for vid, kind, mw, mh, style in raw_views:
            sc = iso_scale if kind == "iso" else scale
            r = r_iso if kind == "iso" else r_main
            vw = max(round(mw * r, 2), 6.0)
            vh = max(round(mh * r, 2), 6.0)
            broken = False
            break_count = 0
            # Long parts can use up to MAX_VIEW_BREAKS (=2) on front view if slightly wider than slot
            if family == "long" and kind == "front" and vw > avail_w * 0.72 and not primary_scale_override:
                needed_breaks = min(MAX_VIEW_BREAKS, int(math.ceil(vw / (avail_w * 0.65))) - 1)
                if 1 <= needed_breaks <= MAX_VIEW_BREAKS and vw <= avail_w * 1.85:
                    broken = True
                    break_count = needed_breaks
                    vw = round(avail_w * 0.62, 2)
            scaled.append((vid, kind, vw, vh, sc, style, broken, break_count))

        # Place in 2-row grid first (2 cols on A4 portrait; 3 cols on A3 landscape when >= 5 views),
        # falling back to a single row for tall vertical assemblies/parts that fit side-by-side.
        default_split = 3 if (sheet_format == "A3_LANDSCAPE" and len(scaled) >= 5) else 2
        candidate_splits = [default_split]
        if len(scaled) > default_split:
            candidate_splits.append(len(scaled))

        for split_idx in candidate_splits:
            top_row = scaled[:split_idx]
            bot_row = scaled[split_idx:]

            top_w = sum(v[2] for v in top_row) + gap * max(0, len(top_row) - 1)
            top_h = max((v[3] for v in top_row), default=0.0)
            bot_w = sum(v[2] for v in bot_row) + gap * max(0, len(bot_row) - 1)
            bot_h = max((v[3] for v in bot_row), default=0.0)
            total_h = top_h + (gap + bot_h if bot_row else 0.0)

            if max(top_w, bot_w) <= avail_w and total_h <= avail_h:
                placed: list[dict[str, Any]] = []
                # Top row anchored near y_max
                cur_x = x_min + (avail_w - top_w) / 2.0
                row1_cy = y_max - top_h / 2.0
                for vid, kind, vw, vh, sc, style, broken, bc in top_row:
                    placed.append({
                        "view_id": vid,
                        "kind": kind,
                        "scale": sc,
                        "center_mm": [round(cur_x + vw / 2.0, 2), round(row1_cy, 2)],
                        "extents_mm": [vw, vh],
                        "style": style,
                        "broken": broken,
                        "break_count": bc,
                    })
                    cur_x += vw + gap

                if bot_row:
                    cur_x = x_min + (avail_w - bot_w) / 2.0
                    row2_cy = y_max - top_h - gap - bot_h / 2.0
                    for vid, kind, vw, vh, sc, style, broken, bc in bot_row:
                        placed.append({
                            "view_id": vid,
                            "kind": kind,
                            "scale": sc,
                            "center_mm": [round(cur_x + vw / 2.0, 2), round(row2_cy, 2)],
                            "extents_mm": [vw, vh],
                            "style": style,
                            "broken": broken,
                            "break_count": bc,
                        })
                        cur_x += vw + gap

                min_bottom = min(v["center_mm"][1] - v["extents_mm"][1] / 2.0 for v in placed)
                clearance = round(min_bottom - table_top, 2)
                if clearance >= MIN_TABLE_CLEARANCE_MM - 1e-6:
                    return scale, iso_scale, placed, clearance

    return None


def resolve_backend(request: dict[str, Any], family: str, views: list[dict[str, Any]], require_balloons: bool) -> tuple[str, str]:
    """Deterministically route backend='auto' -> 'solidcraft' or 'fusion'."""
    req_backend = request["backend"]
    src_kind = request["source"]["source_kind"]
    if req_backend != "auto":
        return req_backend, f"Explicitly requested backend='{req_backend}'"

    if src_kind == "fusion":
        return "fusion", "Auto-routed to 'fusion' for native Fusion design"
    if src_kind in ("step", "solidcraft"):
        return "solidcraft", f"Auto-routed to 'solidcraft' for direct '{src_kind}' input"
    # Descriptor defaults to solidcraft (headless, zero Fusion desktop dependency)
    return "solidcraft", "Auto-routed to 'solidcraft' for headless descriptor input"


def plan_drawing(raw_request: dict[str, Any]) -> dict[str, Any]:
    """Compute a validated, CAD-agnostic DrawingPlan offline (zero CAD calls)."""
    req = validate_drawing_request(raw_request)
    src = req["source"]
    job_name = sanitize_job_name(src["name"])
    family = classify_family(src, override=req["family"])
    bom_rows = src["bom_rows"]

    require_balloons = (
        req["require_balloons"]
        if req["require_balloons"] is not None
        else (family == "assembly" and len(bom_rows) > 0)
    )

    if family == "none":
        sheet_fmt = req["sheet_format"] or "A4_PORTRAIT"
        table_spec = _compute_table_spec(sheet_fmt, [])
        backend, reason = resolve_backend(req, family, [], False)
        plan = {
            "job_name": job_name,
            "source": src,
            "backend": backend,
            "routing_reason": f"{reason}; purchased component (family='none') skipped",
            "family": family,
            "skip_drawing": True,
            "sheet_format": sheet_fmt,
            "projection": "FIRST_ANGLE",
            "primary_scale": "1:1",
            "iso_scale": "1:1",
            "require_balloons": False,
            "views": [],
            "table_spec": table_spec,
            "capability_warnings": [],
            "export_formats": req["export_formats"],
            "settings": req["settings"],
        }
        plan["plan_id"] = compute_plan_id(plan)
        return validate_drawing_plan(plan)

    size_mm = src["size_mm"] or [200.0, 100.0, 10.0]
    raw_views = _view_dims_for_family(family, size_mm, src["up_axis"], src["is_bent_sheet"])
    if req["require_section"]:
        raw_views.append(("V5_SECTION", "section", raw_views[0][2] * 0.7, raw_views[0][3] * 0.7, "visible_edges"))
    if req["require_detail"]:
        raw_views.append(("V6_DETAIL", "detail", raw_views[0][2] * 0.45, raw_views[0][3] * 0.45, "visible_edges"))

    sheet_order = [req["sheet_format"]] if req["sheet_format"] else ["A4_PORTRAIT", "A3_LANDSCAPE"]
    solved = None
    chosen_sheet = sheet_order[0]
    chosen_table = _compute_table_spec(chosen_sheet, bom_rows)
    for fmt in sheet_order:
        t_spec = _compute_table_spec(fmt, bom_rows)
        res = _layout_views_on_sheet(fmt, raw_views, t_spec, req["primary_scale"], family)
        if res is not None:
            solved = res
            chosen_sheet = fmt
            chosen_table = t_spec
            break

    if solved is None:
        raise ValueError(
            f"Cannot fit {len(raw_views)} views and {len(bom_rows)} BOM rows on {sheet_order} "
            f"with >= {MIN_TABLE_CLEARANCE_MM} mm clearance (try smaller primary_scale or A3_LANDSCAPE)."
        )

    primary_scale, iso_scale, views, clearance = solved
    chosen_table["clearance_to_views_mm"] = clearance

    backend, routing_reason = resolve_backend(req, family, views, require_balloons)

    plan = {
        "job_name": job_name,
        "source": src,
        "backend": backend,
        "routing_reason": routing_reason,
        "family": family,
        "skip_drawing": False,
        "sheet_format": chosen_sheet,
        "projection": "FIRST_ANGLE",
        "primary_scale": primary_scale,
        "iso_scale": iso_scale,
        "require_balloons": require_balloons,
        "views": views,
        "table_spec": chosen_table,
        "capability_warnings": [],
        "export_formats": req["export_formats"],
        "settings": req["settings"],
    }

    # Check backend capability gaps explicitly (zero silent omissions!)
    be = get_backend(backend)
    plan["capability_warnings"] = be.check_plan(plan)
    plan["plan_id"] = compute_plan_id(plan)
    return validate_drawing_plan(plan)


def backend_matrix() -> dict[str, Any]:
    return list_backend_capabilities()
