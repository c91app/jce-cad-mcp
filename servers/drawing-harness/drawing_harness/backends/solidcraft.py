"""SolidCraft 2D Drawing backend adapter (STEP / .sc -> JCE A4/A3 PDF & DXF).

Executes real SolidCraft CLI MCP commands via `call_command` (`file.import_step`,
`drawing.create`, `drawing.template.apply`, `drawing.set`, `drawing.view.base`,
`drawing.save_file`, `drawing.export`) with explicit `--allow-path` sandboxing.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from ..models import make_build_result
from ..template_spec import BUNDLE_ROOT, FUSION_LINE_COLOURS, TEMPLATE_PATH
from ..part_rules import DrawingSettings
from ..sc_helpers import engineering_note_params, engineering_note_text, resolve_solidcraft_cli, table_top_mm
from .base import DrawingBackend


_VIEW_KIND_MAP = {
    "front": "front",
    "side": "right",
    "top": "top",
    "iso": "iso",
    "flat": "front",
}
_STYLE_MAP = {
    "visible_edges": "visible",
    "hidden_edges": "visible_hidden",
    "shaded_visible": "shaded_visible",
}


def compile_solidcraft_recipe(plan: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    """Translate a canonical DrawingPlan into real SolidCraft `call_command` steps."""
    src = plan.get("source") or {}
    job_name = plan["job_name"]
    sheet_name = f"01_{job_name}"
    design_sc = str((out_dir / f"{job_name}.sc").resolve())
    drawing_scdwg = str((out_dir / f"{job_name}.scdwg").resolve())
    staged_pdf = str((out_dir / f"{job_name}_staged.pdf").resolve())
    steps: list[dict[str, Any]] = []

    src_kind = src.get("source_kind")
    src_path = src.get("path")
    if src_kind == "step" and src_path:
        steps.append({"tool": "doc.open", "args": {"path": str(Path(src_path).resolve())}})
        steps.append({"tool": "file.save", "args": {"path": design_sc}})
    elif src_kind == "solidcraft" and src_path:
        steps.append({"tool": "doc.open", "args": {"path": str(Path(src_path).resolve())}})
    else:
        steps.append({"tool": "file.new", "args": {}})

    steps.append({
        "tool": "drawing.create",
        "args": {
            "template": "iso-a4-part" if plan["sheet_format"] == "A4_PORTRAIT" else "iso-a3-part",
            "name": job_name,
            "first_sheet_name": sheet_name,
            "standard_views": False,
        },
    })
    if plan["sheet_format"] == "A4_PORTRAIT" and TEMPLATE_PATH.exists():
        steps.append({"tool": "drawing.template.apply", "args": {"template": str(TEMPLATE_PATH.resolve())}})
    steps.append({
        "tool": "drawing.set",
        "args": {"projection": "first", "language": "pt", "profile": "iso_decimal_point"},
    })

    for v in plan.get("views") or []:
        kind = v["kind"]
        if kind in ("section", "detail"):
            continue  # section/detail require parent view geometry coordinates
        steps.append({
            "tool": "drawing.view.base",
            "args": {
                "sheet": sheet_name,
                "view": _VIEW_KIND_MAP.get(kind, "front"),
                "scale": v["scale"],
                "position_mm": v["center_mm"],
                "visual_style": _STYLE_MAP.get(v.get("style", "visible_edges"), "visible"),
            },
        })

    note = engineering_note_text(DrawingSettings.from_dict(plan.get("settings")).title_block)
    if note:
        table = plan.get("table_spec") or {}
        # No table: the note sits on the title block
        top = (table["anchor_mm"][1] + table["total_height_mm"]) if table.get("enabled") else table_top_mm(0, 0.0)
        steps.append({"tool": "drawing.note.add", "args": engineering_note_params(sheet_name, note, top)})

    steps.append({"tool": "drawing.save_file", "args": {"path": drawing_scdwg}})
    steps.append({
        "tool": "drawing.export",
        "args": {
            "sheets": [sheet_name],
            "format": "pdf",
            "stamp": False,
            "path": staged_pdf,
            "lines": "kinds",
            "line_colours": FUSION_LINE_COLOURS,
        },
    })
    if "dxf" in (plan.get("export_formats") or []):
        steps.append({
            "tool": "drawing.export",
            "args": {
                "sheets": [sheet_name],
                "format": "dxf",
                "stamp": False,
                "path": str((out_dir / f"{job_name}.dxf").resolve()),
            },
        })

    return {
        "schema": "jce.solidcraft.drawing_recipe.v1",
        "job_name": job_name,
        "plan_id": plan["plan_id"],
        "sheet_name": sheet_name,
        "template": str(TEMPLATE_PATH.resolve()),
        "staged_pdf": staged_pdf,
        "steps": steps,
    }


class SolidCraftBackend(DrawingBackend):
    name = "solidcraft"

    def capabilities(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "supports_step_direct": True,
            "supports_fusion_native": False,
            "supports_balloons": False,
            "supports_sections": False,
            "supports_details": False,
            "supports_breaks": False,
            "output_formats": ["pdf", "dxf"],
            "notes": (
                "Headless SolidCraft CLI MCP single-sheet recipe backend using JCE A4 vertical template "
                "(data/jce_a4_vertical.scdwgt). Supports direct STEP/.sc base views "
                "and PDF/DXF export; for full multi-sheet STEP packs with balloons and detail views, "
                "use 'build_assembly_drawings'."
            ),
        }

    def build(
        self,
        plan: dict[str, Any],
        out_dir: Path,
        *,
        dry_run: bool = False,
        cli_exe: str | None = None,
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

        recipe = compile_solidcraft_recipe(plan, out_dir)
        recipe_path = out_dir / f"{job_name}_solidcraft_recipe.json"
        recipe_path.write_text(json.dumps(recipe, indent=2, ensure_ascii=False), encoding="utf-8")

        if dry_run:
            return make_build_result(
                ok=True,
                backend=self.name,
                dry_run=True,
                job_name=job_name,
                plan_id=plan_id,
                staged_pdf=recipe["staged_pdf"],
                exported_files=[str(recipe_path.resolve())],
                compiled_script_path=str(recipe_path.resolve()),
                warnings=warnings,
                elapsed_s=time.perf_counter() - t0,
            )

        cli_path = resolve_solidcraft_cli(cli_exe)
        if cli_path is None:
            return make_build_result(
                ok=False,
                backend=self.name,
                dry_run=False,
                job_name=job_name,
                plan_id=plan_id,
                compiled_script_path=str(recipe_path.resolve()),
                warnings=warnings,
                elapsed_s=time.perf_counter() - t0,
                error="solidcraft-cli binary not found; install SolidCraft or run with dry_run=True.",
            )

        allow_dirs: list[Path] = [BUNDLE_ROOT.resolve(), out_dir.resolve()]
        src = plan.get("source") or {}
        if src.get("source_kind") in ("step", "solidcraft"):
            src_path = Path(src["path"]).resolve()
            if not src_path.exists():
                return make_build_result(
                    ok=False,
                    backend=self.name,
                    dry_run=False,
                    job_name=job_name,
                    plan_id=plan_id,
                    compiled_script_path=str(recipe_path.resolve()),
                    warnings=warnings,
                    elapsed_s=time.perf_counter() - t0,
                    error=f"Input file not found: {src_path}",
                )
            allow_dirs.append(src_path.parent)

        extra_args = ["mcp"]
        seen_dirs: set[str] = set()
        for d in allow_dirs:
            ds = str(d)
            if ds not in seen_dirs:
                seen_dirs.add(ds)
                extra_args += ["--allow-path", ds]

        try:
            from ..mcp_client import SolidCraftMcpClient

            exported: list[str] = []
            with SolidCraftMcpClient(cli_path, extra_args=extra_args) as client:
                for step in recipe["steps"]:
                    raw = client.call_tool("call_command", {"id": step["tool"], "params": step["args"]})
                    if raw.get("isError"):
                        raise RuntimeError(f"SolidCraft command '{step['tool']}' failed: {raw}")
                    if step["tool"] == "drawing.export":
                        exported.append(step["args"]["path"])
            return make_build_result(
                ok=True,
                backend=self.name,
                dry_run=False,
                job_name=job_name,
                plan_id=plan_id,
                staged_pdf=recipe["staged_pdf"],
                exported_files=exported,
                compiled_script_path=str(recipe_path.resolve()),
                warnings=warnings,
                elapsed_s=time.perf_counter() - t0,
            )
        except Exception as exc:
            return make_build_result(
                ok=False,
                backend=self.name,
                dry_run=False,
                job_name=job_name,
                plan_id=plan_id,
                compiled_script_path=str(recipe_path.resolve()),
                warnings=warnings,
                elapsed_s=time.perf_counter() - t0,
                error=f"SolidCraft drawing execution failed: {exc}",
            )
