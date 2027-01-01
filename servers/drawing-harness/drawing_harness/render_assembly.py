"""T13 assembly & sub-assembly overview renderer (no welding symbols) and its BOM rows."""
from __future__ import annotations

import time
from collections import Counter
from typing import Any

from .template_spec import TITLE_H, build_fusion_bom_columns
from .mcp_client import SolidCraftMcpClient

from .part_classifier import _dot, pick_jce_iso_scale, pick_jce_ortho_scale
from .part_rules import DrawingSettings, EmittedSheetLedger, sheet_format_for_assembly
from .sc_helpers import (
    ASSEMBLY_TABLE_ROW_MM,
    _add_dim_safe,
    _call,
    _lift_above_table,
    _set_jce_sheet_meta,
    _view_box,
    _view_inspect,
    add_engineering_note,
    fit_ortho_scale,
    label_view_scale,
    place_shaded_iso,
    table_top_mm,
)


def _draw_assembly_sheet(
    sc: SolidCraftMcpClient,
    *,
    sheet_name: str,
    title_id: str,
    title_desc: str,
    title_sub: str,
    bom_component_id: int | None,
    bom_levels: str,  # "top" or "flat"
    view_source: dict[str, Any] | None,
    bom_items: list[dict[str, Any]],
    all_points: list[list[float]],
    settings: DrawingSettings,
    date_str: str,
    ledger: EmittedSheetLedger,
) -> dict[str, Any]:
    """Render a Master Assembly OR Sub-Assembly overview sheet (zero welding symbols, contiguous 1..N BOM)."""
    t0 = time.perf_counter()
    warnings: list[str] = []
    asm_fmt = sheet_format_for_assembly(len(bom_items), override=settings.assembly_sheet_format if view_source is None else "A4_PORTRAIT")
    ledger.sheet_format = asm_fmt

    if asm_fmt == "A3_LANDSCAPE":
        _call(
            sc,
            "drawing.sheet.set",
            {
                "sheet": sheet_name,
                "size": {"standard": "a3"},
                "orientation": "landscape",
                "margins": {"left_mm": 20.0, "right_mm": 10.0, "top_mm": 10.0, "bottom_mm": 10.0},
            },
        )

    xs = [p[0] for p in all_points] or [0.0, 1000.0]
    ys = [p[1] for p in all_points] or [0.0, 1000.0]
    zs = [p[2] for p in all_points] or [0.0, 1000.0]
    dx, dy, dz = max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)

    spans = sorted([(dx, "x", [1.0, 0.0, 0.0]), (dy, "y", [0.0, 1.0, 0.0]), (dz, "z", [0.0, 0.0, 1.0])], reverse=True)
    ax_long, ax_mid, ax_short = spans[0], spans[1], spans[2]
    max_main_w = 170.0 if asm_fmt == "A3_LANDSCAPE" else 124.0
    max_main_h = 148.0 if asm_fmt == "A3_LANDSCAPE" else 82.0

    main_dir, main_up = ax_short[2], ax_mid[2]
    side_dir, side_up = ax_mid[2], ax_short[2]

    main_scale = pick_jce_ortho_scale(ax_long[0], max_paper_w_mm=max_main_w)
    main_scale, _ = fit_ortho_scale(main_scale, ax_long[0], max_main_w, ax_mid[0], max_main_h)

    iso_scale = pick_jce_iso_scale([dx, dy, dz], max_box_mm=(96.0 if asm_fmt == "A3_LANDSCAPE" else 48.0))

    if asm_fmt == "A3_LANDSCAPE":
        main_at = [114.0, 206.0]
        side_at = [114.0, 62.0]
        iso_at = [320.0, 224.0]
    else:
        main_at = [108.0, 224.0]
        side_at = [108.0, 152.0]
        iso_at = [156.0, 114.0]

    base_extra: dict[str, Any] = {"source": view_source} if view_source is not None else {}

    # 1. Main Plan/Front View
    main_view = _call(
        sc,
        "drawing.view.base",
        {
            "sheet": sheet_name,
            "view": {"direction": main_dir, "up": main_up},
            "scale": main_scale,
            "position_mm": main_at,
            "visual_style": "visible",
            **base_extra,
        },
    )["view"]
    mx0, my0, mx1, my1 = _view_box(sc, main_view)
    if my1 > 260.0:
        main_at = [main_at[0], round(main_at[1] - (my1 - 260.0), 2)]
        _call(sc, "drawing.view.edit", {"view": main_view, "set": {"place": {"at": main_at}}})
        mx0, my0, mx1, my1 = _view_box(sc, main_view)
    ledger.views_created.append("assembly_main")

    # 2. Side / Elevation View aligned below Main View
    if asm_fmt == "A4_PORTRAIT":
        side_at = [108.0, max(126.0, round(my0 - 30.0, 2))]
    side_view = _call(
        sc,
        "drawing.view.base",
        {
            "sheet": sheet_name,
            "view": {"direction": side_dir, "up": side_up},
            "scale": main_scale,
            "position_mm": side_at,
            "visual_style": "visible",
            **base_extra,
        },
    )["view"]
    sx0, sy0, sx1, sy1 = _view_box(sc, side_view)
    if asm_fmt == "A3_LANDSCAPE" and sy0 < 22.0:
        side_at = [side_at[0], round(side_at[1] + (24.0 - sy0), 2)]
        _call(sc, "drawing.view.edit", {"view": side_view, "set": {"place": {"at": side_at}}})
        sx0, sy0, sx1, sy1 = _view_box(sc, side_view)
    elif asm_fmt == "A4_PORTRAIT" and sy1 > my0 - 18.0:
        side_at = [side_at[0], round(side_at[1] - (sy1 - (my0 - 20.0)), 2)]
        _call(sc, "drawing.view.edit", {"view": side_view, "set": {"place": {"at": side_at}}})
        sx0, sy0, sx1, sy1 = _view_box(sc, side_view)
    ledger.views_created.append("assembly_side")

    # 3. Bottom-Up BOM Table docked above 39 mm title block (contiguous 1..N, zero truncated words!)
    # Slightly wider DESCRICAO column (58 mm) so descriptions never clip mid-word
    bom_cols = build_fusion_bom_columns(single_part=False)
    bom_cols[0]["width_mm"] = 14.0  # ITEM
    bom_cols[1]["width_mm"] = 14.0  # QTD
    bom_cols[2]["width_mm"] = 60.0  # DESCRIÇÃO
    bom_cols[3]["width_mm"] = 46.0  # MATERIAL
    bom_cols[4]["width_mm"] = 46.0  # DIMENSÕES
    probe_col = {
        "name": "source",
        "heading": "SRC",
        "width_mm": 40.0,
        "align": "centre",
        "content": [{"field": {"format": {"decimals": None, "unit": None}, "key": "name", "source": "row"}}],
    }

    list_cfg: dict[str, Any] = {"levels": bom_levels}
    if bom_component_id is not None:
        list_cfg["component"] = bom_component_id

    table_id = None
    row_count = 0
    try:
        table_id = _call(
            sc,
            "drawing.table.add",
            {
                "sheet": sheet_name,
                "kind": "parts_list",
                "set": {
                    "heading": "bottom",
                    "row_height_mm": ASSEMBLY_TABLE_ROW_MM,
                    "cap_mm": 2.2,
                    "list": list_cfg,
                    "place": {"anchor": {"corner": "bottom_right", "offset_mm": [0.0, TITLE_H]}},
                    "columns": [*bom_cols, probe_col],
                },
            },
        )["table"]

        def _bom_desc(bi: dict[str, Any]) -> str:
            sid = bi["short_id"]
            if "_" in sid:
                sid = sid.split("_", 1)[1]
            return f"{sid} — {bi['descricao']}"[:29].rstrip()

        overrides: list[dict[str, str]] = []
        for bi in bom_items:
            try:
                _call(
                    sc,
                    "drawing.table.edit",
                    {
                        "table": table_id,
                        "set": {
                            "columns": [*bom_cols, probe_col],
                            "filter": {"text": [{"column": "source", "contains": bi["component_name"]}]},
                        },
                    },
                )
                sub_rows = _call(sc, "drawing.table.inspect", {"table": table_id}).get("rows") or []
                if sub_rows:
                    rk = sub_rows[0]["key"]
                    overrides.extend([
                        {"row": rk, "column": "description", "text": _bom_desc(bi)},
                        {"row": rk, "column": "material", "text": bi["material"][:25]},
                        {"row": rk, "column": "dimensoes", "text": bi["dimensoes"][:25]},
                    ])
            except Exception:
                pass

        # Clear temporary filter (`{}` = empty Filter struct!) and renumber contiguously 1..N BEFORE adding balloons!
        _call(
            sc,
            "drawing.table.edit",
            {
                "table": table_id,
                "set": {
                    "columns": bom_cols,
                    "filter": {},
                    "overrides": overrides,
                },
            },
        )
        try:
            _call(sc, "drawing.parts_list.renumber", {"table": table_id, "order": "item", "start": 1, "step": 1})
        except Exception:
            pass

        # Place monotonic crossing-free balloons around Main View perimeter
        main_info = _view_inspect(sc, main_view)
        ax_vx, ax_vy = main_info["direction"]["x"], main_info["direction"]["y"]
        half_w = (mx1 - mx0) / 2.0
        half_h = (my1 - my0) / 2.0

        projected_items: list[tuple[float, float, dict[str, Any]]] = []
        for bi in bom_items:
            em = bi.get("balloon_edge_mid")
            if em is None:
                continue
            projected_items.append((_dot(em, ax_vx), _dot(em, ax_vy), bi))

        n_total = len(projected_items)
        n_top = min(11 if asm_fmt == "A3_LANDSCAPE" else 6, n_total)
        by_x = sorted(projected_items, key=lambda t: (t[0], -t[1]))
        top_items = by_x[:n_top]
        right_items = sorted(by_x[n_top:], key=lambda t: -t[1])

        balloon_pairs: list[tuple[dict[str, Any], list[float]]] = []
        if len(top_items) == 1:
            balloon_pairs.append((top_items[0][2], [0.0, round(half_h + 15.0, 2)]))
        else:
            span_x_min = -half_w - 4.0
            span_x_max = half_w + 10.0
            for i, (_, _, bi) in enumerate(top_items):
                frac = i / max(len(top_items) - 1, 1)
                bx = span_x_min + frac * (span_x_max - span_x_min)
                balloon_pairs.append((bi, [round(bx, 2), round(half_h + 15.0, 2)]))
        for i, (_, _, bi) in enumerate(right_items):
            by = (half_h + 4.0) - i * 13.5
            balloon_pairs.append((bi, [round(half_w + 16.0, 2), round(by, 2)]))

        for bi, slot_local in balloon_pairs:
            try:
                _call(
                    sc,
                    "drawing.balloon.add",
                    {
                        "view": main_view,
                        "edge": {"point": bi["balloon_edge_mid"], "path": bi["occ_path"]},
                        "at": slot_local,
                        "parts_list": table_id,
                    },
                )
                ledger.balloons_count += 1
            except Exception as exc:
                warnings.append(f"balloon_skip({bi['short_id']}): {exc}")

        final_rows = _call(sc, "drawing.table.inspect", {"table": table_id}).get("rows") or []
        row_count = len(final_rows)
        ledger.table_row_count = row_count
    except Exception as exc:
        warnings.append(f"asm_bom_skip: {exc}")

    # Lift side_view above BOM on A4_PORTRAIT!
    bom_top_y = table_top_mm(row_count, ASSEMBLY_TABLE_ROW_MM) + 8.0
    if asm_fmt == "A4_PORTRAIT":
        if sy0 < bom_top_y + 24.0:
            # Place side view above iso/BOM cleanly
            side_at = [side_at[0], round(max(side_at[1], bom_top_y + 30.0), 2)]
            if side_at[1] + (sy1 - sy0) / 2.0 < my0 - 16.0:
                _call(sc, "drawing.view.edit", {"view": side_view, "set": {"place": {"at": side_at}}})
                sx0, sy0, sx1, sy1 = _view_box(sc, side_view)

    # 4. Shaded Isometric View (high-DPI 600, cleanly above BOM with VIEW-SCL-01 label!)
    if asm_fmt == "A3_LANDSCAPE":
        iso_at = [320.0, max(round(bom_top_y + 42.0, 2), 218.0)]
    else:
        iso_at = [152.0, round(bom_top_y + 22.0, 2)]

    max_x_frame = 406.0 if asm_fmt == "A3_LANDSCAPE" else 194.0
    iso_view, iso_at, (ix0, iy0, ix1, iy1) = place_shaded_iso(
        sc,
        sheet_name=sheet_name,
        scale=iso_scale,
        at_mm=iso_at,
        floor_y=bom_top_y + 4.0,
        source=view_source,
        max_x=max_x_frame,
        clear_to_x=max_x_frame - 2.0,
    )
    if asm_fmt == "A4_PORTRAIT" and iy1 > sy0 - 8.0:
        # Compact iso slightly if needed to keep clean gap below side_view
        avail_h = max(24.0, (sy0 - 10.0) - (bom_top_y + 4.0))
        new_iso = pick_jce_iso_scale([dx, dy, dz], max_box_mm=avail_h * 0.85)
        iso_scale = new_iso
        iso_at = [iso_at[0], round((bom_top_y + 4.0 + sy0 - 10.0) / 2.0, 2)]
        _call(sc, "drawing.view.edit", {"view": iso_view, "set": {"scale": iso_scale, "place": {"at": iso_at}}})
        iso_at = _lift_above_table(sc, iso_view, iso_at, floor_y=bom_top_y + 4.0)
        ix0, iy0, ix1, iy1 = _view_box(sc, iso_view)
    elif asm_fmt == "A3_LANDSCAPE" and iy1 > 276.0:
        avail_h = max(35.0, 274.0 - (bom_top_y + 4.0))
        iso_scale = pick_jce_iso_scale([dx, dy, dz], max_box_mm=avail_h * 0.85)
        iso_at = [iso_at[0], round((bom_top_y + 4.0 + 274.0) / 2.0, 2)]
        _call(sc, "drawing.view.edit", {"view": iso_view, "set": {"scale": iso_scale, "place": {"at": iso_at}}})
        ix0, iy0, ix1, iy1 = _view_box(sc, iso_view)
    ledger.views_created.append("assembly_iso")

    # Caption goes above the iso if >= 9 mm clear of side_view, else to its left.
    if asm_fmt == "A4_PORTRAIT" and (iy1 + 9.0) > sy0:
        lbl_pos = [max(26.0, ix0 - 36.0), round((iy0 + iy1) / 2.0, 2)]
    else:
        lbl_pos = [max(24.0, min(max_x_frame - 38.0, ix0)), round(iy1 + 4.5, 2)]
    label_view_scale(sc, ledger, settings, key="assembly_iso", scale=iso_scale, sheet_scale=main_scale,
                     text=f"ISOMÉTRICA ({iso_scale})", sheet_name=sheet_name, at_mm=lbl_pos, warnings=warnings)

    # 5. Overall assembly envelope dimensions (L, W, H)
    pt_entries: list[tuple[list[float], list[int]]] = []
    for bi in bom_items:
        for p, op in (bi.get("envelope_points") or []):
            pt_entries.append((p, op))

    if pt_entries:
        p_lmin = min(pt_entries, key=lambda x: _dot(x[0], ax_long[2]))
        p_lmax = max(pt_entries, key=lambda x: _dot(x[0], ax_long[2]))
        p_mmin = min(pt_entries, key=lambda x: _dot(x[0], ax_mid[2]))
        p_mmax = max(pt_entries, key=lambda x: _dot(x[0], ax_mid[2]))
        p_smin = min(pt_entries, key=lambda x: _dot(x[0], ax_short[2]))
        p_smax = max(pt_entries, key=lambda x: _dot(x[0], ax_short[2]))

        if _add_dim_safe(
            sc,
            main_view,
            {"linear": {"a": {"point": p_lmin[0], "path": p_lmin[1]}, "b": {"point": p_lmax[0], "path": p_lmax[1]}, "direction": "horizontal"}},
            [round((mx0 + mx1) / 2.0, 2), round(my0 - 9.5, 2)],
            ax_long[0],
            settings=settings,
            warnings=warnings,
            label="asm_overall_L",
        ):
            ledger.overall_dims_count += 1

        if _add_dim_safe(
            sc,
            main_view,
            {"linear": {"a": {"point": p_mmin[0], "path": p_mmin[1]}, "b": {"point": p_mmax[0], "path": p_mmax[1]}, "direction": "vertical"}},
            [max(26.0, round(mx0 - 10.5, 2)), round((my0 + my1) / 2.0, 2)],
            ax_mid[0],
            settings=settings,
            warnings=warnings,
            label="asm_overall_W",
        ):
            ledger.overall_dims_count += 1

        if _add_dim_safe(
            sc,
            side_view,
            {"linear": {"a": {"point": p_smin[0], "path": p_smin[1]}, "b": {"point": p_smax[0], "path": p_smax[1]}, "direction": "vertical"}},
            [max(26.0, round(sx0 - 10.5, 2)), round((sy0 + sy1) / 2.0, 2)],
            ax_short[0],
            settings=settings,
            warnings=warnings,
            label="asm_overall_H",
        ):
            ledger.overall_dims_count += 1

    add_engineering_note(
        sc,
        sheet_name=sheet_name,
        tb=settings.title_block,
        table_top_mm=table_top_mm(row_count, ASSEMBLY_TABLE_ROW_MM),
        ledger=ledger,
        warnings=warnings,
    )

    # Title block (TITLE-01: NO '(QTD: N)')
    title_3lines = f"{title_id}\n{title_desc[:28]}\n{title_sub[:28]}"
    _set_jce_sheet_meta(sc, sheet_name, main_scale, title_3lines, settings.title_block, date_str, shaded_dpi=settings.shaded_dpi)
    ledger.title_block_text = title_3lines
    ledger.material_text = settings.title_block.material_grade or "Aço Estrutural"

    return {
        "sheet_format": asm_fmt,
        "scale": main_scale,
        "iso_scale": iso_scale,
        "envelope_mm": [round(ax_long[0], 1), round(ax_mid[0], 1), round(ax_short[0], 1)],
        "balloons_count": ledger.balloons_count,
        "table_row_count": row_count,
        "warnings": warnings,
        "sheet_total_s": round(time.perf_counter() - t0, 4),
    }


def leaf_bom_entry(
    cn: str,
    part_by_cname: dict[str, dict[str, Any]],
    purchased_by_cname: dict[str, dict[str, Any]],
    occ_path_override: list[int] | None = None,
) -> dict[str, Any] | None:
    """BOM row descriptor for one leaf component (manufactured or purchased)."""
    if cn in part_by_cname:
        p = part_by_cname[cn]
        op = occ_path_override or p["occ_path"]
        return {
            "component_name": cn,
            "short_id": p["meta"]["short_id"],
            "descricao": p["meta"]["descricao"],
            "material": p["material"],
            "dimensoes": p["dimensoes"],
            "occ_path": op,
            "balloon_edge_mid": p["balloon_edge_mid"],
            "envelope_points": [(pt, op) for pt in p["geom"].points[:20]],
        }
    if cn in purchased_by_cname:
        c = purchased_by_cname[cn]
        op = occ_path_override or c["occ_path"]
        return {
            "component_name": cn,
            "short_id": c["short_id"],
            "descricao": c["descricao"],
            "material": c["material"],
            "dimensoes": c["dimensoes"],
            "occ_path": op,
            "balloon_edge_mid": c["balloon_edge_mid"],
            "envelope_points": [],
        }
    return None


def build_master_bom_items(
    master_bom_mode: str,
    *,
    root_cid: int,
    has_subassemblies: bool,
    counts: Counter[str],
    master_top_counts: Counter[str],
    master_top_first: dict[str, tuple[int, list[int], bool]],
    sub_info: dict[int, dict[str, Any]],
    part_by_cname: dict[str, dict[str, Any]],
    purchased_by_cname: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], str, int | None]:
    """Master BOM rows (top-level sub-assemblies or flat leaf parts) plus the table's levels/component."""
    master_bom_items: list[dict[str, Any]] = []
    if master_bom_mode == "subassemblies" and has_subassemblies:
        bom_lvls = "top"
        bom_cid = root_cid
        for cname in sorted(master_top_counts):
            mcid, mpath, is_sub = master_top_first[cname]
            if is_sub:
                srec = sub_info[mcid]
                # Collect points & representative balloon edge from first manufacturing child inside this sub-assembly
                sub_pts: list[tuple[list[float], list[int]]] = []
                rep_edge = None
                rep_path = mpath
                for cn_ch in srec.get("child_cnames") or []:
                    if cn_ch in part_by_cname:
                        pp = part_by_cname[cn_ch]
                        ch_op = srec["child_paths"].get(cn_ch, pp["occ_path"])
                        sub_pts.extend((pt, ch_op) for pt in pp["geom"].points[:12])
                        if rep_edge is None and pp["balloon_edge_mid"] is not None:
                            rep_edge = pp["balloon_edge_mid"]
                            rep_path = ch_op
                env_txt = "Subconjunto"
                if sub_pts:
                    sxs = [p[0][0] for p in sub_pts]
                    sys = [p[0][1] for p in sub_pts]
                    szs = [p[0][2] for p in sub_pts]
                    dims_s = sorted([max(sxs) - min(sxs), max(sys) - min(sys), max(szs) - min(szs)], reverse=True)
                    env_txt = f"{dims_s[0]:.0f}x{dims_s[1]:.0f} mm"
                master_bom_items.append({
                    "component_name": cname,
                    "short_id": srec["meta"]["short_id"],
                    "descricao": srec["meta"]["descricao"],
                    "material": "Subconjunto",
                    "dimensoes": env_txt,
                    "occ_path": rep_path,
                    "balloon_edge_mid": rep_edge,
                    "envelope_points": sub_pts,
                })
            else:
                ent = leaf_bom_entry(cname, part_by_cname, purchased_by_cname, occ_path_override=mpath)
                if ent:
                    master_bom_items.append(ent)
    else:
        bom_lvls = "flat"
        bom_cid = None
        for cname in sorted(counts):
            ent = leaf_bom_entry(cname, part_by_cname, purchased_by_cname)
            if ent:
                master_bom_items.append(ent)
    return master_bom_items, bom_lvls, bom_cid
