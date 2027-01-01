"""Real-file Fusion script compiler: injects SPEC_JSON into py_compile-checked runtime .py files."""
from __future__ import annotations

import json
import os
from typing import Any

from .catalog import FINISH_PROFILES
from .validator import resolve_and_validate_spec

PKG_DIR = os.path.dirname(os.path.abspath(__file__))
BUILD_RUNTIME_PATH = os.path.join(PKG_DIR, "fusion_runtime_build.py")
VERIFY_RUNTIME_PATH = os.path.join(PKG_DIR, "fusion_runtime_verify.py")
DETAIL_RUNTIME_PATH = os.path.join(PKG_DIR, "fusion_runtime_detail.py")

REPORT_BEGIN = "===FUSION_JOB_REPORT_BEGIN==="
REPORT_END = "===FUSION_JOB_REPORT_END==="
VERIFY_BEGIN = "===FUSION_VERIFY_REPORT_BEGIN==="
VERIFY_END = "===FUSION_VERIFY_REPORT_END==="
DETAIL_BEGIN = "===FUSION_DETAIL_REPORT_BEGIN==="
DETAIL_END = "===FUSION_DETAIL_REPORT_END==="


def _inject_payload(runtime_path: str, payload: dict[str, Any]) -> str:
    with open(runtime_path, "r", encoding="utf-8") as f:
        src = f.read()
    marker = "SPEC_JSON = None"
    if marker not in src:
        raise RuntimeError(f"Runtime template missing '{marker}': {runtime_path}")
    injected = f"SPEC_JSON = {json.dumps(json.dumps(payload))}"
    return src.replace(marker, injected, 1)


def compile_build_script(
    spec: dict[str, Any],
    index_path: str | None = None,
    new_doc: bool = False,
    resolved_spec: dict[str, Any] | None = None,
) -> str:
    """Validate (unless already resolved) & compile a CadJobSpec into ONE atomic Fusion build script."""
    resolved = dict(resolved_spec) if resolved_spec is not None else resolve_and_validate_spec(spec, index_path=index_path)
    resolved["new_doc"] = bool(new_doc)
    return _inject_payload(BUILD_RUNTIME_PATH, resolved)


def compile_verify_script(wbs_check: bool = False) -> str:
    """Compile the read-only Stage 2 Fusion verification audit script."""
    payload = {
        "wbs_check": bool(wbs_check),
        "finish_profiles": FINISH_PROFILES,
    }
    return _inject_payload(VERIFY_RUNTIME_PATH, payload)


def compile_detail_script(
    release_name: str,
    out_dir: str,
    formats: list[str] | None = None,
    per_part_step: bool = False,
    chamfer_mm: float = 0.0,
    parts_filter: list[str] | None = None,
) -> str:
    """Compile the Stage 3 Fusion detailing & fabrication export script."""
    payload = {
        "release_name": release_name,
        "out_dir": os.path.abspath(out_dir),
        "formats": list(formats or ["step", "f3d", "dxf"]),
        "per_part_step": bool(per_part_step),
        "chamfer_mm": float(chamfer_mm or 0.0),
        "parts_filter": list(parts_filter or []),
    }
    return _inject_payload(DETAIL_RUNTIME_PATH, payload)


def parse_marked_json(text: str | None, begin: str, end: str) -> dict[str, Any] | None:
    if not text or begin not in text or end not in text:
        return None
    chunk = text.split(begin, 1)[1].split(end, 1)[0].strip()
    return json.loads(chunk)


def parse_build_report(text: str | None) -> dict[str, Any] | None:
    return parse_marked_json(text, REPORT_BEGIN, REPORT_END)


def parse_verify_report(text: str | None) -> dict[str, Any] | None:
    return parse_marked_json(text, VERIFY_BEGIN, VERIFY_END)


def parse_detail_report(text: str | None) -> dict[str, Any] | None:
    return parse_marked_json(text, DETAIL_BEGIN, DETAIL_END)
