#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "mcp>=1.9.0",
#   "pydantic>=2.0.0",
# ]
# ///
"""Official MCP SDK stdio server wrapping the 3-stage Fusion 3D CAD harness (Specs 014-018).

Run with:
  uv run bin/fusion_harness_mcp.py

Bounded compact tool surface (4 tools):
  1. `validate_cad_spec(spec)`  — offline validation, Ferrus SKU lookup/suggestions, expected volumes/masses
  2. `build_design(spec, ...)`  — Stage 1: atomic parametric build, constrained sketches, Material+Appearance, idempotent, optional Engineering Sheet PNG
  3. `verify_design(wbs_check)` — Stage 2: read-only deep audit (interference, sketch constraints, mass vs Ferrus kg/m, floor alignment, WBS)
  4. `detail_design(...)`       — Stage 3: idempotent chamfers + STEP/F3D/DXF release pack + manifest.json
"""
from __future__ import annotations

import os
import sys
from typing import Annotated, Literal, Optional, Union

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # mcp 1.x compatibility
    from mcp.server.fastmcp import FastMCP as MCPServer
from pydantic import BaseModel, Field, model_validator

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from cad_harness import runner as _runner  # noqa: E402
from cad_harness import validator as _validator  # noqa: E402

FinishType = Literal["", "Inox", "Galv", "Aluminio"]
DetailLevelType = Literal["simplified", "detailed"]
ExportFormatType = Literal["step", "f3d", "dxf"]
NumOrExpr = Union[float, int, str]
ShapeType = Literal[
    "CHS", "RHS", "SHS", "FLAT_BAR", "ROUND_BAR", "SQUARE_BAR",
    "ANGLE", "TEE", "BEAM", "UPN", "CHANNEL_U", "SHEET",
]


class BasePart(BaseModel):
    """Shared identity, placement, finish, and orientation fields for all CAD part types."""

    tag: Optional[str] = Field(None, description="Short human balloon tag (e.g. 'C1', 'R1', 'B1', 'S1'). Auto-assigned if omitted.")
    uid: Optional[str] = Field(None, description="Optional stable machine ID (auto-derived deterministically from job:tag if omitted).")
    name: str = Field(..., min_length=1, description="Unique component name.")
    finish: Optional[FinishType] = Field(None, description="Metal finish: '' (Carbon Steel), 'Inox', 'Galv', 'Aluminio'.")
    material: Optional[str] = Field(None, description="Legacy alias for finish.")
    x: NumOrExpr = Field(0.0, description="World X origin in job units or expression.")
    y: NumOrExpr = Field(0.0, description="World Y elevation in job units (0 = floor) or expression.")
    z: NumOrExpr = Field(0.0, description="World Z origin in job units or expression.")
    rot_deg: Optional[tuple[NumOrExpr, NumOrExpr, NumOrExpr]] = Field(None, description="Optional Euler rotation [rx, ry, rz] in degrees around local origin before translation.")


class FerrusProfilePart(BasePart):
    """Unified compact model for all 11 standard Ferrus shapes (by SKU or custom dimensions)."""

    type: Literal["ferrus_profile"] = "ferrus_profile"
    sku: Optional[str] = Field(None, description="Optional Ferrus SKU (e.g. 'Tubo 60x40x3 mm', 'IPE 100', 'UPN 100', 'Chapa 3mm').")
    shape: Optional[ShapeType] = Field(None, description="Required when 'sku' is omitted.")
    length: NumOrExpr = Field(..., description="Profile extrusion length (or sheet length) in job units, or global parameter expression.")
    width: Optional[NumOrExpr] = Field(None, description="Required for SHEET parts (planar width or expression).")
    h: Optional[NumOrExpr] = Field(None, description="Cross-section outer height or OD (when sku omitted).")
    w: Optional[NumOrExpr] = Field(None, description="Cross-section width / flange width (when sku omitted).")
    t: Optional[NumOrExpr] = Field(None, description="Wall / flange / sheet thickness (when sku omitted).")
    tw: Optional[NumOrExpr] = Field(None, description="Web thickness for BEAM/UPN (when sku omitted).")
    detail_level: Optional[DetailLevelType] = Field(None, description="Optional per-part override: 'simplified' or 'detailed' (EN 10219 tube corner radii & beam root fillets).")
    axis: Optional[Literal["x", "y", "z"]] = Field(None, description="Extrusion axis (default 'z' on floor, 'y' for SHEET).")


class CircularCutout(BaseModel):
    type: Literal["circle"] = "circle"
    cx: float
    cy: float
    dia: float = Field(..., gt=0)


class PolygonCutout(BaseModel):
    type: Literal["polygon"] = "polygon"
    points: list[tuple[float, float]] = Field(..., min_length=3)


CutoutSpec = Annotated[Union[CircularCutout, PolygonCutout], Field(discriminator="type")]


class ExtrudeProfilePart(BasePart):
    """Open custom 2D closed polygon contour with optional circular/polygonal cutouts."""

    type: Literal["extrude_profile"] = "extrude_profile"
    outer: list[tuple[float, float]] = Field(..., min_length=3, description="Closed 2D outer contour [u, v] points on floor.")
    height: NumOrExpr = Field(..., description="Extrusion thickness upward (+Y) in job units or expression.")
    cutouts: list[CutoutSpec] = Field(default_factory=list, description="Optional inner circular or polygonal cutouts.")


class HolePattern(BaseModel):
    inset: float = Field(..., gt=0)
    dia: float = Field(..., gt=0)
    count: Literal[4] = 4


class PlatePart(BasePart):
    type: Literal["plate"] = "plate"
    w: NumOrExpr
    d: NumOrExpr
    h: NumOrExpr
    holes: Optional[HolePattern] = None


class BlockPart(BasePart):
    type: Literal["block"] = "block"
    w: NumOrExpr
    d: NumOrExpr
    h: NumOrExpr


class SheetMetalBendPart(BasePart):
    type: Literal["sheet_metal_bend"] = "sheet_metal_bend"
    l1: NumOrExpr
    l2: NumOrExpr
    t: NumOrExpr
    r_in: NumOrExpr
    width: NumOrExpr


PartSpec = Annotated[
    Union[FerrusProfilePart, ExtrudeProfilePart, PlatePart, BlockPart, SheetMetalBendPart],
    Field(discriminator="type"),
]


class CadJobSpec(BaseModel):
    name: str = Field("unnamed_job", min_length=1)
    units: Optional[Literal["mm", "cm"]] = Field(None, description="Job units ('mm' default for v2, 'cm' for legacy).")
    detail_level: DetailLevelType = Field("simplified", description="'simplified' (fast straight profiles) or 'detailed' (EN 10219 tube corner radii & beam/angle root fillets).")
    parameters: Optional[dict[str, NumOrExpr]] = Field(None, description="Optional assembly-wide global parameters (name -> number or safe arithmetic expression).")
    finish: FinishType = Field("", description="Default metal finish: '' (Carbon Steel), 'Inox', 'Galv', 'Aluminio'.")
    material: Optional[str] = Field(None, description="Legacy alias for default finish.")
    parametric: bool = Field(True, description="Register scoped UserParameters and fully constrained 2D sketches.")
    wbs_check: bool = Field(False, description="Enforce optional JCE WBS component naming.")
    volume_tolerance_cm3: Optional[float] = Field(None, gt=0, description="Optional fixed tolerance override (default: max(0.1, 0.5%)).")
    parts: list[PartSpec] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _validate_via_core(self) -> "CadJobSpec":
        _validator.validate_spec(self.model_dump(exclude_none=True))
        return self


mcp = MCPServer("fusion-cad-harness")


@mcp.tool()
def validate_cad_spec(spec: CadJobSpec) -> dict:
    """Offline validation: resolves Ferrus SKUs read-only, checks geometry & returns expected volumes/masses."""
    return _validator.validate_summary(spec.model_dump(exclude_none=True))


@mcp.tool()
def build_design(
    spec: CadJobSpec,
    shot_path: Optional[str] = None,
    sheet_path: Optional[str] = None,
    new_doc: bool = False,
    log_path: Optional[str] = None,
) -> dict:
    """Stage 1: Build parametric, grounded, idempotent 3D parts in ONE atomic Fusion transaction.

    Defaults to building/updating in the active Fusion tab (`new_doc=False`, safe alongside existing parts).
    Pass `new_doc=True` to open a fresh blank Fusion Design tab first without closing existing tabs.
    Pass `shot_path='auto'` for a bare 3D PNG or `sheet_path='auto'` for an annotated Engineering Sheet PNG
    (3D render + BOM + Ferrus SKUs + masses + PASS/FAIL badge + parameters) under `exports/cad_harness/`.
    """
    return _runner.execute_build_spec(
        spec.model_dump(exclude_none=True),
        shot_path=shot_path,
        sheet_path=sheet_path,
        new_doc=new_doc,
        log_path=log_path,
    )


@mcp.tool()
def verify_design(
    wbs_check: bool = False,
    log_path: Optional[str] = None,
) -> dict:
    """Stage 2: Read-only engineering audit (3D interference, sketch isFullyConstrained + 0 FixConstraint, mass vs Ferrus kg/m, world bboxes, WBS)."""
    return _runner.execute_verify_design(
        wbs_check=wbs_check,
        log_path=log_path,
    )


@mcp.tool()
def detail_design(
    release_name: str = "release",
    formats: tuple[ExportFormatType, ...] = ("step", "f3d", "dxf"),
    per_part_step: bool = False,
    chamfer_mm: float = 0.0,
    k_factor: float = 0.44,
    parts_filter: Optional[list[str]] = None,
    log_path: Optional[str] = None,
) -> dict:
    """Stage 3: Apply optional idempotent deburring chamfers and export STEP/F3D/DXF release pack + manifest.json under exports/cad_harness/<release_name>/."""
    return _runner.execute_detail_design(
        release_name=release_name,
        formats=list(formats),
        per_part_step=per_part_step,
        chamfer_mm=chamfer_mm,
        k_factor=k_factor,
        parts_filter=parts_filter,
        log_path=log_path,
    )


if __name__ == "__main__":
    mcp.run()
