"""Canonical drawing request, plan and result models with pure-stdlib validation."""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

from .part_rules import DrawingSettings

VALID_SOURCE_KINDS = ("step", "fusion", "solidcraft", "descriptor")
VALID_UP_AXES = ("y", "z")
VALID_BACKENDS = ("auto", "solidcraft", "fusion")
RESOLVED_BACKENDS = ("solidcraft", "fusion")
VALID_FAMILIES = ("assembly", "long", "plate", "compact", "none")
VALID_SHEET_FORMATS = ("A4_PORTRAIT", "A3_LANDSCAPE")
VALID_VIEW_KINDS = ("front", "side", "top", "iso", "flat", "section", "detail")
VALID_VIEW_STYLES = ("visible_edges", "hidden_edges", "shaded_visible")
VALID_EXPORT_FORMATS = ("pdf", "dwg", "dxf")

# Approved ISO reduction scales (SCL-01 strictly forbids enlarged scales >= 2:1)
APPROVED_SCALES: tuple[str, ...] = (
    "1:1",
    "1:2",
    "1:2.5",
    "1:3",
    "1:4",
    "1:5",
    "1:8",
    "1:10",
    "1:15",
    "1:20",
    "1:25",
    "1:30",
    "1:40",
    "1:50",
    "1:60",
    "1:80",
)

# JCE sheet frame geometry in mm (origin = bottom-left corner of sheet)
SHEET_FORMATS: dict[str, dict[str, float]] = {
    "A4_PORTRAIT": {
        "width_mm": 210.0,
        "height_mm": 297.0,
        "frame_x_min": 20.0,
        "frame_x_max": 200.0,
        "frame_y_min": 10.0,
        "frame_y_max": 287.0,
        "title_block_h": 39.0,
        "table_anchor_x": 20.0,
        "table_anchor_y": 49.0,
        "table_width": 180.0,
    },
    "A3_LANDSCAPE": {
        "width_mm": 420.0,
        "height_mm": 297.0,
        "frame_x_min": 20.0,
        "frame_x_max": 410.0,
        "frame_y_min": 10.0,
        "frame_y_max": 287.0,
        "title_block_h": 39.0,
        "table_anchor_x": 230.0,
        "table_anchor_y": 49.0,
        "table_width": 180.0,
    },
}

DEFAULT_ROW_HEIGHT_MM = 5.45
MIN_TABLE_CLEARANCE_MM = 5.0
MAX_VIEW_BREAKS = 2

_TAG_RE = re.compile(r"^[A-Z][A-Z0-9_-]{0,11}$")
_JOB_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_PLAN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SCALE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*$")
_DECIMAL_COMMA_RE = re.compile(r"\d,\d")


def parse_scale_ratio(scale_str: str) -> float:
    """Parse 'num:den' scale string into float ratio (num / den), rejecting enlarged scales >= 2:1."""
    if not isinstance(scale_str, str):
        raise ValueError(f"Scale must be a string (got {scale_str!r})")
    m = _SCALE_RE.match(scale_str)
    if not m:
        raise ValueError(f"Invalid scale '{scale_str}'; expected format like '1:10' or '1:2.5'")
    num, den = float(m.group(1)), float(m.group(2))
    if num <= 0.0 or den <= 0.0:
        raise ValueError(f"Scale numerator and denominator must be > 0 (got '{scale_str}')")
    ratio = num / den
    if ratio >= 2.0 - 1e-9:
        raise ValueError(f"SCL-01 violation: enlarged scale '{scale_str}' (>= 2:1) is forbidden")
    return ratio


def validate_approved_scale(scale_str: str) -> str:
    """Ensure scale is an approved JCE ISO scale and not enlarged."""
    cleaned = str(scale_str).strip()
    parse_scale_ratio(cleaned)
    if cleaned not in APPROVED_SCALES:
        raise ValueError(f"Scale '{cleaned}' is not in approved JCE scales {list(APPROVED_SCALES)}")
    return cleaned


def sanitize_job_name(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", (raw or "").strip()).strip("_")
    cleaned = cleaned[:80]
    if not cleaned or not _JOB_NAME_RE.match(cleaned):
        raise ValueError(f"Cannot derive valid job_name from {raw!r}")
    return cleaned


def validate_bom_rows(raw_rows: Any) -> list[dict[str, Any]]:
    """Validate BomRow list enforcing tag format, non-empty id/descricao, decimal point, qtd >= 1."""
    if raw_rows is None:
        return []
    if not isinstance(raw_rows, list):
        raise ValueError("source.bom_rows must be a list")
    rows: list[dict[str, Any]] = []
    seen_tags: set[str] = set()
    for idx, row in enumerate(raw_rows, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"bom_rows[{idx - 1}] must be an object")
        raw_tag = row.get("tag")
        if raw_tag is not None and str(raw_tag).strip():
            tag = str(raw_tag).strip().upper()
            if not _TAG_RE.match(tag):
                raise ValueError(f"bom_rows[{idx - 1}]: invalid tag '{raw_tag}' (must match ^[A-Z][A-Z0-9_-]{{0,11}}$)")
            if tag in seen_tags:
                raise ValueError(f"bom_rows[{idx - 1}]: duplicate tag '{tag}'")
        else:
            n = idx
            while f"P{n}" in seen_tags:
                n += 1
            tag = f"P{n}"
        seen_tags.add(tag)

        row_id = str(row.get("id") or "").strip()
        if not (1 <= len(row_id) <= 64):
            raise ValueError(f"bom_rows[{idx - 1}]: 'id' must be 1..64 chars")
        desc = str(row.get("descricao") or "").strip()
        if not (1 <= len(desc) <= 160):
            raise ValueError(f"bom_rows[{idx - 1}]: 'descricao' must be 1..160 chars")
        material = str(row.get("material") or "").strip()
        dimensoes = str(row.get("dimensoes") or "").strip()
        if _DECIMAL_COMMA_RE.search(dimensoes):
            raise ValueError(f"bom_rows[{idx - 1}]: DIM-03 violation — dimensoes '{dimensoes}' uses decimal comma; use '.'")
        qtd_raw = row.get("qtd")
        if isinstance(qtd_raw, bool) or not isinstance(qtd_raw, int) or qtd_raw < 1:
            raise ValueError(f"bom_rows[{idx - 1}]: 'qtd' must be an integer >= 1 (got {qtd_raw!r})")
        rows.append({
            "tag": tag,
            "id": row_id,
            "descricao": desc,
            "material": material,
            "dimensoes": dimensoes,
            "qtd": qtd_raw,
        })
    return rows


def validate_drawing_source(raw: Any) -> dict[str, Any]:
    """Validate and normalize DrawingSource."""
    if not isinstance(raw, dict):
        raise ValueError("DrawingSource must be a JSON object")
    kind = str(raw.get("source_kind") or "").strip().lower()
    if kind not in VALID_SOURCE_KINDS:
        raise ValueError(f"Invalid source_kind '{kind}'; expected one of {VALID_SOURCE_KINDS}")

    name = str(raw.get("name") or "").strip()
    if not (1 <= len(name) <= 120):
        raise ValueError("source.name must be a non-empty string (1..120 chars)")

    path_raw = raw.get("path")
    path_str = str(path_raw).strip() if path_raw is not None and str(path_raw).strip() else None
    if kind == "step":
        if not path_str:
            raise ValueError("source.path is required when source_kind == 'step'")
        if Path(path_str).suffix.lower() not in (".step", ".stp"):
            raise ValueError(f"STEP source.path '{path_str}' must end with .step or .stp")
    elif kind == "solidcraft":
        if not path_str:
            raise ValueError("source.path is required when source_kind == 'solidcraft'")
        if Path(path_str).suffix.lower() != ".sc":
            raise ValueError(f"SolidCraft source.path '{path_str}' must end with .sc")

    fusion_doc_ref = raw.get("fusion_doc_ref")
    if fusion_doc_ref is not None:
        fusion_doc_ref = str(fusion_doc_ref).strip() or None

    size_raw = raw.get("size_mm")
    size_mm: list[float] | None = None
    if size_raw is None:
        if kind == "descriptor":
            raise ValueError("source.size_mm ([dx, dy, dz]) is required when source_kind == 'descriptor'")
    else:
        if not isinstance(size_raw, (list, tuple)) or len(size_raw) != 3:
            raise ValueError("source.size_mm must be a 3-element list [dx, dy, dz]")
        parsed: list[float] = []
        for idx, v in enumerate(size_raw):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or float(v) <= 0.0:
                raise ValueError(f"source.size_mm[{idx}] must be > 0 (got {v!r})")
            parsed.append(round(float(v), 4))
        size_mm = parsed

    up_axis = str(raw.get("up_axis") or "y").strip().lower()
    if up_axis not in VALID_UP_AXES:
        raise ValueError(f"Invalid source.up_axis '{up_axis}'; expected one of {VALID_UP_AXES}")

    part_type_code = raw.get("part_type_code")
    if part_type_code is not None:
        part_type_code = str(part_type_code).strip().upper() or None

    is_bent_sheet = bool(raw.get("is_bent_sheet", False))
    bom_rows = validate_bom_rows(raw.get("bom_rows"))

    return {
        "source_kind": kind,
        "name": name,
        "path": path_str,
        "fusion_doc_ref": fusion_doc_ref,
        "size_mm": size_mm,
        "up_axis": up_axis,
        "part_type_code": part_type_code,
        "is_bent_sheet": is_bent_sheet,
        "bom_rows": bom_rows,
    }


def validate_drawing_request(raw: Any) -> dict[str, Any]:
    """Validate and normalize DrawingRequest."""
    if not isinstance(raw, dict):
        raise ValueError("DrawingRequest must be a JSON object")
    source = validate_drawing_source(raw.get("source"))

    backend = str(raw.get("backend") or "auto").strip().lower()
    if backend not in VALID_BACKENDS:
        raise ValueError(f"Invalid backend '{backend}'; expected one of {VALID_BACKENDS}")

    family_raw = raw.get("family")
    family = None
    if family_raw is not None and str(family_raw).strip():
        family = str(family_raw).strip().lower()
        if family not in VALID_FAMILIES:
            raise ValueError(f"Invalid family '{family}'; expected one of {VALID_FAMILIES}")

    sheet_raw = raw.get("sheet_format")
    sheet_format = None
    if sheet_raw is not None and str(sheet_raw).strip():
        sheet_format = str(sheet_raw).strip().upper()
        if sheet_format not in VALID_SHEET_FORMATS:
            raise ValueError(f"Invalid sheet_format '{sheet_format}'; expected one of {VALID_SHEET_FORMATS}")

    scale_raw = raw.get("primary_scale")
    primary_scale = validate_approved_scale(scale_raw) if scale_raw is not None and str(scale_raw).strip() else None

    require_balloons = raw.get("require_balloons")
    if require_balloons is not None:
        require_balloons = bool(require_balloons)
    require_section = bool(raw.get("require_section", False))
    require_detail = bool(raw.get("require_detail", False))

    fmts_raw = raw.get("export_formats")
    if fmts_raw is None:
        export_formats = ["pdf"]
    else:
        if not isinstance(fmts_raw, list) or not fmts_raw:
            raise ValueError("export_formats must be a non-empty list")
        export_formats = []
        for f in fmts_raw:
            fn = str(f).strip().lower()
            if fn not in VALID_EXPORT_FORMATS:
                raise ValueError(f"Invalid export format '{f}'; expected subset of {VALID_EXPORT_FORMATS}")
            if fn not in export_formats:
                export_formats.append(fn)
        if "pdf" not in export_formats:
            export_formats.insert(0, "pdf")

    raw_settings = raw.get("settings")
    if raw_settings is None:
        settings_dict = DrawingSettings.from_dict(None).to_dict()
    elif isinstance(raw_settings, DrawingSettings):
        settings_dict = raw_settings.to_dict()
    elif isinstance(raw_settings, dict):
        settings_dict = DrawingSettings.from_dict(raw_settings).to_dict()
    else:
        raise ValueError(f"settings must be a JSON object (got {type(raw_settings).__name__})")

    return {
        "source": source,
        "backend": backend,
        "family": family,
        "sheet_format": sheet_format,
        "primary_scale": primary_scale,
        "require_balloons": require_balloons,
        "require_section": require_section,
        "require_detail": require_detail,
        "export_formats": export_formats,
        "settings": settings_dict,
    }


def compute_plan_id(payload: dict[str, Any]) -> str:
    canonical = {k: v for k, v in payload.items() if k != "plan_id"}
    return hashlib.sha256(json.dumps(canonical, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def validate_drawing_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Verify invariants on a canonical DrawingPlan before dispatching to any backend."""
    if not isinstance(plan, dict):
        raise ValueError("DrawingPlan must be a JSON object")
    job_name = plan.get("job_name")
    if not isinstance(job_name, str) or not _JOB_NAME_RE.match(job_name):
        raise ValueError(f"Invalid or missing DrawingPlan.job_name: {job_name!r}")
    plan_id = plan.get("plan_id")
    if not isinstance(plan_id, str) or not _PLAN_ID_RE.match(plan_id):
        raise ValueError(f"Invalid or missing DrawingPlan.plan_id: {plan_id!r}")
    backend = plan.get("backend")
    if backend not in RESOLVED_BACKENDS:
        raise ValueError(f"DrawingPlan.backend must be resolved ({RESOLVED_BACKENDS}), got {backend!r}")
    if plan.get("projection") != "FIRST_ANGLE":
        raise ValueError(f"DrawingPlan.projection must be 'FIRST_ANGLE', got {plan.get('projection')!r}")
    sheet_fmt = plan.get("sheet_format")
    if sheet_fmt not in SHEET_FORMATS:
        raise ValueError(f"Invalid DrawingPlan.sheet_format: {sheet_fmt!r}")
    family = plan.get("family")
    if family not in VALID_FAMILIES:
        raise ValueError(f"Invalid DrawingPlan.family: {family!r}")

    if "settings" in plan and plan["settings"] is not None:
        if isinstance(plan["settings"], DrawingSettings):
            pass
        elif isinstance(plan["settings"], dict):
            DrawingSettings.from_dict(plan["settings"])
        else:
            raise ValueError(f"DrawingPlan.settings must be a JSON object (got {type(plan['settings']).__name__})")

    primary_ratio: float | None = None
    if plan.get("primary_scale") is not None:
        primary_scale = validate_approved_scale(plan["primary_scale"])
        primary_ratio = parse_scale_ratio(primary_scale)
    if plan.get("iso_scale") is not None:
        iso_scale = validate_approved_scale(plan["iso_scale"])
        iso_ratio = parse_scale_ratio(iso_scale)
        if primary_ratio is not None and iso_ratio > primary_ratio + 1e-9:
            raise ValueError(
                f"Invalid DrawingPlan scales: iso_scale '{iso_scale}' is larger than primary_scale '{plan['primary_scale']}'"
            )

    skip = bool(plan.get("skip_drawing", False))
    views = plan.get("views") or []
    if skip and views:
        raise ValueError("DrawingPlan with skip_drawing=True must have empty views")
    if not skip and not views:
        raise ValueError("DrawingPlan with skip_drawing=False must have >= 1 view")

    frame = SHEET_FORMATS[sheet_fmt]
    fx0, fx1 = frame["frame_x_min"], frame["frame_x_max"]
    fy0, fy1 = frame["frame_y_min"], frame["frame_y_max"]

    seen_vids: set[str] = set()
    for v in views:
        vid = str(v.get("view_id") or "").strip()
        if not vid or vid in seen_vids:
            raise ValueError(f"Invalid or duplicate view_id: {vid!r}")
        seen_vids.add(vid)
        if v.get("kind") not in VALID_VIEW_KINDS:
            raise ValueError(f"Invalid view kind: {v.get('kind')!r}")
        v_scale = validate_approved_scale(v.get("scale", ""))
        if v.get("kind") == "iso" and primary_ratio is not None:
            if parse_scale_ratio(v_scale) > primary_ratio + 1e-9:
                raise ValueError(
                    f"View '{vid}': iso scale '{v_scale}' is larger than primary_scale '{plan['primary_scale']}'"
                )
        if v.get("style") not in VALID_VIEW_STYLES:
            raise ValueError(f"Invalid view style: {v.get('style')!r}")
        bc = int(v.get("break_count", 0))
        if not (0 <= bc <= MAX_VIEW_BREAKS):
            raise ValueError(f"BRK-01 violation on {vid}: break_count={bc} exceeds max {MAX_VIEW_BREAKS}")

        extents = v.get("extents_mm")
        if not isinstance(extents, (list, tuple)) or len(extents) != 2:
            raise ValueError(f"View '{vid}': extents_mm must be [w, h] (got {extents!r})")
        vw, vh = extents[0], extents[1]
        if (
            isinstance(vw, bool) or isinstance(vh, bool)
            or not isinstance(vw, (int, float)) or not isinstance(vh, (int, float))
            or not math.isfinite(float(vw)) or not math.isfinite(float(vh))
            or float(vw) <= 0.0 or float(vh) <= 0.0
        ):
            raise ValueError(f"View '{vid}': extents_mm values must be > 0 (got {extents!r})")
        vw_f, vh_f = float(vw), float(vh)

        center = v.get("center_mm")
        if not isinstance(center, (list, tuple)) or len(center) != 2:
            raise ValueError(f"View '{vid}': center_mm must be [cx, cy] (got {center!r})")
        cx, cy = center[0], center[1]
        if (
            isinstance(cx, bool) or isinstance(cy, bool)
            or not isinstance(cx, (int, float)) or not isinstance(cy, (int, float))
            or not math.isfinite(float(cx)) or not math.isfinite(float(cy))
        ):
            raise ValueError(f"View '{vid}': center_mm coordinates must be finite numbers (got {center!r})")
        cx_f, cy_f = float(cx), float(cy)
        if not (fx0 <= cx_f <= fx1 and fy0 <= cy_f <= fy1):
            raise ValueError(
                f"View '{vid}': center_mm {center!r} is outside {sheet_fmt} frame "
                f"[{fx0}, {fx1}] x [{fy0}, {fy1}]"
            )
        if (
            cx_f - vw_f / 2.0 < fx0 - 1e-6
            or cx_f + vw_f / 2.0 > fx1 + 1e-6
            or cy_f - vh_f / 2.0 < fy0 - 1e-6
            or cy_f + vh_f / 2.0 > fy1 + 1e-6
        ):
            raise ValueError(
                f"View '{vid}': bounding box around {center!r} with extents {extents!r} "
                f"exceeds {sheet_fmt} frame [{fx0}, {fx1}] x [{fy0}, {fy1}]"
            )

    ts = plan.get("table_spec") or {}
    if ts.get("enabled") and views:
        clr = float(ts.get("clearance_to_views_mm", -1.0))
        if clr < MIN_TABLE_CLEARANCE_MM - 1e-6:
            raise ValueError(f"LAY-01 violation: table clearance {clr:.2f} mm < {MIN_TABLE_CLEARANCE_MM} mm")
    return plan


def make_build_result(
    *,
    ok: bool,
    backend: str,
    dry_run: bool,
    job_name: str,
    plan_id: str,
    staged_pdf: str | None = None,
    exported_files: list[str] | None = None,
    compiled_script_path: str | None = None,
    warnings: list[str] | None = None,
    elapsed_s: float = 0.0,
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "ok": bool(ok),
        "backend": backend,
        "dry_run": bool(dry_run),
        "job_name": job_name,
        "plan_id": plan_id,
        "staged_pdf": staged_pdf,
        "exported_files": list(exported_files or []),
        "compiled_script_path": compiled_script_path,
        "warnings": list(warnings or []),
        "elapsed_s": round(float(elapsed_s), 4),
        "error": error,
    }


def make_verification_report(
    *,
    result: str,
    pdf: str,
    pdf_sha256: str,
    rules_sha256: str,
    sheet_count: int,
    faults: list[dict[str, Any]],
    report_dir: str,
    marked_images: list[str],
) -> dict[str, Any]:
    fail_count = sum(1 for f in faults if f.get("level") == "fail" and not f.get("excepted"))
    warn_count = sum(1 for f in faults if f.get("level") == "warn" and not f.get("excepted"))
    return {
        "ok": result == "PASSED",
        "result": result,
        "pdf": pdf,
        "pdf_sha256": pdf_sha256,
        "rules_sha256": rules_sha256,
        "sheet_count": int(sheet_count),
        "fail_count": fail_count,
        "warn_count": warn_count,
        "faults": faults,
        "report_dir": report_dir,
        "marked_images": marked_images,
    }


def make_release_result(
    *,
    released: bool,
    result: str,
    final_pdf: str | None,
    draft_pdf: str | None,
    editable_pdf: str | None,
    editable_field_count: int,
    report_dir: str,
) -> dict[str, Any]:
    return {
        "released": bool(released),
        "result": result,
        "final_pdf": final_pdf,
        "draft_pdf": draft_pdf,
        "editable_pdf": editable_pdf,
        "editable_field_count": int(editable_field_count),
        "report_dir": report_dir,
    }
