"""Offline 3D CAD job validator, unit normalizer, polygon geometry checks & analytical math.

100% pure Python stdlib; zero Autodesk Fusion dependency; never touches production DBs.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import re
from typing import Any

from .catalog import (
    FINISH_PROFILES,
    SUPPORTED_FERRUS_SHAPES,
    match_dimensions,
    normalize_finish,
    resolve_sku,
)
from .expr_eval import (
    GLOBAL_PARAM_RE as _GLOBAL_PARAM_RE,
    RESERVED_PARAM_TOKENS,
    eval_num as _eval_num,
    extract_names as _extract_names,
    resolve_global_parameters,
    safe_eval_ast as _safe_eval_ast,
    to_mm as _to_mm,
)
from .geometry2d import (
    point_in_polygon as _point_in_polygon,
    point_to_segment_dist as _point_to_segment_dist,
    polygon_is_self_intersecting as _polygon_is_self_intersecting,
    polygon_signed_area as _polygon_signed_area,
    segments_intersect as _segments_intersect,
    validate_polygon as _validate_polygon,
)
from .wbs import validate_wbs_name

LEGACY_TYPES = ("plate", "block", "sheet_metal_bend")
ALL_PART_TYPES = LEGACY_TYPES + ("ferrus_profile", "extrude_profile")
VALID_AXES = ("x", "y", "z")


def sanitize_param_prefix(name: str) -> str:
    """Create a Fusion-safe scoped user parameter prefix `p_<sanitized>`."""
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", name.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        raise ValueError(f"Part name '{name}' produces an empty parameter prefix")
    prefix = f"p_{cleaned}"
    if prefix.lower() in RESERVED_PARAM_TOKENS:
        prefix = f"p_part_{cleaned}"
    return prefix


def infer_job_units(spec: dict[str, Any]) -> str:
    """Determine job units: explicit `units`, or 'cm' for legacy-only specs, else 'mm'."""
    raw = spec.get("units")
    if raw is not None:
        u = str(raw).strip().lower()
        if u not in ("mm", "cm"):
            raise ValueError(f"Invalid units '{raw}'; expected 'mm' or 'cm'")
        return u
    parts = spec.get("parts") or []
    if parts and all(isinstance(p, dict) and p.get("type") in LEGACY_TYPES for p in parts):
        return "cm"
    return "mm"


_PART_TAG_RE = re.compile(r"^[A-Z][A-Z0-9_-]{0,11}$")
_PART_UID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


def _auto_tag_prefix(part: dict[str, Any]) -> str:
    kind = part.get("type")
    if kind == "plate":
        return "B"
    if kind == "block":
        return "K"
    if kind == "sheet_metal_bend":
        return "S"
    if kind == "extrude_profile":
        return "G"
    if kind == "ferrus_profile":
        shp = str(part.get("shape") or "").strip().upper()
        sku = str(part.get("sku") or "").strip().upper()
        if shp == "SHEET" or sku.startswith("CHAPA"):
            return "S"
        return "P"
    return "T"


def _resolve_part_identity(
    job_name: str,
    part: dict[str, Any],
    name: str,
    seen_tags: set[str],
    seen_uids: set[str],
    auto_counters: dict[str, int],
) -> tuple[str, str]:
    raw_tag = part.get("tag")
    if raw_tag is not None:
        if not isinstance(raw_tag, str) or not raw_tag.strip():
            raise ValueError(f"{name}: 'tag' must be a non-empty string (e.g. 'C1', 'R2', 'S1')")
        tag = raw_tag.strip().upper()
        if not _PART_TAG_RE.match(tag):
            raise ValueError(
                f"{name}: invalid tag '{raw_tag}'; must match ^[A-Z][A-Z0-9_-]{{0,11}}$ (e.g. 'C1', 'B01', 'R2')"
            )
        if tag in seen_tags:
            raise ValueError(f"{name}: duplicate part tag '{tag}'")
    else:
        pref = _auto_tag_prefix(part)
        n = auto_counters.get(pref, 0) + 1
        while f"{pref}{n}" in seen_tags:
            n += 1
        auto_counters[pref] = n
        tag = f"{pref}{n}"
    seen_tags.add(tag)

    raw_uid = part.get("uid")
    if raw_uid is not None:
        if not isinstance(raw_uid, str) or not _PART_UID_RE.match(raw_uid.strip()):
            raise ValueError(f"{name}: invalid uid '{raw_uid}'; must be 4-64 alphanumeric/_/- chars")
        uid = raw_uid.strip()
    else:
        uid = hashlib.sha256(f"{job_name}:{tag}".encode("utf-8")).hexdigest()[:12]
    if uid in seen_uids:
        raise ValueError(f"{name}: duplicate part uid '{uid}'")
    seen_uids.add(uid)
    return tag, uid


def _safe_eval_ast(node: ast.AST, env: dict[str, float]) -> float:
    if isinstance(node, ast.Expression):
        return _safe_eval_ast(node.body, env)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise ValueError(f"Undefined parameter '{node.id}' in expression")
        return float(env[node.id])
    if isinstance(node, ast.UnaryOp):
        val = _safe_eval_ast(node.operand, env)
        if isinstance(node.op, ast.UAdd):
            return +val
        if isinstance(node.op, ast.USub):
            return -val
        raise ValueError(f"Unsupported unary operator in expression: {type(node.op).__name__}")
    if isinstance(node, ast.BinOp):
        left = _safe_eval_ast(node.left, env)
        right = _safe_eval_ast(node.right, env)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if abs(right) < 1e-12:
                raise ValueError("Division by zero in parameter expression")
            return left / right
        raise ValueError(f"Unsupported binary operator in expression: {type(node.op).__name__}")
    raise ValueError(f"Disallowed expression construct: {type(node).__name__}")


def _extract_names(expr: str) -> set[str]:
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid parameter expression '{expr}': {exc}") from exc
    names: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            names.add(n.id)
        elif isinstance(n, (ast.Call, ast.Attribute, ast.Subscript, ast.Lambda, ast.ListComp, ast.DictComp)):
            raise ValueError(f"Disallowed expression syntax in '{expr}': {type(n).__name__}")
    return names


def resolve_global_parameters(raw_params: Any, units: str) -> tuple[dict[str, float], list[dict[str, Any]]]:
    """Validate and topologically evaluate optional global `CadJobSpec.parameters`.

    Returns (env_in_job_units, ordered_fusion_params_list).
    """
    if raw_params is None:
        return {}, []
    if not isinstance(raw_params, dict):
        raise ValueError("Job spec 'parameters' must be a JSON object mapping name -> number or arithmetic expression")

    deps: dict[str, set[str]] = {}
    for k, v in raw_params.items():
        if not isinstance(k, str) or not _GLOBAL_PARAM_RE.match(k):
            raise ValueError(f"Invalid global parameter name '{k}'; must match [A-Za-z_][A-Za-z0-9_]*")
        if k.startswith("p_"):
            raise ValueError(f"Global parameter '{k}' cannot start with reserved prefix 'p_'")
        if k.lower() in RESERVED_PARAM_TOKENS:
            raise ValueError(f"Global parameter '{k}' collides with reserved Fusion token")
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise ValueError(f"Global parameter '{k}' must be a number or arithmetic expression string")
        deps[k] = _extract_names(v) if isinstance(v, str) else set()
        unknown = deps[k] - set(raw_params.keys())
        if unknown:
            raise ValueError(f"Global parameter '{k}' references undefined parameter(s): {sorted(unknown)}")

    # Kahn topological sort with cycle detection
    ordered: list[str] = []
    remaining = {k: set(d) for k, d in deps.items()}
    while remaining:
        ready = sorted(k for k, d in remaining.items() if not d)
        if not ready:
            raise ValueError(f"Circular dependency detected in global parameters: {sorted(remaining.keys())}")
        for k in ready:
            ordered.append(k)
            del remaining[k]
        for d in remaining.values():
            d -= set(ready)

    env: dict[str, float] = {}
    fusion_params: list[dict[str, Any]] = []
    for k in ordered:
        raw_v = raw_params[k]
        if isinstance(raw_v, str):
            val = _safe_eval_ast(ast.parse(raw_v, mode="eval"), env)
            expr = raw_v.strip()
        else:
            val = float(raw_v)
            expr = f"{round(val, 4)} {units}"
        env[k] = round(val, 6)
        fusion_params.append({
            "name": k,
            "value_units": round(val, 4),
            "value_mm": round(_to_mm(val, units), 4),
            "units": units,
            "expression": expr,
        })
    return env, fusion_params


def _eval_num(raw: Any, env: dict[str, float], field_label: str) -> tuple[float, str | None]:
    """Evaluate a numeric value or safe arithmetic string expression. Returns (float_val, expr_or_None)."""
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"{field_label}: expected number or expression, got {raw!r}")
    if isinstance(raw, (int, float)):
        return float(raw), None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            raise ValueError(f"{field_label}: empty expression")
        _extract_names(s)
        val = _safe_eval_ast(ast.parse(s, mode="eval"), env)
        return val, s
    raise ValueError(f"{field_label}: unsupported value {raw!r}")


def _to_mm(val: float, units: str) -> float:
    return float(val) * 10.0 if units == "cm" else float(val)


def _polygon_signed_area(pts: list[tuple[float, float]]) -> float:
    n = len(pts)
    area = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return 0.5 * area


def _orient(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float], eps: float = 1e-9) -> bool:
    return (
        min(a[0], b[0]) - eps <= c[0] <= max(a[0], b[0]) + eps
        and min(a[1], b[1]) - eps <= c[1] <= max(a[1], b[1]) + eps
        and abs(_orient(a, b, c)) <= eps
    )


def _segments_intersect(
    a1: tuple[float, float], a2: tuple[float, float],
    b1: tuple[float, float], b2: tuple[float, float],
    eps: float = 1e-9,
) -> bool:
    o1 = _orient(a1, a2, b1)
    o2 = _orient(a1, a2, b2)
    o3 = _orient(b1, b2, a1)
    o4 = _orient(b1, b2, a2)
    if (o1 * o2 < -eps) and (o3 * o4 < -eps):
        return True
    if abs(o1) <= eps and _on_segment(a1, a2, b1, eps):
        return True
    if abs(o2) <= eps and _on_segment(a1, a2, b2, eps):
        return True
    if abs(o3) <= eps and _on_segment(b1, b2, a1, eps):
        return True
    if abs(o4) <= eps and _on_segment(b1, b2, a2, eps):
        return True
    return False


def _polygon_is_self_intersecting(pts: list[tuple[float, float]]) -> bool:
    n = len(pts)
    for i in range(n):
        a1, a2 = pts[i], pts[(i + 1) % n]
        for j in range(i + 1, n):
            # Adjacent edges share a vertex; skip them
            if j == i or (j == (i + 1) % n) or (i == 0 and j == n - 1):
                continue
            b1, b2 = pts[j], pts[(j + 1) % n]
            if _segments_intersect(a1, a2, b1, b2):
                return True
    return False


def _point_in_polygon(pt: tuple[float, float], poly: list[tuple[float, float]]) -> bool:
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if ((y1 > y) != (y2 > y)) and (x < (x2 - x1) * (y - y1) / (y2 - y1 + 1e-30) + x1):
            inside = not inside
    return inside


def _point_to_segment_dist(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    px, py = pt
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    seg_len2 = dx * dx + dy * dy
    if seg_len2 <= 1e-18:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_len2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _validate_polygon(pts_raw: Any, label: str) -> list[tuple[float, float]]:
    if not isinstance(pts_raw, list) or len(pts_raw) < 3:
        raise ValueError(f"{label}: polygon must have at least 3 [u, v] points")
    pts: list[tuple[float, float]] = []
    for idx, p in enumerate(pts_raw):
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise ValueError(f"{label}: point[{idx}] must be a [u, v] pair")
        pts.append((float(p[0]), float(p[1])))
    # Drop duplicate closing vertex if user repeated pts[0] at the end
    if len(pts) > 3 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-9:
        pts = pts[:-1]
    if len(pts) < 3:
        raise ValueError(f"{label}: polygon must have at least 3 distinct vertices")
    for i in range(len(pts)):
        a, b = pts[i], pts[(i + 1) % len(pts)]
        if math.hypot(b[0] - a[0], b[1] - a[1]) < 1e-9:
            raise ValueError(f"{label}: duplicate consecutive vertex at index {i}")
    if _polygon_is_self_intersecting(pts):
        raise ValueError(f"{label}: polygon is self-intersecting")
    area = abs(_polygon_signed_area(pts))
    if area <= 1e-6:
        raise ValueError(f"{label}: polygon has zero/degenerate area")
    return pts


def _detailed_radii_mm(shape: str, dims: dict[str, float]) -> dict[str, float]:
    """Compute realistic EN 10219 / structural fillet radii (mm) clamped safely inside geometry."""
    h = dims.get("h_mm", 0.0)
    w = dims.get("w_mm", 0.0)
    t = dims.get("t_mm", 0.0)
    tw = dims.get("tw_mm", t)
    if shape in ("RHS", "SHS"):
        r_out = min(2.0 * t, min(w, h) / 3.0)
        r_in = min(1.0 * t, min(w - 2.0 * t, h - 2.0 * t) / 3.0)
        return {"r_out_mm": round(r_out, 4), "r_in_mm": round(r_in, 4)}
    if shape == "ANGLE":
        r_root = min(t, min(w - t, h - t) / 3.0)
        return {"r_root_mm": round(r_root, 4)}
    if shape == "TEE":
        r_root = min(t, min((w - t) / 2.0, h - t) / 3.0)
        return {"r_root_mm": round(r_root, 4)}
    if shape == "UPN":
        r_root = min(t, min(w - tw, (h - 2.0 * t) / 2.0) / 3.0)
        return {"r_root_mm": round(r_root, 4)}
    if shape == "BEAM":
        r_root = min(t, min((w - tw) / 2.0, (h - 2.0 * t) / 2.0) / 3.0)
        return {"r_root_mm": round(r_root, 4)}
    return {}


def _ferrus_cross_section_area_mm2(shape: str, dims: dict[str, float], detail_level: str = "simplified") -> float:
    h = dims.get("h_mm", 0.0)
    w = dims.get("w_mm", 0.0)
    t = dims.get("t_mm", 0.0)
    tw = dims.get("tw_mm", t)
    detailed = detail_level == "detailed"
    if shape == "CHS":
        r_out = h / 2.0
        r_in = r_out - t
        return math.pi * (r_out ** 2 - r_in ** 2)
    if shape in ("RHS", "SHS"):
        base = w * h - (w - 2.0 * t) * (h - 2.0 * t)
        if detailed:
            r_out = dims.get("r_out_mm", 0.0)
            r_in = dims.get("r_in_mm", 0.0)
            return base - (4.0 - math.pi) * (r_out ** 2) + (4.0 - math.pi) * (r_in ** 2)
        return base
    if shape == "FLAT_BAR":
        return h * t
    if shape == "ROUND_BAR":
        return math.pi * ((h / 2.0) ** 2)
    if shape == "SQUARE_BAR":
        return h * h
    if shape == "ANGLE":
        base = h * t + (w - t) * t
        if detailed:
            rr = dims.get("r_root_mm", 0.0)
            return base + (1.0 - math.pi / 4.0) * (rr ** 2)
        return base
    if shape == "TEE":
        base = w * t + (h - t) * t
        if detailed:
            rr = dims.get("r_root_mm", 0.0)
            return base + 2.0 * (1.0 - math.pi / 4.0) * (rr ** 2)
        return base
    if shape == "UPN":
        base = 2.0 * w * t + (h - 2.0 * t) * tw
        if detailed:
            rr = dims.get("r_root_mm", 0.0)
            return base + 2.0 * (1.0 - math.pi / 4.0) * (rr ** 2)
        return base
    if shape == "BEAM":
        base = 2.0 * w * t + (h - 2.0 * t) * tw
        if detailed:
            rr = dims.get("r_root_mm", 0.0)
            return base + 4.0 * (1.0 - math.pi / 4.0) * (rr ** 2)
        return base
    if shape == "CHANNEL_U":
        f1 = dims.get("flange1_mm", w)
        f2 = dims.get("flange2_mm", w)
        web = dims.get("web_mm", h)
        return (f1 + web + f2 - 2.0 * t) * t
    if shape == "SHEET":
        return dims["length_mm"] * dims["width_mm"]
    raise ValueError(f"Unsupported Ferrus shape '{shape}'")


def _topology_hash(resolved_part: dict[str, Any]) -> str:
    """Hash structural topology + placement (excluding scalar parameter edits when shape matches)."""
    key = {
        "type": resolved_part["type"],
        "shape": resolved_part.get("shape"),
        "detail_level": resolved_part.get("detail_level", "simplified"),
        "finish": resolved_part.get("finish"),
        "axis": resolved_part.get("axis"),
        "has_holes": bool(resolved_part.get("holes")),
        "pos_mm": [resolved_part["x_mm"], resolved_part["y_mm"], resolved_part["z_mm"]],
        "rot_deg": resolved_part.get("rot_deg", [0.0, 0.0, 0.0]),
    }
    if resolved_part["type"] == "extrude_profile":
        key["outer_n"] = len(resolved_part["outer_mm"])
        key["cutout_types"] = [c["type"] for c in resolved_part.get("cutouts_mm", [])]
        # Polygon vertex layout changes require rebuild rather than scalar param update
        key["outer_mm"] = resolved_part["outer_mm"]
        key["cutouts_mm"] = resolved_part.get("cutouts_mm", [])
    raw = json.dumps(key, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def resolve_and_validate_spec(
    spec: dict[str, Any],
    index_path: str | None = None,
) -> dict[str, Any]:
    """Validate and normalize a CadJobSpec into an internal canonical mm payload."""
    if not isinstance(spec, dict):
        raise ValueError("Job spec must be a JSON object")

    job_name = spec.get("name", "unnamed_job")
    if job_name is None or not isinstance(job_name, str) or not job_name.strip():
        raise ValueError("Job spec 'name' must be a non-empty string")
    job_name = job_name.strip()

    units = infer_job_units(spec)
    global_env, global_fusion_params = resolve_global_parameters(spec.get("parameters"), units)
    default_finish = normalize_finish(spec.get("finish") or spec.get("material"))
    parametric = bool(spec.get("parametric", True))
    wbs_check = bool(spec.get("wbs_check", False))
    default_detail_level = str(spec.get("detail_level", "simplified")).strip().lower()
    if default_detail_level not in ("simplified", "detailed"):
        raise ValueError(f"Invalid detail_level '{default_detail_level}'; expected 'simplified' or 'detailed'")

    tol_override = spec.get("volume_tolerance_cm3")
    if tol_override is not None:
        tol_override = float(tol_override)
        if tol_override <= 0:
            raise ValueError(f"volume_tolerance_cm3 must be > 0 (got {tol_override})")

    parts = spec.get("parts")
    if not isinstance(parts, list) or not parts:
        raise ValueError("Job spec must contain a non-empty 'parts' list")

    seen_names: set[str] = set()
    seen_prefixes: dict[str, str] = {}
    seen_tags: set[str] = set()
    seen_uids: set[str] = set()
    auto_tag_counters: dict[str, int] = {}
    resolved_parts: list[dict[str, Any]] = []

    # Reserve any explicit tags first so auto-assigned tags never collide with later explicit tags
    for part in parts:
        if isinstance(part, dict) and isinstance(part.get("tag"), str) and part["tag"].strip():
            # Validation of format & duplicates happens in the main loop; this only reserves prefixes for auto-gen
            pass
    explicit_reserved = {
        part["tag"].strip().upper()
        for part in parts
        if isinstance(part, dict) and isinstance(part.get("tag"), str) and part["tag"].strip()
    }

    for idx, part in enumerate(parts):
        if not isinstance(part, dict):
            raise ValueError(f"parts[{idx}] must be an object")
        name = part.get("name", "")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"parts[{idx}] missing non-empty 'name'")
        name = name.strip()
        if name in seen_names:
            raise ValueError(f"Duplicate part name: {name}")
        seen_names.add(name)

        # Ensure auto-generated tags skip any explicit tags appearing later in the list
        if part.get("tag") is None:
            pref = _auto_tag_prefix(part)
            n = auto_tag_counters.get(pref, 0) + 1
            while f"{pref}{n}" in seen_tags or f"{pref}{n}" in explicit_reserved:
                n += 1
            auto_tag_counters[pref] = n - 1
        tag, uid = _resolve_part_identity(job_name, part, name, seen_tags, seen_uids, auto_tag_counters)

        prefix = sanitize_param_prefix(name)
        if prefix in seen_prefixes:
            raise ValueError(
                f"Sanitized parameter prefix collision: '{name}' and '{seen_prefixes[prefix]}' both map to '{prefix}'"
            )
        seen_prefixes[prefix] = name

        if wbs_check:
            wbs_ok, wbs_reason = validate_wbs_name(name)
            if not wbs_ok:
                raise ValueError(f"WBS naming violation: {wbs_reason}")

        kind = part.get("type")
        if kind not in ALL_PART_TYPES:
            raise ValueError(f"parts[{idx}] ({name}) invalid type '{kind}'; expected one of {ALL_PART_TYPES}")

        raw_finish = part.get("finish") if part.get("finish") is not None else part.get("material")
        finish = normalize_finish(raw_finish) if raw_finish is not None else default_finish
        density = FINISH_PROFILES[finish]["density_g_cm3"]

        x_val, _ = _eval_num(part.get("x", 0.0), global_env, f"{name}.x")
        y_val, _ = _eval_num(part.get("y", 0.0), global_env, f"{name}.y")
        z_val, _ = _eval_num(part.get("z", 0.0), global_env, f"{name}.z")
        x_mm = _to_mm(x_val, units)
        y_mm = _to_mm(y_val, units)
        z_mm = _to_mm(z_val, units)
        raw_rot = part.get("rot_deg")
        if raw_rot is None:
            rot_deg = [0.0, 0.0, 0.0]
        else:
            if not isinstance(raw_rot, (list, tuple)) or len(raw_rot) != 3:
                raise ValueError(f"{name}: 'rot_deg' must be a 3-element list [rx, ry, rz] in degrees")
            rot_deg = [
                round(_eval_num(raw_rot[0], global_env, f"{name}.rot_deg[0]")[0], 6),
                round(_eval_num(raw_rot[1], global_env, f"{name}.rot_deg[1]")[0], 6),
                round(_eval_num(raw_rot[2], global_env, f"{name}.rot_deg[2]")[0], 6),
            ]
        param_exprs: dict[str, str] = {}

        part_detail = str(part.get("detail_level") or default_detail_level).strip().lower()
        if part_detail not in ("simplified", "detailed"):
            raise ValueError(f"{name}: invalid detail_level '{part_detail}'; expected 'simplified' or 'detailed'")

        rp: dict[str, Any] = {
            "tag": tag,
            "uid": uid,
            "name": name,
            "body_name": f"{name}_Body",
            "param_prefix": prefix,
            "type": kind,
            "detail_level": part_detail,
            "finish": finish,
            "param_exprs": param_exprs,
            "x_mm": round(x_mm, 4),
            "y_mm": round(y_mm, 4),
            "z_mm": round(z_mm, 4),
            "rot_deg": rot_deg,
        }

        if kind == "ferrus_profile":
            sku_raw = part.get("sku")
            shape_raw = part.get("shape")
            cat_item = None
            if sku_raw:
                cat_item = resolve_sku(str(sku_raw), index_path=index_path)
                shape = cat_item["canonical_shape"]
                if shape_raw and str(shape_raw).strip().upper() != shape:
                    raise ValueError(
                        f"{name}: shape '{shape_raw}' conflicts with Ferrus SKU '{cat_item['material']}' (shape '{shape}')"
                    )
            else:
                if not shape_raw:
                    raise ValueError(f"{name}: ferrus_profile requires either 'sku' or 'shape'")
                shape = str(shape_raw).strip().upper()
                if shape not in SUPPORTED_FERRUS_SHAPES:
                    raise ValueError(f"{name}: unsupported shape '{shape}'; expected one of {SUPPORTED_FERRUS_SHAPES}")

            length_raw = part.get("length", part.get("length_mm"))
            if length_raw is None:
                raise ValueError(f"{name}: 'length' must be > 0")
            length_num, length_expr = _eval_num(length_raw, global_env, f"{name}.length")
            if length_num <= 0:
                raise ValueError(f"{name}: 'length' must be > 0")
            length_mm = length_num if ("length_mm" in part and "length" not in part) else _to_mm(length_num, units)
            if length_expr:
                param_exprs["L"] = length_expr

            if cat_item:
                h_mm = float(cat_item.get("h_mm", 0.0))
                w_mm = float(cat_item.get("w_mm", 0.0))
                t_mm = float(cat_item.get("t_mm", 0.0))
                tw_mm = float(cat_item.get("tw_mm", t_mm))
                flange1_mm = float(cat_item.get("flange1_mm", w_mm))
                flange2_mm = float(cat_item.get("flange2_mm", w_mm))
                web_mm = float(cat_item.get("web_mm", h_mm))
                matched_sku = cat_item["material"]
                catalog_kg_m = cat_item.get("kg_m")
            else:
                h_raw = part.get("h")
                h_val, h_expr = _eval_num(h_raw if h_raw is not None else 0.0, global_env, f"{name}.h")
                h_mm = _to_mm(h_val, units)
                if h_expr:
                    param_exprs["H"] = h_expr

                w_raw = part.get("w")
                if w_raw is not None:
                    w_val, w_expr = _eval_num(w_raw, global_env, f"{name}.w")
                    w_mm = _to_mm(w_val, units)
                    if w_expr:
                        param_exprs["W"] = w_expr
                elif shape in ("SHS", "SQUARE_BAR", "CHS", "ROUND_BAR", "TEE"):
                    w_mm = h_mm
                else:
                    w_mm = 0.0

                t_raw = part.get("t")
                t_val, t_expr = _eval_num(t_raw if t_raw is not None else 0.0, global_env, f"{name}.t")
                t_mm = _to_mm(t_val, units)
                if t_expr:
                    param_exprs["T"] = t_expr

                tw_raw = part.get("tw")
                if tw_raw is not None:
                    tw_val, tw_expr = _eval_num(tw_raw, global_env, f"{name}.tw")
                    tw_mm = _to_mm(tw_val, units)
                    if tw_expr:
                        param_exprs["Tw"] = tw_expr
                else:
                    tw_mm = t_mm
                if shape == "FLAT_BAR" and t_mm <= 0 and w_mm > 0:
                    t_mm = w_mm
                elif shape == "FLAT_BAR" and w_mm <= 0 and t_mm > 0:
                    w_mm = t_mm
                flange1_mm = w_mm
                flange2_mm = w_mm
                web_mm = h_mm
                auto_hit = match_dimensions(shape, h_mm=h_mm, w_mm=w_mm, t_mm=t_mm, tw_mm=tw_mm, index_path=index_path)
                matched_sku = auto_hit["material"] if auto_hit else None
                catalog_kg_m = auto_hit.get("kg_m") if auto_hit else None

            width_mm = 0.0
            if shape == "SHEET":
                w_in = part.get("width", part.get("width_mm"))
                if w_in is None:
                    raise ValueError(f"{name}: SHEET requires positive 'width'")
                w_num, w_expr = _eval_num(w_in, global_env, f"{name}.width")
                if w_num <= 0:
                    raise ValueError(f"{name}: SHEET requires positive 'width'")
                width_mm = w_num if ("width_mm" in part and "width" not in part) else _to_mm(w_num, units)
                if w_expr:
                    param_exprs["W"] = w_expr
                if t_mm <= 0:
                    raise ValueError(f"{name}: SHEET requires positive thickness 't'")
            elif shape == "CHS":
                if h_mm <= 0 or t_mm <= 0 or 2.0 * t_mm >= h_mm:
                    raise ValueError(f"{name}: CHS requires h > 0, t > 0, and 2*t < h (got h={h_mm}, t={t_mm})")
                w_mm = h_mm
            elif shape in ("RHS", "SHS"):
                if shape == "SHS":
                    w_mm = h_mm
                if h_mm <= 0 or w_mm <= 0 or t_mm <= 0 or 2.0 * t_mm >= min(h_mm, w_mm):
                    raise ValueError(f"{name}: {shape} requires h,w,t > 0 and 2*t < min(h,w) (got {h_mm}x{w_mm}x{t_mm})")
            elif shape in ("ROUND_BAR", "SQUARE_BAR"):
                if h_mm <= 0:
                    raise ValueError(f"{name}: {shape} requires h > 0")
                w_mm = h_mm
                t_mm = h_mm
            elif shape == "FLAT_BAR":
                if h_mm <= 0 or t_mm <= 0:
                    raise ValueError(f"{name}: FLAT_BAR requires h > 0 and t > 0")
                w_mm = t_mm
            elif shape == "ANGLE":
                if h_mm <= 0 or w_mm <= 0 or t_mm <= 0 or t_mm >= min(h_mm, w_mm):
                    raise ValueError(f"{name}: ANGLE requires h,w,t > 0 and t < min(h,w)")
            elif shape == "TEE":
                if h_mm <= 0 or w_mm <= 0 or t_mm <= 0 or t_mm >= min(h_mm, w_mm):
                    raise ValueError(f"{name}: TEE requires h,w,t > 0 and t < min(h,w)")
            elif shape in ("BEAM", "UPN"):
                if h_mm <= 0 or w_mm <= 0 or t_mm <= 0 or tw_mm <= 0:
                    raise ValueError(f"{name}: {shape} requires h, w, t, tw > 0")
                if 2.0 * t_mm >= h_mm or tw_mm >= w_mm:
                    raise ValueError(f"{name}: {shape} invalid web/flange proportions (h={h_mm}, w={w_mm}, t={t_mm}, tw={tw_mm})")
            elif shape == "CHANNEL_U":
                if web_mm <= 0 or flange1_mm <= 0 or flange2_mm <= 0 or t_mm <= 0:
                    raise ValueError(f"{name}: CHANNEL_U requires web, flanges, and t > 0")
                if 2.0 * t_mm >= web_mm or t_mm >= min(flange1_mm, flange2_mm):
                    raise ValueError(f"{name}: CHANNEL_U thickness t={t_mm} too large for {flange1_mm}x{web_mm}x{flange2_mm}")

            axis = str(part.get("axis") or ("y" if shape == "SHEET" else "z")).strip().lower()
            if axis not in VALID_AXES:
                raise ValueError(f"{name}: invalid axis '{axis}'; expected one of {VALID_AXES}")

            dims = {
                "h_mm": round(h_mm, 4),
                "w_mm": round(w_mm, 4),
                "t_mm": round(t_mm, 4),
                "tw_mm": round(tw_mm, 4),
                "flange1_mm": round(flange1_mm, 4),
                "flange2_mm": round(flange2_mm, 4),
                "web_mm": round(web_mm, 4),
                "length_mm": round(length_mm, 4),
                "width_mm": round(width_mm, 4),
            }
            if part_detail == "detailed":
                dims.update(_detailed_radii_mm(shape, dims))
            area_mm2 = _ferrus_cross_section_area_mm2(shape, dims, detail_level=part_detail)
            vol_cm3 = (area_mm2 * t_mm / 1000.0) if shape == "SHEET" else (area_mm2 * length_mm / 1000.0)
            dxf_spec = None
            if shape == "SHEET":
                dxf_spec = {"kind": "plate", "w_mm": dims["length_mm"], "d_mm": dims["width_mm"], "holes_mm": None}
            rp.update({
                "shape": shape,
                "axis": axis,
                "sku": matched_sku,
                "catalog_kg_m": catalog_kg_m,
                "dims": dims,
                "dxf_spec": dxf_spec,
                "expected_cm3": round(vol_cm3, 4),
                "estimated_kg": round(vol_cm3 * density / 1000.0, 4),
            })

        elif kind == "extrude_profile":
            outer_raw = _validate_polygon(part.get("outer"), f"{name}.outer")
            outer_mm = [(round(_to_mm(u, units), 4), round(_to_mm(v, units), 4)) for u, v in outer_raw]
            height_raw = part.get("height", part.get("h"))
            if height_raw is None:
                raise ValueError(f"{name}: extrude_profile 'height' must be > 0")
            height_num, height_expr = _eval_num(height_raw, global_env, f"{name}.height")
            if height_num <= 0:
                raise ValueError(f"{name}: extrude_profile 'height' must be > 0")
            height_mm = _to_mm(height_num, units)
            if height_expr:
                param_exprs["H"] = height_expr

            outer_area_mm2 = abs(_polygon_signed_area(outer_mm))
            cutout_area_mm2 = 0.0
            cutouts_mm: list[dict[str, Any]] = []
            for cidx, c in enumerate(part.get("cutouts") or []):
                if not isinstance(c, dict):
                    raise ValueError(f"{name}.cutouts[{cidx}] must be an object")
                ctype = c.get("type")
                if ctype == "circle":
                    cx = round(_to_mm(float(c["cx"]), units), 4)
                    cy = round(_to_mm(float(c["cy"]), units), 4)
                    dia = round(_to_mm(float(c.get("dia", 0.0)), units), 4)
                    if dia <= 0:
                        raise ValueError(f"{name}.cutouts[{cidx}]: circle 'dia' must be > 0")
                    if not _point_in_polygon((cx, cy), outer_mm):
                        raise ValueError(f"{name}.cutouts[{cidx}]: circle center ({cx}, {cy}) outside outer polygon")
                    min_edge_d = min(
                        _point_to_segment_dist((cx, cy), outer_mm[i], outer_mm[(i + 1) % len(outer_mm)])
                        for i in range(len(outer_mm))
                    )
                    if dia / 2.0 >= min_edge_d:
                        raise ValueError(
                            f"{name}.cutouts[{cidx}]: circle radius ({dia / 2.0} mm) breaks outer edge (clearance {min_edge_d:.3f} mm)"
                        )
                    cutout_area_mm2 += math.pi * ((dia / 2.0) ** 2)
                    cutouts_mm.append({"type": "circle", "cx_mm": cx, "cy_mm": cy, "dia_mm": dia})
                elif ctype == "polygon":
                    cpts_raw = _validate_polygon(c.get("points"), f"{name}.cutouts[{cidx}]")
                    cpts_mm = [(round(_to_mm(u, units), 4), round(_to_mm(v, units), 4)) for u, v in cpts_raw]
                    for pt_c in cpts_mm:
                        if not _point_in_polygon(pt_c, outer_mm):
                            raise ValueError(f"{name}.cutouts[{cidx}]: vertex {pt_c} outside outer polygon")
                    for i in range(len(cpts_mm)):
                        a1, a2 = cpts_mm[i], cpts_mm[(i + 1) % len(cpts_mm)]
                        for j in range(len(outer_mm)):
                            b1, b2 = outer_mm[j], outer_mm[(j + 1) % len(outer_mm)]
                            if _segments_intersect(a1, a2, b1, b2):
                                raise ValueError(f"{name}.cutouts[{cidx}]: polygon cutout crosses outer boundary")
                    cutout_area_mm2 += abs(_polygon_signed_area(cpts_mm))
                    cutouts_mm.append({"type": "polygon", "points_mm": cpts_mm})
                else:
                    raise ValueError(f"{name}.cutouts[{cidx}]: unsupported cutout type '{ctype}' (expected 'circle' or 'polygon')")

            net_area_mm2 = outer_area_mm2 - cutout_area_mm2
            if net_area_mm2 <= 1e-6:
                raise ValueError(f"{name}: cutout area ({cutout_area_mm2:.2f}) >= outer area ({outer_area_mm2:.2f})")
            vol_cm3 = net_area_mm2 * height_mm / 1000.0
            rp.update({
                "shape": "EXTRUDE_PROFILE",
                "axis": "y",
                "outer_mm": outer_mm,
                "height_mm": round(height_mm, 4),
                "cutouts_mm": cutouts_mm,
                "dxf_spec": {"kind": "extrude_profile", "outer_mm": outer_mm, "cutouts_mm": cutouts_mm},
                "expected_cm3": round(vol_cm3, 4),
                "estimated_kg": round(vol_cm3 * density / 1000.0, 4),
            })

        elif kind in ("plate", "block"):
            w_num, w_expr = _eval_num(part.get("w"), global_env, f"{name}.w")
            d_num, d_expr = _eval_num(part.get("d"), global_env, f"{name}.d")
            h_num, h_expr = _eval_num(part.get("h"), global_env, f"{name}.h")
            if w_num <= 0 or d_num <= 0 or h_num <= 0:
                raise ValueError(f"{name}: 'w', 'd', 'h' must be > 0")
            w_mm = round(_to_mm(w_num, units), 4)
            d_mm = round(_to_mm(d_num, units), 4)
            h_mm = round(_to_mm(h_num, units), 4)
            if w_expr:
                param_exprs["W"] = w_expr
            if d_expr:
                param_exprs["D"] = d_expr
            if h_expr:
                param_exprs["H"] = h_expr
            holes_mm = None
            hole_vol_mm3 = 0.0
            if kind == "plate" and part.get("holes"):
                holes = part["holes"]
                count = int(holes.get("count", 4))
                if count != 4:
                    raise ValueError(f"{name}: holes 'count' must equal 4 (got {count})")
                inset_mm = round(_to_mm(float(holes.get("inset", 0.0)), units), 4)
                dia_mm = round(_to_mm(float(holes.get("dia", 0.0)), units), 4)
                if inset_mm <= 0 or dia_mm <= 0:
                    raise ValueError(f"{name}: holes 'inset' and 'dia' must be > 0")
                if inset_mm * 2.0 >= w_mm or inset_mm * 2.0 >= d_mm:
                    raise ValueError(f"{name}: hole inset ({inset_mm} mm) too large for plate ({w_mm}x{d_mm} mm)")
                if dia_mm / 2.0 >= inset_mm:
                    raise ValueError(f"{name}: hole radius ({dia_mm / 2.0} mm) exceeds edge inset ({inset_mm} mm)")
                holes_mm = {"inset_mm": inset_mm, "dia_mm": dia_mm, "count": 4}
                hole_vol_mm3 = 4.0 * math.pi * ((dia_mm / 2.0) ** 2) * h_mm
            vol_cm3 = (w_mm * d_mm * h_mm - hole_vol_mm3) / 1000.0
            if vol_cm3 <= 0:
                raise ValueError(f"{name}: computed volume <= 0")
            rp.update({
                "shape": kind.upper(),
                "axis": "y",
                "dims": {"w_mm": w_mm, "d_mm": d_mm, "h_mm": h_mm},
                "holes": holes_mm,
                "dxf_spec": {"kind": "plate", "w_mm": w_mm, "d_mm": d_mm, "holes_mm": holes_mm} if kind == "plate" else None,
                "expected_cm3": round(vol_cm3, 4),
                "estimated_kg": round(vol_cm3 * density / 1000.0, 4),
            })

        elif kind == "sheet_metal_bend":
            l1_num, l1_expr = _eval_num(part.get("l1"), global_env, f"{name}.l1")
            l2_num, l2_expr = _eval_num(part.get("l2"), global_env, f"{name}.l2")
            t_num, t_expr = _eval_num(part.get("t"), global_env, f"{name}.t")
            rin_num, rin_expr = _eval_num(part.get("r_in"), global_env, f"{name}.r_in")
            width_num, width_expr = _eval_num(part.get("width"), global_env, f"{name}.width")
            if min(l1_num, l2_num, t_num, rin_num, width_num) <= 0:
                raise ValueError(f"{name}: l1, l2, t, r_in, width must be > 0")
            l1_mm = round(_to_mm(l1_num, units), 4)
            l2_mm = round(_to_mm(l2_num, units), 4)
            t_mm = round(_to_mm(t_num, units), 4)
            r_in_mm = round(_to_mm(rin_num, units), 4)
            width_mm = round(_to_mm(width_num, units), 4)
            for suf, ex in (("L1", l1_expr), ("L2", l2_expr), ("T", t_expr), ("Rin", rin_expr), ("W", width_expr)):
                if ex:
                    param_exprs[suf] = ex
            r_out_mm = r_in_mm + t_mm
            if r_out_mm >= l1_mm or r_out_mm >= l2_mm:
                raise ValueError(f"{name}: outer bend radius ({r_out_mm} mm) must be < l1 ({l1_mm}) and l2 ({l2_mm})")
            area_mm2 = (l1_mm - r_out_mm) * t_mm + (l2_mm - r_out_mm) * t_mm + (math.pi / 4.0) * (r_out_mm ** 2 - r_in_mm ** 2)
            vol_cm3 = area_mm2 * width_mm / 1000.0
            rp.update({
                "shape": "SHEET_METAL_BEND",
                "axis": "z",
                "dims": {
                    "l1_mm": l1_mm,
                    "l2_mm": l2_mm,
                    "t_mm": t_mm,
                    "r_in_mm": r_in_mm,
                    "width_mm": width_mm,
                },
                "dxf_spec": {
                    "kind": "sheet_metal_bend",
                    "l1_mm": l1_mm,
                    "l2_mm": l2_mm,
                    "t_mm": t_mm,
                    "r_in_mm": r_in_mm,
                    "width_mm": width_mm,
                },
                "expected_cm3": round(vol_cm3, 4),
                "estimated_kg": round(vol_cm3 * density / 1000.0, 4),
            })

        rp["topology_hash"] = _topology_hash(rp)
        resolved_parts.append(rp)

    return {
        "job_name": job_name,
        "units": units,
        "detail_level": default_detail_level,
        "default_finish": default_finish,
        "parametric": parametric,
        "wbs_check": wbs_check,
        "volume_tolerance_cm3": tol_override,
        "global_parameters": global_fusion_params,
        "finish_profiles": FINISH_PROFILES,
        "parts": resolved_parts,
    }


def validate_spec(spec: dict[str, Any], index_path: str | None = None) -> bool:
    resolve_and_validate_spec(spec, index_path=index_path)
    return True


def validate_summary(spec: dict[str, Any], index_path: str | None = None) -> dict[str, Any]:
    resolved = resolve_and_validate_spec(spec, index_path=index_path)
    expected_cm3 = {p["body_name"]: p["expected_cm3"] for p in resolved["parts"]}
    parts_brief = [
        {
            "tag": p["tag"],
            "uid": p["uid"],
            "name": p["name"],
            "type": p["type"],
            "shape": p["shape"],
            "sku": p.get("sku"),
            "finish": p["finish"],
            "expected_cm3": p["expected_cm3"],
            "estimated_kg": p["estimated_kg"],
            "catalog_kg_m": p.get("catalog_kg_m"),
        }
        for p in resolved["parts"]
    ]
    return {
        "valid": True,
        "job_name": resolved["job_name"],
        "units": resolved["units"],
        "parametric": resolved["parametric"],
        "wbs_check": resolved["wbs_check"],
        "part_count": len(resolved["parts"]),
        "expected_cm3": expected_cm3,
        "parts": parts_brief,
    }
