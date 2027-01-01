"""Constants and helpers shared with the bundled JCE A4 portrait SolidCraft template."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .mcp_client import SolidCraftMcpClient

BUNDLE_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = Path(__file__).resolve().parent / "data" / "jce_a4_vertical.scdwgt"
DEFAULT_CLI = Path("/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli")

# Dimension green used on exported drawings
FUSION_DIM_GREEN = [0, 128, 0]
FUSION_LINE_COLOURS = {
    "line": FUSION_DIM_GREEN,
    "text": FUSION_DIM_GREEN,
    "centre": [0, 0, 0],
    "hidden": [0, 0, 0],
}

TITLE_H = 39.0  # the parts table docks on top of it


def _field(source: str, key: str) -> dict[str, Any]:
    return {"field": {"format": {"decimals": None, "unit": None}, "key": key, "source": source}}


def build_fusion_bom_columns(*, single_part: bool = False) -> list[dict[str, Any]]:
    """5-column Fusion BOM table totaling exactly 180.0 mm width."""
    first_heading = "ID" if single_part else "ITEM"
    w_first = 24.0 if single_part else 16.0
    w_desc = 46.0 if single_part else 54.0
    return [
        {"name": "item", "heading": first_heading, "width_mm": w_first, "align": "centre", "content": [_field("row", "item")]},
        {"name": "quantity", "heading": "QTD", "width_mm": 16.0, "align": "centre", "content": [_field("row", "quantity")]},
        {"name": "description", "heading": "DESCRIÇÃO", "width_mm": w_desc, "align": "centre", "content": [_field("row", "description")]},
        {"name": "material", "heading": "MATERIAL", "width_mm": 46.0, "align": "centre", "content": [_field("row", "material")]},
        {"name": "dimensoes", "heading": "DIMENSÕES", "width_mm": 48.0, "align": "centre", "content": [_field("row", "description")]},
    ]


def _call(sc: SolidCraftMcpClient, cmd_id: str, params: dict[str, Any]) -> Any:
    res = sc.call_tool("call_command", {"id": cmd_id, "params": params})
    txt = res["content"][0]["text"]
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        raise RuntimeError(f"SolidCraft command {cmd_id} failed: {txt}")
