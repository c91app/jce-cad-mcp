"""Standard part sheet renderer (T11 / ROUND_BAR / T8 / T2 / T1 / T3) and its parts table."""
from __future__ import annotations

import math
import time
from typing import Any

from .template_spec import TITLE_H, build_fusion_bom_columns
from .mcp_client import SolidCraftMcpClient

from .part_classifier import PartGeometry, _dot, pick_jce_iso_scale, pick_jce_ortho_scale
from .part_rules import DrawingSettings, EmittedSheetLedger, get_rule_contract
from .sc_helpers import (
    PART_TABLE_ROW_MM,
    ViewBox,
    _add_dim_safe,
    _add_view_label,
    _call,
    _lift_above_table,
    _project_pt_to_view_paper,
    _should_show_iso,
    _view_box,
    _view_inspect,
    fit_ortho_scale,
    label_view_scale,
    place_shaded_iso,
)


def _place_acute_miter_angle(
    sc: SolidCraftMcpClient,
    *,
    view_id: str,
    view_info: dict[str, Any],
    geom: PartGeometry,
    occ_path: list[int],
    end_side: str,
    expected_deg: float,
    scale_den: float,
    settings: DrawingSettings,
    warnings: list[str],
) -> bool:
    """Place compact in-wedge acute miter angle (MITER-03) with guaranteed clearance from extension rays."""
    pair = geom.find_miter_edge_pair(end_side)
    if pair is None:
        warnings.append(f"miter_edge_not_found({end_side})")
        return False
    miter_e, long_e = pair

    shared = min(
        (miter_e["start"], miter_e["end"]),
        key=lambda p: min(math.dist(p, long_e["start"]), math.dist(p, long_e["end"])),
    )
    other_m = miter_e["end"] if shared is miter_e["start"] else miter_e["start"]
    other_l = long_e["end"] if math.dist(shared, long_e["start"]) < math.dist(shared, long_e["end"]) else long_e["start"]

    vx, vy = _project_pt_to_view_paper(shared, view_info, geom.points, scale_den)
    mx, my = _project_pt_to_view_paper(other_m, view_info, geom.points, scale_den)
    lx, ly = _project_pt_to_view_paper(other_l, view_info, geom.points, scale_den)

    box = view_info["boundary_mm"]
    fx0, fy0, fx1, fy1 = box["min"][0], box["min"][1], box["max"][0], box["max"][1]

    dm = [mx - vx, my - vy]
    dl = [lx - vx, ly - vy]
    nm = math.hypot(*dm) or 1.0
    nl = math.hypot(*dl) or 1.0
    um = [dm[0] / nm, dm[1] / nm]
    ul = [dl[0] / nl, dl[1] / nl]

    bis_in = [um[0] + ul[0], um[1] + ul[1]]
    bn = math.hypot(*bis_in) or 1.0
    bis_in = [bis_in[0] / bn, bis_in[1] / bn]
    bis_out = [-bis_in[0], -bis_in[1]]

    paper_h = fy1 - fy0
    if paper_h <= 8.0:
        # Thin tube view: compact ~10.5 mm arc inside the acute wedge.
        # Compute exact perpendicular clearance so text NEVER touches the slanted miter ray
        arc_r = 10.5 if expected_deg >= 40.0 else 12.5
        in_line = [round(vx + bis_in[0] * arc_r, 2), round(vy + bis_in[1] * arc_r, 2)]
        # Place text slightly beyond the arc along the exact bisector (staying well inside the angle wedge, never on the ray!)
        text_r = arc_r + 3.2
        tx = vx + bis_in[0] * text_r
        ty = vy + bis_in[1] * text_r
        # Keep >= 4.2 mm outside the thin tube top/bottom edge (TXT-04)
        if bis_in[1] < 0:
            ty = min(ty, fy0 - 4.5)
        else:
            ty = max(ty, fy1 + 4.5)
        # When clamping `ty` vertically pushes text toward the slanted miter ray, shift further inward along `ul`!
        if bis_in[1] > 0:
            tx += ul[0] * (9.5 if expected_deg < 42.0 else 4.5)
        elif expected_deg < 42.0:
            tx += ul[0] * 4.5
        in_text = [round(max(26.0, min(190.0, tx)), 2), round(ty, 2)]
        candidates = [
            (in_line, in_text),
            ([round(vx + bis_out[0] * 9.0, 2), round(vy + bis_out[1] * 9.0, 2)],
             [round(max(26.0, min(190.0, vx + bis_out[0] * 13.0)), 2),
              round(vy + bis_out[1] * 13.0, 2)]),
        ]
    else:
        # Tall zoomed detail view (PORMENOR A): compact exterior wedge cleanly outside part body
        out_line = [round(vx + bis_out[0] * 9.0, 2), round(vy + bis_out[1] * 9.0, 2)]
        out_text = [round(max(26.0, min(190.0, vx + bis_out[0] * 13.5)), 2), round(vy + bis_out[1] * 13.5, 2)]
        candidates = [
            (out_line, out_text),
            ([round(vx + bis_in[0] * 11.0, 2), round(vy + bis_in[1] * 11.0, 2)],
             [round(max(26.0, min(190.0, vx + bis_in[0] * 15.0)), 2),
              round(fy0 - 5.0 if bis_in[1] < 0 else fy1 + 5.0, 2)]),
        ]

    kind = {
        "angle": {
            "a": {"edge": {"point": miter_e["mid"], "path": occ_path}},
            "b": {"edge": {"point": long_e["mid"], "path": occ_path}},
        }
    }
    for line_pt, text_pt in candidates:
        res = _add_dim_safe(
            sc,
            view_id,
            kind,
            line_pt,
            expected_deg,
            settings=settings,
            text_to_mm=text_pt,
            warnings=warnings,
            label=f"miter_{end_side}",
        )
        if res is None:
            continue
        val = float(res.get("value", expected_deg))
        if val <= 90.5:
            return True
        try:
            _call(sc, "drawing.dimension.delete", {"dimension": res["dimension"]})
        except Exception:
            pass
    return False


def _dimension_side_wall_holes(
    sc: SolidCraftMcpClient,
    *,
    view_id: str,
    box: tuple[float, float, float, float],
    geom: PartGeometry,
    occ_path: list[int],
    settings: DrawingSettings,
    ledger: EmittedSheetLedger,
    warnings: list[str],
) -> int:
    """Center marks, u stations, transverse position and Ø for the holes seen square-on in the `side` view."""
    x0, y0, x1, y1 = box
    holes = [h for h in geom.perpendicular_holes if abs(_dot(h["axis"], geom.v)) > 0.5]
    if len(holes) < len(geom.perpendicular_holes):
        warnings.append("side_wall_holes_not_dimensioned: hole axis is not square to the side view")
    if not holes:
        return 0

    def pt_ref(p: list[float]) -> dict[str, Any]:
        return {"point": p, "path": occ_path}

    def dim(kind: dict[str, Any], at: list[float], value: float, label: str, text: list[float] | None = None) -> bool:
        return _add_dim_safe(
            sc, view_id, kind, at, value, settings=settings, text_to_mm=text, warnings=warnings, label=label
        ) is not None

    added = 0
    for h in holes:
        try:
            _call(sc, "drawing.center_mark.add", {"view": view_id, "edge": pt_ref(h["mid"]), "overshoot_mm": 1.8})
            ledger.holes_center_marks_count += 1
        except Exception as exc:
            warnings.append(f"side_hole_cm_skip: {exc}")

    datum = pt_ref(geom.extreme_point(u_max=False, v_max=True, n_max=True))
    stations = {round(h["u"], 1): h for h in holes}
    for i, key in enumerate(sorted(stations)):
        h = stations[key]
        target = {"centre": h["mid"], "path": occ_path}
        kind = {"linear": {"a": datum, "b": target, "direction": "horizontal"}}
        if dim(kind, [round((x0 + x1) / 2.0, 2), round(y1 + 8.0 + 6.5 * i, 2)], h["u"], f"side_hole_u_{i}"):
            added += 1
            ledger.hole_u_positions_dimensioned += 1

    first = stations[min(stations)]
    low = pt_ref(geom.extreme_point(u_max=True, v_max=True, n_max=False))
    kind = {"linear": {"a": low, "b": {"centre": first["mid"], "path": occ_path}, "direction": "vertical"}}
    if dim(kind, [round(min(192.0, x1 + 9.0), 2), round((y0 + y1) / 2.0, 2)], first["n"], "side_hole_pos"):
        added += 1
        ledger.hole_v_positions_dimensioned += 1

    for i, (d, h) in enumerate(sorted({h["d"]: h for h in holes}.items())):
        at = [round(max(28.0, x0 - 10.0 + 22.0 * i), 2), round(y0 - 9.0, 2)]
        if dim({"radial": {"edge": pt_ref(h["mid"]), "diameter": True}}, at, d, "side_hole_dia", text=at):
            added += 1
            ledger.hole_diameter_dimensioned = True
    return added


def _draw_standard_part_sheet(
    sc: SolidCraftMcpClient,
    *,
    sheet_name: str,
    body_name: str,
    occ_path: list[int],
    geom: PartGeometry,
    rule_type: str,
    meta: dict[str, Any],
    settings: DrawingSettings,
    ledger: EmittedSheetLedger,
) -> dict[str, Any]:
    """Place views and rule-driven associative dimensions for T11, ROUND_BAR, T8, T2, T1, T3."""
    t_v0 = time.perf_counter()
    warnings: list[str] = []
    contract = get_rule_contract(rule_type)

    max_w = 144.0 if rule_type in ("T8", "ROUND_BAR", "T11") and geom.length > 800.0 else 130.0
    scale_str = meta.get("scale_override") or pick_jce_ortho_scale(geom.length, max_paper_w_mm=max_w)
    scale_str, s_den = fit_ortho_scale(scale_str, geom.length, max_w, geom.width, 80.0)

    src = {"occurrences": [occ_path]}

    need_detail = False
    if rule_type == "T11" and (geom.holes or geom.cutouts):
        stations = sorted({0.0, *(h["u"] for h in geom.holes), *(c["u_start"] for c in geom.cutouts), *(c["u_end"] for c in geom.cutouts)})
        min_gap_paper = min((b - a) / s_den for a, b in zip(stations, stations[1:])) if len(stations) >= 2 else 99.0
        if min_gap_paper < 6.0 or (geom.width / s_den) < 7.0:
            need_detail = True

    # Suppress redundant zero-dim middle `side` view on T11 tubes (end 1:1 section already defines H×W!)
    # Keep `side` view on plates/bars (`T1`, `T2`, `T8`, `T3`) where it carries thickness `t`!
    # A tube drilled on two perpendicular walls needs it to show the second wall's holes.
    show_side_view = rule_type not in ("ROUND_BAR", "T11") or (
        rule_type == "T11" and bool(geom.perpendicular_holes)
    )

    will_show_iso = _should_show_iso(geom, rule_type, settings)
    two_view_centered = (not will_show_iso) and (not need_detail) and (not show_side_view)

    face_at = [108.0, 254.0 if need_detail else (210.0 if two_view_centered else 226.0)]
    side_at = [108.0, 156.0]

    # View 1: Primary feature-first Face / Longitudinal view (ORIENT-01)
    face_view = _call(
        sc,
        "drawing.view.base",
        {
            "sheet": sheet_name,
            "view": {"direction": [-x for x in geom.n], "up": geom.v},
            "scale": scale_str,
            "position_mm": face_at,
            "visual_style": "visible",
            "source": src,
        },
    )["view"]
    finfo = _view_inspect(sc, face_view)
    fx0, fy0, fx1, fy1 = ViewBox.from_inspect(finfo)
    if fy1 > 266.0:
        face_at = [face_at[0], round(face_at[1] - (fy1 - 266.0), 2)]
        _call(sc, "drawing.view.edit", {"view": face_view, "set": {"place": {"at": face_at}}})
        finfo = _view_inspect(sc, face_view)
        fx0, fy0, fx1, fy1 = ViewBox.from_inspect(finfo)
    ledger.views_created.append("face")

    # View 2: 2nd orthographic thickness view (plates & flat bars only — no empty tube middle views!)
    side_view = None
    sx0 = sy0 = sx1 = sy1 = 0.0
    if show_side_view:
        side_target_y = min(side_at[1], round(fy0 - 34.0, 2))
        side_at = [108.0, max(124.0, side_target_y)]
        side_view = _call(
            sc,
            "drawing.view.base",
            {
                "sheet": sheet_name,
                "view": {"direction": [-x for x in geom.v], "up": [-x for x in geom.n]},
                "scale": scale_str,
                "position_mm": side_at,
                "visual_style": "visible",
                "source": src,
            },
        )["view"]
        sx0, sy0, sx1, sy1 = _view_box(sc, side_view)
        if sy1 > fy0 - 20.0:
            side_at = [side_at[0], round(side_at[1] - (sy1 - (fy0 - 22.0)), 2)]
            _call(sc, "drawing.view.edit", {"view": side_view, "set": {"place": {"at": side_at}}})
            sx0, sy0, sx1, sy1 = _view_box(sc, side_view)
        if need_detail:
            # The detail view takes the lower band: lift `side` to just under the face view's length dims
            stations = len({round(h["u"], 1) for h in geom.perpendicular_holes})
            face_dims = 14.5 if (contract.require_miter_angles_if_present and geom.miter_ends) else 9.0
            top = fy0 - face_dims - 5.0 - (11.0 + 6.5 * max(0, stations - 1))
            side_at = [side_at[0], round(side_at[1] + top - sy1, 2)]
            _call(sc, "drawing.view.edit", {"view": side_view, "set": {"place": {"at": side_at}}})
            sx0, sy0, sx1, sy1 = _view_box(sc, side_view)
        ledger.views_created.append("side")

    # View 3: 1:1 End Cross-Section (T11 & ROUND_BAR) — centered when no Iso sits beside it!
    end_view = None
    end_scale = "1:1" if max(geom.width, geom.thickness) <= 65.0 else pick_jce_ortho_scale(max(geom.width, geom.thickness), max_paper_w_mm=52.0)
    if rule_type in ("T11", "ROUND_BAR"):
        end_at = [108.0, 126.0] if two_view_centered else [66.0, 102.0]
        # Consistent landscape orientation on rectangular tubes: put smaller side vertical (`up`) so wider side (`60`) is horizontal!
        end_up = geom.v if geom.width <= geom.thickness + 0.5 else geom.n
        end_view = _call(
            sc,
            "drawing.view.base",
            {
                "sheet": sheet_name,
                "view": {"direction": [-x for x in geom.u], "up": end_up},
                "scale": end_scale,
                "position_mm": end_at,
                "visual_style": "visible",
                "source": src,
            },
        )["view"]
        end_at = _lift_above_table(sc, end_view, end_at, floor_y=80.0)
        ex0, ey0, ex1, ey1 = _view_box(sc, end_view)
        ledger.views_created.append("end_section")
        # T11 captions above the section; ROUND_BAR captions BELOW the end circle so the radial Ø never overlaps.
        label_text, label_at = (
            (f"SECÇÃO — ESCALA {end_scale}", [max(24.0, ex0 - 2.0), ey1 + 6.0])
            if rule_type == "T11"
            else (f"TOPO — ESCALA {end_scale}", [max(24.0, ex0 - 6.0), ey0 - 7.5])
        )
        label_view_scale(sc, ledger, settings, key="end_section", scale=end_scale, sheet_scale=scale_str,
                         text=label_text, sheet_name=sheet_name, at_mm=label_at, warnings=warnings)

    # Optional View 3B: 1:2 PORMENOR A detail view for crowded drilled/notched tubes
    detail_view = None
    detail_scale_den = 2.0
    if need_detail:
        feat_us = [*(h["u"] for h in geom.holes if h["u"] < geom.length * 0.45),
                   *(c["u_start"] for c in geom.cutouts if c["u_start"] < geom.length * 0.45),
                   *(c["u_end"] for c in geom.cutouts if c["u_end"] < geom.length * 0.45)]
        zone_max_u = max(feat_us) + 22.0 if feat_us else 160.0
        u0, u1 = geom.low[0] - 4.0, geom.low[0] + zone_max_u
        v0, v1 = geom.low[1] - 6.0, geom.high[1] + 6.0
        n_target = geom.high[2]
        axes = finfo["direction"]
        corners_3d = [
            [uu * geom.u[i] + vv * geom.v[i] + n_target * geom.n[i] for i in range(3)]
            for uu in (u0, u1)
            for vv in (v0, v1)
        ]
        xs_d = [_dot(p, axes["x"]) for p in corners_3d]
        ys_d = [_dot(p, axes["y"]) for p in corners_3d]
        detail_at = [110.0, 178.0]
        detail_label: dict[str, Any] = {"words": "PORMENOR", "scale_words": "ESCALA"}
        if side_view is not None:
            # Below `side` (its Ø callout, then this view's own dims); label moved beside the view to save height
            half_w, half_h = (u1 - u0) / (2.0 * detail_scale_den), (v1 - v0) / (2.0 * detail_scale_den)
            detail_at = [round(max(110.0, 88.0 + half_w), 2), round(sy0 - 28.0 - half_h, 2)]
            detail_label["offset"] = [round(47.0 - detail_at[0], 2), 0.0]
        try:
            detail = _call(
                sc,
                "drawing.view.detail",
                {
                    "parent": face_view,
                    "scale": "1:2",
                    "place": {"at": detail_at},
                    "boundary": {
                        "rectangle": {
                            "min": [round(min(xs_d), 2), round(min(ys_d), 2)],
                            "max": [round(max(xs_d), 2), round(max(ys_d), 2)],
                        }
                    },
                },
            )
            detail_view, detail_letter = detail["view"], detail.get("letter") or "A"
            _call(
                sc,
                "drawing.view.edit",
                {"view": detail_view, "set": {"label": detail_label}},
            )
            ledger.views_created.append(f"detail_{detail_letter}")
        except Exception as exc:
            warnings.append(f"detail_view_skip: {exc}")
            detail_view = None

    # View 4: Compact shaded isometric preview (omitted on hairline rods per `slender_iso_mode`)
    iso_scale = None
    if _should_show_iso(geom, rule_type, settings):
        iso_scale = pick_jce_iso_scale(geom.size, max_box_mm=46.0)
        _, _, (ix0, iy0, ix1, iy1) = place_shaded_iso(
            sc, sheet_name=sheet_name, scale=iso_scale, at_mm=[162.0, 100.0], floor_y=76.0, source=src
        )
        ledger.views_created.append("iso")
        label_view_scale(sc, ledger, settings, key="iso", scale=iso_scale, sheet_scale=scale_str,
                         text=f"ISOMÉTRICA ({iso_scale})", sheet_name=sheet_name,
                         at_mm=[max(134.0, ix0 - 6.0), iy0 - 5.5], warnings=warnings)

    t_views = round(time.perf_counter() - t_v0, 4)

    # ==========================================================================
    # RULE-DRIVEN ASSOCIATIVE DIMENSIONS
    # ==========================================================================
    t_d0 = time.perf_counter()
    dims_added = 0

    def pt_ref(p: list[float]) -> dict[str, Any]:
        return {"point": p, "path": occ_path}

    # 1. Overall outer length on Face view
    l_offset = 14.5 if (contract.require_miter_angles_if_present and geom.miter_ends) else 9.0
    if _add_dim_safe(
        sc,
        face_view,
        {"overall": {"body": body_name, "path": occ_path, "direction": "horizontal"}},
        [face_at[0], round(fy0 - l_offset, 2)],
        geom.length,
        settings=settings,
        warnings=warnings,
        label="face_overall_L",
    ):
        dims_added += 1
        ledger.overall_dims_count += 1

    # 2. ROUND_BAR: center mark + external radial Ø{D} via edge["mid"] (M1)
    if rule_type == "ROUND_BAR" and geom.bar_diameter_mm is not None and end_view is not None:
        ex0, ey0, ex1, ey1 = _view_box(sc, end_view)
        if geom.full_circles:
            cap_edge = max(geom.full_circles, key=lambda item: _dot(item[1], geom.u))[0]
            try:
                _call(
                    sc,
                    "drawing.center_mark.add",
                    {"view": end_view, "edge": pt_ref(cap_edge["mid"]), "overshoot_mm": 2.5},
                )
                ledger.bar_center_mark_present = True
            except Exception as exc:
                warnings.append(f"bar_cm_skip: {exc}")
            ext_txt = [round(ex1 + 10.0, 2), round(ey1 + 4.0, 2)]
            if _add_dim_safe(
                sc,
                end_view,
                {"radial": {"edge": pt_ref(cap_edge["mid"]), "diameter": True}},
                ext_txt,
                geom.bar_diameter_mm,
                settings=settings,
                text_to_mm=ext_txt,
                warnings=warnings,
                label="bar_radial_dia",
            ):
                dims_added += 1
                ledger.radial_bar_diameter_dimensioned = True
    elif rule_type != "T11":
        w_x = max(26.0, round(fx0 - 10.0, 2))
        if _add_dim_safe(
            sc,
            face_view,
            {"overall": {"body": body_name, "path": occ_path, "direction": "vertical"}},
            [w_x, round((fy0 + fy1) / 2.0, 2)],
            geom.width,
            settings=settings,
            warnings=warnings,
            label="face_overall_W",
        ):
            dims_added += 1
            ledger.overall_dims_count += 1

    # 3. Cross-section / thickness dims
    if rule_type == "T11" and end_view is not None:
        ex0, ey0, ex1, ey1 = _view_box(sc, end_view)
        a_big, b_small = sorted((geom.width, geom.thickness), reverse=True)
        d1 = _add_dim_safe(
            sc,
            end_view,
            {"overall": {"body": body_name, "path": occ_path, "direction": "horizontal"}},
            [round((ex0 + ex1) / 2.0, 2), round(ey0 - 8.5, 2)],
            a_big,
            settings=settings,
            warnings=warnings,
            label="tube_end_W",
        )
        d2 = _add_dim_safe(
            sc,
            end_view,
            {"overall": {"body": body_name, "path": occ_path, "direction": "vertical"}},
            [max(25.0, round(ex0 - 9.0, 2)), round((ey0 + ey1) / 2.0, 2)],
            b_small,
            settings=settings,
            warnings=warnings,
            label="tube_end_H",
        )
        if d1:
            dims_added += 1
            ledger.section_dims_count += 1
        if d2:
            dims_added += 1
            ledger.section_dims_count += 1
    elif rule_type != "ROUND_BAR" and side_view is not None:
        t_x = min(192.0, round(sx1 + 9.0, 2))
        t_text = [min(190.0, round(sx1 + 14.0, 2)), round(sy1 + 5.5, 2)] if (sy1 - sy0) < 6.0 else None
        if _add_dim_safe(
            sc,
            side_view,
            {"overall": {"body": body_name, "path": occ_path, "direction": "vertical"}},
            [t_x, round((sy0 + sy1) / 2.0, 2)],
            geom.thickness,
            settings=settings,
            text_to_mm=t_text,
            warnings=warnings,
            label="side_thickness",
        ):
            dims_added += 1
            ledger.overall_dims_count += 1

    # 4. Mitered / angled tube ends (MITER-03 compact in-wedge!)
    if contract.require_miter_angles_if_present and geom.miter_ends:
        if contract.require_inner_length_if_mitered and geom.inner_length_mm is not None and geom.inner_length_mm < geom.length - 1.0:
            short_edge = geom.find_short_longitudinal_edge()
            if short_edge is not None:
                if _add_dim_safe(
                    sc,
                    face_view,
                    {"length": {"edge": pt_ref(short_edge["mid"])}},
                    [face_at[0], round(fy1 + 13.5, 2)],
                    float(short_edge["length"]),
                    settings=settings,
                    warnings=warnings,
                    label="tube_inner_L",
                ):
                    dims_added += 1
                    ledger.inner_length_dimensioned = True

        for m in geom.miter_ends:
            use_detail_for_miter = (detail_view is not None and m["end_side"] == "start")
            target_v = detail_view if use_detail_for_miter else face_view
            target_info = _view_inspect(sc, detail_view) if use_detail_for_miter else finfo
            target_den = detail_scale_den if use_detail_for_miter else float(s_den)
            if _place_acute_miter_angle(
                sc,
                view_id=target_v,
                view_info=target_info,
                geom=geom,
                occ_path=occ_path,
                end_side=m["end_side"],
                expected_deg=m["cut_angle_deg"],
                scale_den=target_den,
                settings=settings,
                warnings=warnings,
            ):
                dims_added += 1
                ledger.miter_angles_dimensioned += 1

    # 5. Holes & Rectangular Cutouts
    feat_view = detail_view if detail_view is not None else face_view
    feat_den = detail_scale_den if detail_view is not None else float(s_den)
    fbx0, fby0, fbx1, fby1 = _view_box(sc, feat_view)
    feat_at_x = round((fbx0 + fbx1) / 2.0, 2)

    if geom.holes and contract.require_hole_dims_if_present:
        target_holes = (
            [h for h in geom.holes if h["u"] < geom.length * 0.45]
            if detail_view is not None
            else geom.holes
        )
        if not target_holes:
            target_holes = geom.holes[:2]

        for h in target_holes:
            try:
                _call(
                    sc,
                    "drawing.center_mark.add",
                    {"view": feat_view, "edge": pt_ref(h["mid"]), "overshoot_mm": 1.8},
                )
                ledger.holes_center_marks_count += 1
            except Exception:
                pass

        u_groups: dict[float, dict[str, Any]] = {}
        for h in target_holes:
            u_groups.setdefault(round(h["u"], 1), h)
        ordered_holes = [u_groups[k] for k in sorted(u_groups)]

        c_start = geom.extreme_point(u_max=False, v_max=True, n_max=True)
        c_end = geom.extreme_point(u_max=True, v_max=True, n_max=True)
        prev_ref = pt_ref(c_start)
        prev_u = 0.0
        for idx, h in enumerate(ordered_holes[:6]):
            here_ref = {"centre": h["mid"], "path": occ_path}
            span = h["u"] - prev_u
            paper_span = span / feat_den
            y_line = round(fby1 + (8.0 if idx % 2 == 0 else 14.5), 2)
            text_pt = [max(25.0, round(fbx0 - 6.0, 2)), round(y_line + 1.5, 2)] if (idx == 0 and paper_span < 9.0) else None
            if _add_dim_safe(
                sc,
                feat_view,
                {"linear": {"a": prev_ref, "b": here_ref, "direction": "horizontal"}},
                [feat_at_x, y_line],
                span,
                settings=settings,
                text_to_mm=text_pt,
                warnings=warnings,
                label=f"hole_u_{idx}",
            ):
                dims_added += 1
                ledger.hole_u_positions_dimensioned += 1
            prev_ref, prev_u = here_ref, h["u"]

        if detail_view is None and (geom.length - prev_u) > 1.0:
            last_span = geom.length - prev_u
            paper_last = last_span / feat_den
            text_pt = [min(191.0, round(fbx1 + 6.0, 2)), round(fby1 + 9.5, 2)] if paper_last < 9.0 else None
            if _add_dim_safe(
                sc,
                feat_view,
                {"linear": {"a": prev_ref, "b": pt_ref(c_end), "direction": "horizontal"}},
                [feat_at_x, round(fby1 + 8.0, 2)],
                last_span,
                settings=settings,
                text_to_mm=text_pt,
                warnings=warnings,
                label="hole_u_end",
            ):
                dims_added += 1
                ledger.hole_u_positions_dimensioned += 1

        first_h = ordered_holes[0]
        last_h = ordered_holes[-1]
        c_bot_near = (
            geom.extreme_point(u_max=True, v_max=False, n_max=True)
            if detail_view is None
            else min(
                geom.points,
                key=lambda p: (
                    (_dot(p, geom.v) - geom.low[1]) ** 2 * 10.0
                    + (_dot(p, geom.n) - geom.high[2]) ** 2 * 10.0
                    + abs(_dot(p, geom.u) - (geom.low[0] + last_h["u"]))
                ),
            )
        )
        if _add_dim_safe(
            sc,
            feat_view,
            {"linear": {"a": pt_ref(c_bot_near), "b": {"centre": last_h["mid"], "path": occ_path}, "direction": "vertical"}},
            [min(192.0, round(fbx1 + 9.0, 2)), round((fby0 + fby1) / 2.0, 2)],
            last_h["v"],
            settings=settings,
            warnings=warnings,
            label="hole_v_pos",
        ):
            dims_added += 1
            ledger.hole_v_positions_dimensioned += 1

        # External hole diameter callout (NO count prefix per DIM-04; routed cleanly away from linear dims!)
        dia_pt = (
            [min(190.0, round(fbx1 + 12.0, 2)), round(fby0 - 7.5, 2)]
            if detail_view is not None
            else [max(28.0, round(fbx0 - 10.0, 2)), round(fby0 - 14.0, 2)]
        )
        if _add_dim_safe(
            sc,
            feat_view,
            {"radial": {"edge": pt_ref(last_h["mid"] if detail_view is not None else first_h["mid"]), "diameter": True}},
            dia_pt,
            first_h["d"],
            settings=settings,
            text_to_mm=dia_pt,
            warnings=warnings,
            label="hole_dia",
        ):
            dims_added += 1
            ledger.hole_diameter_dimensioned = True

    # 5B. Perpendicular-wall holes, dimensioned on the second longitudinal view that shows them
    if side_view is not None and geom.perpendicular_holes and contract.require_hole_dims_if_present:
        dims_added += _dimension_side_wall_holes(
            sc,
            view_id=side_view,
            box=(sx0, sy0, sx1, sy1),
            geom=geom,
            occ_path=occ_path,
            settings=settings,
            ledger=ledger,
            warnings=warnings,
        )

    # 6. Rectangular Cutouts (length, width, u-position AND vertical v-position + symmetry note!)
    if geom.cutouts and contract.require_cutout_dims_if_present:
        c0 = geom.cutouts[0]
        c_start = geom.extreme_point(u_max=False, v_max=False, n_max=True)
        ok_len = _add_dim_safe(
            sc,
            feat_view,
            {"linear": {"a": pt_ref(c0["p_bl"]), "b": pt_ref(c0["p_br"]), "direction": "horizontal"}},
            [feat_at_x, round(fby0 - 8.5, 2)],
            c0["length_u"],
            settings=settings,
            warnings=warnings,
            label="cutout_L",
        )
        ok_pos = _add_dim_safe(
            sc,
            feat_view,
            {"linear": {"a": pt_ref(c_start), "b": pt_ref(c0["p_bl"]), "direction": "horizontal"}},
            [feat_at_x, round(fby0 - 19.5, 2)],
            c0["u_start"],
            settings=settings,
            warnings=warnings,
            label="cutout_u_pos",
        )
        ok_w = _add_dim_safe(
            sc,
            feat_view,
            {"linear": {"a": pt_ref(c0["p_bl"]), "b": pt_ref(c0["p_tl"]), "direction": "vertical"}},
            [max(25.0, round(fbx0 - 10.0, 2)), round((fby0 + fby1) / 2.0, 2)],
            c0["width_v"],
            settings=settings,
            warnings=warnings,
            label="cutout_W",
        )
        # Vertical offset from top tube edge down to cutout top edge (clearly above 26, zero clash with 45° below!)
        c_top = geom.extreme_point(u_max=False, v_max=True, n_max=True)
        top_v_gap = round(geom.width - c0["v_end"], 2)
        ok_v = _add_dim_safe(
            sc,
            feat_view,
            {"linear": {"a": pt_ref(c_top), "b": pt_ref(c0["p_tl"]), "direction": "vertical"}},
            [max(25.0, round(fbx0 - 10.0, 2)), round(fby1 - 2.0, 2)],
            top_v_gap,
            settings=settings,
            text_to_mm=[max(25.0, round(fbx0 - 11.5, 2)), round(fby1 + 4.5, 2)],
            warnings=warnings,
            label="cutout_v_pos",
        )
        if ok_len and ok_w:
            dims_added += int(bool(ok_len)) + int(bool(ok_pos)) + int(bool(ok_w)) + int(bool(ok_v))
            ledger.cutouts_dimensioned_count += 1

        # Add symmetry & wall-face note when features repeat at the far end of the tube
        if detail_view is not None and (len(geom.cutouts) >= 2 or len(geom.holes) >= 4):
            sym_note = f"NOTA: PORMENOR {detail_letter} SIMÉTRICO NO OUTRO TOPO (1 FACE)."
            # With `side` on the sheet the detail sits low, over the end section's band: note goes above the face view
            note_y = round(fy1 + 15.0 if side_view is not None else fby0 - 28.0, 2)
            _add_view_label(sc, sheet_name=sheet_name, text=sym_note, at_mm=[26.0, note_y], cap_mm=2.2, warnings=warnings)
            ledger.notes.append(sym_note)

    t_dims = round(time.perf_counter() - t_d0, 4)
    return {
        "scale": scale_str,
        "iso_scale": iso_scale,
        "end_scale": end_scale if end_view else None,
        "detail_scale": "1:2" if detail_view else None,
        "views_s": t_views,
        "dims_s": t_dims,
        "dims_added": dims_added,
        "warnings": warnings,
    }


def add_single_part_table(
    sc: SolidCraftMcpClient,
    *,
    sheet_name: str,
    part: dict[str, Any],
    ledger: EmittedSheetLedger,
    warnings: list[str],
) -> bool:
    """Dock the bottom-up one-row JCE parts table above the title block."""
    columns_single = build_fusion_bom_columns(single_part=True)
    probe_col = {
        "name": "source",
        "heading": "SRC",
        "width_mm": 30.0,
        "align": "centre",
        "content": [{"field": {"format": {"decimals": None, "unit": None}, "key": "name", "source": "row"}}],
    }
    table_ok = False
    try:
        tbl_id = _call(
            sc,
            "drawing.table.add",
            {
                "sheet": sheet_name,
                "kind": "parts_list",
                "set": {
                    "heading": "bottom",
                    "row_height_mm": PART_TABLE_ROW_MM,
                    "cap_mm": 2.4,
                    "place": {"anchor": {"corner": "bottom_right", "offset_mm": [0.0, TITLE_H]}},
                    "columns": [*columns_single, probe_col],
                    "filter": {"text": [{"column": "source", "contains": part["component_name"]}]},
                },
            },
        )["table"]
        rows = _call(sc, "drawing.table.inspect", {"table": tbl_id}).get("rows") or []
        if rows:
            row_key = rows[0]["key"]
            cells = {
                "item": part["meta"]["short_id"],
                "quantity": str(part["qty"]),
                "description": part["meta"]["descricao"][:28],
                "material": part["material"],
                "dimensoes": part["dimensoes"],
            }
            _call(
                sc,
                "drawing.table.edit",
                {
                    "table": tbl_id,
                    "set": {
                        "columns": columns_single,
                        "overrides": [{"row": row_key, "column": c, "text": t} for c, t in cells.items()],
                        "filter": {"text": [{"column": "item", "contains": part["meta"]["short_id"]}]},
                    },
                },
            )
            table_ok = True
            ledger.table_row_count = 1
    except Exception as exc:
        warnings.append(f"table_skip: {exc}")
    return table_ok
