"""Host-side Stage 2 engineering audit module (pure Python 3 stdlib, 100% offline-testable).

Evaluates raw Fusion Stage 2 verification facts against:
1. Canonical JCE WBS naming grammar (`wbs.validate_wbs_name`)
2. Alloy-density-scaled Ferrus catalog mass checks (`catalog.FINISH_PROFILES`), including
   planar `SHEET` area mass (`kg_m * length_m * width_m`)
3. World-space floor alignment (`world_bbox_min_cm[1] < floor_tol_cm`)
"""
from __future__ import annotations

from typing import Any

from . import catalog as _catalog
from . import wbs as _wbs


def compute_expected_ferrus_mass_kg(
    *,
    kg_m: float,
    length_mm: float,
    width_mm: float = 0.0,
    shape: str = "",
    finish: str = "",
) -> float:
    """Compute alloy-density-scaled expected mass (kg) for a Ferrus catalog part."""
    rho = float(_catalog.FINISH_PROFILES.get(finish, {}).get("density_g_cm3", 7.85))
    len_m = float(length_mm) / 1000.0
    if shape.upper() == "SHEET" and float(width_mm) > 0.0:
        area_m2 = len_m * (float(width_mm) / 1000.0)
        return kg_m * (rho / 7.85) * area_m2
    return kg_m * (rho / 7.85) * len_m


def audit_verify_report(
    report: dict[str, Any],
    *,
    wbs_check: bool = False,
    floor_tol_cm: float = -0.05,
) -> dict[str, Any]:
    """Run host-side Stage 2 engineering audits on a Fusion verify report and return enriched report."""
    out = dict(report)
    warnings = list(out.get("warnings") or [])
    hygiene_errors = list(out.get("hygiene_errors") or [])
    wbs_errors = list(out.get("wbs_errors") or [])
    bodies = list(out.get("bodies") or [])
    mass_checks = list(out.get("mass_checks") or [])

    # 1. Host-side canonical WBS check (single source of truth: wbs.py)
    if wbs_check:
        seen_comps: set[str] = set()
        for b in bodies:
            comp = str(b.get("component") or "")
            if not comp or comp in seen_comps:
                continue
            seen_comps.add(comp)
            ok_wbs, _msg = _wbs.validate_wbs_name(comp)
            err_tag = f"wbs_invalid:{comp}"
            if not ok_wbs and err_tag not in wbs_errors:
                wbs_errors.append(err_tag)

    # 2. Host-side floor alignment check (Y-up XZ floor at y = 0)
    floor_issues: list[dict[str, Any]] = []
    for b in bodies:
        bb_min = b.get("world_bbox_min_cm")
        if isinstance(bb_min, list) and len(bb_min) >= 2:
            y_min = float(bb_min[1])
            if y_min < floor_tol_cm:
                occ = str(b.get("occurrence") or b.get("component") or "unknown")
                floor_issues.append({"occurrence": occ, "y_min_cm": round(y_min, 3)})
                warn_tag = f"floor_below_zero:{occ}:y_min={y_min:.3f}cm"
                if warn_tag not in warnings:
                    warnings.append(warn_tag)

    # 3. Host-side Ferrus mass check (supports occurrence_meta if emitted by thin Fusion adapter)
    occ_meta = out.get("occurrence_meta")
    if isinstance(occ_meta, list) and occ_meta:
        mass_checks = []
        for meta in occ_meta:
            kg_m = meta.get("kg_m")
            length_mm = meta.get("length_mm")
            if not kg_m or not length_mm:
                continue
            occ = str(meta.get("occurrence") or "")
            sku = str(meta.get("sku") or "")
            shape = str(meta.get("shape") or "")
            finish = str(meta.get("finish") or "")
            width_mm = float(meta.get("width_mm") or 0.0)
            actual_kg = float(meta.get("actual_kg") or 0.0)
            expected_kg = compute_expected_ferrus_mass_kg(
                kg_m=float(kg_m),
                length_mm=float(length_mm),
                width_mm=width_mm,
                shape=shape,
                finish=finish,
            )
            if expected_kg <= 0:
                continue
            delta_pct = round(((actual_kg - expected_kg) / expected_kg) * 100.0, 2)
            tol_pct = 12.0 if shape in ("BEAM", "UPN", "RHS", "SHS", "ANGLE", "TEE", "CHANNEL_U") else 5.0
            abs_d = abs(delta_pct)
            if abs_d <= tol_pct:
                status = "ok"
            elif abs_d <= 25.0:
                status = "warning"
                w = f"mass_drift:{occ}:{delta_pct}% (sku={sku})"
                if w not in warnings:
                    warnings.append(w)
            else:
                status = "warning"
                w = f"catalog_mass_anomaly:{occ}:{delta_pct}% (sku={sku})"
                if w not in warnings:
                    warnings.append(w)
            mass_checks.append({
                "occurrence": occ,
                "sku": sku,
                "shape": shape,
                "finish": finish,
                "actual_kg": round(actual_kg, 4),
                "expected_kg": round(expected_kg, 4),
                "delta_pct": delta_pct,
                "tol_pct": tol_pct,
                "status": status,
            })

    out["warnings"] = warnings
    out["hygiene_errors"] = hygiene_errors
    out["wbs_errors"] = wbs_errors
    out["mass_checks"] = mass_checks
    out["floor_issues"] = floor_issues
    out["ok"] = (
        bool(out.get("ok", True))
        and int(out.get("interference_count", 0)) == 0
        and int(out.get("unconstrained_sketch_count", 0)) == 0
        and len(hygiene_errors) == 0
        and len(wbs_errors) == 0
    )
    return out
