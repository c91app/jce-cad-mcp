"""Structured `{ok, warnings, artifacts, timings}` results and one JSONL log line per tool call."""
from __future__ import annotations

import time
from typing import Any, Callable

from . import runner

_ARTIFACT_KEYS = (
    "plan_path", "staged_pdf", "final_pdf", "draft_pdf", "editable_pdf", "output_pdf",
    "compiled_script_path", "report_dir", "perf_log_path",
)
_ARTIFACT_LIST_KEYS = ("exported_files", "marked_images", "sheet_pngs")


def _artifacts(result: dict[str, Any]) -> list[str]:
    found = [result.get(k) for k in _ARTIFACT_KEYS]
    for key in _ARTIFACT_LIST_KEYS:
        found += list(result.get(key) or [])
    found += list((result.get("nesting_files") or {}).values())
    return list(dict.fromkeys(str(p) for p in found if p))


def run_tool(
    tool: str,
    fn: Callable[[], dict[str, Any]],
    *,
    logged_by_core: bool = False,
    log_path: Any = runner.DEFAULT_LOG_PATH,
) -> dict[str, Any]:
    """Run one tool call. Errors become `ok: false`; calls the core does not log are logged here."""
    t0 = time.perf_counter()
    failed = False
    try:
        out = dict(fn())
    except Exception as exc:
        failed = True
        out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    elapsed = round(time.perf_counter() - t0, 4)
    out.setdefault("ok", True)
    out["warnings"] = list(out.get("warnings") or out.get("capability_warnings") or [])
    out["artifacts"] = _artifacts(out)
    out["timings"] = {**(out.get("stages_s") or {}), "total_s": elapsed}
    if failed or not logged_by_core:
        runner.append_log(
            {"cmd": tool, "ok": bool(out["ok"]), "error": out.get("error"), "elapsed_s": elapsed},
            log_path=log_path,
        )
    return out
