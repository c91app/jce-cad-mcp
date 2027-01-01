"""Hardcoded drawing rule contracts and request settings shared by all backends.

Pure stdlib, no CAD imports.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from typing import Any

# ==============================================================================
# GLOBAL HARNESS CONSTANTS & TAXONOMY MAP
# ==============================================================================

ASSEMBLY_A3_ROW_THRESHOLD = 10  # Sheet 01 switches to A3_LANDSCAPE when BOM rows > 10

VALID_DECIMALS = ("auto", 0, 1, 2)
VALID_MASTER_BOM_MODES = ("subassemblies", "flat_parts")
VALID_ASSEMBLY_FORMATS = ("auto", "A3_LANDSCAPE", "A4_PORTRAIT")
VALID_SLENDER_ISO_MODES = ("omit_hairline", "always", "never")
VALID_COLOR_PALETTES = ("jce_classic",)

# Maps JCE rule codes (T1..T13 / ROUND_BAR / SKIP_CMP) -> models.VALID_FAMILIES
RULE_TO_FAMILY: dict[str, str] = {
    "T13": "assembly",
    "T11": "long",
    "T10": "long",
    "T8": "long",
    "ROUND_BAR": "long",
    "T9": "plate",
    "T1": "plate",
    "T2": "plate",
    "T3": "plate",
    "T4": "plate",
    "T5": "plate",
    "T6": "compact",
    "T7": "plate",
    "T12": "compact",
    "SKIP_CMP": "none",
}

# Global invariants enforced across ALL sheets & ALL CAD backends by Gate A
GLOBAL_RULES: dict[str, str] = {
    "TITLE-01": "Title block MUST NEVER contain '(QTD:' — quantity belongs only in the parts table.",
    "ASM-01": "Multi-part assemblies (>= 2 drawable parts) MUST start with Sheet 01 = T13 Assembly Overview.",
    "MAT-01": "MATERIAL text MUST include measured stock thickness (Tubo HxWxt, Chapa t, Varão Maciço ØD).",
    "ORIENT-01": "Primary face view MUST orient toward the face with highest feature density (holes, cutouts, miters).",
    "MITER-03": "Miter cut angle text MUST sit close to its own compact acute arc (~10 mm radius, zero wrap-around tail).",
    "VIEW-SCL-01": "Every secondary view whose scale differs from the Title Block scale MUST display a Portuguese scale label.",
}


def sheet_format_for_assembly(bom_row_count: int, override: str = "A4_PORTRAIT") -> str:
    """Return canonical JCE sheet format for an assembly/sub-assembly overview sheet.

    Standard default is ALWAYS vertical A4 (`A4_PORTRAIT`) for all sheets;
    pass `override='A3_LANDSCAPE'` (or `'auto'`) to opt into A3.
    """
    if override == "A3_LANDSCAPE":
        return "A3_LANDSCAPE"
    if override == "auto":
        return "A3_LANDSCAPE" if bom_row_count > ASSEMBLY_A3_ROW_THRESHOLD else "A4_PORTRAIT"
    return "A4_PORTRAIT"


# ==============================================================================
# REQUEST SETTINGS LIST & FUTURE TITLE-BLOCK METADATA (CLI / JSON / MCP / DB)
# ==============================================================================


@dataclass
class TitleBlockMetadata:
    """Pre-wired title-block & project metadata (set through CLI flags, settings JSON or MCP)."""

    dept: str = ""
    created_by: str = field(default_factory=lambda: os.environ.get("DRAWING_HARNESS_CREATED_BY", ""))
    approved_by: str = ""
    document_status: str = ""
    dwg_no: str = ""
    rev: str = ""
    date_of_issue: str = ""
    legal_owner: str = ""
    material_grade: str = ""  # e.g. "S235JR" or "AISI 304"
    surface_finish: str = ""  # e.g. "Galvanizado a Quente"
    general_tolerance: str = ""  # e.g. "ISO 2768-mK"; printed only when supplied

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "TitleBlockMetadata":
        if not raw:
            return cls()
        allowed = {f.name for f in cls.__dataclass_fields__.values()}
        cleaned = {k: str(v) for k, v in raw.items() if k in allowed and v is not None}
        return cls(**cleaned)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DrawingSettings:
    """User-configurable request settings list for 2D drawing generation (CLI, JSON & MCP)."""

    decimals: str | int = "auto"  # "auto" | 0 | 1 | 2
    include_assembly_sheet: bool = True
    include_subassembly_sheets: bool = True
    master_bom_mode: str = "subassemblies"  # "subassemblies" | "flat_parts"
    include_nesting_list: bool = True
    assembly_sheet_format: str = "A4_PORTRAIT"  # Standard default is ALWAYS vertical A4 ("A4_PORTRAIT" | "A3_LANDSCAPE" | "auto")
    shaded_dpi: int = 600  # 150..1200 (shaded iso inside PDF)
    color_palette: str = "jce_classic"  # Keeps black geometry + JCE green (#008000) dims
    show_view_scale_labels: bool = True
    slender_iso_mode: str = "omit_hairline"  # "omit_hairline" | "always" | "never"
    include_welding_symbols: bool = False  # no welding drawings/symbols
    title_block: TitleBlockMetadata = field(default_factory=TitleBlockMetadata)

    def __post_init__(self) -> None:
        if isinstance(self.decimals, str) and self.decimals.strip().isdigit():
            self.decimals = int(self.decimals.strip())
        if self.decimals not in VALID_DECIMALS:
            raise ValueError(f"Invalid decimals={self.decimals!r}; expected one of {VALID_DECIMALS}")
        if self.master_bom_mode not in VALID_MASTER_BOM_MODES:
            raise ValueError(f"Invalid master_bom_mode={self.master_bom_mode!r}; expected {VALID_MASTER_BOM_MODES}")
        if self.assembly_sheet_format not in VALID_ASSEMBLY_FORMATS:
            raise ValueError(f"Invalid assembly_sheet_format={self.assembly_sheet_format!r}; expected {VALID_ASSEMBLY_FORMATS}")
        if self.slender_iso_mode not in VALID_SLENDER_ISO_MODES:
            raise ValueError(f"Invalid slender_iso_mode={self.slender_iso_mode!r}; expected {VALID_SLENDER_ISO_MODES}")
        if self.color_palette not in VALID_COLOR_PALETTES:
            raise ValueError(f"Invalid color_palette={self.color_palette!r}; expected {VALID_COLOR_PALETTES}")
        self.shaded_dpi = max(150, min(1200, int(self.shaded_dpi)))
        if isinstance(self.title_block, dict):
            self.title_block = TitleBlockMetadata.from_dict(self.title_block)

    def resolve_decimals(self, value: float) -> int:
        """Resolve exact dimension decimal count per user's `decimals` setting."""
        if isinstance(self.decimals, int):
            return self.decimals
        if abs(value - round(value)) < 0.005:
            return 0
        if abs(value - round(value, 1)) < 0.005:
            return 1
        return 2

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "DrawingSettings":
        if not raw:
            return cls()
        data = dict(raw)
        tb = data.pop("title_block", None)
        allowed = {f.name for f in cls.__dataclass_fields__.values()} - {"title_block"}
        kwargs = {k: v for k, v in data.items() if k in allowed and v is not None}
        if tb is not None:
            kwargs["title_block"] = TitleBlockMetadata.from_dict(tb) if isinstance(tb, dict) else tb
        return cls(**kwargs)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["title_block"] = self.title_block.to_dict()
        return out


# ==============================================================================
# CANONICAL 3D GEOMETRY FACTS (BACKEND-NEUTRAL)
# ==============================================================================


def _vec3(raw: Any, default: tuple[float, float, float]) -> tuple[float, float, float]:
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        return (float(raw[0]), float(raw[1]), float(raw[2]))
    return default


@dataclass(frozen=True)
class HoleFeature:
    u_mm: float
    v_mm: float
    diameter_mm: float
    axis: tuple[float, float, float] = (0.0, 0.0, 1.0)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | "HoleFeature") -> "HoleFeature":
        if isinstance(raw, cls):
            return raw
        return cls(
            u_mm=float(raw.get("u_mm", 0.0)),
            v_mm=float(raw.get("v_mm", 0.0)),
            diameter_mm=float(raw.get("diameter_mm", 0.0)),
            axis=_vec3(raw.get("axis"), (0.0, 0.0, 1.0)),
        )


@dataclass(frozen=True)
class CutoutFeature:
    u_start_mm: float
    u_end_mm: float
    v_start_mm: float
    v_end_mm: float
    length_u_mm: float
    width_v_mm: float

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | "CutoutFeature") -> "CutoutFeature":
        if isinstance(raw, cls):
            return raw
        return cls(
            u_start_mm=float(raw.get("u_start_mm", 0.0)),
            u_end_mm=float(raw.get("u_end_mm", 0.0)),
            v_start_mm=float(raw.get("v_start_mm", 0.0)),
            v_end_mm=float(raw.get("v_end_mm", 0.0)),
            length_u_mm=float(raw.get("length_u_mm", 0.0)),
            width_v_mm=float(raw.get("width_v_mm", 0.0)),
        )


@dataclass(frozen=True)
class MiterEndFeature:
    end_side: str  # "start" (low u) or "end" (high u)
    cut_angle_deg: float  # Acute angle (<= 90 deg) between end cut edge and longitudinal wall
    face_normal: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | "MiterEndFeature") -> "MiterEndFeature":
        if isinstance(raw, cls):
            return raw
        return cls(
            end_side=str(raw.get("end_side", "start")),
            cut_angle_deg=float(raw.get("cut_angle_deg", 0.0)),
            face_normal=_vec3(raw.get("face_normal"), (0.0, 0.0, 0.0)),
        )


@dataclass(frozen=True)
class BendFeature:
    index: int
    angle_deg: float
    inner_radius_mm: float
    outer_radius_mm: float
    direction: str = "down"  # "down" or "up"

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | "BendFeature") -> "BendFeature":
        if isinstance(raw, cls):
            return raw
        return cls(
            index=int(raw.get("index", 1)),
            angle_deg=float(raw.get("angle_deg", 90.0)),
            inner_radius_mm=float(raw.get("inner_radius_mm", 0.0)),
            outer_radius_mm=float(raw.get("outer_radius_mm", 0.0)),
            direction=str(raw.get("direction", "down")),
        )


@dataclass
class PartGeometryFacts:
    """Backend-neutral 3D geometry facts extracted from SolidCraft OR Autodesk Fusion."""

    part_id: str
    component_name: str
    rule_type: str
    qty: int = 1
    length_mm: float = 0.0
    width_mm: float = 0.0
    thickness_mm: float = 0.0
    wall_thickness_mm: float | None = None
    inner_length_mm: float | None = None
    is_round_bar: bool = False
    bar_diameter_mm: float | None = None
    is_hollow_tube: bool = False
    is_bent_sheet: bool = False
    bends: list[BendFeature] = field(default_factory=list)
    miter_ends: list[MiterEndFeature] = field(default_factory=list)
    holes: list[HoleFeature] = field(default_factory=list)
    cutouts: list[CutoutFeature] = field(default_factory=list)
    assembly_bom_rows: int = 0
    is_subassembly: bool = False
    parent_subassembly: str | None = None

    @property
    def bend_count(self) -> int:
        return len(self.bends)

    @property
    def hole_count(self) -> int:
        return len(self.holes)

    @property
    def distinct_hole_axes_count(self) -> int:
        """Return number of distinct non-parallel hole axes across `self.holes`."""
        axes: list[tuple[float, float, float]] = []
        for h in self.holes:
            ax = h.axis
            mag = (ax[0] ** 2 + ax[1] ** 2 + ax[2] ** 2) ** 0.5
            if mag < 1e-9:
                continue
            u = (ax[0] / mag, ax[1] / mag, ax[2] / mag)
            if not any(abs(u[0] * a[0] + u[1] * a[1] + u[2] * a[2]) > 0.95 for a in axes):
                axes.append(u)
        return len(axes)

    @property
    def has_perpendicular_holes(self) -> bool:
        return self.distinct_hole_axes_count >= 2

    @property
    def cutout_count(self) -> int:
        return len(self.cutouts)

    @property
    def miter_end_count(self) -> int:
        return len(self.miter_ends)

    @property
    def has_distinct_inner_length(self) -> bool:
        return (
            self.miter_end_count > 0
            and self.inner_length_mm is not None
            and self.inner_length_mm < self.length_mm - 1.0
        )

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "PartGeometryFacts":
        data = raw or {}
        return cls(
            part_id=str(data.get("part_id", "")),
            component_name=str(data.get("component_name", "")),
            rule_type=str(data.get("rule_type", "T1")),
            qty=int(data.get("qty", 1)),
            length_mm=float(data.get("length_mm", 0.0)),
            width_mm=float(data.get("width_mm", 0.0)),
            thickness_mm=float(data.get("thickness_mm", 0.0)),
            wall_thickness_mm=(
                float(data["wall_thickness_mm"]) if data.get("wall_thickness_mm") is not None else None
            ),
            inner_length_mm=(
                float(data["inner_length_mm"]) if data.get("inner_length_mm") is not None else None
            ),
            is_round_bar=bool(data.get("is_round_bar", False)),
            bar_diameter_mm=(
                float(data["bar_diameter_mm"]) if data.get("bar_diameter_mm") is not None else None
            ),
            is_hollow_tube=bool(data.get("is_hollow_tube", False)),
            is_bent_sheet=bool(data.get("is_bent_sheet", False)),
            bends=[BendFeature.from_dict(b) for b in (data.get("bends") or [])],
            miter_ends=[MiterEndFeature.from_dict(m) for m in (data.get("miter_ends") or [])],
            holes=[HoleFeature.from_dict(h) for h in (data.get("holes") or [])],
            cutouts=[CutoutFeature.from_dict(c) for c in (data.get("cutouts") or [])],
            assembly_bom_rows=int(data.get("assembly_bom_rows", 0)),
            is_subassembly=bool(data.get("is_subassembly", False)),
            parent_subassembly=(
                str(data["parent_subassembly"]) if data.get("parent_subassembly") is not None else None
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ==============================================================================
# CANONICAL 2D SHEET LEDGER (BACKEND-NEUTRAL)
# ==============================================================================


@dataclass
class EmittedSheetLedger:
    """Backend-neutral record of what views, dims, notes & metadata a CAD engine placed."""

    sheet_index: int
    sheet_name: str
    part_id: str
    rule_type: str
    backend: str = "solidcraft"
    sheet_format: str = "A4_PORTRAIT"
    views_created: list[str] = field(default_factory=list)
    unlabeled_diff_scale_views: list[str] = field(default_factory=list)
    has_flat_pattern: bool = False
    flat_blank_dims_count: int = 0
    bend_lines_dimensioned: int = 0
    bend_note_present: bool = False
    miter_angles_dimensioned: int = 0
    inner_length_dimensioned: bool = False
    holes_center_marks_count: int = 0
    hole_diameter_dimensioned: bool = False
    hole_u_positions_dimensioned: int = 0
    hole_v_positions_dimensioned: int = 0
    cutouts_dimensioned_count: int = 0
    flat_holes_count: int = 0  # holes the flat pattern shows
    flat_holes_dimensioned: int = 0  # of those, with u, v and Ø all placed
    overall_dims_count: int = 0
    section_dims_count: int = 0
    radial_bar_diameter_dimensioned: bool = False
    bar_center_mark_present: bool = False
    balloons_count: int = 0
    table_row_count: int = 0
    material_text: str = ""
    title_block_text: str = ""
    notes: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "EmittedSheetLedger":
        data = raw or {}
        return cls(
            sheet_index=int(data.get("sheet_index", 1)),
            sheet_name=str(data.get("sheet_name", "Sheet1")),
            part_id=str(data.get("part_id", "")),
            rule_type=str(data.get("rule_type", "T1")),
            backend=str(data.get("backend", "solidcraft")),
            sheet_format=str(data.get("sheet_format", "A4_PORTRAIT")),
            views_created=[str(v) for v in (data.get("views_created") or [])],
            unlabeled_diff_scale_views=[str(v) for v in (data.get("unlabeled_diff_scale_views") or [])],
            has_flat_pattern=bool(data.get("has_flat_pattern", False)),
            flat_blank_dims_count=int(data.get("flat_blank_dims_count", 0)),
            bend_lines_dimensioned=int(data.get("bend_lines_dimensioned", 0)),
            bend_note_present=bool(data.get("bend_note_present", False)),
            miter_angles_dimensioned=int(data.get("miter_angles_dimensioned", 0)),
            inner_length_dimensioned=bool(data.get("inner_length_dimensioned", False)),
            holes_center_marks_count=int(data.get("holes_center_marks_count", 0)),
            hole_diameter_dimensioned=bool(data.get("hole_diameter_dimensioned", False)),
            hole_u_positions_dimensioned=int(data.get("hole_u_positions_dimensioned", 0)),
            hole_v_positions_dimensioned=int(data.get("hole_v_positions_dimensioned", 0)),
            cutouts_dimensioned_count=int(data.get("cutouts_dimensioned_count", 0)),
            flat_holes_count=int(data.get("flat_holes_count", 0)),
            flat_holes_dimensioned=int(data.get("flat_holes_dimensioned", 0)),
            overall_dims_count=int(data.get("overall_dims_count", 0)),
            section_dims_count=int(data.get("section_dims_count", 0)),
            radial_bar_diameter_dimensioned=bool(data.get("radial_bar_diameter_dimensioned", False)),
            bar_center_mark_present=bool(data.get("bar_center_mark_present", False)),
            balloons_count=int(data.get("balloons_count", 0)),
            table_row_count=int(data.get("table_row_count", 0)),
            material_text=str(data.get("material_text", "")),
            title_block_text=str(data.get("title_block_text", "")),
            notes=[str(n) for n in (data.get("notes") or [])],
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ==============================================================================
# DECLARATIVE HARDCODED RULE CONTRACTS (ONE ENTRY PER JCE PART TYPE)
# ==============================================================================


@dataclass(frozen=True)
class PartRuleContract:
    """Hardcoded manufacturing drawing contract for one JCE part/assembly type."""

    rule_type: str
    family: str
    label_pt: str
    description: str

    # View & table requirements
    min_views: int = 2
    require_bom_table: bool = True
    min_overall_dims: int = 2
    min_section_dims: int = 0

    # Material string invariants (MAT-01)
    require_tube_wall_in_material: bool = False
    require_sheet_thickness_in_material: bool = False
    require_solid_bar_label: bool = False

    # Conditional 3D -> 2D feature contracts (enforced whenever 3D feature exists)
    require_flat_pattern_if_bent: bool = False
    require_bend_lines_if_bent: bool = False
    require_bend_note_if_bent: bool = False
    require_miter_angles_if_present: bool = False
    require_inner_length_if_mitered: bool = False
    require_hole_dims_if_present: bool = False
    require_hole_v_pos_if_present: bool = False
    require_cutout_dims_if_present: bool = False
    require_radial_bar_diameter: bool = False
    require_balloons_if_assembly: bool = False


PART_RULE_CONTRACTS: dict[str, PartRuleContract] = {
    "T13": PartRuleContract(
        rule_type="T13",
        family="assembly",
        label_pt="Conjunto / Subconjunto (Montagem)",
        description="Assembly or sub-assembly overview (no welding symbols): overall L/W/H dims, ITEM BOM, non-crossing balloons.",
        min_views=3,
        require_bom_table=True,
        min_overall_dims=2,
        require_balloons_if_assembly=True,
    ),
    "T11": PartRuleContract(
        rule_type="T11",
        family="long",
        label_pt="Tubo Estrutural (Reto / Meia-Esquadria / Furado)",
        description=(
            "Structural tube: always show outer L, 1:1 outer HxW end section, wall thickness in MATERIAL, "
            "compact in-wedge cut angles + inner L on every miter end, and all holes + rectangular cutouts when present."
        ),
        min_views=2,  # Plain straight tube needs Face + 1:1 Section (+ Iso when not hairline)
        require_bom_table=True,
        min_overall_dims=1,
        min_section_dims=2,
        require_tube_wall_in_material=True,
        require_miter_angles_if_present=True,
        require_inner_length_if_mitered=True,
        require_hole_dims_if_present=True,
        require_hole_v_pos_if_present=True,
        require_cutout_dims_if_present=True,
    ),
    "T9": PartRuleContract(
        rule_type="T9",
        family="plate",
        label_pt="Chapa Quinada (Qualquer Espessura)",
        description=(
            "Bent sheet metal of ANY thickness: mandatory horizontal flat pattern, bend lines + distances, "
            "simplified bend note ('Planificação (e=t mm). Q1: 90° para baixo.'), "
            "folded profile dims (+ 1:2 flange detail if wide), and 'Chapa {t} mm'."
        ),
        min_views=2,  # Flat pattern + Folded profile (+ Iso / corner detail when needed)
        require_bom_table=True,
        min_overall_dims=2,
        require_sheet_thickness_in_material=True,
        require_flat_pattern_if_bent=True,
        require_bend_lines_if_bent=True,
        require_bend_note_if_bent=True,
        require_hole_dims_if_present=True,
        require_hole_v_pos_if_present=True,
        require_cutout_dims_if_present=True,
    ),
    "ROUND_BAR": PartRuleContract(
        rule_type="ROUND_BAR",
        family="long",
        label_pt="Varão Maciço",
        description="Solid round bar: overall L, labeled 1:1 end circle with center mark + external radial ØD, labeled 'Varão Maciço ØD mm'.",
        min_views=2,  # Longitudinal + 1:1 End circle (hairline Iso omitted by default)
        require_bom_table=True,
        min_overall_dims=1,
        require_solid_bar_label=True,
        require_radial_bar_diameter=True,
    ),
    "T8": PartRuleContract(
        rule_type="T8",
        family="long",
        label_pt="Barra Chata com Furos",
        description="Flat bar with holes: overall L/W/t, complete chained u hole dims + v position, external hole Ø + center marks.",
        min_views=3,
        require_bom_table=True,
        min_overall_dims=3,
        require_miter_angles_if_present=True,
        require_hole_dims_if_present=True,
        require_hole_v_pos_if_present=True,
        require_cutout_dims_if_present=True,
    ),
    "T2": PartRuleContract(
        rule_type="T2",
        family="plate",
        label_pt="Chapa Retangular com Furos",
        description="Flat plate with holes: overall L/W/t, chained u & v hole positions, external hole Ø + center marks.",
        min_views=3,
        require_bom_table=True,
        min_overall_dims=3,
        require_sheet_thickness_in_material=True,
        require_hole_dims_if_present=True,
        require_hole_v_pos_if_present=True,
        require_cutout_dims_if_present=True,
    ),
    "T1": PartRuleContract(
        rule_type="T1",
        family="plate",
        label_pt="Chapa / Barra Retangular Simples",
        description="Plain rectangular plate/bar: overall L, W, and thickness t.",
        min_views=2,  # Face + Side (+ Iso when not hairline)
        require_bom_table=True,
        min_overall_dims=3,
    ),
    "T3": PartRuleContract(
        rule_type="T3",
        family="plate",
        label_pt="Chapa com Recorte / Perfilado",
        description="Shaped plate with cutouts or angled cuts: overall L/W/t plus cutouts, holes, and angled cuts if present.",
        min_views=2,
        require_bom_table=True,
        min_overall_dims=3,
        require_miter_angles_if_present=True,
        require_hole_dims_if_present=True,
        require_cutout_dims_if_present=True,
    ),
    "T12": PartRuleContract(
        rule_type="T12",
        family="compact",
        label_pt="Flange / Anel",
        description="Flange or ring: outer Ø, inner Ø, thickness t, bolt circle, and hole Ø.",
        min_views=2,
        require_bom_table=True,
        min_overall_dims=2,
        require_hole_dims_if_present=True,
    ),
}


def get_rule_contract(rule_type: str) -> PartRuleContract:
    """Return the hardcoded contract for `rule_type`, falling back to `T3` for unknown shapes."""
    key = (rule_type or "T3").strip().upper()
    return PART_RULE_CONTRACTS.get(key, PART_RULE_CONTRACTS["T3"])
