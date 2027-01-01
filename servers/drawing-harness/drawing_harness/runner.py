"""Drawing harness orchestrator, JSONL telemetry and an optional read-only BOM lookup."""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .backends import get_backend
from .models import validate_drawing_plan
from .paths import EXPORTS_DIR, LOG_PATH
from .planner import plan_drawing as _plan_drawing
from .verifier import release_pdf, verify_pdf

DEFAULT_EXPORTS_DIR = EXPORTS_DIR
DEFAULT_LOG_PATH = LOG_PATH


def append_log(record: dict[str, Any], log_path: Path | str | None = DEFAULT_LOG_PATH) -> None:
    if not log_path:
        return
    p = Path(log_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **record}
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def load_bom_rows_readonly(
    product_code: str,
    db_path: Path | str | None = None,
    *,
    variant_code: str | None = None,
) -> list[dict[str, Any]]:
    """Opt-in read-only BOM lookup from a SQLite database exposing a `v_variant_flat_bom` view.

    Used only when `db_path` or `DRAWING_HARNESS_BOM_DB` names a database; opened with `?mode=ro`.
    """
    db_path = db_path or os.environ.get("DRAWING_HARNESS_BOM_DB")
    if not db_path:
        return []
    p = Path(db_path)
    if not p.exists():
        return []
    uri = f"{p.resolve().as_uri()}?mode=ro"
    rows: list[dict[str, Any]] = []
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') AND name = 'v_variant_flat_bom'"
        )
        if not cur.fetchone():
            return []
        if variant_code:
            q = conn.execute(
                "SELECT wbs_id, short_id, descricao, material, dimensoes, qty "
                "FROM v_variant_flat_bom "
                "WHERE product_code = ? AND variant_code = ? "
                "ORDER BY wbs_id, short_id LIMIT 100",
                (product_code, variant_code),
            )
        else:
            q = conn.execute(
                "SELECT wbs_id, short_id, descricao, material, dimensoes, qty "
                "FROM v_variant_flat_bom "
                "WHERE product_code = ? "
                "ORDER BY wbs_id, short_id LIMIT 100",
                (product_code,),
            )
        for idx, r in enumerate(q.fetchall(), start=1):
            rows.append({
                "tag": f"P{idx}",
                "id": str(r["wbs_id"] or r["short_id"] or f"PART_{idx}"),
                "descricao": str(r["descricao"] or "Peça"),
                "material": str(r["material"] or ""),
                "dimensoes": str(r["dimensoes"] or "").replace(",", "."),
                "qtd": max(1, int(round(float(r["qty"] or 1)))),
            })
    return rows


def execute_plan_drawing(
    request: dict[str, Any],
    *,
    out_path: str | Path | None = None,
    log_path: str | Path | None = DEFAULT_LOG_PATH,
) -> dict[str, Any]:
    """Stage 1: Offline CAD-agnostic 2D layout planning + backend routing."""
    t0 = time.perf_counter()
    plan = _plan_drawing(request)
    dt = round(time.perf_counter() - t0, 4)

    target = Path(out_path) if out_path else (DEFAULT_EXPORTS_DIR / f"{plan['job_name']}_plan.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")

    result = dict(plan)
    result["plan_path"] = str(target.resolve())
    result["elapsed_s"] = dt
    append_log({
        "cmd": "plan_drawing",
        "ok": True,
        "job_name": plan["job_name"],
        "plan_id": plan["plan_id"],
        "backend": plan["backend"],
        "family": plan["family"],
        "sheet_format": plan["sheet_format"],
        "primary_scale": plan["primary_scale"],
        "warnings": len(plan["capability_warnings"]),
        "elapsed_s": dt,
    }, log_path=log_path)
    return result


def execute_build_drawing(
    plan_or_request: dict[str, Any],
    *,
    backend: str | None = None,
    dry_run: bool = False,
    out_dir: str | Path | None = None,
    fusion_url: str | None = None,
    cli_exe: str | None = None,
    log_path: str | Path | None = DEFAULT_LOG_PATH,
) -> dict[str, Any]:
    """Stage 2: Dispatch canonical DrawingPlan to SolidCraft or Fusion backend."""
    if "plan_id" in plan_or_request and "views" in plan_or_request:
        plan = dict(plan_or_request)
        if backend and backend != "auto":
            plan["backend"] = backend
            plan["routing_reason"] = f"Overridden at build time to backend='{backend}'"
            be = get_backend(backend)
            plan["capability_warnings"] = be.check_plan(plan)
        plan = validate_drawing_plan(plan)
    else:
        req = dict(plan_or_request)
        if backend:
            req["backend"] = backend
        plan = _plan_drawing(req)

    target_dir = Path(out_dir) if out_dir else (DEFAULT_EXPORTS_DIR / plan["job_name"])
    be = get_backend(plan["backend"])
    res = be.build(
        plan,
        target_dir,
        dry_run=dry_run,
        fusion_url=fusion_url,
        cli_exe=cli_exe,
    )
    append_log({
        "cmd": "build_drawing",
        "ok": res["ok"],
        "job_name": res["job_name"],
        "plan_id": res["plan_id"],
        "backend": res["backend"],
        "dry_run": res["dry_run"],
        "staged_pdf": res["staged_pdf"],
        "error": res["error"],
        "elapsed_s": res["elapsed_s"],
    }, log_path=log_path)
    return res


def execute_verify_drawing(
    pdf_path: str | Path,
    *,
    log_path: str | Path | None = DEFAULT_LOG_PATH,
) -> dict[str, Any]:
    """Stage 3: Run CAD-agnostic rules.toml verification against any drawing PDF."""
    t0 = time.perf_counter()
    rep = verify_pdf(pdf_path)
    dt = round(time.perf_counter() - t0, 4)
    append_log({
        "cmd": "verify_drawing",
        "ok": rep["ok"],
        "result": rep["result"],
        "pdf": rep["pdf"],
        "fail_count": rep["fail_count"],
        "warn_count": rep["warn_count"],
        "elapsed_s": dt,
    }, log_path=log_path)
    return rep


def execute_release_drawing(
    staged_pdf: str | Path,
    final_pdf: str | Path,
    *,
    make_editable: bool = True,
    extra_gate_ok: bool = True,
    gate_a_report: dict[str, Any] | None = None,
    log_path: str | Path | None = DEFAULT_LOG_PATH,
) -> dict[str, Any]:
    """Stage 4: Non-destructive dual-gate release (Gate A + Gate B PASSED -> final PDF; else _DRAFT)."""
    t0 = time.perf_counter()
    res = release_pdf(
        staged_pdf,
        final_pdf,
        make_editable=make_editable,
        extra_gate_ok=extra_gate_ok,
        gate_a_report=gate_a_report,
    )
    dt = round(time.perf_counter() - t0, 4)
    append_log({
        "cmd": "release_drawing",
        "ok": res["released"],
        "result": res["result"],
        "gate_a_ok": res.get("gate_a_ok"),
        "gate_b_ok": res.get("gate_b_ok"),
        "final_pdf": res["final_pdf"],
        "draft_pdf": res["draft_pdf"],
        "editable_pdf": res["editable_pdf"],
        "elapsed_s": dt,
    }, log_path=log_path)
    return res


def preview_release_drawing(
    staged_pdf: str | Path,
    final_pdf: str | Path,
    *,
    extra_gate_ok: bool = True,
    gate_a_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dry run of a release: check both gates without writing any drawing file."""
    rep = verify_pdf(staged_pdf)
    gate_a_ok = bool(extra_gate_ok) and (gate_a_report is None or gate_a_report.get("ok") is True)
    gate_b_ok = rep["result"] == "PASSED"
    return {
        "ok": True,
        "dry_run": True,
        "would_release": gate_a_ok and gate_b_ok,
        "released": False,
        "gate_a_ok": gate_a_ok,
        "gate_b_ok": gate_b_ok,
        "gate_b_result": rep["result"],
        "planned_final_pdf": str(Path(final_pdf).resolve()),
        "faults": rep["faults"],
        "report_dir": rep["report_dir"],
    }
