"""Generic multi-sheet SolidCraft 2D Assembly Drawing Engine.

Orchestrator only: sheets are rendered by `render_part`, `render_bent` and `render_assembly`
on the primitives in `sc_helpers`. Zero hardcoded part names. Opens ANY `.step` or `.sc` file in SolidCraft headless CLI:
  1. Accepts configurable `DrawingSettings` (decimals, master BOM mode, sub-assemblies,
     nesting cut list, shaded DPI=600, view scale labels, slender Iso guard, future Title Block metadata).
  2. Deletes non-steel site/concrete `CMP` components (e.g. `Base_Betao`) via `component.delete`
     on the working `.sc` copy so BOM numbering is 100% contiguous `1..N` with zero gaps.
  3. Inspects 3D `body_topology` for ALL manufacturing parts BEFORE any `sheet.recognize`.
  4. Auto-discovers nested sub-assemblies (`CN100`, `CN200`, `CN300`, `CN400`, etc.) and orders sheets:
       - Sheet 01: Master Assembly Overview (`T13`, no welding symbols)
       - For each Sub-Assembly: Sub-Assembly Overview (`T13`, `A4_PORTRAIT`, 3-5 BOM rows) -> its parts
       - Direct top-level parts
  5. Enforces every hardcoded rule in `part_rules.py` + Gate A (`completeness.py`) + Gate B (`rules.toml`):
       - `TITLE-01`: zero `(QTD: N)` in title block on ALL sheets
       - `VIEW-SCL-01`: Portuguese scale labels on every secondary view differing from Title Block scale
       - `MITER-03`: compact in-wedge acute miter angles with collision-free text clearance
       - `T9` (Chapa of ANY thickness): horizontal flat pattern + bend lines + bend note + `1:2` flange
         corner detail on wide panels + thickness on folded L-profiles
       - `T11`: feature-first `ORIENT-01`, consistent horizontal `60×40` section, per-sheet `PORMENOR A`
         with vertical cutout dim + `SIMÉTRICO NO OUTRO TOPO` note, no empty middle view on plain tubes
       - `ROUND_BAR`: `Varão Maciço ØD mm` + center mark + external radial `⌀D` via `edge["mid"]`
  6. Exports `<job>_nesting_bom.csv` + `<job>_cut_list_summary.{json,md}`.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Any

from .template_spec import BUNDLE_ROOT, FUSION_LINE_COLOURS, TEMPLATE_PATH
from .mcp_client import SolidCraftMcpClient

from .completeness import evaluate_pack_completeness
from .models import sanitize_job_name
from .nesting_export import export_nesting_and_cut_list
from .part_classifier import (
    PartGeometry,
    PartMetadataProvider,
    StepAndSidecarProvider,
    classify_part_rule,
    format_dimensions_text,
    infer_default_material,
    is_site_reference_component,
)
from .part_rules import (
    BendFeature,
    DrawingSettings,
    EmittedSheetLedger,
    PartGeometryFacts,
)
from .render_assembly import _draw_assembly_sheet, build_master_bom_items, leaf_bom_entry
from .render_bent import _draw_bent_sheet
from .render_part import _draw_standard_part_sheet, add_single_part_table
from .runner import DEFAULT_EXPORTS_DIR, DEFAULT_LOG_PATH, append_log
from .sc_helpers import (
    PART_TABLE_ROW_MM,
    _call,
    _outline_points_from_flat,
    _set_jce_sheet_meta,
    add_engineering_note,
    check_duplicate_instance_transforms,
    resolve_solidcraft_cli,
    table_top_mm,
)
from .verifier import release_pdf


# ==============================================================================
# MAIN GENERIC PIPELINE ENTRYPOINT
# ==============================================================================


def build_step_assembly_drawings(
    step_path: str | Path,
    *,
    out_dir: str | Path | None = None,
    sidecar_path: str | Path | None = None,
    provider: PartMetadataProvider | None = None,
    settings: DrawingSettings | None = None,
    author: str | None = None,
    max_parts: int | None = None,
    render_sheet_pngs: bool = True,
    cli_exe: str | Path | None = None,
    log_path: str | Path | None = DEFAULT_LOG_PATH,
) -> dict[str, Any]:
    """Run the complete generic STEP -> multi-sheet JCE PDF -> Gate A + Gate B -> Nesting -> PNG pipeline."""
    t_total0 = time.perf_counter()
    step = Path(step_path).resolve()
    if not step.exists():
        raise FileNotFoundError(f"STEP/SC file not found: {step}")

    cli = resolve_solidcraft_cli(cli_exe)
    if cli is None:
        raise FileNotFoundError("solidcraft-cli binary not found; install SolidCraft or add it to PATH.")

    cfg = settings or DrawingSettings()
    if author:
        cfg.title_block.created_by = author

    job_name = sanitize_job_name(step.stem)
    work_dir = Path(out_dir).resolve() if out_dir else (DEFAULT_EXPORTS_DIR / job_name).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    meta_provider = provider or StepAndSidecarProvider(sidecar_path=sidecar_path)
    date_str = dt.date.today().strftime("%d/%m/%Y")

    perf: dict[str, Any] = {
        "job_name": job_name,
        "source_path": str(step),
        "out_dir": str(work_dir),
        "ts": datetime_now_iso(),
        "settings": cfg.to_dict(),
        "stages_s": {},
        "subassemblies": [],
        "parts": [],
        "skipped_parts": [],
        "removed_site_components": [],
    }

    extra_args = ["mcp"]
    for d in {BUNDLE_ROOT.resolve(), step.parent, work_dir}:
        extra_args += ["--allow-path", str(d)]

    t0 = time.perf_counter()
    with SolidCraftMcpClient(cli, extra_args=extra_args) as sc:
        perf["stages_s"]["cli_startup_s"] = round(time.perf_counter() - t0, 4)

        t0 = time.perf_counter()
        _call(sc, "doc.open", {"path": str(step)})
        perf["stages_s"]["doc_open_s"] = round(time.perf_counter() - t0, 4)

        # 1. Inspect component tree & delete site/concrete CMP components cleanly BEFORE BOM/drawing
        t0 = time.perf_counter()
        clist = _call(sc, "component.list", {})
        # Pre-flight: refuse a corrupt STEP (stacked instances) before anything is drawn
        check_duplicate_instance_transforms(clist.get("components") or [])
        comps = {c["id"]: c for c in (clist.get("components") or [])}

        # Identify site-reference CMP components to delete from working copy
        for cid, comp in list(comps.items()):
            if cid == 0:
                continue
            cname = comp["name"].split(":")[0].strip()
            meta = meta_provider.get_metadata(cname)
            if meta.get("wbs_type") == "CMP" and is_site_reference_component(cname, meta):
                try:
                    _call(sc, "component.delete", {"component": cid})
                    perf["removed_site_components"].append({"id": cid, "name": cname})
                except Exception:
                    if comp.get("bodies"):
                        _call(sc, "solid.remove", {"bodies": list(comp["bodies"])})
                        perf["removed_site_components"].append({"id": cid, "name": cname, "fallback": "solid.remove"})

        # Refresh component.list after site-reference deletion
        clist = _call(sc, "component.list", {})
        comps = {c["id"]: c for c in (clist.get("components") or [])}

        # Determine effective root assembly (unwrap single-child STEP wrapper `[0] -> [1]`)
        root_cid = 0
        root_path: list[int] = []
        root_kids = comps.get(0, {}).get("children") or []
        if len(root_kids) == 1 and not comps.get(0, {}).get("bodies"):
            cand = comps[root_kids[0]["component"]]
            if cand.get("children"):
                root_cid = root_kids[0]["component"]
                root_path = [root_kids[0]["id"]]

        # Discover sub-assemblies (direct children of root_cid that themselves have children) & leaf parts
        counts: Counter[str] = Counter()
        first_leaf: dict[str, tuple[int, list[int], list[str]]] = {}
        leaf_parent_sub: dict[str, str | None] = {}
        sub_order: list[int] = []
        sub_info: dict[int, dict[str, Any]] = {}
        master_top_counts: Counter[str] = Counter()
        master_top_first: dict[str, tuple[int, list[int], bool]] = {}

        def _walk_leaves(cid: int, path: list[int], parent_sub_name: str | None) -> None:
            comp = comps[cid]
            children = comp.get("children") or []
            if not children:
                cname = comp["name"].split(":")[0].strip()
                counts[cname] += 1
                bods = list(comp.get("bodies") or [])
                first_leaf.setdefault(cname, (cid, path, bods))
                leaf_parent_sub.setdefault(cname, parent_sub_name)
                return
            for ch in children:
                _walk_leaves(ch["component"], path + [ch["id"]], parent_sub_name)

        for ch in comps.get(root_cid, {}).get("children") or []:
            child_cid = ch["component"]
            child_comp = comps[child_cid]
            child_name = child_comp["name"].split(":")[0].strip()
            ch_path = root_path + [ch["id"]]
            is_sub = bool(child_comp.get("children"))
            master_top_counts[child_name] += 1
            master_top_first.setdefault(child_name, (child_cid, ch_path, is_sub))
            if is_sub:
                if child_cid not in sub_info:
                    sub_order.append(child_cid)
                    sub_info[child_cid] = {
                        "cid": child_cid,
                        "component_name": child_name,
                        "occ_path": ch_path,
                        "meta": meta_provider.get_metadata(child_name),
                        "direct_children": [],
                    }
                _walk_leaves(child_cid, ch_path, child_name)
            else:
                _walk_leaves(child_cid, ch_path, None)

        # Single-part STEP fallback
        if not counts and comps.get(0, {}).get("bodies"):
            root_bodies = list(comps[0]["bodies"])
            counts[job_name] = 1
            first_leaf[job_name] = (0, [], root_bodies)
            leaf_parent_sub[job_name] = None
        perf["stages_s"]["component_list_s"] = round(time.perf_counter() - t0, 4)

        t0 = time.perf_counter()
        design_sc = work_dir / f"{job_name}.sc"
        design_sc.unlink(missing_ok=True)
        _call(sc, "file.save", {"path": str(design_sc)})
        perf["stages_s"]["save_sc_s"] = round(time.perf_counter() - t0, 4)

        # 2. Inspect body_topology for ALL leaf parts BEFORE any sheet.recognize
        t_cls_total = time.perf_counter()
        part_by_cname: dict[str, dict[str, Any]] = {}
        purchased_items: list[dict[str, Any]] = []
        all_steel_points: list[list[float]] = []

        for cname in sorted(counts):
            qty = counts[cname]
            cid, occ_path, bodies = first_leaf[cname]
            t_p0 = time.perf_counter()
            meta = meta_provider.get_metadata(cname)
            geom = None
            t_topo = 0.0
            balloon_edge_mid: list[float] | None = None

            if bodies:
                if len(bodies) == 1 and meta.get("wbs_type") != "CMP" and not meta.get("skip"):
                    t_tp0 = time.perf_counter()
                    raw = sc.call_tool("body_topology", {"body": bodies[0]})
                    topo = json.JSONDecoder().raw_decode(raw["content"][0]["text"])[0]
                    geom = PartGeometry(topo)
                    t_topo = round(time.perf_counter() - t_tp0, 4)
                    all_steel_points.extend(geom.points[:24])
                    straight = [
                        e for e in geom.edges
                        if e.get("length", 0.0) > 2.0
                        and math.dist(e["mid"], [(a + b) / 2.0 for a, b in zip(e["start"], e["end"])]) < 1e-2
                    ]
                    if straight:
                        balloon_edge_mid = max(straight, key=lambda e: float(e["length"]))["mid"]
                    elif geom.edges:
                        balloon_edge_mid = geom.edges[0]["mid"]
                else:
                    try:
                        raw = sc.call_tool("body_topology", {"body": bodies[0]})
                        topo = json.JSONDecoder().raw_decode(raw["content"][0]["text"])[0]
                        edges = topo.get("edges") or []
                        if edges:
                            balloon_edge_mid = max(edges, key=lambda e: float(e.get("length", 0.0)))["mid"]
                    except Exception:
                        pass

            cls = classify_part_rule(cname, geom, meta, body_count=len(bodies))
            t_cls = round(time.perf_counter() - t_p0, 4)

            if cls["rule_type"] == "SKIP_CMP" or geom is None:
                skip_rec = {
                    "component_name": cname,
                    "short_id": meta["short_id"],
                    "descricao": meta["descricao"],
                    "qty": qty,
                    "rule_type": cls["rule_type"],
                    "reason": cls["reason"],
                    "body_count": len(bodies),
                    "material": meta.get("material") or "Comercial (CMP)",
                    "dimensoes": "-",
                    "occ_path": occ_path,
                    "balloon_edge_mid": balloon_edge_mid,
                    "parent_subassembly": leaf_parent_sub.get(cname),
                }
                perf["skipped_parts"].append({k: v for k, v in skip_rec.items() if k not in ("occ_path", "balloon_edge_mid")})
                purchased_items.append(skip_rec)
                continue

            material_txt = meta.get("material") or infer_default_material(geom, cls["rule_type"], meta.get("wbs_type"))
            dims_txt = format_dimensions_text(geom, cls["rule_type"])
            part_by_cname[cname] = {
                "component_name": cname,
                "body_name": bodies[0],
                "occ_path": occ_path,
                "qty": qty,
                "meta": meta,
                "geom": geom,
                "rule_type": cls["rule_type"],
                "confidence": cls["confidence"],
                "reason": cls["reason"],
                "material": material_txt,
                "dimensoes": dims_txt,
                "topology_s": t_topo,
                "classify_s": t_cls,
                "balloon_edge_mid": balloon_edge_mid,
                "flat_data": None,
                "flat_blank_mm": None,
                "parent_subassembly": leaf_parent_sub.get(cname),
            }

        perf["stages_s"]["inspect_and_classify_all_s"] = round(time.perf_counter() - t_cls_total, 4)
        if not part_by_cname:
            raise RuntimeError(f"No drawable manufacturing leaf parts found in {step.name}")

        # 3. Sheet-metal recognition for ALL T9 bent sheets of ANY thickness BEFORE drawing creation!
        # Also updates `part["dimensoes"]` to exact flat-blank size right now so Sheet 01 BOM == Part Sheet!
        t0 = time.perf_counter()
        created_sm_rules: set[str] = set()
        sm_recognized_count = 0
        for part in part_by_cname.values():
            if part["rule_type"] != "T9":
                continue
            g: PartGeometry = part["geom"]
            t_mm = round(g.wall_thickness_mm or g.thickness, 2)
            r_in = round(g.bends[0].inner_radius_mm, 2) if g.bends else t_mm
            rule_key = f"Chapa_{t_mm:g}mm_R{r_in:g}"
            try:
                if rule_key not in created_sm_rules:
                    _call(sc, "sheet.recognize", {"body": part["body_name"], "new_rule": rule_key})
                    created_sm_rules.add(rule_key)
                else:
                    _call(sc, "sheet.recognize", {"body": part["body_name"], "rule": rule_key})
                flat_data = _call(sc, "sheet.flat_pattern", {"body": part["body_name"]})
                part["flat_data"] = flat_data
                pts = _outline_points_from_flat(flat_data)
                if pts:
                    bw = round(max(p[0] for p in pts) - min(p[0] for p in pts), 2)
                    bh = round(max(p[1] for p in pts) - min(p[1] for p in pts), 2)
                    part["flat_blank_mm"] = (bw, bh)
                    part["dimensoes"] = format_dimensions_text(g, "T9", flat_blank_mm=(bw, bh))
                rec_bends = []
                for bi, b in enumerate(flat_data.get("bends") or [], start=1):
                    r_b = round(float(b.get("radius", r_in)), 2)
                    rec_bends.append(
                        BendFeature(
                            index=bi,
                            angle_deg=round(float(b.get("angle_deg", 90.0)), 1),
                            inner_radius_mm=r_b,
                            outer_radius_mm=round(r_b + t_mm, 2),
                            direction=str(b.get("direction", "down")).lower(),
                        )
                    )
                if rec_bends:
                    g.bends = rec_bends
                sm_recognized_count += 1
            except Exception as exc:
                part["sheet_recognize_error"] = str(exc)

        if sm_recognized_count > 0:
            _call(sc, "file.save", {"path": str(design_sc)})
        perf["stages_s"]["sheet_recognize_all_s"] = round(time.perf_counter() - t0, 4)

        # 4. Build Industry-Ordered Sheet Plan:
        #    Sheet 01 (Master Assembly) -> [Sub-Assembly Overview -> its parts] * K -> Direct top-level parts
        sub_list_sorted = sorted(sub_order, key=lambda cid: sub_info[cid]["component_name"])
        use_subassemblies = cfg.include_subassembly_sheets and len(sub_list_sorted) >= 1
        use_master = cfg.include_assembly_sheet and (len(part_by_cname) >= 2)

        ordered_plan: list[dict[str, Any]] = []
        placed_parts: set[str] = set()

        if use_master:
            ordered_plan.append({"kind": "master_assembly", "cid": root_cid, "name": job_name})

        if use_subassemblies:
            for scid in sub_list_sorted:
                srec = sub_info[scid]
                # Collect direct children of this sub-assembly
                sub_children_cnames: list[str] = []
                sub_child_paths: dict[str, list[int]] = {}
                for ch in comps[scid].get("children") or []:
                    cc = comps[ch["component"]]
                    cc_name = cc["name"].split(":")[0].strip()
                    if cc_name not in sub_child_paths:
                        sub_children_cnames.append(cc_name)
                        sub_child_paths[cc_name] = srec["occ_path"] + [ch["id"]]
                srec["child_cnames"] = sorted(sub_children_cnames)
                srec["child_paths"] = sub_child_paths
                ordered_plan.append({"kind": "subassembly", "cid": scid, "srec": srec})
                for cn in srec["child_cnames"]:
                    if cn in part_by_cname and cn not in placed_parts:
                        ordered_plan.append({"kind": "part", "part": part_by_cname[cn]})
                        placed_parts.add(cn)

        # Append any remaining (direct top-level) manufacturing parts
        for cn in sorted(part_by_cname):
            if cn not in placed_parts:
                ordered_plan.append({"kind": "part", "part": part_by_cname[cn]})
                placed_parts.add(cn)

        if max_parts is not None:
            # Cap manufacturing part sheets while keeping assembly sheets
            kept = []
            p_cnt = 0
            for item in ordered_plan:
                if item["kind"] == "part":
                    if p_cnt >= max_parts:
                        continue
                    p_cnt += 1
                kept.append(item)
            ordered_plan = kept

        # Assign clean sequential sheet names
        sheet_names: list[str] = []
        for idx, item in enumerate(ordered_plan, start=1):
            if item["kind"] == "master_assembly":
                sn = f"{idx:02d}_{job_name[:16]}_MONT"
            elif item["kind"] == "subassembly":
                sn = f"{idx:02d}_{item['srec']['meta']['short_id']}_SUB"
            else:
                sn = f"{idx:02d}_{item['part']['meta']['short_id']}"
            item["sheet_index"] = idx
            item["sheet_name"] = sn
            sheet_names.append(sn)

        # 5. Create SolidCraft multi-sheet drawing with `view_letters_reuse=True`
        t0 = time.perf_counter()
        _call(
            sc,
            "drawing.create",
            {"template": "iso-a4-part", "name": job_name, "first_sheet_name": sheet_names[0], "standard_views": False},
        )
        _call(sc, "drawing.template.apply", {"template": str(TEMPLATE_PATH.resolve())})
        _call(
            sc,
            "drawing.set",
            {"projection": "first", "language": "pt", "profile": "iso_decimal_point", "view_letters_reuse": True},
        )
        for sname in sheet_names[1:]:
            _call(sc, "drawing.sheet.add", {"name": sname})
        perf["stages_s"]["drawing_setup_s"] = round(time.perf_counter() - t0, 4)

        purchased_by_cname = {p["component_name"]: p for p in purchased_items}

        # Track canonical Gate A facts + ledgers for EVERY sheet
        pack_facts: list[PartGeometryFacts] = []
        pack_ledgers: list[EmittedSheetLedger] = []

        # 6. Render every sheet in industry order
        for item in ordered_plan:
            idx = item["sheet_index"]
            sname = item["sheet_name"]

            if item["kind"] == "master_assembly":
                # Build Master BOM items (either clean top-level sub-assemblies OR flat leaf parts)
                master_bom_items, bom_lvls, bom_cid = build_master_bom_items(
                    cfg.master_bom_mode,
                    root_cid=root_cid,
                    has_subassemblies=bool(sub_list_sorted),
                    counts=counts,
                    master_top_counts=master_top_counts,
                    master_top_first=master_top_first,
                    sub_info=sub_info,
                    part_by_cname=part_by_cname,
                    purchased_by_cname=purchased_by_cname,
                )

                asm_facts = PartGeometryFacts(
                    part_id=job_name,
                    component_name=job_name,
                    rule_type="T13",
                    qty=1,
                    assembly_bom_rows=len(master_bom_items),
                )
                asm_ledger = EmittedSheetLedger(
                    sheet_index=idx,
                    sheet_name=sname,
                    part_id=job_name,
                    rule_type="T13",
                    backend="solidcraft",
                )
                asm_res = _draw_assembly_sheet(
                    sc,
                    sheet_name=sname,
                    title_id=job_name,
                    title_desc="Conjunto Geral",
                    title_sub=f"Montagem ({len(master_bom_items)} itens)",
                    bom_component_id=bom_cid,
                    bom_levels=bom_lvls,
                    view_source=None,
                    bom_items=master_bom_items,
                    all_points=all_steel_points,
                    settings=cfg,
                    date_str=date_str,
                    ledger=asm_ledger,
                )
                pack_facts.append(asm_facts)
                pack_ledgers.append(asm_ledger)
                perf["assembly_sheet"] = {"sheet_index": idx, "sheet_name": sname, **asm_res}

            elif item["kind"] == "subassembly":
                srec = item["srec"]
                sub_bom_items: list[dict[str, Any]] = []
                sub_all_pts: list[list[float]] = []
                for cn_ch in srec["child_cnames"]:
                    ch_op = srec["child_paths"].get(cn_ch)
                    ent = leaf_bom_entry(cn_ch, part_by_cname, purchased_by_cname, occ_path_override=ch_op)
                    if ent:
                        sub_bom_items.append(ent)
                        sub_all_pts.extend(pt for pt, _ in ent["envelope_points"])

                sub_facts = PartGeometryFacts(
                    part_id=srec["meta"]["short_id"],
                    component_name=srec["component_name"],
                    rule_type="T13",
                    qty=master_top_counts.get(srec["component_name"], 1),
                    assembly_bom_rows=len(sub_bom_items),
                    is_subassembly=True,
                )
                sub_ledger = EmittedSheetLedger(
                    sheet_index=idx,
                    sheet_name=sname,
                    part_id=srec["meta"]["short_id"],
                    rule_type="T13",
                    backend="solidcraft",
                )
                sub_res = _draw_assembly_sheet(
                    sc,
                    sheet_name=sname,
                    title_id=srec["meta"]["short_id"],
                    title_desc=srec["meta"]["descricao"],
                    title_sub=f"Subconjunto ({len(sub_bom_items)} itens)",
                    bom_component_id=srec["cid"],
                    bom_levels="top",
                    view_source={"occurrences": [srec["occ_path"]]},
                    bom_items=sub_bom_items,
                    all_points=sub_all_pts,
                    settings=cfg,
                    date_str=date_str,
                    ledger=sub_ledger,
                )
                pack_facts.append(sub_facts)
                pack_ledgers.append(sub_ledger)
                perf["subassemblies"].append({
                    "sheet_index": idx,
                    "sheet_name": sname,
                    "short_id": srec["meta"]["short_id"],
                    "component_name": srec["component_name"],
                    "qty": master_top_counts.get(srec["component_name"], 1),
                    **sub_res,
                })

            else:
                part = item["part"]
                t_sheet0 = time.perf_counter()
                g: PartGeometry = part["geom"]
                facts = g.to_geometry_facts(
                    part_id=part["meta"]["short_id"],
                    component_name=part["component_name"],
                    rule_type=part["rule_type"],
                    qty=part["qty"],
                )
                facts.parent_subassembly = part.get("parent_subassembly")
                ledger = EmittedSheetLedger(
                    sheet_index=idx,
                    sheet_name=sname,
                    part_id=part["meta"]["short_id"],
                    rule_type=part["rule_type"],
                    backend="solidcraft",
                    sheet_format="A4_PORTRAIT",
                    material_text=part["material"],
                )

                if part["rule_type"] == "T9" and part.get("flat_data") is not None:
                    draw_res = _draw_bent_sheet(
                        sc,
                        sheet_name=sname,
                        body_name=part["body_name"],
                        occ_path=part["occ_path"],
                        geom=g,
                        meta=part["meta"],
                        flat_data=part["flat_data"],
                        settings=cfg,
                        ledger=ledger,
                    )
                    if draw_res.get("flat_blank_mm"):
                        part["flat_blank_mm"] = draw_res["flat_blank_mm"]
                        part["dimensoes"] = format_dimensions_text(g, "T9", flat_blank_mm=draw_res["flat_blank_mm"])
                else:
                    draw_res = _draw_standard_part_sheet(
                        sc,
                        sheet_name=sname,
                        body_name=part["body_name"],
                        occ_path=part["occ_path"],
                        geom=g,
                        rule_type=part["rule_type"],
                        meta=part["meta"],
                        settings=cfg,
                        ledger=ledger,
                    )
                    if part.get("sheet_recognize_error"):
                        draw_res["warnings"].append(f"sheet_recognize_error: {part['sheet_recognize_error']}")

                # Title block — TITLE-01: STRICTLY NO '(QTD: N)'!
                t_tb0 = time.perf_counter()
                title_3lines = (
                    f"{part['meta']['short_id']}\n"
                    f"{part['meta']['descricao'][:30]}\n"
                    f"{part['material']}"
                )
                _set_jce_sheet_meta(
                    sc,
                    sname,
                    draw_res["scale"],
                    title_3lines,
                    cfg.title_block,
                    date_str,
                    shaded_dpi=cfg.shaded_dpi,
                )
                ledger.title_block_text = title_3lines
                t_tb = round(time.perf_counter() - t_tb0, 4)

                # Bottom-up single-part JCE parts table
                t_tbl0 = time.perf_counter()
                table_ok = add_single_part_table(
                    sc, sheet_name=sname, part=part, ledger=ledger, warnings=draw_res["warnings"]
                )
                t_tbl = round(time.perf_counter() - t_tbl0, 4)
                add_engineering_note(
                    sc,
                    sheet_name=sname,
                    tb=cfg.title_block,
                    table_top_mm=table_top_mm(1, PART_TABLE_ROW_MM),
                    ledger=ledger,
                    warnings=draw_res["warnings"],
                )

                pack_facts.append(facts)
                pack_ledgers.append(ledger)
                perf["parts"].append({
                    "sheet_index": idx,
                    "sheet_name": sname,
                    "component_name": part["component_name"],
                    "parent_subassembly": part.get("parent_subassembly"),
                    "short_id": part["meta"]["short_id"],
                    "descricao": part["meta"]["descricao"],
                    "qty": part["qty"],
                    "rule_type": part["rule_type"],
                    "confidence": part["confidence"],
                    "reason": part["reason"],
                    "material": part["material"],
                    "dimensoes": part["dimensoes"],
                    "length_mm": round(g.length, 2),
                    "width_mm": round(g.width, 2),
                    "blank_w_mm": part["flat_blank_mm"][0] if part.get("flat_blank_mm") else round(g.length, 2),
                    "blank_h_mm": part["flat_blank_mm"][1] if part.get("flat_blank_mm") else round(g.width, 2),
                    "bend_count": len(g.bends),
                    "miter_angles_deg": [m["cut_angle_deg"] for m in g.miter_ends],
                    "geometry": g.summary_dict(),
                    "scale": draw_res["scale"],
                    "iso_scale": draw_res["iso_scale"],
                    "end_scale": draw_res.get("end_scale"),
                    "detail_scale": draw_res.get("detail_scale"),
                    "dims_added": draw_res["dims_added"],
                    "table_ok": table_ok,
                    "warnings": draw_res["warnings"],
                    "ledger": ledger.to_dict(),
                    "timings_s": {
                        "topology_s": part["topology_s"],
                        "views_s": draw_res["views_s"],
                        "dims_s": draw_res["dims_s"],
                        "title_block_s": t_tb,
                        "table_s": t_tbl,
                        "sheet_total_s": round(time.perf_counter() - t_sheet0, 4),
                    },
                })

        # 7. Save native .scdwg and export high-DPI vector+shaded PDF
        t0 = time.perf_counter()
        drawing_file = work_dir / f"{job_name}_A4.scdwg"
        drawing_file.unlink(missing_ok=True)
        _call(sc, "drawing.save_file", {"path": str(drawing_file)})
        perf["stages_s"]["save_drawing_s"] = round(time.perf_counter() - t0, 4)

        t0 = time.perf_counter()
        staged_pdf = work_dir / f"{job_name}_A4_staged.pdf"
        _call(
            sc,
            "drawing.export",
            {
                "sheets": sheet_names,
                "format": "pdf",
                "stamp": False,
                "path": str(staged_pdf),
                "lines": "kinds",
                "line_colours": FUSION_LINE_COLOURS,
            },
        )
        perf["stages_s"]["export_pdf_s"] = round(time.perf_counter() - t0, 4)

    # 8. Nesting BOM CSV + Cut List Summary
    if cfg.include_nesting_list:
        t0 = time.perf_counter()
        perf["nesting"] = export_nesting_and_cut_list(
            job_name=job_name,
            parts=perf["parts"],
            purchased_items=purchased_items,
            out_dir=work_dir,
        )
        perf["stages_s"]["nesting_export_s"] = round(time.perf_counter() - t0, 4)

    # 9. Gate A (CAD-agnostic 3D-to-2D Feature Completeness)
    t0 = time.perf_counter()
    gate_a = evaluate_pack_completeness(pack_facts, pack_ledgers, is_assembly=use_master)
    perf["stages_s"]["gate_a_completeness_s"] = round(time.perf_counter() - t0, 4)

    # 10. Single-pass Gate B (rules.toml) + Dual-Gate Release Controller
    t0 = time.perf_counter()
    final_pdf = work_dir / f"{job_name}_A4_Drawings.pdf"
    rel = release_pdf(
        staged_pdf,
        final_pdf,
        make_editable=True,
        extra_gate_ok=gate_a["ok"],
        gate_a_report=gate_a,
    )
    ver = rel.pop("verification")
    perf["stages_s"]["gate_b_and_release_s"] = round(time.perf_counter() - t0, 4)

    # 11. Render every sheet to crisp 150 DPI PNG for visual review
    sheet_pngs: list[str] = []
    target_pdf = Path(rel["final_pdf"] or rel["draft_pdf"] or staged_pdf)
    if render_sheet_pngs and target_pdf.exists():
        t0 = time.perf_counter()
        png_dir = work_dir / "sheets_png"
        png_dir.mkdir(parents=True, exist_ok=True)
        for old in png_dir.glob("*.png"):
            old.unlink()
        subprocess.run(
            ["pdftoppm", "-png", "-r", "150", str(target_pdf), str(png_dir / "sheet")],
            check=True,
        )
        sheet_pngs = sorted(str(p.resolve()) for p in png_dir.glob("sheet-*.png"))
        perf["stages_s"]["render_pngs_s"] = round(time.perf_counter() - t0, 4)

    perf["stages_s"]["total_pipeline_s"] = round(time.perf_counter() - t_total0, 4)
    perf["gate_a"] = gate_a
    perf["verification"] = ver
    perf["release"] = rel
    perf["sheet_pngs"] = sheet_pngs
    perf["sheet_count"] = len(sheet_names)
    perf["subassembly_count"] = len(perf["subassemblies"])
    perf["mfg_part_count"] = len(perf["parts"])
    perf["skipped_count"] = len(perf["skipped_parts"])

    perf_path = work_dir / "perf_log.json"
    perf_path.write_text(json.dumps(perf, indent=2, ensure_ascii=False), encoding="utf-8")
    perf["perf_log_path"] = str(perf_path.resolve())

    append_log(
        {
            "cmd": "assembly_2d",
            "ok": rel["released"],
            "job_name": job_name,
            "backend": "solidcraft",
            "sheet_count": len(sheet_names),
            "subassembly_count": len(perf["subassemblies"]),
            "skipped_count": len(perf["skipped_parts"]),
            "decimals": cfg.decimals,
            "master_bom_mode": cfg.master_bom_mode,
            "shaded_dpi": cfg.shaded_dpi,
            "gate_a_result": gate_a["result"],
            "gate_a_fails": gate_a["fail_count"],
            "gate_b_result": ver["result"],
            "gate_b_fails": ver["fail_count"],
            "gate_b_warns": ver["warn_count"],
            "total_pipeline_s": perf["stages_s"]["total_pipeline_s"],
            "perf_log": str(perf_path.resolve()),
        },
        log_path=log_path,
    )
    return perf


def preview_step_assembly_build(step_path: str | Path, *, out_dir: str | Path | None = None) -> dict[str, Any]:
    """Dry run of an assembly build: resolve input, CLI and output folder without launching SolidCraft."""
    step = Path(step_path).resolve()
    cli = resolve_solidcraft_cli()
    problems = []
    if not step.is_file():
        problems.append(f"STEP/SC file not found: {step}")
    elif step.suffix.lower() not in (".step", ".stp", ".sc"):
        problems.append(f"Unsupported input type: {step.suffix}")
    if cli is None:
        problems.append("solidcraft-cli not found")
    job_name = sanitize_job_name(step.stem)
    work_dir = Path(out_dir).resolve() if out_dir else (DEFAULT_EXPORTS_DIR / job_name).resolve()
    return {
        "ok": not problems,
        "dry_run": True,
        "warnings": problems,
        "job_name": job_name,
        "planned_out_dir": str(work_dir),
        "planned_final_pdf": str(work_dir / f"{job_name}_A4_Drawings.pdf"),
        "solidcraft_cli": str(cli) if cli else None,
    }


def datetime_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
