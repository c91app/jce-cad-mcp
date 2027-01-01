#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "mcp>=1.9.0",
#   "pydantic>=2.0.0",
# ]
# ///
"""MCP server for the 2D manufacturing drawing harness (thin adapter over `drawing_harness`).

Run with:
  uv run bin/drawing_harness_mcp.py

Six tools:
  1. get_drawing_settings_schema - defaults, valid values and global rules
  2. plan_drawing                - offline layout planning and backend routing
  3. build_drawing               - single-sheet build via SolidCraft or Fusion (dry run by default)
  4. build_assembly_drawings     - multi-sheet pack from a STEP/.sc file (dry run by default)
  5. verify_drawing              - check a drawing PDF against the layout rules
  6. release_drawing             - gated promotion to the final PDF (dry run by default)

Every tool returns {ok, warnings, artifacts, timings} plus its own fields.
"""
from __future__ import annotations

import os
import sys
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, Field, model_validator

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # mcp 1.x fallback
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[assignment]

BUNDLE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BUNDLE_ROOT)  # ahead of bin/, where drawing_harness.py would shadow the package

from drawing_harness import models as _models  # noqa: E402
from drawing_harness import part_rules as _part_rules  # noqa: E402
from drawing_harness import runner as _runner  # noqa: E402
from drawing_harness import solidcraft_assembly_engine as _asm_engine  # noqa: E402
from drawing_harness.envelope import run_tool as _run_tool  # noqa: E402

SourceKindType = Literal["step", "fusion", "solidcraft", "descriptor"]
UpAxisType = Literal["y", "z"]
BackendChoiceType = Literal["auto", "solidcraft", "fusion"]
FamilyType = Literal["assembly", "long", "plate", "compact", "none"]
SheetFormatType = Literal["A4_PORTRAIT", "A3_LANDSCAPE"]
ExportFormatType = Literal["pdf", "dwg", "dxf"]
DecimalsType = Union[Literal["auto"], Literal[0, 1, 2]]
MasterBomModeType = Literal["subassemblies", "flat_parts"]
SlenderIsoModeType = Literal["omit_hairline", "always", "never"]


class TitleBlockMetadataSpec(BaseModel):
    """Title-block and project metadata."""

    dept: str = Field("", description="Department (e.g. 'Engenharia').")
    created_by: str = Field(
        default_factory=lambda: os.environ.get("DRAWING_HARNESS_CREATED_BY", ""),
        description="Author name (default: DRAWING_HARNESS_CREATED_BY, else empty).",
    )
    approved_by: str = Field("", description="Approver name.")
    document_status: str = Field("", description="Document lifecycle status (e.g. 'Em Produção', 'Revisão').")
    dwg_no: str = Field("", description="Drawing number / reference.")
    rev: str = Field("", description="Revision code (e.g. 'A', '01').")
    date_of_issue: str = Field("", description="Issue date (DD/MM/YYYY).")
    legal_owner: str = Field("", description="Company / client legal owner box.")
    material_grade: str = Field("", description="Default alloy grade (e.g. 'S235JR', 'AISI 304').")
    surface_finish: str = Field("", description="Surface treatment (e.g. 'Galvanizado', 'Pintado RAL 7016').")
    general_tolerance: str = Field("", description="General tolerance note, e.g. 'ISO 2768-mK'; empty prints nothing.")


class DrawingSettingsSpec(BaseModel):
    """Configurable per-request Settings List for 2D manufacturing packs."""

    decimals: DecimalsType = Field("auto", description="Dimension decimals: 'auto' (0, 1 or 2 places as the value needs) or fixed 0/1/2.")
    include_assembly_sheet: bool = Field(True, description="Include Sheet 01 Master Assembly Overview.")
    include_subassembly_sheets: bool = Field(True, description="Auto-generate Sub-Assembly overview sheets (no weld symbols).")
    master_bom_mode: MasterBomModeType = Field("subassemblies", description="Sheet 01 BOM: 'subassemblies' (clean top-level) or 'flat_parts'.")
    include_nesting_list: bool = Field(True, description="Export a nesting BOM CSV + cut list JSON/MD.")
    assembly_sheet_format: Literal["A4_PORTRAIT", "A3_LANDSCAPE", "auto"] = Field("A4_PORTRAIT", description="Sheet 01 format (default ALWAYS 'A4_PORTRAIT').")
    shaded_dpi: int = Field(600, ge=150, le=1200, description="Shaded 3D isometric DPI inside PDF (default 600).")
    color_palette: Literal["jce_classic"] = Field("jce_classic", description="Line/dim color palette (black geometry + JCE green dims).")
    show_view_scale_labels: bool = Field(True, description="Show Portuguese scale labels on views differing from Title Block scale.")
    slender_iso_mode: SlenderIsoModeType = Field("omit_hairline", description="Omit useless 1-px stick Isos on very slender rods.")
    include_welding_symbols: bool = Field(False, description="Keep False — no welding drawings/symbols.")
    title_block: TitleBlockMetadataSpec = Field(default_factory=TitleBlockMetadataSpec)


class BomRowSpec(BaseModel):
    tag: Optional[str] = Field(None, description="Short balloon tag (e.g. 'B1', 'C1', 'P1'). Auto-assigned if omitted.")
    id: str = Field(..., min_length=1, max_length=64, description="Part identifier (WBS ID).")
    descricao: str = Field(..., min_length=1, max_length=160, description="Portuguese/engineering part description.")
    material: str = Field("", description="Material / Ferrus profile callout.")
    dimensoes: str = Field("", description="Dimensions string using decimal '.' (never ',', per DIM-03).")
    qtd: int = Field(..., ge=1, description="Quantity (>= 1).")


class DrawingSourceSpec(BaseModel):
    source_kind: SourceKindType = Field(..., description="3D input kind: 'step', 'fusion', 'solidcraft', or 'descriptor'.")
    name: str = Field(..., min_length=1, max_length=120, description="Part or assembly name (supports WBS type code).")
    path: Optional[str] = Field(None, description="Path to .step/.stp or .sc file when source_kind is 'step' or 'solidcraft'.")
    fusion_doc_ref: Optional[str] = Field(None, description="Fusion cloud DataFile URN or open document name.")
    size_mm: Optional[list[float]] = Field(None, min_length=3, max_length=3, description="Overall bounding box [dx, dy, dz] in mm.")
    up_axis: UpAxisType = Field("y", description="Model vertical axis: 'y' or 'z'.")
    part_type_code: Optional[str] = Field(None, description="Optional WBS type token (MONT, CH, TU, BA, CN, VC, VR, CMP).")
    is_bent_sheet: bool = Field(False, description="True for bent sheet metal requiring folded + flat views.")
    bom_rows: list[BomRowSpec] = Field(default_factory=list, description="Optional JCE BOM table rows.")


class DrawingRequestSpec(BaseModel):
    source: DrawingSourceSpec
    backend: BackendChoiceType = Field("auto", description="'auto', 'solidcraft' (STEP/balloons/sections), or 'fusion' (native .f2d).")
    family: Optional[FamilyType] = Field(None, description="Optional family override; auto-classified if omitted.")
    sheet_format: Optional[SheetFormatType] = Field(None, description="Optional sheet override ('A4_PORTRAIT' or 'A3_LANDSCAPE').")
    primary_scale: Optional[str] = Field(None, description="Optional approved ISO scale ('1:1'..'1:80'; enlarged >= 2:1 forbidden).")
    require_balloons: Optional[bool] = Field(None, description="Include part balloons (auto True for assemblies with BOM rows).")
    require_section: bool = Field(False, description="Include a section view.")
    require_detail: bool = Field(False, description="Include a detail view.")
    export_formats: list[ExportFormatType] = Field(default_factory=lambda: ["pdf"], description="Export formats (always includes 'pdf').")
    settings: DrawingSettingsSpec = Field(default_factory=DrawingSettingsSpec, description="Per-request DrawingSettings & TitleBlockMetadata.")

    @model_validator(mode="after")
    def _validate_via_core(self) -> "DrawingRequestSpec":
        _models.validate_drawing_request(self.model_dump(exclude_none=True))
        return self


mcp = MCPServer("jce-drawing-harness")


@mcp.tool()
def get_drawing_settings_schema() -> dict:
    """Return the DrawingSettings & TitleBlockMetadata defaults, valid values and global rules."""
    return _run_tool("get_drawing_settings_schema", lambda: {
        "defaults": _part_rules.DrawingSettings().to_dict(),
        "valid_decimals": list(_part_rules.VALID_DECIMALS),
        "valid_master_bom_modes": list(_part_rules.VALID_MASTER_BOM_MODES),
        "valid_assembly_formats": list(_part_rules.VALID_ASSEMBLY_FORMATS),
        "valid_slender_iso_modes": list(_part_rules.VALID_SLENDER_ISO_MODES),
        "global_rules": dict(_part_rules.GLOBAL_RULES),
    })


@mcp.tool()
def plan_drawing(request: DrawingRequestSpec, out_path: Optional[str] = None) -> dict:
    """Offline layout planning: classifies the family, picks an approved ISO scale and A4/A3 sheet,
    checks table clearance, routes backend='auto' and reports capability warnings.
    """
    return _run_tool(
        "plan_drawing",
        lambda: _runner.execute_plan_drawing(request.model_dump(exclude_none=True), out_path=out_path),
        logged_by_core=True,
    )


@mcp.tool()
def build_drawing(
    plan_or_request: dict,
    backend: Optional[BackendChoiceType] = None,
    dry_run: bool = True,
    out_dir: Optional[str] = None,
    fusion_url: Optional[str] = None,
) -> dict:
    """Generate a single-sheet drawing from a DrawingPlan or DrawingRequest via SolidCraft or Fusion.

    The default `dry_run=True` only compiles the script/recipe; pass `dry_run=False` to drive the CAD host.
    For multi-sheet STEP assemblies use `build_assembly_drawings`.
    """
    return _run_tool(
        "build_drawing",
        lambda: _runner.execute_build_drawing(
            plan_or_request, backend=backend, dry_run=dry_run, out_dir=out_dir, fusion_url=fusion_url
        ),
        logged_by_core=True,
    )


@mcp.tool()
def build_assembly_drawings(
    step_path: str,
    settings: Optional[DrawingSettingsSpec] = None,
    sidecar_path: Optional[str] = None,
    out_dir: Optional[str] = None,
    max_parts: Optional[int] = None,
    render_sheet_pngs: bool = True,
    dry_run: bool = True,
) -> dict:
    """Build a multi-sheet A4 manufacturing drawing pack from a `.step`/`.stp`/`.sc` file (SolidCraft).

    The default `dry_run=True` only checks the input, the CLI and the output folder. With `dry_run=False`
    it discovers sub-assemblies, classifies every part from its 3D topology, runs both release gates,
    writes a nesting BOM CSV and cut list, and renders each sheet to PNG.
    """
    if dry_run:
        return _run_tool(
            "build_assembly_drawings",
            lambda: _asm_engine.preview_step_assembly_build(step_path, out_dir=out_dir),
        )

    def _build() -> dict:
        cfg = _part_rules.DrawingSettings.from_dict(settings.model_dump() if settings is not None else None)
        res = _asm_engine.build_step_assembly_drawings(
            step_path,
            out_dir=out_dir,
            sidecar_path=sidecar_path,
            settings=cfg,
            max_parts=max_parts,
            render_sheet_pngs=render_sheet_pngs,
        )
        # Compact summary; the per-part ledger is in `perf_log_path`
        gates = {
            name: {k: res[key][k] for k in ("result", "fail_count", "warn_count", "faults")}
            for name, key in (("gate_a", "gate_a"), ("gate_b", "verification"))
        }
        return {
            "ok": bool(res["release"]["released"]),
            "dry_run": False,
            "job_name": res["job_name"],
            "sheet_count": res["sheet_count"],
            "subassembly_count": res.get("subassembly_count", 0),
            "mfg_part_count": res.get("mfg_part_count", 0),
            "skipped_count": res["skipped_count"],
            "settings": res.get("settings"),
            **gates,
            "released": res["release"]["released"],
            "output_pdf": res["release"]["final_pdf"] or res["release"]["draft_pdf"],
            "editable_pdf": res["release"].get("editable_pdf"),
            "nesting_files": (res.get("nesting") or {}).get("files"),
            "sheet_pngs": res.get("sheet_pngs") or [],
            "stages_s": res["stages_s"],
            "perf_log_path": res["perf_log_path"],
        }

    return _run_tool("build_assembly_drawings", _build, logged_by_core=True)


@mcp.tool()
def verify_drawing(pdf_path: str) -> dict:
    """Check a drawing PDF against the layout rules and write annotated PNGs (needs Poppler)."""
    return _run_tool("verify_drawing", lambda: _runner.execute_verify_drawing(pdf_path), logged_by_core=True)


@mcp.tool()
def release_drawing(
    staged_pdf: str,
    final_pdf: str,
    make_editable: bool = True,
    extra_gate_ok: bool = True,
    gate_a_report: Optional[dict[str, Any]] = None,
    dry_run: bool = True,
) -> dict:
    """Promote `staged_pdf` to `final_pdf` only when Gate A and Gate B both pass.

    The default `dry_run=True` only reports whether it would release. With `dry_run=False`, an existing
    final PDF is backed up to `*_BACKUP.pdf` before replacement, and a failure writes `*_DRAFT.pdf`.
    Gate A fails on `extra_gate_ok=False` or a `gate_a_report` that is not `ok: true`; with neither,
    only Gate B is checked.
    """
    if dry_run:
        return _run_tool(
            "release_drawing",
            lambda: _runner.preview_release_drawing(
                staged_pdf, final_pdf, extra_gate_ok=extra_gate_ok, gate_a_report=gate_a_report
            ),
        )

    def _release() -> dict:
        res = _runner.execute_release_drawing(
            staged_pdf,
            final_pdf,
            make_editable=make_editable,
            extra_gate_ok=extra_gate_ok,
            gate_a_report=gate_a_report,
        )
        return {"ok": res["released"], "dry_run": False, **res}

    return _run_tool("release_drawing", _release, logged_by_core=True)


if __name__ == "__main__":
    mcp.run()
