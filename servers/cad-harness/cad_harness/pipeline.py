"""Deep 3-stage CAD Harness pipeline module (Stage 1 Build, Stage 2 Verify, Stage 3 Detail, Doctor).

Orchestrates validation, compilation, Fusion transport execution, DXF emission,
Engineering Sheet rendering, and JSONL telemetry behind one clean interface.
"""
from __future__ import annotations

import base64
import datetime
import json
import os
import shutil
import sys
import time
from typing import Any, Callable

from . import audit as _audit
from . import catalog as _catalog
from . import compiler as _compiler
from . import dxf_writer as _dxf_writer
from . import sheet_renderer as _sheet_renderer
from . import transport as _transport
from . import validator as _validator

REPO_ROOT = _catalog.REPO_ROOT
DEFAULT_EXPORTS_DIR = os.path.join(REPO_ROOT, "exports", "cad_harness")
DEFAULT_LOG = os.path.join(DEFAULT_EXPORTS_DIR, "runs.jsonl")


def safe_filename(name: str, default: str = "job") -> str:
    """Sanitize a component/job/release name into a portable filename stem."""
    cleaned = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in (name or "")).strip("_")
    return cleaned or default


def resolve_exports_dir() -> str:
    """Resolve exports directory: CAD_HARNESS_EXPORT_DIR env var -> repo/bundle exports/cad_harness."""
    env_dir = os.environ.get("CAD_HARNESS_EXPORT_DIR", "").strip()
    if env_dir:
        return os.path.abspath(env_dir)
    return DEFAULT_EXPORTS_DIR


def resolve_log_path(log_path: str | None = None) -> str | None:
    """Resolve JSONL log path: explicit arg -> FUSION_HARNESS_LOG -> <exports_dir>/runs.jsonl."""
    if log_path is not None:
        return log_path
    if "FUSION_HARNESS_LOG" in os.environ:
        env_log = os.environ.get("FUSION_HARNESS_LOG", "").strip()
        if not env_log:
            return ""
        return os.path.abspath(env_log)
    return os.path.join(resolve_exports_dir(), "runs.jsonl")


def resolve_addin_dir(platform: str | None = None) -> str:
    """Resolve Autodesk Fusion AddIns directory for macOS (darwin) or Windows (win32)."""
    plat = platform or sys.platform
    if plat == "win32":
        appdata = os.environ.get("APPDATA", "").strip() or os.path.expanduser("~")
        return os.path.join(appdata, "Autodesk", "Autodesk Fusion 360", "API", "AddIns")
    return os.path.expanduser("~/Library/Application Support/Autodesk/Autodesk Fusion/API/AddIns")


def append_log(log_path: str | None, entry: dict[str, Any]) -> None:
    if not log_path:
        return
    try:
        parent = os.path.dirname(os.path.abspath(log_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        entry = {"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(), **entry}
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _resolve_transport(
    transport: _transport.FusionTransport | None,
    url: str | None,
) -> _transport.FusionTransport:
    return transport if transport is not None else _transport.HttpFusionAdapter(url=url)


def _execute_fusion_script(
    script: str,
    parser_fn: Callable[[str | None], dict[str, Any] | None],
    *,
    tx: _transport.FusionTransport,
    timeout: int,
) -> tuple[dict[str, Any], str, dict[str, Any] | None, float]:
    """Single unified Fusion round-trip: health -> timed run_script -> text extract -> parse report."""
    health = tx.health(timeout=min(timeout, 10))
    if health.get("status") != "healthy":
        raise RuntimeError(f"Fusion add-in unhealthy: {health}")

    t0 = time.perf_counter()
    res = tx.run_script(script, timeout=timeout)
    dt = time.perf_counter() - t0

    texts = [c["text"] for c in res.get("content", []) if c.get("type") == "text"]
    raw_text = "\n".join(texts)
    report = parser_fn(raw_text)
    return res, raw_text, report, dt


def execute_build_spec(
    spec: dict[str, Any],
    shot_path: str | None = None,
    sheet_path: str | None = None,
    new_doc: bool = False,
    timeout: int = 45,
    url: str | None = None,
    log_path: str | None = None,
    transport: _transport.FusionTransport | None = None,
) -> dict[str, Any]:
    """Stage 1: validate once -> health -> 1 atomic build -> verify -> optional shot/sheet -> log."""
    log_path = resolve_log_path(log_path)
    exports_dir = resolve_exports_dir()
    resolved = _validator.resolve_and_validate_spec(spec)
    job_name = resolved["job_name"]
    part_names = [p["name"] for p in resolved["parts"]]
    safe = safe_filename(job_name, "job")

    if sheet_path == "auto":
        sheet_path = os.path.join(exports_dir, f"{safe}_sheet.png")
    if shot_path == "auto" or (sheet_path and not shot_path):
        shot_path = os.path.join(exports_dir, f"{safe}.png")

    tx = _resolve_transport(transport, url)
    script = _compiler.compile_build_script(spec, new_doc=new_doc, resolved_spec=resolved)
    res, raw_text, report, build_dt = _execute_fusion_script(
        script, _compiler.parse_build_report, tx=tx, timeout=timeout
    )

    if res.get("isError") or report is None or not report.get("ok"):
        stage = "execute" if res.get("isError") else "verify"
        msg = res.get("message", "Execution failed") if res.get("isError") else (
            "Missing structured build report" if report is None else "Build verification checks failed"
        )
        summary = {
            "ok": False,
            "job_name": job_name,
            "stage": stage,
            "elapsed_s": round(build_dt, 3),
            "message": msg,
            "output": raw_text if report is None else "",
            "report": report,
            "shot": None,
        }
        append_log(log_path, {"cmd": "build_design", "job_name": job_name, "parts": part_names, "ok": False, "stage": stage, "elapsed_s": summary["elapsed_s"], "error": msg})
        return summary

    shot_dt = 0.0
    saved_shot = None
    if shot_path:
        t_shot = time.perf_counter()
        shot_res = tx.get_screenshot(view="iso-top-right", width=800, height=600, timeout=timeout)
        shot_dt = time.perf_counter() - t_shot
        if shot_res.get("isError"):
            summary = {
                "ok": False,
                "job_name": job_name,
                "stage": "shot",
                "elapsed_s": round(build_dt + shot_dt, 3),
                "message": shot_res.get("message", "Screenshot failed"),
                "report": report,
                "shot": None,
            }
            append_log(log_path, {"cmd": "build_design", "job_name": job_name, "parts": part_names, "ok": False, "stage": "shot", "elapsed_s": summary["elapsed_s"], "error": summary["message"]})
            return summary
        for item in shot_res.get("content", []):
            if item.get("type") == "image":
                parent = os.path.dirname(os.path.abspath(shot_path))
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with open(shot_path, "wb") as f:
                    f.write(base64.b64decode(item["data"]))
                saved_shot = shot_path
                break

    summary: dict[str, Any] = {
        "ok": True,
        "job_name": job_name,
        "stage": "done",
        "build_elapsed_s": round(build_dt, 3),
        "shot_elapsed_s": round(shot_dt, 3),
        "elapsed_s": round(build_dt + shot_dt, 3),
        "report": report,
        "shot": saved_shot,
        "sheet": None,
    }
    if sheet_path:
        verify_for_sheet = execute_verify_design(
            wbs_check=resolved["wbs_check"], timeout=timeout, url=url, log_path="", transport=tx
        )
        if not verify_for_sheet.get("ok"):
            summary["ok"] = False
            summary["stage"] = "verify"
        sheet_info = _sheet_renderer.render_engineering_sheet(
            resolved_spec=resolved,
            build_summary=summary,
            out_png_path=sheet_path,
            shot_png_path=saved_shot,
            verify_summary=verify_for_sheet,
        )
        summary["sheet"] = sheet_info
        summary["verify_summary"] = verify_for_sheet

    append_log(log_path, {
        "cmd": "build_design",
        "job_name": job_name,
        "parts": part_names,
        "ok": summary["ok"],
        "build_elapsed_s": summary["build_elapsed_s"],
        "shot_elapsed_s": summary["shot_elapsed_s"],
        "elapsed_s": summary["elapsed_s"],
        "body_count": report.get("body_count"),
        "parameter_count": report.get("parameter_count"),
        "shot": saved_shot,
        "sheet": (summary["sheet"] or {}).get("png_path"),
    })
    return summary


def execute_verify_design(
    wbs_check: bool = False,
    timeout: int = 45,
    url: str | None = None,
    log_path: str | None = None,
    transport: _transport.FusionTransport | None = None,
) -> dict[str, Any]:
    """Stage 2: Read-only engineering audit on the active Fusion design."""
    log_path = resolve_log_path(log_path)
    tx = _resolve_transport(transport, url)
    script = _compiler.compile_verify_script(wbs_check=wbs_check)
    res, raw_text, report, dt = _execute_fusion_script(
        script, _compiler.parse_verify_report, tx=tx, timeout=timeout
    )

    if res.get("isError") or report is None:
        summary = {
            "ok": False,
            "elapsed_s": round(dt, 3),
            "message": res.get("message", "Verification execution failed"),
            "output": raw_text,
            "report": report,
        }
        append_log(log_path, {"cmd": "verify_design", "ok": False, "elapsed_s": summary["elapsed_s"], "error": summary["message"]})
        return summary

    report = _audit.audit_verify_report(report, wbs_check=wbs_check)
    summary = {
        "ok": bool(report.get("ok")),
        "elapsed_s": round(dt, 3),
        "report": report,
    }
    append_log(log_path, {
        "cmd": "verify_design",
        "ok": summary["ok"],
        "elapsed_s": summary["elapsed_s"],
        "body_count": report.get("body_count"),
        "interference_count": report.get("interference_count"),
        "unconstrained_sketch_count": report.get("unconstrained_sketch_count"),
    })
    return summary


def execute_detail_design(
    release_name: str = "release",
    formats: list[str] | None = None,
    per_part_step: bool = False,
    chamfer_mm: float = 0.0,
    k_factor: float = 0.44,
    parts_filter: list[str] | None = None,
    out_dir: str | None = None,
    timeout: int = 45,
    url: str | None = None,
    log_path: str | None = None,
    transport: _transport.FusionTransport | None = None,
) -> dict[str, Any]:
    """Stage 3: Post-build detailing (idempotent chamfers), STEP/F3D/DXF exports + manifest.json."""
    log_path = resolve_log_path(log_path)
    fmts = [f.strip().lower() for f in (formats or ["step", "f3d", "dxf"])]
    invalid_fmts = [f for f in fmts if f not in ("step", "f3d", "dxf")]
    if invalid_fmts:
        raise ValueError(f"Unsupported export formats: {invalid_fmts}; expected subset of ['step', 'f3d', 'dxf']")
    if chamfer_mm < 0:
        raise ValueError(f"chamfer_mm must be >= 0 (got {chamfer_mm})")
    if not (0.0 < k_factor < 1.0):
        raise ValueError(f"k_factor must be in (0, 1) (got {k_factor})")

    safe_rel = safe_filename(release_name, "release")
    target_dir = os.path.abspath(out_dir) if out_dir else os.path.join(resolve_exports_dir(), safe_rel)
    os.makedirs(target_dir, exist_ok=True)

    tx = _resolve_transport(transport, url)
    script = _compiler.compile_detail_script(
        release_name=safe_rel,
        out_dir=target_dir,
        formats=fmts,
        per_part_step=per_part_step,
        chamfer_mm=chamfer_mm,
        parts_filter=parts_filter,
    )
    res, raw_text, report, dt = _execute_fusion_script(
        script, _compiler.parse_detail_report, tx=tx, timeout=timeout
    )

    if res.get("isError") or report is None:
        summary = {
            "ok": False,
            "release_name": safe_rel,
            "out_dir": target_dir,
            "elapsed_s": round(dt, 3),
            "message": res.get("message", "Detail export execution failed"),
            "output": raw_text,
            "report": report,
        }
        append_log(log_path, {"cmd": "detail_design", "release_name": safe_rel, "ok": False, "elapsed_s": summary["elapsed_s"], "error": summary["message"]})
        return summary

    exported_files = list(report.get("exported_files") or [])
    if "dxf" in fmts:
        dxf_dir = os.path.join(target_dir, "dxf")
        os.makedirs(dxf_dir, exist_ok=True)
        for item in report.get("dxf_specs") or []:
            comp_name = item["component"]
            safe_comp = safe_filename(comp_name, "part")
            entry = _dxf_writer.write_dxf_for_spec(
                item["dxf_spec"], dxf_dir, safe_comp, comp_name, k_factor=k_factor
            )
            if entry is not None:
                exported_files.append(entry)

    manifest_path = os.path.join(target_dir, "manifest.json")
    manifest = {
        "release_name": safe_rel,
        "document": report.get("document", ""),
        "ok": bool(report.get("ok")),
        "formats": fmts,
        "chamfer_mm": chamfer_mm,
        "k_factor": k_factor,
        "elapsed_s": round(dt, 3),
        "chamfers": report.get("chamfers") or [],
        "exported_files": exported_files,
        "warnings": report.get("warnings") or [],
        "errors": report.get("errors") or [],
    }
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)

    summary = {
        "ok": manifest["ok"],
        "release_name": safe_rel,
        "out_dir": target_dir,
        "manifest": manifest_path,
        "elapsed_s": manifest["elapsed_s"],
        "file_count": len(exported_files),
        "report": manifest,
    }
    append_log(log_path, {
        "cmd": "detail_design",
        "release_name": safe_rel,
        "ok": summary["ok"],
        "elapsed_s": summary["elapsed_s"],
        "file_count": summary["file_count"],
        "manifest": manifest_path,
    })
    return summary


def run_doctor(
    url: str | None = None,
    timeout: int = 5,
    offline: bool = False,
    transport: _transport.FusionTransport | None = None,
    health_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Preflight diagnostics for cross-PC portability (Python, uv, catalog, rasterizer, exports, Fusion)."""
    checks: list[dict[str, Any]] = []
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 10)
    checks.append({
        "name": "python",
        "ok": py_ok,
        "required": True,
        "detail": f"Python {py_ver} ({sys.executable})",
    })

    uv_path = shutil.which("uv")
    checks.append({
        "name": "uv",
        "ok": bool(uv_path),
        "required": False,
        "detail": uv_path or "uv not found on PATH (optional; required only for MCP stdio server)",
    })

    cat_path = _catalog.resolve_catalog_path()
    try:
        items = _catalog.load_ferrus_index_readonly(cat_path)
        cat_ok = len(items) > 0
        cat_detail = f"{len(items)} SKUs loaded read-only from {cat_path}"
    except Exception as exc:
        cat_ok = False
        cat_detail = str(exc)
    checks.append({
        "name": "catalog",
        "ok": cat_ok,
        "required": True,
        "detail": cat_detail,
    })

    rast = _sheet_renderer.find_svg_rasterizer()
    checks.append({
        "name": "rasterizer",
        "ok": rast["kind"] is not None,
        "required": False,
        "detail": f"{rast['name']} ({rast['path']})" if rast["path"] else "svg-only (no rsvg-convert or Edge/Chrome found)",
    })

    exports_dir = resolve_exports_dir()
    try:
        os.makedirs(exports_dir, exist_ok=True)
        probe = os.path.join(exports_dir, ".doctor_write_probe")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
        exp_ok = True
        exp_detail = f"writable: {exports_dir}"
    except OSError as exc:
        exp_ok = False
        exp_detail = f"not writable ({exports_dir}): {exc}"
    checks.append({
        "name": "exports_dir",
        "ok": exp_ok,
        "required": True,
        "detail": exp_detail,
    })

    tx = transport if transport is not None else _transport.HttpFusionAdapter(url=url)
    fusion_url = tx.url
    if offline:
        checks.append({
            "name": "fusion_addin",
            "ok": True,
            "required": False,
            "detail": f"skipped (--offline); configured URL: {fusion_url}",
        })
    else:
        try:
            h = health_fn(timeout=timeout, url=url) if (health_fn is not None and transport is None) else tx.health(timeout=timeout)
            f_ok = h.get("status") == "healthy"
            f_detail = f"healthy at {fusion_url} ({h})" if f_ok else f"unhealthy at {fusion_url}: {h}"
        except Exception as exc:
            f_ok = False
            f_detail = f"unreachable at {fusion_url}: {exc}"
        checks.append({
            "name": "fusion_addin",
            "ok": f_ok,
            "required": True,
            "detail": f_detail,
        })

    overall_ok = all(c["ok"] for c in checks if c["required"])
    return {
        "ok": overall_ok,
        "platform": sys.platform,
        "offline": offline,
        "checks": checks,
        "paths": {
            "catalog": cat_path,
            "exports_dir": exports_dir,
            "log": resolve_log_path() or "",
            "addin_dir": resolve_addin_dir(),
            "fusion_url": fusion_url,
        },
    }
