"""T9 bent sheet-metal sheet renderer (Chapa of ANY thickness)."""
from __future__ import annotations

import math
import time
from typing import Any

from .mcp_client import SolidCraftMcpClient

from .part_classifier import PartGeometry, _dot, pick_jce_iso_scale, pick_jce_ortho_scale
from .part_rules import DrawingSettings, EmittedSheetLedger, get_rule_contract
from .sc_helpers import (
    ViewBox,
    _add_dim_safe,
    _call,
    _flat_axes,
    _lift_above_table,
    _outline_points_from_flat,
    _should_show_iso,
    _view_box,
    _view_inspect,
    fit_ortho_scale,
    label_view_scale,
    place_shaded_iso,
)


def _draw_bent_sheet(
    sc: SolidCraftMcpClient,
    *,
    sheet_name: str,
    body_name: str,
    occ_path: list[int],
    geom: PartGeometry,
    meta: dict[str, Any],
    flat_data: dict[str, Any],
    settings: DrawingSettings,
    ledger: EmittedSheetLedger,
) -> dict[str, Any]:
    """Render T9 bent sheet: horizontal flat pattern + bend lines + bend note + folded profile (+ 1:2 flange detail if wide)."""
    t_v0 = time.perf_counter()
    warnings: list[str] = []
    src = {"occurrences": [occ_path]}

    bends = list(flat_data.get("bends") or [])
    contract = get_rule_contract("T9")
    shapes = [c for c in (flat_data.get("cutout_shapes") or []) if isinstance(c, dict)]
    holes_2d = [c["circle"] for c in shapes if c.get("circle")]
    cutouts_2d = [c["segments"] for c in shapes if c.get("segments")]
    outline_pts = _outline_points_from_flat(flat_data)
    if not outline_pts:
        def _collect_all(obj: Any) -> None:
            if isinstance(obj, list) and len(obj) >= 2 and all(isinstance(v, (int, float)) for v in obj[:2]):
                outline_pts.append([float(obj[0]), float(obj[1])])
            elif isinstance(obj, dict):
                for v in obj.values():
                    _collect_all(v)
            elif isinstance(obj, list):
                for v in obj:
                    _collect_all(v)

        _collect_all(flat_data)

    raw_xs = [p[0] for p in outline_pts] or [0.0, geom.length]
    raw_ys = [p[1] for p in outline_pts] or [0.0, geom.width]
    blank_w_raw = max(raw_xs) - min(raw_xs)
    blank_h_raw = max(raw_ys) - min(raw_ys)
    blank_long = max(blank_w_raw, blank_h_raw, geom.length)
    blank_short = min(blank_w_raw, blank_h_raw)

    scale_str = meta.get("scale_override") or pick_jce_ortho_scale(blank_long, max_paper_w_mm=138.0)
    scale_str, s_den = fit_ortho_scale(scale_str, blank_long, 138.0, blank_short, 72.0)

    # 1. Flat Pattern view (strictly HORIZONTAL — H1)
    flat_at = [108.0, 226.0]
    flat_view = _call(
        sc,
        "drawing.view.flat",
        {"sheet": sheet_name, "body": body_name, "scale": scale_str, "position_mm": flat_at},
    )["view"]
    finfo = _view_inspect(sc, flat_view)
    fx0, fy0, fx1, fy1 = ViewBox.from_inspect(finfo)
    if (fy1 - fy0) > (fx1 - fx0) + 1.0:
        rot = (float(finfo.get("rotation", 0.0)) + 90.0) % 360.0
        _call(sc, "drawing.view.edit", {"view": flat_view, "set": {"rotation": rot}})
        finfo = _view_inspect(sc, flat_view)
        fx0, fy0, fx1, fy1 = ViewBox.from_inspect(finfo)

    if fy1 > 264.0:
        flat_at = [flat_at[0], round(flat_at[1] - (fy1 - 264.0), 2)]
        _call(sc, "drawing.view.edit", {"view": flat_view, "set": {"place": {"at": flat_at}}})
        finfo = _view_inspect(sc, flat_view)
        fx0, fy0, fx1, fy1 = ViewBox.from_inspect(finfo)
    ledger.views_created.append("flat")
    ledger.has_flat_pattern = True

    # 2. Folded profile view
    prof_max = max(geom.width, geom.thickness)
    is_wide_panel = geom.width > 200.0
    if is_wide_panel:
        prof_scale = scale_str
        prof_at = [108.0, min(144.0, round(fy0 - 38.0, 2))]
        prof_dir = {"direction": [-x for x in geom.v], "up": geom.n}
    else:
        prof_scale = "1:2" if prof_max <= 100.0 else pick_jce_ortho_scale(prof_max, max_paper_w_mm=55.0)
        prof_at = [66.0, 118.0]
        prof_dir = {"direction": [-x for x in geom.u], "up": geom.v}

    prof_view = _call(
        sc,
        "drawing.view.base",
        {
            "sheet": sheet_name,
            "view": prof_dir,
            "scale": prof_scale,
            "position_mm": prof_at,
            "visual_style": "visible",
            "source": src,
        },
    )["view"]
    prof_at = _lift_above_table(sc, prof_view, prof_at, floor_y=80.0)
    pinfo = _view_inspect(sc, prof_view)
    px0, py0, px1, py1 = ViewBox.from_inspect(pinfo)
    ledger.views_created.append("folded_profile")

    # 2B. Wide-panel bent flange 1:2 corner detail
    flange_detail_view = None
    if is_wide_panel and (geom.thickness / s_den) < 3.5:
        axes_p = pinfo["direction"]
        # Zoom around the left bent flange corner (u=low[0]..low[0]+35, n=low[2]..high[2])
        v_mid = 0.5 * (geom.low[1] + geom.high[1])
        pts_d = [
            [uu * geom.u[i] + v_mid * geom.v[i] + nn * geom.n[i] for i in range(3)]
            for uu in (geom.low[0] - 4.0, geom.low[0] + max(32.0, geom.thickness * 1.8))
            for nn in (geom.low[2] - 4.0, geom.high[2] + 4.0)
        ]
        dxs = [_dot(p, axes_p["x"]) for p in pts_d]
        dys = [_dot(p, axes_p["y"]) for p in pts_d]
        try:
            flange_detail_view = _call(
                sc,
                "drawing.view.detail",
                {
                    "parent": prof_view,
                    "scale": "1:2",
                    "place": {"at": [62.0, 96.0]},
                    "boundary": {
                        "rectangle": {
                            "min": [round(min(dxs), 2), round(min(dys), 2)],
                            "max": [round(max(dxs), 2), round(max(dys), 2)],
                        }
                    },
                },
            )["view"]
            _call(
                sc,
                "drawing.view.edit",
                {"view": flange_detail_view, "set": {"label": {"words": "PORMENOR", "scale_words": "ESCALA"}}},
            )
            _lift_above_table(sc, flange_detail_view, [62.0, 96.0], floor_y=76.0)
            ledger.views_created.append("flange_detail_A")
        except Exception as exc:
            warnings.append(f"flange_detail_skip: {exc}")
            flange_detail_view = None

    # 3. Shaded Isometric preview (only when not a hairline needle)
    iso_scale = None
    if _should_show_iso(geom, "T9", settings):
        iso_scale = pick_jce_iso_scale(geom.size, max_box_mm=46.0)
        _, _, (ix0, iy0, ix1, iy1) = place_shaded_iso(
            sc, sheet_name=sheet_name, scale=iso_scale, at_mm=[160.0, 100.0], floor_y=76.0, source=src
        )
        if is_wide_panel and py0 < iy1 + 14.0:
            lift = (iy1 + 16.0) - py0
            if py1 + lift < fy0 - 18.0:
                prof_at = [prof_at[0], round(prof_at[1] + lift, 2)]
                _call(sc, "drawing.view.edit", {"view": prof_view, "set": {"place": {"at": prof_at}}})
                px0, py0, px1, py1 = _view_box(sc, prof_view)
        ledger.views_created.append("iso")
        label_view_scale(sc, ledger, settings, key="iso", scale=iso_scale, sheet_scale=scale_str,
                         text=f"ISOMÉTRICA ({iso_scale})", sheet_name=sheet_name,
                         at_mm=[max(134.0, ix0), iy0 - 5.5], warnings=warnings)

    # Label folded profile when its scale differs from Title Block scale (VIEW-SCL-01!)
    label_view_scale(sc, ledger, settings, key="folded_profile", scale=prof_scale, sheet_scale=scale_str,
                     text=f"PERFIL DOBRADO — ESCALA {prof_scale}", sheet_name=sheet_name,
                     at_mm=[max(26.0, px0 - 6.0), py1 + 6.5], warnings=warnings)

    t_views = round(time.perf_counter() - t_v0, 4)

    # ==========================================================================
    # FLAT PATTERN DIMENSIONS (blank L x W + bend-line distances + bend note)
    # ==========================================================================
    t_d0 = time.perf_counter()
    dims_added = 0
    rot_final = float(finfo.get("rotation", 0.0))
    across, line = _flat_axes(rot_final)

    def _u2(p: list[float]) -> float:
        return p[0] * across[0] + p[1] * across[1]

    def _v2(p: list[float]) -> float:
        return p[0] * line[0] + p[1] * line[1]

    u_min, u_max = min(_u2(p) for p in outline_pts), max(_u2(p) for p in outline_pts)
    v_min, v_max = min(_v2(p) for p in outline_pts), max(_v2(p) for p in outline_pts)
    flat_u_len = round(u_max - u_min, 2)
    flat_v_len = round(v_max - v_min, 2)

    def _corner(ui: int, vi: int) -> dict[str, Any]:
        tu = u_min if ui == 0 else u_max
        tv = v_min if vi == 0 else v_max
        pt = min(outline_pts, key=lambda p: math.hypot(_u2(p) - tu, _v2(p) - tv))
        return {"corner": [pt[0], pt[1]]}

    def _flat_dim(a: dict, b: dict, axis_vec: list[float], through: list[float], val: float, *, text_mm: list[float] | None = None, label: str = "") -> bool:
        nonlocal dims_added
        res = _add_dim_safe(
            sc,
            flat_view,
            {"flat_distance": {"a": a, "b": b, "direction": {"along": axis_vec}}},
            through,
            val,
            settings=settings,
            text_to_mm=text_mm,
            warnings=warnings,
            label=label,
        )
        if res is not None:
            dims_added += 1
            return True
        return False

    want_holes = contract.require_hole_dims_if_present
    want_cutouts = contract.require_cutout_dims_if_present
    # Station -> (flat place, hole?) per axis; holes sharing a station share its dimension
    u_stations: dict[float, tuple[dict[str, Any], bool]] = {}
    v_stations: dict[float, tuple[dict[str, Any], bool]] = {}
    if want_holes:
        for hole in holes_2d:
            c = hole["center"][:2]
            u_stations.setdefault(round(_u2(c) - u_min, 2), ({"hole": c}, True))
            v_stations.setdefault(round(_v2(c) - v_min, 2), ({"hole": c}, True))
    cutouts_done = 0
    if want_cutouts:
        # Both edges of every rectangular cut-out, so the stations give its size and position
        for segments in cutouts_2d:
            pts = [seg["line"][0] for seg in segments if "line" in seg]
            if len(pts) != len(segments) or len(pts) != 4:
                warnings.append("flat_cutout_not_dimensioned: only rectangular cut-outs are supported")
                continue
            for pick in (min, max):
                cu = pick(pts, key=_u2)
                cv = pick(pts, key=_v2)
                u_stations.setdefault(round(_u2(cu) - u_min, 2), ({"corner": cu}, False))
                v_stations.setdefault(round(_v2(cv) - v_min, 2), ({"corner": cv}, False))
            cutouts_done += 1
    # With hole / cut-out stations on the left, the overall width goes outermost, beyond them
    width_x = max(24.0, round(fx0 - 11.0 - 7.0 * len(v_stations), 2))

    if _flat_dim(_corner(0, 0), _corner(1, 0), across, [flat_at[0], round(fy0 - 9.5, 2)], flat_u_len, label="flat_blank_L"):
        ledger.flat_blank_dims_count += 1
        ledger.overall_dims_count += 1
    if _flat_dim(
        _corner(0, 0),
        _corner(0, 1),
        line,
        [width_x, round((fy0 + fy1) / 2.0, 2)],
        flat_v_len,
        text_mm=[max(24.0, round(fx0 - 12.0, 2)), round(fy1 + 7.5, 2)] if (fy1 - fy0) < 10.0 else None,
        label="flat_blank_W",
    ):
        ledger.flat_blank_dims_count += 1
        ledger.overall_dims_count += 1

    bend_summary_parts: list[str] = []
    for b_idx, bend in enumerate(bends, start=1):
        b_start = bend.get("start") or [0.0, 0.0]
        b_end = bend.get("end") or [0.0, 0.0]
        b_dir = [b_end[0] - b_start[0], b_end[1] - b_start[1]]
        b_mid = [(b_start[0] + b_end[0]) / 2.0, (b_start[1] + b_end[1]) / 2.0]
        runs_horiz = abs(b_dir[0] * across[0] + b_dir[1] * across[1]) >= abs(b_dir[0] * line[0] + b_dir[1] * line[1])
        if runs_horiz:
            b_v = _v2(b_mid)
            d_bot, d_top = b_v - v_min, v_max - b_v
            if d_bot <= d_top:
                edge_ref, span = _corner(1, 0), d_bot
                text_y = round(fy0 - 6.5, 2) if (span / s_den) < 8.0 else round(fy0 + (span / s_den) * 0.5, 2)
            else:
                edge_ref, span = _corner(1, 1), d_top
                text_y = round(fy1 + 6.5, 2) if (span / s_den) < 8.0 else round(fy1 - (span / s_den) * 0.5, 2)
            line_x = min(192.0, round(fx1 + 8.5 + (b_idx - 1) * 7.0, 2))
            text_pt = [min(190.0, round(line_x + 2.0, 2)), text_y] if (span / s_den) < 8.0 else None
            ok = _flat_dim(edge_ref, {"bend": b_idx}, line, [line_x, round((fy0 + fy1) / 2.0, 2)], span, text_mm=text_pt, label=f"bend_{b_idx}_v")
        else:
            b_u = _u2(b_mid)
            d_left, d_right = b_u - u_min, u_max - b_u
            if d_left <= d_right:
                edge_ref, span = _corner(0, 1), d_left
                text_x = max(25.0, round(fx0 - 9.0, 2)) if (span / s_den) < 10.0 else round(fx0 + (span / s_den) * 0.5, 2)
            else:
                edge_ref, span = _corner(1, 1), d_right
                text_x = min(191.0, round(fx1 + 9.0, 2)) if (span / s_den) < 10.0 else round(fx1 - (span / s_den) * 0.5, 2)
            line_y = round(fy1 + 8.5, 2)
            text_pt = [text_x, round(line_y + 2.0, 2)] if (span / s_den) < 10.0 else None
            ok = _flat_dim(edge_ref, {"bend": b_idx}, across, [flat_at[0], line_y], span, text_mm=text_pt, label=f"bend_{b_idx}_u")
        if ok:
            ledger.bend_lines_dimensioned += 1

        ang = float(bend.get("angle_deg", 90.0))
        sense = {"down": "para baixo", "up": "para cima"}.get(str(bend.get("direction", "down")).lower(), str(bend.get("direction", "")))
        bend_summary_parts.append(f"Q{b_idx}: {ang:.0f}° {sense}")

    # Mandatory bend note (BEND-03) — concise Portuguese bend angle & direction (no R / K / Confirmar ferramenta)
    t_sheet = geom.wall_thickness_mm or geom.thickness
    note_y = round(min(fy0 - 17.5, max(py1 + 14.0, fy0 - 21.0)), 2)
    bend_line_txt = " | ".join(bend_summary_parts) if bend_summary_parts else "Quinagem 90°"
    note_content = f"Planificação (e={t_sheet:g} mm). {bend_line_txt}."
    try:
        _call(
            sc,
            "drawing.note.add",
            {"anchor": {"sheet": sheet_name}, "at": [26.0, note_y], "content": note_content, "cap_mm": 2.3},
        )
        ledger.bend_note_present = True
        ledger.notes.append(note_content)
    except Exception as exc:
        warnings.append(f"bend_note_skip: {exc}")

    # Hole & rectangular cut-out positions, each measured from the blank's (u_min, v_min) datum corner
    # and stacked outside the bend-line dimensions.
    horiz_bends = vert_bends = 0
    for bend in bends:
        d = [bend.get("end", [0.0, 0.0])[i] - bend.get("start", [0.0, 0.0])[i] for i in (0, 1)]
        if abs(d[0] * across[0] + d[1] * across[1]) >= abs(d[0] * line[0] + d[1] * line[1]):
            horiz_bends += 1
        else:
            vert_bends += 1
    # Ascending stations from the (u_min, v_min) datum, stacked outward past the bend-line dimensions
    first_y = fy1 + 8.5 + (7.0 if vert_bends else 0.0)
    stations_ok = True
    placed_u: set[float] = set()
    placed_v: set[float] = set()
    placed_dia: set[float] = set()
    for i, span in enumerate(sorted(u_stations)):
        target, is_hole = u_stations[span]
        through = [round((fx0 + fx1) / 2.0, 2), round(min(280.0, first_y + 6.5 * i), 2)]
        ok = _flat_dim(_corner(0, 0), target, across, through, span, label=f"flat_u_{span:g}")
        stations_ok &= ok
        if ok:
            placed_u.add(span)
        if ok and is_hole:
            ledger.hole_u_positions_dimensioned += 1
    for i, span in enumerate(sorted(v_stations)):
        target, is_hole = v_stations[span]
        x = round(max(24.0, fx0 - 9.0 - 7.0 * i), 2)
        # Keep the figure between its own arrows so it never lands on a neighbouring station's line
        text_mm = [round(x - 1.8, 2), round(fy0 + span / s_den / 2.0, 2)] if span / s_den >= 12.0 else None
        ok = _flat_dim(
            _corner(0, 0), target, line, [x, round((fy0 + fy1) / 2.0, 2)], span, text_mm=text_mm, label=f"flat_v_{span:g}"
        )
        stations_ok &= ok
        if ok:
            placed_v.add(span)
        if ok and is_hole:
            ledger.hole_v_positions_dimensioned += 1
    if stations_ok:
        ledger.cutouts_dimensioned_count += cutouts_done

    if holes_2d and want_holes:
        by_dia: dict[float, list[float]] = {}
        for hole in sorted(holes_2d, key=lambda h: -_u2(h["center"])):
            by_dia.setdefault(round(2.0 * float(hole["radius"]), 2), hole["center"][:2])
        for i, (dia, centre) in enumerate(sorted(by_dia.items())):
            res = _add_dim_safe(
                sc,
                flat_view,
                {"flat_radial": {"hole": {"hole": centre}, "diameter": True}},
                None,
                dia,
                settings=settings,
                text_to_mm=[round(min(186.0, fx1 + 26.0), 2), round(fy1 + 6.0 + 7.0 * i, 2)],
                warnings=warnings,
                label="flat_hole_dia",
            )
            if res:
                dims_added += 1
                ledger.hole_diameter_dimensioned = True
                placed_dia.add(dia)

    ledger.flat_holes_count = len(holes_2d)
    ledger.flat_holes_dimensioned = sum(
        round(_u2(h["center"]) - u_min, 2) in placed_u
        and round(_v2(h["center"]) - v_min, 2) in placed_v
        and round(2.0 * float(h["radius"]), 2) in placed_dia
        for h in holes_2d
    )

    # Folded profile dimensions
    d_p1 = _add_dim_safe(
        sc,
        prof_view,
        {"overall": {"body": body_name, "path": occ_path, "direction": "horizontal"}},
        [round((px0 + px1) / 2.0, 2), round(py0 - 8.5, 2)],
        geom.length if is_wide_panel else geom.thickness,
        settings=settings,
        warnings=warnings,
        label="folded_H",
    )
    if d_p1:
        dims_added += 1

    # On wide panels with a 1:2 flange corner detail, dimension the true outer flange height (15 / 20 mm)!
    if flange_detail_view is not None:
        fdx0, fdy0, fdx1, fdy1 = _view_box(sc, flange_detail_view)
        near_end = [p for p in geom.points if (_dot(p, geom.u) - geom.low[0]) < max(40.0, geom.thickness * 2.5)]
        fl_top = max(near_end or geom.points, key=lambda p: _dot(p, geom.n))
        fl_bot = min(near_end or geom.points, key=lambda p: _dot(p, geom.n))
        d_fl = _add_dim_safe(
            sc,
            flange_detail_view,
            {"linear": {"a": {"point": fl_bot, "path": occ_path}, "b": {"point": fl_top, "path": occ_path}, "direction": "vertical"}},
            [round(fdx1 + 8.5, 2), round((fdy0 + fdy1) / 2.0, 2)],
            geom.thickness,
            settings=settings,
            warnings=warnings,
            label="flange_detail_H",
        )
        if d_fl:
            dims_added += 1
    else:
        d_p2 = _add_dim_safe(
            sc,
            prof_view,
            {"overall": {"body": body_name, "path": occ_path, "direction": "vertical"}},
            [max(25.0, round(px0 - 9.5, 2)), round((py0 + py1) / 2.0, 2)],
            geom.thickness if is_wide_panel else geom.width,
            settings=settings,
            text_to_mm=[max(24.0, round(px0 - 12.0, 2)), round(py1 + 5.5, 2)] if (py1 - py0) < 6.0 else None,
            warnings=warnings,
            label="folded_V",
        )
        if d_p2:
            dims_added += 1

    t_dims = round(time.perf_counter() - t_d0, 4)
    return {
        "scale": scale_str,
        "iso_scale": iso_scale,
        "end_scale": prof_scale,
        "flat_blank_mm": (flat_u_len, flat_v_len),
        "views_s": t_views,
        "dims_s": t_dims,
        "dims_added": dims_added,
        "warnings": warnings,
    }
