#!/usr/bin/env python3
"""Pure-stdlib CLI for the 2D manufacturing drawing harness.

Subcommands (`--log PATH`, given before the subcommand, sets the JSONL execution log):
  doctor [--offline] [--json]
  backends
  settings-schema
  plan <request.json> [--out plan.json]
  build <plan_or_request.json> [--backend auto|solidcraft|fusion] [--dry-run] [--out-dir DIR] [--fusion-url URL]
  verify <drawing.pdf>
  release <staged.pdf> <final.pdf> [--no-editable] [--gate-a-report gate_a_report.json]
  bench-fusion <request.json> [--dry-run] [--fusion-url URL]
  assembly-2d <file.step|.stp|.sc> [--out-dir DIR] [--sidecar meta.json] [--settings-json settings.json] [...]

A general tolerance note prints only when `title_block.general_tolerance` (e.g. "ISO 2768-mK") is set
in `--settings-json`. `release` checks Gate B, plus Gate A when `--gate-a-report` is given;
`assembly-2d` checks both.

Exit codes: 0 success/PASSED; 1 failed build or gate; 2 error or UNCHECKED.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("drawing_harness needs Python 3.11 or newer")

BUNDLE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BUNDLE_ROOT))  # ahead of bin/, so the package is not shadowed by this script

from drawing_harness.benchmark_fusion import benchmark_fusion_drawing
from drawing_harness.doctor import run_doctor
from drawing_harness.part_rules import DrawingSettings
from drawing_harness.planner import backend_matrix
from drawing_harness.runner import (
    DEFAULT_LOG_PATH,
    execute_build_drawing,
    execute_plan_drawing,
    execute_release_drawing,
    execute_verify_drawing,
)
from drawing_harness.solidcraft_assembly_engine import build_step_assembly_drawings


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="drawing_harness", description="2D manufacturing drawing harness")
    ap.add_argument("--log", default=str(DEFAULT_LOG_PATH or ""), help="JSONL execution log path")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_doc = sub.add_parser("doctor", help="Preflight: Python, uv, template, Poppler, SolidCraft, Fusion")
    p_doc.add_argument("--offline", action="store_true", help="Skip CAD hosts; optional tools only warn")
    p_doc.add_argument("--json", action="store_true", help="Print the structured result")
    sub.add_parser("backends", help="Show registered 2D backends and capability matrix")
    sub.add_parser("settings-schema", help="Print the full configurable DrawingSettings & TitleBlockMetadata schema")

    p_plan = sub.add_parser("plan", help="Offline JCE layout planning and backend routing")
    p_plan.add_argument("request", type=Path, help="Path to DrawingRequest JSON file")
    p_plan.add_argument("--out", type=Path, default=None, help="Output plan JSON path")

    p_build = sub.add_parser("build", help="Dispatch DrawingPlan/Request to SolidCraft or Fusion backend")
    p_build.add_argument("spec", type=Path, help="Path to DrawingPlan or DrawingRequest JSON file")
    p_build.add_argument("--backend", choices=["auto", "solidcraft", "fusion"], default=None)
    p_build.add_argument("--dry-run", action="store_true", help="Compile script/recipe without invoking live CAD")
    p_build.add_argument("--out-dir", type=Path, default=None)
    p_build.add_argument("--fusion-url", default=None)

    p_ver = sub.add_parser("verify", help="Verify a drawing PDF against the layout rules")
    p_ver.add_argument("pdf", type=Path)

    p_rel = sub.add_parser("release", help="Non-destructive release gate (PASSED -> final; else _DRAFT)")
    p_rel.add_argument("staged_pdf", type=Path)
    p_rel.add_argument("final_pdf", type=Path)
    p_rel.add_argument("--no-editable", action="store_true", help="Skip generating fill-in editable PDF copy")
    p_rel.add_argument("--gate-a-report", type=Path, default=None, help="Gate A report JSON; blocks unless ok")

    p_bf = sub.add_parser("bench-fusion", help="Run timed Fusion 2D drawing cycle and append to scoreboard")
    p_bf.add_argument("request", type=Path, help="Path to DrawingRequest JSON file")
    p_bf.add_argument("--dry-run", action="store_true")
    p_bf.add_argument("--fusion-url", default=None)

    p_asm = sub.add_parser("assembly-2d", help="Generic STEP/SC -> multi-sheet JCE PDF + Gate A/B + Nesting + perf log")
    p_asm.add_argument("step_file", type=Path, help="Path to .step/.stp/.sc file")
    p_asm.add_argument("--sidecar", type=Path, default=None, help="Optional JSON metadata override file")
    p_asm.add_argument("--settings-json", type=Path, default=None, help="Optional DrawingSettings JSON file")
    p_asm.add_argument("--out-dir", type=Path, default=None)
    p_asm.add_argument("--max-parts", type=int, default=None)
    # Request Settings List flags
    p_asm.add_argument("--decimals", choices=["auto", "0", "1", "2"], default=None, help="Dimension decimal places")
    p_asm.add_argument("--master-bom", choices=["subassemblies", "flat_parts"], default=None, help="Sheet 01 BOM granularity")
    p_asm.add_argument("--no-subassemblies", action="store_true", help="Skip sub-assembly overview sheets")
    p_asm.add_argument("--no-nesting", action="store_true", help="Skip nesting BOM CSV & cut-list summary")
    p_asm.add_argument("--assembly-format", choices=["auto", "A3_LANDSCAPE", "A4_PORTRAIT"], default=None)
    p_asm.add_argument("--shaded-dpi", type=int, default=None, help="Shaded 3D isometric DPI (default 600)")
    p_asm.add_argument("--slender-iso", choices=["omit_hairline", "always", "never"], default=None)
    p_asm.add_argument("--no-view-labels", action="store_true", help="Disable per-view scale labels")
    # Title-block metadata flags
    p_asm.add_argument("--dept", default=None)
    p_asm.add_argument("--created-by", default=None)
    p_asm.add_argument("--approved-by", default=None)
    p_asm.add_argument("--dwg-no", default=None)
    p_asm.add_argument("--rev", default=None)
    p_asm.add_argument("--doc-status", default=None)
    p_asm.add_argument("--material-grade", default=None)
    p_asm.add_argument("--surface-finish", default=None)
    return ap


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "doctor":
            res = run_doctor(offline=args.offline)
            if args.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            else:
                for c in res["checks"]:
                    mark = "SKIP" if c["ok"] is None else "OK" if c["ok"] else "FAIL" if c["required"] else "WARN"
                    print(f"{mark:4}  {c['name']}: {c['detail']}")
            return 0 if res["ok"] else 1
        if args.cmd == "backends":
            print(json.dumps(backend_matrix(), indent=2, ensure_ascii=False))
            return 0
        if args.cmd == "settings-schema":
            print(json.dumps(DrawingSettings().to_dict(), indent=2, ensure_ascii=False))
            return 0
        if args.cmd == "plan":
            payload = json.loads(args.request.read_text(encoding="utf-8"))
            res = execute_plan_drawing(payload, out_path=args.out, log_path=args.log)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0
        if args.cmd == "build":
            payload = json.loads(args.spec.read_text(encoding="utf-8"))
            res = execute_build_drawing(
                payload,
                backend=args.backend,
                dry_run=args.dry_run,
                out_dir=args.out_dir,
                fusion_url=args.fusion_url,
                log_path=args.log,
            )
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0 if res["ok"] else 1
        if args.cmd == "verify":
            res = execute_verify_drawing(args.pdf, log_path=args.log)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            if res["result"] == "PASSED":
                return 0
            return 2 if res["result"] == "UNCHECKED" else 1
        if args.cmd == "release":
            res = execute_release_drawing(
                args.staged_pdf,
                args.final_pdf,
                make_editable=not args.no_editable,
                gate_a_report=(
                    json.loads(args.gate_a_report.read_text(encoding="utf-8")) if args.gate_a_report else None
                ),
                log_path=args.log,
            )
            print(json.dumps(res, indent=2, ensure_ascii=False))
            if res["released"]:
                return 0
            return 2 if res["result"] == "UNCHECKED" else 1
        if args.cmd == "bench-fusion":
            payload = json.loads(args.request.read_text(encoding="utf-8"))
            res = benchmark_fusion_drawing(payload, dry_run=args.dry_run, fusion_url=args.fusion_url)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0 if res["entry"]["build_ok"] else 1
        if args.cmd == "assembly-2d":
            raw_settings = (
                json.loads(args.settings_json.read_text(encoding="utf-8"))
                if args.settings_json and args.settings_json.exists()
                else {}
            )
            if args.decimals is not None:
                raw_settings["decimals"] = args.decimals
            if args.master_bom is not None:
                raw_settings["master_bom_mode"] = args.master_bom
            if args.no_subassemblies:
                raw_settings["include_subassembly_sheets"] = False
            if args.no_nesting:
                raw_settings["include_nesting_list"] = False
            if args.assembly_format is not None:
                raw_settings["assembly_sheet_format"] = args.assembly_format
            if args.shaded_dpi is not None:
                raw_settings["shaded_dpi"] = args.shaded_dpi
            if args.slender_iso is not None:
                raw_settings["slender_iso_mode"] = args.slender_iso
            if args.no_view_labels:
                raw_settings["show_view_scale_labels"] = False
            tb = dict(raw_settings.get("title_block") or {})
            for k, v in (
                ("dept", args.dept),
                ("created_by", args.created_by),
                ("approved_by", args.approved_by),
                ("dwg_no", args.dwg_no),
                ("rev", args.rev),
                ("document_status", args.doc_status),
                ("material_grade", args.material_grade),
                ("surface_finish", args.surface_finish),
            ):
                if v is not None:
                    tb[k] = v
            if tb:
                raw_settings["title_block"] = tb
            settings = DrawingSettings.from_dict(raw_settings)

            res = build_step_assembly_drawings(
                args.step_file,
                out_dir=args.out_dir,
                sidecar_path=args.sidecar,
                settings=settings,
                max_parts=args.max_parts,
                log_path=args.log,
            )
            print(json.dumps({
                "job_name": res["job_name"],
                "sheet_count": res["sheet_count"],
                "subassembly_count": res.get("subassembly_count", 0),
                "mfg_part_count": res.get("mfg_part_count", 0),
                "skipped_count": res["skipped_count"],
                "settings": res.get("settings"),
                "stages_s": res["stages_s"],
                "gate_a_result": res["gate_a"]["result"],
                "gate_a_fails": res["gate_a"]["fail_count"],
                "verify_result": res["verification"]["result"],
                "fail_count": res["verification"]["fail_count"],
                "warn_count": res["verification"]["warn_count"],
                "released": res["release"]["released"],
                "output_pdf": res["release"]["final_pdf"] or res["release"]["draft_pdf"],
                "nesting_files": (res.get("nesting") or {}).get("files"),
                "perf_log_path": res["perf_log_path"],
            }, indent=2, ensure_ascii=False))
            return 0 if res["release"]["released"] else 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
