"""Pure-Python stdlib AutoCAD R12 DXF writer for laser-cut profiles & K-factor sheet-metal flat patterns.

Generates standard R12 ASCII DXF files (millimetres) with explicit layers:
- `CUT`  (color 7 - white): outer profile and inner cutouts/holes
- `BEND` (color 1 - red):   sheet-metal bend centerlines
"""
from __future__ import annotations

import math
import os
from typing import Any


def _dxf_header() -> list[str]:
    return [
        "0", "SECTION",
        "2", "HEADER",
        "9", "$INSUNITS",
        "70", "4",  # millimetres
        "0", "ENDSEC",
        "0", "SECTION",
        "2", "TABLES",
        "0", "TABLE",
        "2", "LAYER",
        "70", "2",
        "0", "LAYER",
        "2", "CUT",
        "70", "0",
        "62", "7",
        "6", "CONTINUOUS",
        "0", "LAYER",
        "2", "BEND",
        "70", "0",
        "62", "1",
        "6", "CONTINUOUS",
        "0", "ENDTAB",
        "0", "ENDSEC",
        "0", "SECTION",
        "2", "ENTITIES",
    ]


def _dxf_footer() -> list[str]:
    return [
        "0", "ENDSEC",
        "0", "EOF",
    ]


def _line(x1: float, y1: float, x2: float, y2: float, layer: str = "CUT") -> list[str]:
    return [
        "0", "LINE",
        "8", layer,
        "10", f"{x1:.4f}",
        "20", f"{y1:.4f}",
        "30", "0.0",
        "11", f"{x2:.4f}",
        "21", f"{y2:.4f}",
        "31", "0.0",
    ]


def _circle(cx: float, cy: float, radius: float, layer: str = "CUT") -> list[str]:
    return [
        "0", "CIRCLE",
        "8", layer,
        "10", f"{cx:.4f}",
        "20", f"{cy:.4f}",
        "30", "0.0",
        "40", f"{radius:.4f}",
    ]


def _poly_lines(pts: list[tuple[float, float]], layer: str = "CUT") -> list[str]:
    out: list[str] = []
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        out.extend(_line(x1, y1, x2, y2, layer=layer))
    return out


def _write_dxf(path: str, entity_lines: list[str]) -> int:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = "\n".join(_dxf_header() + entity_lines + _dxf_footer()) + "\n"
    with open(path, "w", encoding="ascii") as f:
        f.write(payload)
    return os.path.getsize(path)


def compute_bend_flat_pattern(
    l1_mm: float,
    l2_mm: float,
    t_mm: float,
    r_in_mm: float,
    width_mm: float,
    k_factor: float = 0.44,
) -> dict[str, float]:
    """Compute exact 90-degree bend allowance & flat-pattern dimensions (DIN 6935 / K-factor)."""
    if not (0.0 < k_factor < 1.0):
        raise ValueError(f"k_factor must be in (0, 1), got {k_factor}")
    r_out = r_in_mm + t_mm
    leg1_flat = l1_mm - r_out
    leg2_flat = l2_mm - r_out
    bend_allowance = (math.pi / 2.0) * (r_in_mm + k_factor * t_mm)
    flat_length = leg1_flat + bend_allowance + leg2_flat
    bend_line_x = leg1_flat + bend_allowance / 2.0
    return {
        "flat_length_mm": round(flat_length, 4),
        "flat_width_mm": round(width_mm, 4),
        "bend_allowance_mm": round(bend_allowance, 4),
        "bend_line_x_mm": round(bend_line_x, 4),
        "k_factor": round(k_factor, 4),
    }


def write_sheet_metal_bend_dxf(
    path: str,
    l1_mm: float,
    l2_mm: float,
    t_mm: float,
    r_in_mm: float,
    width_mm: float,
    k_factor: float = 0.44,
) -> dict[str, Any]:
    fp = compute_bend_flat_pattern(l1_mm, l2_mm, t_mm, r_in_mm, width_mm, k_factor=k_factor)
    fl = fp["flat_length_mm"]
    fw = fp["flat_width_mm"]
    bx = fp["bend_line_x_mm"]
    entities = _poly_lines([(0.0, 0.0), (fl, 0.0), (fl, fw), (0.0, fw)], layer="CUT")
    entities.extend(_line(bx, 0.0, bx, fw, layer="BEND"))
    size = _write_dxf(path, entities)
    return {"path": path, "size_bytes": size, "kind": "sheet_metal_flat_pattern", **fp}


def write_plate_dxf(
    path: str,
    w_mm: float,
    d_mm: float,
    holes_mm: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entities = _poly_lines([(0.0, 0.0), (w_mm, 0.0), (w_mm, d_mm), (0.0, d_mm)], layer="CUT")
    if holes_mm:
        inset = float(holes_mm["inset_mm"])
        rad = float(holes_mm["dia_mm"]) / 2.0
        for cx, cy in [
            (inset, inset),
            (w_mm - inset, inset),
            (inset, d_mm - inset),
            (w_mm - inset, d_mm - inset),
        ]:
            entities.extend(_circle(cx, cy, rad, layer="CUT"))
    size = _write_dxf(path, entities)
    return {
        "path": path,
        "size_bytes": size,
        "kind": "flat_plate_contour",
        "flat_length_mm": round(w_mm, 4),
        "flat_width_mm": round(d_mm, 4),
    }


def write_extrude_profile_dxf(
    path: str,
    outer_mm: list[tuple[float, float]],
    cutouts_mm: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    entities = _poly_lines([(float(u), float(v)) for u, v in outer_mm], layer="CUT")
    for c in cutouts_mm or []:
        if c["type"] == "circle":
            entities.extend(_circle(float(c["cx_mm"]), float(c["cy_mm"]), float(c["dia_mm"]) / 2.0, layer="CUT"))
        elif c["type"] == "polygon":
            entities.extend(_poly_lines([(float(u), float(v)) for u, v in c["points_mm"]], layer="CUT"))
    xs = [float(u) for u, _ in outer_mm]
    ys = [float(v) for _, v in outer_mm]
    size = _write_dxf(path, entities)
    return {
        "path": path,
        "size_bytes": size,
        "kind": "extrude_profile_contour",
        "flat_length_mm": round(max(xs) - min(xs), 4),
        "flat_width_mm": round(max(ys) - min(ys), 4),
    }


def write_dxf_for_spec(
    dxf_spec: dict[str, Any],
    dxf_dir: str,
    safe_comp: str,
    comp_name: str,
    k_factor: float = 0.44,
) -> dict[str, Any] | None:
    """Unified deep DXF dispatch interface for Stage 3 detail exports."""
    kind = dxf_spec.get("kind")
    if kind == "sheet_metal_bend":
        dxf_path = os.path.join(dxf_dir, f"{safe_comp}_flat.dxf")
        meta = write_sheet_metal_bend_dxf(
            dxf_path,
            dxf_spec["l1_mm"],
            dxf_spec["l2_mm"],
            dxf_spec["t_mm"],
            dxf_spec["r_in_mm"],
            dxf_spec["width_mm"],
            k_factor=k_factor,
        )
        return {"type": "dxf_kfactor_flat_pattern", "component": comp_name, **meta}
    if kind == "plate":
        dxf_path = os.path.join(dxf_dir, f"{safe_comp}.dxf")
        meta = write_plate_dxf(
            dxf_path,
            dxf_spec["w_mm"],
            dxf_spec["d_mm"],
            holes_mm=dxf_spec.get("holes_mm"),
        )
        return {"type": "dxf_flat_contour", "component": comp_name, **meta}
    if kind == "extrude_profile":
        dxf_path = os.path.join(dxf_dir, f"{safe_comp}.dxf")
        meta = write_extrude_profile_dxf(
            dxf_path,
            dxf_spec["outer_mm"],
            cutouts_mm=dxf_spec.get("cutouts_mm"),
        )
        return {"type": "dxf_extrude_contour", "component": comp_name, **meta}
    return None
