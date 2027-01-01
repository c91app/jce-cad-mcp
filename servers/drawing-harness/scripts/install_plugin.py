#!/usr/bin/env python3
"""Cross-platform Antigravity plugin installer for drawing-harness (macOS & Windows).

Copies this standalone bundle into the user's Antigravity plugins directory and
writes the exact local path to `bin/drawing_harness_mcp.py` into the installed
`mcp_config.json`. Never touches `~/.gemini/config/config.json`.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys


def default_plugins_root(platform: str | None = None) -> str:
    plat = platform or sys.platform
    if plat == "win32":
        home = os.environ.get("USERPROFILE", "").strip() or os.path.expanduser("~")
        return os.path.join(home, ".gemini", "config", "plugins")
    return os.path.expanduser("~/.gemini/config/plugins")


def install_plugin(target_root: str | None = None, name: str = "drawing-harness") -> str:
    bundle_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    plugins_root = os.path.abspath(target_root) if target_root else default_plugins_root()
    os.makedirs(plugins_root, exist_ok=True)
    dest = os.path.join(plugins_root, name)
    if os.path.abspath(dest) == os.path.abspath(bundle_root):
        raise ValueError("Bundle is already inside target plugin directory")
    if os.path.exists(dest):
        shutil.rmtree(dest)
    shutil.copytree(
        bundle_root,
        dest,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "exports"),
    )

    mcp_script = os.path.join(dest, "bin", "drawing_harness_mcp.py")
    mcp_cfg = {
        "mcpServers": {
            "jce-drawing-harness": {
                "command": "uv",
                "args": ["run", mcp_script],
            }
        }
    }
    with open(os.path.join(dest, "mcp_config.json"), "w", encoding="utf-8") as f:
        json.dump(mcp_cfg, f, indent=2)
        f.write("\n")
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Install drawing-harness as a local Antigravity plugin.")
    ap.add_argument("--target-dir", default=None, help="Override plugins root directory")
    ap.add_argument("--name", default="drawing-harness", help="Installed plugin directory name")
    a = ap.parse_args(argv)
    dest = install_plugin(target_root=a.target_dir, name=a.name)
    print(f"Installed drawing-harness plugin to: {dest}")
    print("Next step: open Customizations -> Plugins in Antigravity and enable 'drawing-harness'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
