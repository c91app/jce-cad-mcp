"""CAD-agnostic 2D manufacturing drawing harness (pure Python 3 stdlib core)."""
from __future__ import annotations

from .models import (
    APPROVED_SCALES,
    SHEET_FORMATS,
    VALID_BACKENDS,
    VALID_EXPORT_FORMATS,
    VALID_FAMILIES,
    VALID_SOURCE_KINDS,
    validate_drawing_plan,
    validate_drawing_request,
)
from .planner import classify_family, plan_drawing

__all__ = [
    "APPROVED_SCALES",
    "SHEET_FORMATS",
    "VALID_BACKENDS",
    "VALID_EXPORT_FORMATS",
    "VALID_FAMILIES",
    "VALID_SOURCE_KINDS",
    "classify_family",
    "plan_drawing",
    "validate_drawing_plan",
    "validate_drawing_request",
]
