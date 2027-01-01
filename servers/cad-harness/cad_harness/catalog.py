"""Strictly read-only Ferrus S.A. catalog loader, SKU resolver, and finish/alloy profiles.

Reads `catalogo/ferrus_index.json` directly via `json.loads()` — NEVER writes to disk
and NEVER calls `ferrus_catalog.load_catalog()` (which may rewrite the cache on mtime drift).
"""
from __future__ import annotations

import difflib
import json
import os
import re
from functools import lru_cache
from typing import Any

PKG_DIR = os.path.dirname(os.path.abspath(__file__))
BUNDLE_ROOT = os.path.dirname(PKG_DIR)
BUNDLE_INDEX_PATH = os.path.join(BUNDLE_ROOT, "data", "ferrus_index.json")
REPO_ROOT = BUNDLE_ROOT if os.path.isfile(BUNDLE_INDEX_PATH) else os.path.dirname(BUNDLE_ROOT)
DEFAULT_INDEX_PATH = (
    BUNDLE_INDEX_PATH
    if os.path.isfile(BUNDLE_INDEX_PATH)
    else os.path.join(REPO_ROOT, "catalogo", "ferrus_index.json")
)


def resolve_catalog_path(index_path: str | None = None) -> str:
    """Resolve Ferrus catalog path: explicit arg -> CAD_HARNESS_CATALOG -> bundle data/ -> repo catalogo/."""
    if index_path and str(index_path).strip():
        return os.path.abspath(str(index_path).strip())
    env_path = os.environ.get("CAD_HARNESS_CATALOG", "").strip()
    if env_path:
        return os.path.abspath(env_path)
    if os.path.isfile(BUNDLE_INDEX_PATH):
        return BUNDLE_INDEX_PATH
    return DEFAULT_INDEX_PATH

SUPPORTED_FERRUS_SHAPES = (
    "CHS",
    "RHS",
    "SHS",
    "FLAT_BAR",
    "ROUND_BAR",
    "SQUARE_BAR",
    "ANGLE",
    "TEE",
    "BEAM",
    "UPN",
    "CHANNEL_U",
    "SHEET",
)

# Alloy-isolated physical material + visual appearance candidates verified on macOS Fusion.
# IMPORTANT: Material is assigned FIRST, Appearance SECOND (assigning material resets appearance).
# Aluminum NEVER falls back to Steel.
FINISH_PROFILES: dict[str, dict[str, Any]] = {
    "": {
        "label": "Carbon Steel",
        "density_g_cm3": 7.85,
        "material_candidates": [
            "Steel",
            "Steel, Mild",
            "Steel - Standard Structural",
            "Steel - Carbon Steel for Pressure Vessels",
        ],
        "appearance_candidates": [
            "Steel - Satin",
            "Steel - Rough",
            "Steel - Cast",
        ],
    },
    "Inox": {
        "label": "Stainless Steel",
        "density_g_cm3": 7.93,
        "material_candidates": [
            "Stainless Steel",
            "Stainless Steel AISI 304",
            "Stainless Steel 17-4 PH",
            "Steel - Stainless",
        ],
        "appearance_candidates": [
            "Stainless Steel - Brushed Linear Long",
            "Stainless Steel - Polished",
            "Stainless Steel - Satin",
        ],
    },
    "Galv": {
        "label": "Galvanized Steel",
        "density_g_cm3": 7.85,
        "material_candidates": [
            "Steel, Galvanized",
            "Steel",
            "Steel, Mild",
            "Steel - Standard Structural",
        ],
        "appearance_candidates": [
            "Steel - Galvanized (Small)",
            "Steel - Satin",
        ],
    },
    "Aluminio": {
        "label": "Aluminum",
        "density_g_cm3": 2.70,
        "material_candidates": [
            "Aluminum",
            "Aluminum 6061",
            "Aluminum 3003-H14",
            "Aluminum 1100-H14",
            "Aluminum - Moderate-Strength Alloy",
        ],
        "appearance_candidates": [
            "Aluminum - Polished",
            "Aluminum - Satin",
        ],
    },
}

VALID_FINISHES = tuple(FINISH_PROFILES.keys())


def normalize_finish(raw: str | None) -> str:
    if not raw:
        return ""
    s = raw.strip().lower()
    if s in ("", "steel", "aco", "aço", "carbon", "carbon steel"):
        return ""
    if s in ("inox", "stainless", "stainless steel", "aisi 304", "304", "316"):
        return "Inox"
    if s in ("galv", "galv.", "galvanized", "galvanizado", "zincor"):
        return "Galv"
    if s in ("aluminio", "alumínio", "aluminum", "aluminium", "al"):
        return "Aluminio"
    raise ValueError(f"Unsupported finish '{raw}'; expected one of {VALID_FINISHES}")


def _normalize_key(text: str) -> str:
    s = text.strip().lower()
    s = s.replace("×", "x").replace("ø", "o").replace("Ø", "o")
    s = re.sub(r"\s+", " ", s)
    return s


def parse_channel_u_legs(material_name: str, fallback_h: float, fallback_w: float) -> tuple[float, float, float]:
    """Parse 3-leg `AxBxC` from `Calha U 28x32x28x2 mm` -> (flange1_mm, web_mm, flange2_mm).

    In Ferrus `Calhas U`, the first and third numbers are the two flanges and the middle
    number is the web (e.g., `28x32x28` has 28 mm flanges and a 32 mm web).
    """
    m = re.search(
        r"(\d+(?:[.,]\d+)?)\s*[xX×]\s*(\d+(?:[.,]\d+)?)\s*[xX×]\s*(\d+(?:[.,]\d+)?)",
        material_name or "",
    )
    if m:
        f1 = float(m.group(1).replace(",", "."))
        web = float(m.group(2).replace(",", "."))
        f2 = float(m.group(3).replace(",", "."))
        return f1, web, f2
    return float(fallback_w), float(fallback_h), float(fallback_w)


def _enrich_item(raw: dict[str, Any]) -> dict[str, Any]:
    item = dict(raw)
    mat = str(item.get("material", "")).strip()
    shape = str(item.get("shape", "")).strip().upper()
    # Split UPN out of BEAM so UPN builds a U-channel beam, not an I-beam
    if shape == "BEAM" and mat.upper().startswith("UPN"):
        shape = "UPN"
    item["canonical_shape"] = shape
    if shape == "CHANNEL_U":
        f1, web, f2 = parse_channel_u_legs(mat, item.get("h_mm", 0.0), item.get("w_mm", 0.0))
        item["flange1_mm"] = f1
        item["web_mm"] = web
        item["flange2_mm"] = f2
        item["h_mm"] = web
        item["w_mm"] = max(f1, f2)
    return item


@lru_cache(maxsize=8)
def _load_ferrus_index_cached(resolved_path: str) -> tuple[dict[str, Any], ...]:
    if not os.path.isfile(resolved_path):
        raise FileNotFoundError(f"Ferrus catalog index not found: {resolved_path}")
    with open(resolved_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    raw_items = data.get("items", []) if isinstance(data, dict) else data
    return tuple(_enrich_item(it) for it in raw_items)


def load_ferrus_index_readonly(index_path: str | None = None) -> tuple[dict[str, Any], ...]:
    """Read Ferrus catalog index strictly read-only, honoring CAD_HARNESS_CATALOG and bundle paths."""
    return _load_ferrus_index_cached(resolve_catalog_path(index_path))


load_index = load_ferrus_index_readonly


def resolve_sku(sku: str, index_path: str | None = None) -> dict[str, Any]:
    """Resolve an exact (case/whitespace/Ø-insensitive) Ferrus SKU or raise with suggestions."""
    items = load_ferrus_index_readonly(index_path)
    target = _normalize_key(sku)
    by_norm = {_normalize_key(it["material"]): it for it in items}
    hit = by_norm.get(target)
    if hit is None:
        # Also allow omitting trailing " mm"
        hit = by_norm.get(target + " mm")
    if hit is None:
        all_names = [it["material"] for it in items]
        norm_to_orig = {_normalize_key(n): n for n in all_names}
        close = difflib.get_close_matches(target, list(norm_to_orig.keys()), n=5, cutoff=0.45)
        suggestions = [norm_to_orig[c] for c in close]
        hint = f" Did you mean: {suggestions}" if suggestions else ""
        raise ValueError(f"Unknown Ferrus SKU '{sku}'.{hint}")
    if hit["canonical_shape"] == "SPECIAL":
        raise ValueError(
            f"Ferrus SKU '{hit['material']}' is a proprietary SPECIAL profile ({hit.get('sourceSheet')}); "
            "use type='extrude_profile' with explicit 2D contour points instead."
        )
    return dict(hit)


def search_catalog(query: str, limit: int = 15, index_path: str | None = None) -> list[dict[str, Any]]:
    """Read-only substring search across Ferrus SKUs."""
    items = load_ferrus_index_readonly(index_path)
    tokens = [t for t in _normalize_key(query).split() if t]
    out = []
    for it in items:
        hay = _normalize_key(f"{it.get('family', '')} {it.get('canonical_shape', '')} {it.get('material', '')}")
        if all(tok in hay for tok in tokens):
            out.append({
                "sku": it["material"],
                "family": it.get("family"),
                "shape": it["canonical_shape"],
                "h_mm": it.get("h_mm"),
                "w_mm": it.get("w_mm"),
                "t_mm": it.get("t_mm"),
                "tw_mm": it.get("tw_mm"),
                "kg_m": it.get("kg_m"),
            })
            if len(out) >= limit:
                break
    return out


def match_dimensions(
    shape: str,
    h_mm: float = 0.0,
    w_mm: float = 0.0,
    t_mm: float = 0.0,
    tw_mm: float = 0.0,
    tol_mm: float = 0.5,
    index_path: str | None = None,
) -> dict[str, Any] | None:
    """Optional read-only dimensional auto-match for custom profile dimensions."""
    items = load_ferrus_index_readonly(index_path)
    shp = shape.upper()
    best = None
    best_err = float("inf")
    for it in items:
        if it["canonical_shape"] != shp:
            continue
        if shp == "SHEET":
            err = abs(float(it.get("t_mm", 0.0)) - t_mm)
            if err <= tol_mm and err < best_err:
                best_err = err
                best = it
            continue
        ih = float(it.get("h_mm", 0.0))
        iw = float(it.get("w_mm", 0.0))
        it_val = float(it.get("t_mm", 0.0))
        itw = float(it.get("tw_mm", 0.0))
        checks = [abs(ih - h_mm)]
        if shp in ("RHS", "ANGLE", "TEE", "BEAM", "UPN", "CHANNEL_U"):
            checks.append(abs(iw - w_mm))
        if shp not in ("ROUND_BAR", "SQUARE_BAR"):
            checks.append(abs(it_val - t_mm))
        if shp in ("BEAM", "UPN") and tw_mm > 0:
            checks.append(abs(itw - tw_mm))
        max_err = max(checks)
        if max_err <= tol_mm and max_err < best_err:
            best_err = max_err
            best = it
    return dict(best) if best else None
