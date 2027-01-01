"""Environment preflight. `offline=True` skips the CAD hosts and only warns about optional tools."""
from __future__ import annotations

import json
import shutil
import sys
import time
import urllib.request
import zipfile
from typing import Any

POPPLER_TOOLS = ("pdfinfo", "pdftotext", "pdftocairo", "pdftoppm")


def run_doctor(*, offline: bool = False) -> dict[str, Any]:
    t0 = time.perf_counter()
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool | None, detail: str, required: bool = True) -> None:
        checks.append({"name": name, "ok": ok, "required": required, "detail": detail})

    py_ok = sys.version_info >= (3, 11)
    add("python", py_ok, f"{sys.version.split()[0]} (needs 3.11+)")

    uv = shutil.which("uv")
    add("uv", bool(uv), uv or "not found; needed to run the MCP server", required=not offline)

    from .template_spec import TEMPLATE_PATH

    try:
        with zipfile.ZipFile(TEMPLATE_PATH) as z:
            json.loads(z.read("drawing.json"))
        add("template", True, str(TEMPLATE_PATH))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        add("template", False, f"{TEMPLATE_PATH}: {exc}")

    if py_ok:
        from .pdfcheck.report import load_rules

        try:
            add("pdf_rules", True, f"{len(load_rules()['rule'])} rules")
        except (OSError, KeyError, ValueError) as exc:
            add("pdf_rules", False, str(exc))

    missing = [t for t in POPPLER_TOOLS if not shutil.which(t)]
    add("poppler", not missing, f"missing: {', '.join(missing)}" if missing else "found", required=not offline)

    if offline:
        add("solidcraft_cli", None, "skipped (--offline)", required=False)
        add("fusion_addin", None, "skipped (--offline)", required=False)
    else:
        from .backends.fusion import DEFAULT_FUSION_URL, _fusion_health
        from .sc_helpers import resolve_solidcraft_cli

        cli = resolve_solidcraft_cli()
        add("solidcraft_cli", cli is not None, str(cli) if cli else "not found", required=False)
        try:
            healthy = _fusion_health(DEFAULT_FUSION_URL).get("status") == "healthy"
            detail = f"{DEFAULT_FUSION_URL} {'healthy' if healthy else 'unhealthy'}"
        except (OSError, ValueError, AttributeError) as exc:
            healthy, detail = False, f"{DEFAULT_FUSION_URL} unreachable: {exc}"
        add("fusion_addin", healthy, detail, required=False)
        add("cad_backend", cli is not None or healthy, "at least one of SolidCraft or Fusion is needed to draw")

    return {
        "ok": all(c["ok"] for c in checks if c["required"]),
        "warnings": [f"{c['name']}: {c['detail']}" for c in checks if c["ok"] is False and not c["required"]],
        "artifacts": [],
        "timings": {"total_s": round(time.perf_counter() - t0, 4)},
        "checks": checks,
    }
