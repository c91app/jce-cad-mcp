"""Autodesk Fusion 2D Drawing backend adapter (`adsk.drawing` over local HTTP :9100)."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ..completeness import evaluate_pack_completeness
from ..models import make_build_result
from ..part_rules import EmittedSheetLedger, PartGeometryFacts
from .base import DrawingBackend

RUNTIME_PATH = Path(__file__).resolve().parent.parent / "fusion_runtime_drawing.py"
DEFAULT_FUSION_URL = os.environ.get("FUSION_MCP_URL") or "http://localhost:9100"
DRAWING_BEGIN = "===FUSION_DRAWING_REPORT_BEGIN==="
DRAWING_END = "===FUSION_DRAWING_REPORT_END==="


def compile_fusion_drawing_script(plan: dict[str, Any], out_dir: Path) -> str:
    """Inject canonical DrawingPlan + out_dir into the py_compile-checked Fusion runtime."""
    src = RUNTIME_PATH.read_text(encoding="utf-8")
    marker = "PLAN_JSON = None"
    if marker not in src:
        raise RuntimeError(f"Runtime template missing '{marker}': {RUNTIME_PATH}")
    payload = dict(plan)
    payload["out_dir"] = str(out_dir.resolve())
    injected = f"PLAN_JSON = {json.dumps(json.dumps(payload))}"
    return src.replace(marker, injected, 1)


def _fusion_health(url: str, timeout: int = 5) -> dict[str, Any]:
    req = urllib.request.Request(f"{url.rstrip('/')}/health", method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _fusion_exec(url: str, script: str, timeout: int = 60) -> dict[str, Any]:
    body = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "execute_api_script", "arguments": {"script": script}},
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{url.rstrip('/')}/mcp",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "error" in data:
        raise RuntimeError(f"Fusion RPC error: {data['error']}")
    return data.get("result") or {}


def _parse_report(text: str) -> dict[str, Any] | None:
    if DRAWING_BEGIN not in text or DRAWING_END not in text:
        return None
    chunk = text.split(DRAWING_BEGIN, 1)[1].split(DRAWING_END, 1)[0].strip()
    return json.loads(chunk)


class FusionBackend(DrawingBackend):
    name = "fusion"

    def capabilities(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "supports_step_direct": False,
            "supports_fusion_native": True,
            "supports_balloons": False,
            "supports_sections": False,
            "supports_details": False,
            "supports_breaks": False,
            "output_formats": ["pdf", "dwg", "dxf"],
            "notes": (
                "Creates native editable Fusion .f2d drawings via adsk.drawing (requires saved Fusion "
                "DataFile). Section views, detail views, and balloons have no create API in the Fusion API."
            ),
        }

    def build(
        self,
        plan: dict[str, Any],
        out_dir: Path,
        *,
        dry_run: bool = False,
        fusion_url: str | None = None,
        timeout: int = 180,
        **kwargs: Any,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        out_dir.mkdir(parents=True, exist_ok=True)
        job_name = plan["job_name"]
        plan_id = plan["plan_id"]
        warnings = self.check_plan(plan)

        if plan.get("skip_drawing"):
            return make_build_result(
                ok=True,
                backend=self.name,
                dry_run=dry_run,
                job_name=job_name,
                plan_id=plan_id,
                warnings=warnings + ["Drawing skipped (family='none')."],
                elapsed_s=time.perf_counter() - t0,
            )

        compiled = compile_fusion_drawing_script(plan, out_dir)
        script_path = out_dir / f"{job_name}_fusion_drawing.py"
        script_path.write_text(compiled, encoding="utf-8")

        if dry_run:
            return make_build_result(
                ok=True,
                backend=self.name,
                dry_run=True,
                job_name=job_name,
                plan_id=plan_id,
                staged_pdf=str((out_dir / f"{job_name}_staged.pdf").resolve()),
                exported_files=[str(script_path.resolve())],
                compiled_script_path=str(script_path.resolve()),
                warnings=warnings,
                elapsed_s=time.perf_counter() - t0,
            )

        url = (fusion_url or DEFAULT_FUSION_URL).rstrip("/")
        try:
            health = _fusion_health(url, timeout=min(timeout, 8))
            if health.get("status") != "healthy":
                raise RuntimeError(f"Fusion add-in unhealthy at {url}: {health}")
        except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as exc:
            return make_build_result(
                ok=False,
                backend=self.name,
                dry_run=False,
                job_name=job_name,
                plan_id=plan_id,
                compiled_script_path=str(script_path.resolve()),
                warnings=warnings,
                elapsed_s=time.perf_counter() - t0,
                error=f"Fusion bridge unreachable at {url}: {exc}",
            )

        try:
            res = _fusion_exec(url, compiled, timeout=timeout)
            texts = [c["text"] for c in res.get("content", []) if c.get("type") == "text"]
            raw = "\n".join(texts)
            rep = _parse_report(raw)
            if res.get("isError") or not rep or not rep.get("ok"):
                err = (rep or {}).get("error") or raw or res.get("message") or "Fusion drawing execution failed"
                return make_build_result(
                    ok=False,
                    backend=self.name,
                    dry_run=False,
                    job_name=job_name,
                    plan_id=plan_id,
                    compiled_script_path=str(script_path.resolve()),
                    warnings=warnings + list((rep or {}).get("warnings") or []),
                    elapsed_s=time.perf_counter() - t0,
                    error=str(err),
                )
            out = make_build_result(
                ok=True,
                backend=self.name,
                dry_run=False,
                job_name=job_name,
                plan_id=plan_id,
                staged_pdf=rep.get("staged_pdf"),
                exported_files=rep.get("exported_files") or [],
                compiled_script_path=str(script_path.resolve()),
                warnings=warnings + list(rep.get("warnings") or []),
                elapsed_s=time.perf_counter() - t0,
            )
            out["fusion_timings_s"] = rep.get("timings_s") or {}
            out["sheet_count"] = rep.get("sheet_count", 0)
            out["drawing_doc_name"] = rep.get("drawing_doc_name")
            raw_facts = rep.get("geometry_facts")
            raw_ledger = rep.get("emitted_ledger")
            if isinstance(raw_facts, dict) and isinstance(raw_ledger, dict):
                facts = PartGeometryFacts.from_dict(
                    {
                        "part_id": job_name,
                        "component_name": job_name,
                        "rule_type": "T1",
                        **{k: v for k, v in raw_facts.items() if v is not None},
                    }
                )
                ledger = EmittedSheetLedger.from_dict(
                    {
                        "sheet_index": 1,
                        "sheet_name": "Sheet1",
                        "part_id": job_name,
                        "rule_type": facts.rule_type,
                        "sheet_format": plan.get("sheet_format", "A4_PORTRAIT"),
                        **{k: v for k, v in raw_ledger.items() if v is not None},
                        "backend": "fusion",
                    }
                )
                out["gate_a"] = evaluate_pack_completeness(
                    [facts], [ledger], is_assembly=(plan.get("family") == "assembly")
                )
            return out
        except Exception as exc:
            return make_build_result(
                ok=False,
                backend=self.name,
                dry_run=False,
                job_name=job_name,
                plan_id=plan_id,
                compiled_script_path=str(script_path.resolve()),
                warnings=warnings,
                elapsed_s=time.perf_counter() - t0,
                error=f"Fusion drawing execution error: {exc}",
            )
