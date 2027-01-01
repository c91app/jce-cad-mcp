"""Thin CLI adapter & backward-compatible facade for Fusion 3D CAD Harness (Specs 014-018).

Core transport lives in `transport.py`; 3-stage pipeline & doctor live in `pipeline.py`.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import sys
import time
from typing import Any

from . import catalog as _catalog
from . import compiler as _compiler
from . import packager as _packager
from . import pipeline as _pipeline
from . import transport as _transport
from . import validator as _validator

from .pipeline import (  # noqa: F401
    DEFAULT_EXPORTS_DIR,
    DEFAULT_LOG,
    REPO_ROOT,
    append_log,
    execute_build_spec,
    execute_detail_design,
    execute_verify_design,
    resolve_addin_dir,
    resolve_exports_dir,
    resolve_log_path,
    safe_filename,
)
from .transport import (  # noqa: F401
    DEFAULT_URL,
    FakeFusionAdapter,
    FusionTransport,
    HttpFusionAdapter,
    base_url,
    call_tool,
    health_check,
    rpc,
    run_source,
)

execute_job_spec = execute_build_spec
ADDIN_DIR = resolve_addin_dir()
ADDIN_NAME = "Fusion MCP Addin"
DEFAULT_SRC = os.environ.get(
    "FUSION_MCP_SRC",
    os.path.join(REPO_ROOT, "exports", "FusionMCPSample", ADDIN_NAME),
)
SMOKE_DIR = os.path.join(REPO_ROOT, "tools", "fusion_smoke_test")
SMOKE_SPEC = os.path.join(SMOKE_DIR, "smoke_7parts.json")
SHOWCASE_SPEC = os.path.join(SMOKE_DIR, "ferrus_showcase.json")
DETAILED_SPEC = os.path.join(SMOKE_DIR, "ferrus_detailed.json")
SMOKE_FILES = [
    os.path.join(SMOKE_DIR, "01_plates.py"),
    os.path.join(SMOKE_DIR, "02_blocks.py"),
    os.path.join(SMOKE_DIR, "03_sheet_metal_bend.py"),
    os.path.join(SMOKE_DIR, "04_report.py"),
]

INSPECT_SCRIPT = '''import json
import adsk.core
import adsk.fusion


def run(context):
    app = adsk.core.Application.get()
    doc = app.activeDocument
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        print(json.dumps({"error": "No active Fusion Design"}, indent=2))
        return

    root = design.rootComponent
    units_mgr = design.unitsManager
    items = []
    warnings = []
    for occ in root.allOccurrences:
        comp = occ.component
        bodies = []
        for body in comp.bRepBodies:
            proxy = body.createForAssemblyContext(occ)
            bb = proxy.boundingBox
            mat_name = body.material.name if body.material else None
            if not mat_name:
                warnings.append(f"Body '{comp.name}/{body.name}' has no material")
            bodies.append({
                "name": body.name,
                "volume_cm3": round(proxy.volume, 4),
                "material": mat_name,
                "world_bbox_min_cm": [round(bb.minPoint.x, 3), round(bb.minPoint.y, 3), round(bb.minPoint.z, 3)],
                "world_bbox_max_cm": [round(bb.maxPoint.x, 3), round(bb.maxPoint.y, 3), round(bb.maxPoint.z, 3)],
            })
        items.append({
            "occurrence": occ.name,
            "component": comp.name,
            "body_count": len(bodies),
            "bodies": bodies,
        })

    report = {
        "document": doc.name if doc else "",
        "default_length_units": units_mgr.defaultLengthUnits,
        "occurrence_count": root.allOccurrences.count,
        "parameter_count": design.userParameters.count,
        "occurrences": items,
        "warnings": warnings,
    }
    print(json.dumps(report, indent=2))
'''


def run_doctor(
    url: str | None = None,
    timeout: int = 5,
    offline: bool = False,
    transport: FusionTransport | None = None,
) -> dict[str, Any]:
    """Preflight diagnostics delegating to `pipeline.run_doctor`."""
    return _pipeline.run_doctor(
        url=url,
        timeout=timeout,
        offline=offline,
        transport=transport,
        health_fn=health_check,
    )


def show(result: dict[str, Any], out_png: str | None = None, as_json: bool = False, elapsed: float | None = None) -> int:
    ok = not result.get("isError")
    saved_images = []
    texts = []
    n = 0
    for item in result.get("content", []):
        if item.get("type") == "text":
            texts.append(item["text"])
        elif item.get("type") == "image":
            n += 1
            path = out_png or os.path.join(resolve_exports_dir(), "fusion_shot.png")
            if n > 1:
                root, ext = os.path.splitext(path)
                path = f"{root}_{n}{ext}"
            parent = os.path.dirname(os.path.abspath(path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "wb") as f:
                f.write(base64.b64decode(item["data"]))
            saved_images.append(path)

    if as_json:
        payload: dict[str, Any] = {
            "ok": ok,
            "message": result.get("message", ""),
            "text": "\n".join(texts),
            "images": saved_images,
        }
        if elapsed is not None:
            payload["elapsed_s"] = round(elapsed, 3)
        print(json.dumps(payload, indent=2))
    else:
        for t in texts:
            print(t)
        for p in saved_images:
            print(f"[image] {p}")
        if elapsed is not None:
            print(f"[time] {elapsed:.2f}s", file=sys.stderr)
        if not ok:
            print("ERROR:", result.get("message", ""), file=sys.stderr)
    return 0 if ok else 1


def build_batch(paths: list[str]) -> str:
    steps = []
    for p in paths:
        abs_p = os.path.abspath(p)
        with open(abs_p, encoding="utf-8") as f:
            steps.append((os.path.basename(abs_p), abs_p, f.read()))
    wrapper = [
        "import time as _time",
        "_STEPS = " + repr(steps),
        "",
        "def run(context):",
        "    for _name, _path, _src in _STEPS:",
        "        _t0 = _time.perf_counter()",
        "        print('### ' + _name)",
        "        _ns = {'__name__': '__step__', '__file__': _path}",
        "        exec(compile(_src, _name, 'exec'), _ns)",
        "        if 'run' in _ns:",
        "            _ns['run'](context)",
        "        print(f'### {_name} OK ({_time.perf_counter() - _t0:.2f}s)')",
    ]
    return "\n".join(wrapper) + "\n"


def _timed_run(
    src: str,
    timeout: int,
    url: str | None,
    as_json: bool,
    log_path: str | None = None,
    cmd: str = "run",
    targets: list[str] | None = None,
) -> tuple[int, float]:
    t0 = time.perf_counter()
    res = run_source(src, timeout=timeout, url=url)
    dt = time.perf_counter() - t0
    rc = show(res, as_json=as_json, elapsed=dt)
    append_log(resolve_log_path(log_path), {
        "cmd": cmd,
        "targets": targets or [],
        "ok": rc == 0,
        "elapsed_s": round(dt, 3),
        "message": res.get("message", ""),
    })
    return rc, dt


def run_smoke_test(args) -> int:
    with open(SMOKE_SPEC, encoding="utf-8") as f:
        spec = json.load(f)
    summary = execute_build_spec(
        spec,
        shot_path=args.shot,
        timeout=args.timeout,
        url=args.url,
        log_path=args.log,
    )
    print(json.dumps(summary, indent=2))
    if not summary["ok"]:
        return 1
    if args.compare:
        batch_dt = summary["build_elapsed_s"]
        sep_total = 0.0
        for p in SMOKE_FILES:
            with open(p, encoding="utf-8") as f:
                rc, dt = _timed_run(
                    f.read(), timeout=args.timeout, url=args.url, as_json=args.json,
                    log_path=args.log, cmd="smoke-test:run", targets=[os.path.basename(p)],
                )
            sep_total += dt
            if rc != 0:
                return rc
        print(f"[compare] job_batch={batch_dt:.2f}s vs {len(SMOKE_FILES)}x_run={sep_total:.2f}s", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Code-enforced 3-stage Fusion 3D CAD Harness (Specs 014-018).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--url", default=None, help="Override FUSION_MCP_URL (default: http://localhost:9100)")
    parser.add_argument("--timeout", type=int, default=45, help="HTTP timeout in seconds (default: 45)")
    parser.add_argument("--json", action="store_true", help="Structured JSON output where applicable")
    parser.add_argument(
        "--log",
        default=None,
        help="JSONL log path (default: FUSION_HARNESS_LOG or <exports_dir>/runs.jsonl; pass '' to disable)",
    )

    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("health")

    p_doc = sub.add_parser("doctor", help="Preflight environment diagnostics (Python, uv, catalog, rasterizer, exports, Fusion)")
    p_doc.add_argument("--offline", action="store_true", help="Skip live Fusion MCP Add-in HTTP health check")
    p_doc.add_argument("--json", action="store_true", dest="doc_json", help="Structured JSON output")

    p_pkg = sub.add_parser("package", help="Build standalone cross-PC cad-harness bundle and optional .zip archive")
    p_pkg.add_argument("--out", default=None, help="Output bundle directory (default: exports/cad_harness_dist/cad-harness)")
    p_pkg.add_argument("--version", default=_packager.DEFAULT_VERSION, help="Semantic version string (default: 1.0.0)")
    p_pkg.add_argument("--zip", action="store_true", dest="make_zip", help="Also produce cad-harness-<version>.zip archive")
    p_pkg.add_argument("--json", action="store_true", dest="pkg_json", help="Structured JSON output")

    sub.add_parser("tools")
    sub.add_parser("best-practices")
    sub.add_parser("inspect", help="Quick read-only world-space JSON summary of active design")

    p_val = sub.add_parser("validate", help="Offline spec validation + Ferrus lookup + analytical volumes")
    p_val.add_argument("spec")

    for alias in ("build", "job"):
        p_bld = sub.add_parser(alias, help="Stage 1: validate -> health -> 1 atomic parametric build -> verify -> optional 1 shot/sheet -> log")
        p_bld.add_argument("spec")
        p_bld.add_argument("--shot", default=None, help="PNG path or 'auto' (exports/cad_harness/<job>.png)")
        p_bld.add_argument("--sheet", default=None, help="Annotated Engineering Sheet PNG path or 'auto' (exports/cad_harness/<job>_sheet.png)")
        p_bld.add_argument("--new-doc", action="store_true", help="Open a fresh blank Fusion Design tab before building (default: build/update in active tab)")
        p_bld.add_argument("--dry-run", action="store_true", help="Print compiled Fusion script without executing")

    p_ver = sub.add_parser("verify", help="Stage 2: read-only deep audit (interference, sketch constraints, mass vs Ferrus kg/m, WBS)")
    p_ver.add_argument("--wbs", action="store_true", help="Also enforce JCE WBS component naming")

    p_det = sub.add_parser("detail", help="Stage 3: idempotent chamfers + STEP/F3D/DXF release pack under exports/cad_harness/<name>/")
    p_det.add_argument("--name", default="release", help="Release folder/file prefix (default: release)")
    p_det.add_argument("--formats", default="step,f3d,dxf", help="Comma-separated formats: step,f3d,dxf")
    p_det.add_argument("--per-part-step", action="store_true", help="Also export individual STEP per component")
    p_det.add_argument("--chamfer-mm", type=float, default=0.0, help="Optional deburring chamfer (mm) on eligible solid parts")
    p_det.add_argument("--k-factor", type=float, default=0.44, help="Bend K-factor for sheet_metal_bend flat DXF (default: 0.44)")
    p_det.add_argument("--parts-filter", default=None, help="Comma-separated component names to include")
    p_det.add_argument("--out-dir", default=None, help="Override output directory")

    p_cat = sub.add_parser("catalog-search", help="Read-only search in Ferrus catalog")
    p_cat.add_argument("query")
    p_cat.add_argument("--limit", type=int, default=15)

    p_run = sub.add_parser("run")
    p_run.add_argument("file")

    p_bat = sub.add_parser("batch")
    p_bat.add_argument("--dry-run", action="store_true")
    p_bat.add_argument("files", nargs="+")

    p_exc = sub.add_parser("exec")
    p_exc.add_argument("code")

    p_docs = sub.add_parser("docs")
    p_docs.add_argument("term")
    p_docs.add_argument("--category", default=None)

    p_shot = sub.add_parser("shot")
    p_shot.add_argument("--view", default="current")
    p_shot.add_argument("--w", type=int, default=512)
    p_shot.add_argument("--h", type=int, default=512)
    p_shot.add_argument("--out", default=None)

    p_smk = sub.add_parser("smoke-test")
    p_smk.add_argument("--shot", default=None)
    p_smk.add_argument("--compare", action="store_true")

    p_ins = sub.add_parser("install")
    p_ins.add_argument("--src", default=DEFAULT_SRC)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.cmd == "health":
            print(json.dumps(health_check(timeout=min(args.timeout, 10), url=args.url), indent=2))
        elif args.cmd == "doctor":
            rep = run_doctor(url=args.url, timeout=min(args.timeout, 10), offline=args.offline)
            if args.json or getattr(args, "doc_json", False):
                print(json.dumps(rep, indent=2))
            else:
                status_str = "PASS" if rep["ok"] else "FAIL"
                print(f"CAD Harness Doctor [{status_str}] (platform={rep['platform']}, offline={rep['offline']})")
                for c in rep["checks"]:
                    tag = "OK" if c["ok"] else ("FAIL" if c["required"] else "WARN")
                    print(f"  [{tag:4s}] {c['name']:12s} {c['detail']}")
            return 0 if rep["ok"] else 1
        elif args.cmd == "package":
            res = _packager.build_standalone_bundle(
                out_dir=args.out,
                version=args.version,
                make_zip=args.make_zip,
            )
            if args.json or getattr(args, "pkg_json", False):
                print(json.dumps(res, indent=2))
            else:
                status_str = "PASS" if res["ok"] else "FAIL"
                print(f"CAD Harness Package [{status_str}] v{res['version']} ({res['file_count']} files, {res['catalog_sku_count']} SKUs)")
                print(f"  bundle: {res['bundle_dir']}")
                if res["zip_path"]:
                    print(f"  zip:    {res['zip_path']}")
                for v in res["leak_violations"]:
                    print(f"  LEAK:   {v}", file=sys.stderr)
            return 0 if res["ok"] else 1
        elif args.cmd == "tools":
            tools = rpc("tools/list", timeout=args.timeout, url=args.url)["tools"]
            if args.json:
                print(json.dumps(tools, indent=2))
            else:
                for t in tools:
                    print("-", t["name"])
        elif args.cmd == "best-practices":
            return show(call_tool("get_best_practices", {}, timeout=args.timeout, url=args.url), as_json=args.json)
        elif args.cmd == "inspect":
            rc, _ = _timed_run(
                INSPECT_SCRIPT, timeout=args.timeout, url=args.url, as_json=args.json,
                log_path=args.log, cmd="inspect",
            )
            return rc
        elif args.cmd == "validate":
            with open(args.spec, encoding="utf-8") as f:
                spec = json.load(f)
            print(json.dumps(_validator.validate_summary(spec), indent=2))
            return 0
        elif args.cmd in ("build", "job"):
            with open(args.spec, encoding="utf-8") as f:
                spec = json.load(f)
            if args.dry_run:
                print(_compiler.compile_build_script(spec, new_doc=args.new_doc), end="")
                return 0
            summary = execute_build_spec(
                spec, shot_path=args.shot, sheet_path=args.sheet, new_doc=args.new_doc,
                timeout=args.timeout, url=args.url, log_path=args.log,
            )
            print(json.dumps(summary, indent=2))
            return 0 if summary["ok"] else 1
        elif args.cmd == "verify":
            summary = execute_verify_design(
                wbs_check=args.wbs, timeout=args.timeout, url=args.url, log_path=args.log,
            )
            print(json.dumps(summary, indent=2))
            return 0 if summary["ok"] else 1
        elif args.cmd == "detail":
            fmts = [x.strip() for x in args.formats.split(",") if x.strip()]
            parts_filter = [x.strip() for x in args.parts_filter.split(",") if x.strip()] if args.parts_filter else None
            summary = execute_detail_design(
                release_name=args.name,
                formats=fmts,
                per_part_step=args.per_part_step,
                chamfer_mm=args.chamfer_mm,
                k_factor=args.k_factor,
                parts_filter=parts_filter,
                out_dir=args.out_dir,
                timeout=args.timeout,
                url=args.url,
                log_path=args.log,
            )
            print(json.dumps(summary, indent=2))
            return 0 if summary["ok"] else 1
        elif args.cmd == "catalog-search":
            hits = _catalog.search_catalog(args.query, limit=args.limit)
            print(json.dumps(hits, indent=2, ensure_ascii=False))
            return 0
        elif args.cmd == "run":
            with open(args.file, encoding="utf-8") as f:
                rc, _ = _timed_run(
                    f.read(), timeout=args.timeout, url=args.url, as_json=args.json,
                    log_path=args.log, cmd="run", targets=[args.file],
                )
                return rc
        elif args.cmd == "batch":
            combined = build_batch(args.files)
            if args.dry_run:
                print(combined, end="")
                return 0
            rc, _ = _timed_run(
                combined, timeout=args.timeout, url=args.url, as_json=args.json,
                log_path=args.log, cmd="batch", targets=args.files,
            )
            return rc
        elif args.cmd == "exec":
            src = "def run(context):\n" + "\n".join("    " + ln for ln in args.code.splitlines()) + "\n"
            rc, _ = _timed_run(
                src, timeout=args.timeout, url=args.url, as_json=args.json,
                log_path=args.log, cmd="exec",
            )
            return rc
        elif args.cmd == "docs":
            args_d = {"search_term": args.term}
            if args.category:
                args_d["category"] = args.category
            return show(call_tool("get_api_documentation", args_d, timeout=args.timeout, url=args.url), as_json=args.json)
        elif args.cmd == "shot":
            t0 = time.perf_counter()
            out_path = args.out or os.path.join(resolve_exports_dir(), "fusion_shot.png")
            res = call_tool("get_screenshot", {"view": args.view, "width": args.w, "height": args.h}, timeout=args.timeout, url=args.url)
            dt = time.perf_counter() - t0
            rc = show(res, out_png=out_path, as_json=args.json, elapsed=dt)
            append_log(resolve_log_path(args.log), {"cmd": "shot", "targets": [out_path], "ok": rc == 0, "elapsed_s": round(dt, 3)})
            return rc
        elif args.cmd == "smoke-test":
            return run_smoke_test(args)
        elif args.cmd == "install":
            if not os.path.isdir(args.src):
                print(f"Source directory does not exist: {args.src}", file=sys.stderr)
                return 2
            addin_dir = resolve_addin_dir()
            os.makedirs(addin_dir, exist_ok=True)
            dst = os.path.join(addin_dir, ADDIN_NAME)
            if os.path.exists(dst):
                shutil.rmtree(dst)
            shutil.copytree(args.src, dst, ignore=shutil.ignore_patterns("__pycache__", ".git*"))
            print(f"Copied to {dst}")
    except Exception as e:
        append_log(resolve_log_path(args.log), {"cmd": args.cmd, "ok": False, "error": str(e)})
        print(f"Falha: {e}", file=sys.stderr)
        return 1
    return 0
