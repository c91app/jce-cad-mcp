"""Cumulative Autodesk Fusion 2D Drawing Benchmark runner & Markdown scoreboard.

Records exact per-stage wall-clock timings (`plan_s`, `fusion_create_s`, `fusion_views_s`,
`fusion_table_s`, `fusion_export_s`, `build_total_s`, `verify_s`, `release_s`, `total_s`)
plus `rules.toml` pass/fail counts into `fusion_2d_benchmark.json` / `.md` in the exports folder.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import runner

DEFAULT_BENCH_JSON = runner.DEFAULT_EXPORTS_DIR / "fusion_2d_benchmark.json"
DEFAULT_BENCH_MD = runner.DEFAULT_EXPORTS_DIR / "fusion_2d_benchmark.md"


def _load_history(json_path: Path) -> list[dict[str, Any]]:
    if not json_path.exists():
        return []
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
        return list(data.get("runs") or [])
    except Exception:
        return []


def render_markdown_scoreboard(runs: list[dict[str, Any]]) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M +00:00")
    lines = [
        "# Autodesk Fusion 2D Drawing Benchmark Scoreboard",
        "",
        f"**Criado:** {now}",
        f"**Ultima atualizacao:** {now}",
        "",
        "| # | Drawing / Job | Sheets | Plan (s) | Create .f2d (s) | Views (s) | Table (s) | Export (s) | Verify (s) | Release (s) | Total (s) | Status | Faults |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|",
    ]
    for idx, r in enumerate(runs, start=1):
        ft = r.get("fusion_timings_s") or {}
        status = r.get("verify_result") or ("OK" if r.get("build_ok") else "ERROR")
        lines.append(
            f"| {idx} | `{r['job_name']}` | {r.get('sheet_count', 0)} "
            f"| {r.get('plan_s', 0.0):.4f} "
            f"| {ft.get('create_s', 0.0):.3f} "
            f"| {ft.get('views_s', 0.0):.3f} "
            f"| {ft.get('table_s', 0.0):.3f} "
            f"| {ft.get('export_s', 0.0):.3f} "
            f"| {r.get('verify_s', 0.0):.3f} "
            f"| {r.get('release_s', 0.0):.3f} "
            f"| **{r.get('total_s', 0.0):.3f}** "
            f"| {status} | {r.get('fail_count', 0)}F / {r.get('warn_count', 0)}W |"
        )
    if runs:
        ok_runs = [r for r in runs if r.get("build_ok")]
        avg_total = sum(r["total_s"] for r in ok_runs) / len(ok_runs) if ok_runs else 0.0
        lines += [
            "",
            f"- **Total runs:** {len(runs)} (`{len(ok_runs)}` succeeded, `{len(runs) - len(ok_runs)}` failed)",
            f"- **Average total time (successful runs):** `{avg_total:.3f} s`",
        ]
    return "\n".join(lines) + "\n"


def benchmark_fusion_drawing(
    request: dict[str, Any],
    *,
    dry_run: bool = False,
    fusion_url: str | None = None,
    bench_json: Path = DEFAULT_BENCH_JSON,
    bench_md: Path = DEFAULT_BENCH_MD,
) -> dict[str, Any]:
    """Run one timed Fusion 2D drawing cycle (plan -> build -> verify -> release) and append to scoreboard."""
    t_all = time.perf_counter()

    t0 = time.perf_counter()
    req = dict(request)
    req["backend"] = "fusion"
    plan = runner.execute_plan_drawing(req)
    t_plan = round(time.perf_counter() - t0, 4)

    t0 = time.perf_counter()
    build = runner.execute_build_drawing(
        plan,
        backend="fusion",
        dry_run=dry_run,
        fusion_url=fusion_url,
    )
    t_build = round(time.perf_counter() - t0, 4)

    t_verify = t_release = 0.0
    ver_res = None
    fail_cnt = warn_cnt = 0
    released = False
    final_pdf_str = None
    gate_a = build.get("gate_a") if isinstance(build.get("gate_a"), dict) else None
    gate_a_ok = bool(gate_a.get("ok", False)) if gate_a is not None else True

    if not dry_run and build["ok"] and build.get("staged_pdf") and Path(build["staged_pdf"]).exists():
        t0 = time.perf_counter()
        ver = runner.execute_verify_drawing(build["staged_pdf"])
        t_verify = round(time.perf_counter() - t0, 4)
        ver_res = ver["result"]
        fail_cnt = ver["fail_count"]
        warn_cnt = ver["warn_count"]

        dst = Path(build["staged_pdf"]).with_name(f"{plan['job_name']}_FINAL.pdf")
        t0 = time.perf_counter()
        rel = runner.execute_release_drawing(
            build["staged_pdf"],
            dst,
            make_editable=True,
            extra_gate_ok=gate_a_ok,
            gate_a_report=gate_a,
        )
        t_release = round(time.perf_counter() - t0, 4)
        released = rel["released"]
        final_pdf_str = rel["final_pdf"] or rel["draft_pdf"]

    entry = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "job_name": plan["job_name"],
        "plan_id": plan["plan_id"],
        "family": plan["family"],
        "sheet_format": plan["sheet_format"],
        "primary_scale": plan["primary_scale"],
        "dry_run": dry_run,
        "build_ok": build["ok"],
        "sheet_count": build.get("sheet_count", 0),
        "drawing_doc_name": build.get("drawing_doc_name"),
        "plan_s": t_plan,
        "build_total_s": t_build,
        "fusion_timings_s": build.get("fusion_timings_s") or {},
        "verify_s": t_verify,
        "release_s": t_release,
        "total_s": round(time.perf_counter() - t_all, 4),
        "gate_a_ok": gate_a_ok,
        "gate_a_result": gate_a.get("result") if gate_a is not None else None,
        "verify_result": ver_res,
        "fail_count": fail_cnt,
        "warn_count": warn_cnt,
        "released": released,
        "output_pdf": final_pdf_str,
        "error": build.get("error"),
    }

    runs = _load_history(bench_json)
    runs.append(entry)
    bench_json.parent.mkdir(parents=True, exist_ok=True)
    bench_json.write_text(json.dumps({"backend": "fusion", "runs": runs}, indent=2, ensure_ascii=False), encoding="utf-8")
    bench_md.write_text(render_markdown_scoreboard(runs), encoding="utf-8")
    return {
        "entry": entry,
        "total_benchmarked_runs": len(runs),
        "bench_json": str(bench_json.resolve()),
        "bench_md": str(bench_md.resolve()),
    }
