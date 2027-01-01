"""Pluggable 2D drawing backend registry (SolidCraft + Autodesk Fusion)."""
from __future__ import annotations

from typing import Any

from .base import DrawingBackend
from .fusion import FusionBackend
from .solidcraft import SolidCraftBackend

_BACKENDS: dict[str, DrawingBackend] = {
    "solidcraft": SolidCraftBackend(),
    "fusion": FusionBackend(),
}


def get_backend(name: str) -> DrawingBackend:
    key = (name or "").strip().lower()
    if key not in _BACKENDS:
        raise ValueError(f"Unknown drawing backend '{name}'; available: {sorted(_BACKENDS)}")
    return _BACKENDS[key]


def list_backend_capabilities() -> dict[str, Any]:
    return {name: be.capabilities() for name, be in _BACKENDS.items()}


__all__ = ["DrawingBackend", "FusionBackend", "SolidCraftBackend", "get_backend", "list_backend_capabilities"]
