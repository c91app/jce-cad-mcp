"""Abstract CAD-agnostic 2D drawing backend interface & capability descriptors."""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any


class DrawingBackend(ABC):
    """Pluggable backend that turns a canonical DrawingPlan into staged 2D outputs."""

    name: str = "base"

    @abstractmethod
    def capabilities(self) -> dict[str, Any]:
        """Return static capability flags for routing and zero-silent-omission checks."""

    def check_plan(self, plan: dict[str, Any]) -> list[str]:
        """Return explicit capability warnings for any plan feature unsupported by this backend."""
        caps = self.capabilities()
        warnings: list[str] = []
        src = plan.get("source") or {}
        if src.get("source_kind") == "step" and not caps.get("supports_step_direct", False):
            warnings.append(
                f"Backend '{self.name}' does not support direct headless STEP drawing; "
                "import STEP into a saved design first or use backend='solidcraft'."
            )
        if src.get("source_kind") == "fusion" and not caps.get("supports_fusion_native", False):
            warnings.append(
                f"Backend '{self.name}' does not support native Autodesk Fusion designs; "
                "export STEP first or switch to backend='fusion'."
            )
        if (self.name == "fusion" or plan.get("backend") == "fusion") and not str(src.get("fusion_doc_ref") or "").strip():
            warnings.append(
                f"Backend '{self.name}' has no 'source.fusion_doc_ref'; "
                "provide a saved Fusion DataFile reference or ensure the target design is active in Fusion."
            )
        if plan.get("require_balloons") and not caps.get("supports_balloons", False):
            if self.name == "solidcraft":
                warnings.append(
                    f"Backend '{self.name}' single-sheet recipe compiler cannot create balloons programmatically; "
                    "use 'build_assembly_drawings' for multi-sheet STEP packs or add balloons manually."
                )
            else:
                warnings.append(
                    f"Backend '{self.name}' cannot create balloons programmatically; "
                    "add balloons manually or use 'build_assembly_drawings' on an exported STEP pack."
                )
        for v in plan.get("views") or []:
            kind = v.get("kind")
            if kind == "section" and not caps.get("supports_sections", False):
                warnings.append(
                    f"Backend '{self.name}' has no API to create section view '{v['view_id']}'; "
                    "add manually."
                )
            if kind == "detail" and not caps.get("supports_details", False):
                warnings.append(
                    f"Backend '{self.name}' has no API to create detail view '{v['view_id']}'; "
                    "add manually or use 'build_assembly_drawings' for multi-sheet STEP packs."
                )
            if v.get("broken") and not caps.get("supports_breaks", False):
                warnings.append(
                    f"Backend '{self.name}' does not support programmatic break placement on '{v['view_id']}'."
                )
        supported_fmts = set(caps.get("output_formats") or [])
        for fmt in plan.get("export_formats") or []:
            if fmt not in supported_fmts:
                warnings.append(f"Backend '{self.name}' does not support export format '{fmt}'.")
        return warnings

    @abstractmethod
    def build(self, plan: dict[str, Any], out_dir: Path, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        """Execute (or dry-run compile) a canonical DrawingPlan and return DrawingBuildResult."""
