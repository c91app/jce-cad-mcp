"""Nesting BOM and cut-list exporter.

100% pure Python 3 stdlib (zero CAD imports). Generates:
  1. `<job>_nesting_bom.csv` — semicolon-delimited BOM for nesting tools
     (`ID;QTD;DESCRICAO;MATERIAL;DIMENSOES`), using unfolded flat blank dimensions for
     all `T9` bent sheets so laser nesting receives exact blank sizes.
  2. `<job>_cut_list_summary.json` — structured cut & stock summary grouped by stock
     profile (`Tubo ...`, `Varão Maciço ...`, `Barra ...`, `Chapa ...`, `Comerciais CMP`)
     with total linear meters / sheet m² and standard bar/sheet estimates (`6000 mm` bars,
     `3000×1500 mm` laser sheets).
  3. `<job>_cut_list_summary.md` — clean human-readable shop cut list & purchasing sheet.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

DEFAULT_BAR_STOCK_MM = 6000.0
DEFAULT_SAW_KERF_MM = 3.0
DEFAULT_END_TRIM_MM = 15.0
DEFAULT_SHEET_W_MM = 3000.0
DEFAULT_SHEET_H_MM = 1500.0
DEFAULT_SHEET_EFFICIENCY = 0.80  # Conservative laser nesting utilization factor


def _classify_stock_category(rule_type: str, material: str) -> str:
    low = (material or "").lower()
    if rule_type == "SKIP_CMP" or "comercial" in low or "(cmp)" in low:
        return "COMERCIAL_CMP"
    if rule_type in ("T11", "T10") or low.startswith("tubo"):
        return "LINEAR_TUBE"
    if rule_type == "ROUND_BAR" or "varão" in low or "varao" in low:
        return "LINEAR_BAR"
    if rule_type == "T8" or low.startswith("barra"):
        return "LINEAR_BAR"
    if rule_type in ("T9", "T1", "T2", "T3", "T4", "T5", "T7", "T12") or "chapa" in low:
        return "SHEET_LASER"
    return "OTHER"


def _estimate_bars_1d(lengths_mm: list[float], stock_mm: float = DEFAULT_BAR_STOCK_MM) -> dict[str, Any]:
    """First-Fit Decreasing 1D bar packing estimate matching workshop bandsaw kerf + trim."""
    usable = stock_mm - 2.0 * DEFAULT_END_TRIM_MM
    bins: list[float] = []
    oversize: list[float] = []
    for length in sorted(lengths_mm, reverse=True):
        need = length + DEFAULT_SAW_KERF_MM
        if length > usable:
            oversize.append(round(length, 1))
            continue
        placed = False
        for i, rem in enumerate(bins):
            if rem >= need:
                bins[i] = rem - need
                placed = True
                break
        if not placed:
            bins.append(usable - need)
    total_m = round(sum(lengths_mm) / 1000.0, 3)
    return {
        "total_pieces": len(lengths_mm),
        "total_length_m": total_m,
        "stock_bar_mm": int(stock_mm),
        "estimated_bars_6m": len(bins) + len(oversize),
        "oversize_pieces_mm": oversize,
    }


def export_nesting_and_cut_list(
    *,
    job_name: str,
    parts: list[dict[str, Any]],
    purchased_items: list[dict[str, Any]],
    out_dir: Path,
) -> dict[str, Any]:
    """Write `<job>_nesting_bom.csv`, `<job>_cut_list_summary.json`, and `<job>_cut_list_summary.md`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"{job_name}_nesting_bom.csv"
    json_path = out_dir / f"{job_name}_cut_list_summary.json"
    md_path = out_dir / f"{job_name}_cut_list_summary.md"

    # 1. Write the BOM CSV (`ID;QTD;DESCRICAO;MATERIAL;DIMENSOES`)
    csv_rows: list[dict[str, Any]] = []
    for p in parts:
        csv_rows.append({
            "ID": p["short_id"],
            "QTD": int(p["qty"]),
            "DESCRICAO": p["descricao"],
            "MATERIAL": p["material"],
            "DIMENSOES": p["dimensoes"],
            "SUBCONJUNTO": p.get("parent_subassembly") or job_name,
            "REGRA": p["rule_type"],
        })
    for cmp_item in purchased_items:
        csv_rows.append({
            "ID": cmp_item["short_id"],
            "QTD": int(cmp_item["qty"]),
            "DESCRICAO": cmp_item["descricao"],
            "MATERIAL": cmp_item.get("material") or "Comercial (CMP)",
            "DIMENSOES": cmp_item.get("dimensoes") or "-",
            "SUBCONJUNTO": cmp_item.get("parent_subassembly") or job_name,
            "REGRA": "SKIP_CMP",
        })

    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=["ID", "QTD", "DESCRICAO", "MATERIAL", "DIMENSOES", "SUBCONJUNTO", "REGRA"],
            delimiter=";",
        )
        writer.writeheader()
        writer.writerows(csv_rows)

    # 2. Group stock requirements by (category, material)
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for p in parts:
        cat = _classify_stock_category(p["rule_type"], p["material"])
        grouped[(cat, p["material"])].append(p)
    for cmp_item in purchased_items:
        grouped[("COMERCIAL_CMP", cmp_item.get("material") or "Comercial (CMP)")].append(cmp_item)

    linear_groups: list[dict[str, Any]] = []
    sheet_groups: list[dict[str, Any]] = []
    commercial_items: list[dict[str, Any]] = []

    for (cat, mat), items in sorted(grouped.items()):
        if cat in ("LINEAR_TUBE", "LINEAR_BAR"):
            cut_lengths: list[float] = []
            lines = []
            for it in items:
                qty = int(it["qty"])
                length_mm = float(it.get("cut_length_mm") or it.get("length_mm") or 0.0)
                cut_lengths.extend([length_mm] * qty)
                lines.append({
                    "id": it["short_id"],
                    "descricao": it["descricao"],
                    "qty": qty,
                    "cut_length_mm": round(length_mm, 1),
                    "miter_angles_deg": it.get("miter_angles_deg") or [],
                })
            est = _estimate_bars_1d(cut_lengths)
            linear_groups.append({
                "category": cat,
                "material": mat,
                **est,
                "cuts": lines,
            })
        elif cat == "SHEET_LASER":
            total_area_m2 = 0.0
            blanks = []
            for it in items:
                qty = int(it["qty"])
                bw = float(it.get("blank_w_mm") or it.get("length_mm") or 0.0)
                bh = float(it.get("blank_h_mm") or it.get("width_mm") or 0.0)
                area_m2 = (bw * bh / 1_000_000.0) * qty
                total_area_m2 += area_m2
                blanks.append({
                    "id": it["short_id"],
                    "descricao": it["descricao"],
                    "qty": qty,
                    "blank_mm": f"{bw:g}x{bh:g}",
                    "bends": int(it.get("bend_count") or 0),
                    "area_m2": round(area_m2, 3),
                })
            sheet_area = (DEFAULT_SHEET_W_MM * DEFAULT_SHEET_H_MM) / 1_000_000.0
            est_sheets = max(1, math.ceil(total_area_m2 / (sheet_area * DEFAULT_SHEET_EFFICIENCY))) if total_area_m2 > 0 else 0
            sheet_groups.append({
                "category": cat,
                "material": mat,
                "total_pieces": sum(int(i["qty"]) for i in items),
                "total_net_area_m2": round(total_area_m2, 3),
                "std_sheet_mm": f"{int(DEFAULT_SHEET_W_MM)}x{int(DEFAULT_SHEET_H_MM)}",
                "estimated_sheets": est_sheets,
                "blanks": blanks,
            })
        else:
            for it in items:
                commercial_items.append({
                    "id": it["short_id"],
                    "descricao": it["descricao"],
                    "qty": int(it["qty"]),
                    "material": mat,
                })

    summary = {
        "schema": "jce.nesting_cut_list.v1",
        "job_name": job_name,
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stock_defaults": {
            "bar_stock_mm": DEFAULT_BAR_STOCK_MM,
            "saw_kerf_mm": DEFAULT_SAW_KERF_MM,
            "sheet_mm": [DEFAULT_SHEET_W_MM, DEFAULT_SHEET_H_MM],
        },
        "linear_stock": linear_groups,
        "sheet_stock": sheet_groups,
        "commercial_items": commercial_items,
        "files": {
            "nesting_bom_csv": str(csv_path.resolve()),
            "cut_list_json": str(json_path.resolve()),
            "cut_list_md": str(md_path.resolve()),
        },
    }
    json_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    # 3. Render clean Markdown Cut-List & Nesting Template
    now_str = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M (+00:00)")
    md_lines = [
        f"# Lista de Corte & Nesting — `{job_name}`",
        "",
        f"**Criado:** {now_str}  ",
        f"**Ultima atualizacao:** {now_str}  ",
        f"**CSV:** `{csv_path.name}`",
        "",
        "## 1. Perfis Lineares (Serra — Barras de 6000 mm, Kerf 3 mm)",
        "",
        "| Material | Peças | Total (m) | Barras 6m (est.) | Cortes (ID × QTD @ L mm) |",
        "| :--- | :---: | :---: | :---: | :--- |",
    ]
    for g in linear_groups:
        cuts_txt = "; ".join(
            f"{c['id']} ({c['qty']}× {c['cut_length_mm']:g} mm"
            + (f", {'/'.join(str(int(round(a))) + '°' for a in c['miter_angles_deg'])})" if c["miter_angles_deg"] else ")")
            for c in g["cuts"]
        )
        md_lines.append(
            f"| **{g['material']}** | {g['total_pieces']} | {g['total_length_m']:.2f} m | {g['estimated_bars_6m']} | {cuts_txt} |"
        )
    if not linear_groups:
        md_lines.append("| *(nenhum perfil linear)* | 0 | 0.00 m | 0 | — |")

    md_lines += [
        "",
        "## 2. Chapas (Laser + Quinadeira — Chapas 3000×1500 mm)",
        "",
        "| Material | Peças | Área Líquida (m²) | Chapas 3000×1500 (est.) | Planificações / Formatos |",
        "| :--- | :---: | :---: | :---: | :--- |",
    ]
    for g in sheet_groups:
        blanks_txt = "; ".join(
            f"{b['id']} ({b['qty']}× {b['blank_mm']} mm"
            + (f", {b['bends']}Q)" if b["bends"] else ")")
            for b in g["blanks"]
        )
        md_lines.append(
            f"| **{g['material']}** | {g['total_pieces']} | {g['total_net_area_m2']:.2f} m² | {g['estimated_sheets']} | {blanks_txt} |"
        )
    if not sheet_groups:
        md_lines.append("| *(nenhuma chapa)* | 0 | 0.00 m² | 0 | — |")

    md_lines += [
        "",
        "## 3. Componentes Comerciais (CMP)",
        "",
        "| ID | QTD | Descrição | Material |",
        "| :--- | :---: | :--- | :--- |",
    ]
    for c in commercial_items:
        md_lines.append(f"| `{c['id']}` | {c['qty']} | {c['descricao']} | {c['material']} |")
    if not commercial_items:
        md_lines.append("| *(nenhum)* | 0 | — | — |")

    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return summary
