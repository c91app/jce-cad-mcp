"""Reusable SolidCraft drawing primitives shared by the assembly, part and bent-sheet renderers."""
from __future__ import annotations

import math
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from .template_spec import DEFAULT_CLI, TITLE_H, _call
from .mcp_client import SolidCraftMcpClient

from .models import parse_scale_ratio
from .part_classifier import PartGeometry, _dot, pick_jce_ortho_scale
from .part_rules import DrawingSettings, EmittedSheetLedger, TitleBlockMetadata

_SAME_PLACE_TOL = 1e-3
_BOTTOM_MARGIN_MM = 10.0
PART_TABLE_ROW_MM = 6.0
ASSEMBLY_TABLE_ROW_MM = 5.6


def resolve_solidcraft_cli(cli_exe: str | Path | None = None) -> Path | None:
    """Explicit `cli_exe`, else `SOLIDCRAFT_CLI`, else the macOS app bundle, else `solidcraft-cli` on PATH."""
    explicit = cli_exe or os.environ.get("SOLIDCRAFT_CLI")
    if explicit:
        return Path(explicit) if Path(explicit).is_file() else None
    if DEFAULT_CLI.exists():
        return DEFAULT_CLI
    found = shutil.which("solidcraft-cli")
    return Path(found) if found else None


def _compose(parent: list[list[float]], child: list[list[float]]) -> list[list[float]]:
    """Compose two column-major (`m[column][row]`) 4x4 placements."""
    return [[sum(parent[k][r] * child[c][k] for k in range(4)) for r in range(4)] for c in range(4)]


def check_duplicate_instance_transforms(components: list[dict[str, Any]]) -> None:
    """Refuse a corrupt STEP export whose repeated instances are stacked on one another.

    `components` is `component.list`'s list; placements are composed from the root (id 0), so
    two copies are stacked only when they land in the same place in the assembly.
    """
    by_id = {c["id"]: c for c in components}
    placed: dict[int, list[tuple[str, list[list[float]]]]] = {}
    identity = [[float(r == c) for r in range(4)] for c in range(4)]

    def _walk(cid: int, world: list[list[float]]) -> None:
        for occ in by_id.get(cid, {}).get("children") or []:
            here = _compose(world, occ.get("transform") or identity)
            seen = placed.setdefault(occ["component"], [])
            for other_name, other in seen:
                if all(abs(here[c][r] - other[c][r]) <= _SAME_PLACE_TOL for c in range(4) for r in range(4)):
                    raise RuntimeError(
                        f"Corrupt STEP export: '{other_name}' and '{occ['name']}' share an identical placement "
                        "transform (stacked instances, transforms lost). Re-export the assembly before drawing it."
                    )
            seen.append((occ["name"], here))
            _walk(occ["component"], here)

    _walk(0, identity)


def scale_den(scale_str: str) -> float:
    """Model mm per paper mm of a `num:den` scale (fractional scales such as `1:2.5` included)."""
    return 1.0 / parse_scale_ratio(scale_str)


def fit_ortho_scale(
    scale_str: str, length_mm: float, max_paper_w_mm: float, height_mm: float, max_paper_h_mm: float
) -> tuple[str, float]:
    """Step `scale_str` down the approved JCE scales until `height_mm` fits `max_paper_h_mm`."""
    den = scale_den(scale_str)
    while (height_mm / den) > max_paper_h_mm:
        next_s = pick_jce_ortho_scale(length_mm, max_paper_w_mm=max_paper_w_mm, min_scale_den=math.floor(den) + 1)
        next_den = scale_den(next_s)
        if next_den <= den:
            break
        scale_str, den = next_s, next_den
    return scale_str, den


@dataclass(frozen=True)
class ViewBox:
    """A drawing view's paper boundary in mm, origin at the sheet's lower-left corner."""

    x0: float
    y0: float
    x1: float
    y1: float

    @classmethod
    def from_inspect(cls, info: dict[str, Any]) -> "ViewBox":
        box = info["boundary_mm"]
        return cls(box["min"][0], box["min"][1], box["max"][0], box["max"][1])

    def __iter__(self) -> Iterator[float]:
        return iter((self.x0, self.y0, self.x1, self.y1))


def _view_inspect(sc: SolidCraftMcpClient, view_id: str) -> dict[str, Any]:
    return _call(sc, "drawing.view.inspect", {"view": view_id})

def _view_box(sc: SolidCraftMcpClient, view_id: str) -> ViewBox:
    return ViewBox.from_inspect(_view_inspect(sc, view_id))


def _set_jce_sheet_meta(
    sc: SolidCraftMcpClient,
    sheet_name: str,
    scale: str,
    title: str,
    tb: TitleBlockMetadata,
    date_str: str,
    *,
    shaded_dpi: int = 600,
) -> None:
    """Apply sheet scale, crisp shaded DPI, and full pre-wired TitleBlockMetadata."""
    author = tb.created_by
    overrides: dict[str, str] = {
        "created_by": f"{author}   {date_str}".strip(),
        "modified_date": date_str,
        "title": title,
        "reference": tb.dwg_no or "",
        "legal_owner": tb.legal_owner or "",
    }
    if tb.dept:
        overrides["dept"] = tb.dept
    if tb.approved_by:
        overrides["approved_by"] = tb.approved_by
    if tb.document_status:
        overrides["document_status"] = tb.document_status
    if tb.rev:
        overrides["rev"] = tb.rev
    if tb.date_of_issue:
        overrides["date_of_issue"] = tb.date_of_issue

    _call(
        sc,
        "drawing.sheet.set",
        {
            "sheet": sheet_name,
            "scale": scale,
            "dpi": shaded_dpi,
            "title_block_overrides": overrides,
        },
    )


def _add_view_label(
    sc: SolidCraftMcpClient,
    *,
    sheet_name: str,
    text: str,
    at_mm: list[float],
    cap_mm: float = 2.2,
    warnings: list[str] | None = None,
) -> bool:
    """Place a clean Portuguese view/scale caption (VIEW-SCL-01) safely inside margins."""
    x = max(24.0, min(390.0, round(at_mm[0], 2)))
    y = max(58.0, min(282.0, round(at_mm[1], 2)))
    try:
        _call(
            sc,
            "drawing.note.add",
            {"anchor": {"sheet": sheet_name}, "at": [x, y], "content": text, "cap_mm": cap_mm},
        )
        return True
    except Exception as exc:
        if warnings is not None:
            warnings.append(f"view_label_skip({text}): {exc}")
        return False


def label_view_scale(
    sc: SolidCraftMcpClient,
    ledger: EmittedSheetLedger,
    settings: DrawingSettings,
    *,
    key: str,
    scale: str,
    sheet_scale: str,
    text: str,
    sheet_name: str,
    at_mm: list[float],
    warnings: list[str] | None = None,
) -> None:
    """VIEW-SCL-01: caption a view whose scale differs from the title block, or record that it has none."""
    if scale == sheet_scale:
        return
    if settings.show_view_scale_labels:
        _add_view_label(sc, sheet_name=sheet_name, text=text, at_mm=at_mm, warnings=warnings)
    else:
        ledger.unlabeled_diff_scale_views.append(f"{key}({scale})")


def _lift_above_table(sc: SolidCraftMcpClient, view_id: str, anchor: list[float], floor_y: float = 70.0) -> list[float]:
    """Ensure a view sits cleanly above the bottom-up parts table (LAY-01: >= 5 mm clearance)."""
    _, y0, _, _ = _view_box(sc, view_id)
    if y0 < floor_y:
        new_pos = [anchor[0], round(anchor[1] + (floor_y - y0), 2)]
        _call(sc, "drawing.view.edit", {"view": view_id, "set": {"place": {"at": new_pos}}})
        return new_pos
    return anchor


def _add_dim_safe(
    sc: SolidCraftMcpClient,
    view_id: str,
    kind: dict[str, Any],
    line_mm: list[float] | None,
    value_for_decimals: float,
    *,
    settings: DrawingSettings,
    text_to_mm: list[float] | None = None,
    warnings: list[str] | None = None,
    label: str = "",
) -> dict[str, Any] | None:
    try:
        params: dict[str, Any] = {
            "view": view_id,
            "kind": kind,
            "text_height": 2.5,
            "decimals": settings.resolve_decimals(value_for_decimals),
        }
        if line_mm is not None:
            params["line_through_mm"] = line_mm
        res = _call(sc, "drawing.dimension.add", params)
        dim_id = res["dimension"]
        if text_to_mm is not None:
            _call(sc, "drawing.dimension.edit", {"dimension": dim_id, "set": {"text_to_mm": text_to_mm}})
        return res
    except Exception as exc:
        if warnings is not None:
            warnings.append(f"dim_skip({label}): {exc}")
        return None

def _should_show_iso(geom: PartGeometry, rule_type: str, settings: DrawingSettings) -> bool:
    """Apply `settings.slender_iso_mode` to prevent useless 1-px vertical hairline Isos."""
    if settings.slender_iso_mode == "never":
        return False
    if settings.slender_iso_mode == "always":
        return True
    # omit_hairline: skip Iso on ultra-slender straight stock where Iso shrinks to a hairline needle
    cross_max = max(geom.width, geom.thickness, 1.0)
    slenderness = geom.length / cross_max
    if rule_type == "ROUND_BAR" and slenderness > 20.0:
        return False
    if slenderness > 32.0:
        return False
    return True


def _outline_points_from_flat(data: dict[str, Any]) -> list[list[float]]:
    points: list[list[float]] = []

    def _walk(item: Any) -> None:
        if isinstance(item, list) and len(item) >= 2 and all(isinstance(v, (int, float)) for v in item):
            points.append([float(item[0]), float(item[1])])
        elif isinstance(item, dict):
            for k, v in item.items():
                if k in ("bends", "cutout_shapes"):
                    continue
                _walk(v)
        elif isinstance(item, list):
            for child in item:
                _walk(child)

    _walk(data.get("outline") or data.get("boundary") or data)
    return points


def _flat_axes(rot_deg: float) -> tuple[list[float], list[float]]:
    a = math.radians(rot_deg)
    return [math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]


def _project_pt_to_view_paper(
    pt3: list[float],
    view_info: dict[str, Any],
    ref_points: list[list[float]],
    scale_den: float,
) -> tuple[float, float]:
    axes = view_info["direction"]
    ax_x, ax_y = axes["x"], axes["y"]
    xs = [_dot(p, ax_x) for p in ref_points]
    ys = [_dot(p, ax_y) for p in ref_points]
    mx0, my0 = min(xs), min(ys)
    box = view_info["boundary_mm"]
    px = box["min"][0] + (_dot(pt3, ax_x) - mx0) / scale_den
    py = box["min"][1] + (_dot(pt3, ax_y) - my0) / scale_den
    return round(px, 2), round(py, 2)


def place_shaded_iso(
    sc: SolidCraftMcpClient,
    *,
    sheet_name: str,
    scale: str,
    at_mm: list[float],
    floor_y: float,
    source: dict[str, Any] | None = None,
    max_x: float = 194.0,
    clear_to_x: float = 193.0,
) -> tuple[str, list[float], ViewBox]:
    """Place the shaded isometric preview above `floor_y` and inside the right frame edge."""
    params: dict[str, Any] = {
        "sheet": sheet_name,
        "view": "iso",
        "scale": scale,
        "position_mm": at_mm,
        "visual_style": "shaded_visible",
    }
    if source is not None:
        params["source"] = source
    view_id = _call(sc, "drawing.view.base", params)["view"]
    at = _lift_above_table(sc, view_id, at_mm, floor_y=floor_y)
    box = _view_box(sc, view_id)
    if box.x1 > max_x:
        at = [round(at[0] - (box.x1 - clear_to_x), 2), at[1]]
        _call(sc, "drawing.view.edit", {"view": view_id, "set": {"place": {"at": at}}})
        box = _view_box(sc, view_id)
    return view_id, at, box


def table_top_mm(row_count: int, row_mm: float) -> float:
    """Paper height of a bottom-up parts table (rows + heading) docked on the title block."""
    return _BOTTOM_MARGIN_MM + TITLE_H + (row_count + 1) * row_mm


def engineering_note_text(tb: TitleBlockMetadata) -> str:
    """The non-empty engineering metadata as one line ("" when there is none)."""
    fields = (
        ("Material", tb.material_grade),
        ("Acabamento", tb.surface_finish),
        ("Tolerância geral", tb.general_tolerance),
    )
    return " | ".join(f"{label}: {value.strip()}" for label, value in fields if value.strip())


def engineering_note_params(sheet_name: str, text: str, table_top_mm: float) -> dict[str, Any]:
    """`drawing.note.add` arguments: just above the parts table's left end."""
    return {"anchor": {"sheet": sheet_name}, "at": [24.0, round(table_top_mm + 2.5, 2)], "content": text, "cap_mm": 1.8}


def add_engineering_note(
    sc: SolidCraftMcpClient,
    *,
    sheet_name: str,
    tb: TitleBlockMetadata,
    table_top_mm: float,
    ledger: EmittedSheetLedger,
    warnings: list[str],
) -> None:
    """One compact line of the title-block's engineering metadata, just above the parts table's left end."""
    text = engineering_note_text(tb)
    if not text:
        return
    try:
        _call(sc, "drawing.note.add", engineering_note_params(sheet_name, text, table_top_mm))
        ledger.notes.append(text)
    except Exception as exc:
        warnings.append(f"engineering_note_skip: {exc}")
