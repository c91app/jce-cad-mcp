"""Standalone cross-PC packager for CAD Harness & Antigravity Plugin (Spec 018).

Builds a self-contained, zero-`fusion-db`-dependency `cad-harness/` directory
and optional `.zip` archive suitable for macOS and Windows workstations.
Pure Python 3 stdlib only.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import zipfile
from typing import Any

from . import catalog as _catalog

DEFAULT_VERSION = "1.0.0"

ALLOWED_PLUGIN_JSON_KEYS = {
    "name",
    "displayName",
    "version",
    "description",
    "logo",
    "suggestedPrompts",
    "author",
    "homepage",
    "repository",
    "disabled",
}

FORBIDDEN_ARCHIVE_PATTERNS = (
    "__pycache__",
    ".pyc",
    ".git",
    ".env",
    "fusion.db",
    ".DS_Store",
)

STANDALONE_CLI_PY = '''#!/usr/bin/env python3
"""Standalone CLI entrypoint for Fusion 3D CAD Harness."""
from __future__ import annotations

import os
import sys

BUNDLE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BUNDLE_ROOT not in sys.path:
    sys.path.insert(0, BUNDLE_ROOT)

from cad_harness.runner import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
'''

STANDALONE_PYPROJECT_TOML = '''[build-system]
requires = ["setuptools>=61.0"]
build-backend = "setuptools.build_meta"

[project]
name = "cad-harness"
version = "{version}"
description = "Code-enforced 3-stage Autodesk Fusion 3D CAD Harness & MCP Server"
readme = "README.md"
requires-python = ">=3.10"
dependencies = []

[project.scripts]
cad-harness = "cad_harness.runner:main"

[tool.setuptools.packages.find]
include = ["cad_harness*"]
'''

STANDALONE_RULES_MD = '''# Fusion 3D CAD Harness Routing Rules

- Route all Autodesk Fusion 3D structural, frame, plate, bracket, and sheet-metal modeling jobs through the `cad-harness-fusion` MCP tools (`validate_cad_spec` -> `build_design` -> `verify_design` -> `detail_design`) or `bin/fusion_harness.py`.
- Never write ad-hoc per-part Fusion API scripts when the geometry is covered by `ferrus_profile`, `plate`, `extrude_profile`, `sheet_metal_bend`, or `block`.
- Always validate offline first (`validate_cad_spec`) and request an annotated Engineering Verification Sheet (`sheet_path="auto"`) before declaring a build complete.
- Never guess missing dimensions from a drawing or sketch; stop and ask the user (see `CAD-QUESTIONAIR.md` and `skills/cad-from-png/SKILL.md`).
'''

STANDALONE_INSTALL_PLUGIN_PY = '''#!/usr/bin/env python3
"""Cross-platform Antigravity plugin installer for cad-harness (macOS & Windows).

Copies this standalone bundle into the user's Antigravity plugins directory and
writes the exact local path to `bin/fusion_harness_mcp.py` into the installed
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


def install_plugin(target_root: str | None = None, name: str = "cad-harness") -> str:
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

    mcp_script = os.path.join(dest, "bin", "fusion_harness_mcp.py")
    mcp_cfg = {
        "mcpServers": {
            "cad-harness-fusion": {
                "command": "uv",
                "args": ["run", mcp_script],
            }
        }
    }
    with open(os.path.join(dest, "mcp_config.json"), "w", encoding="utf-8") as f:
        json.dump(mcp_cfg, f, indent=2)
        f.write("\\n")
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Install cad-harness as a local Antigravity plugin.")
    ap.add_argument("--target-dir", default=None, help="Override plugins root directory")
    ap.add_argument("--name", default="cad-harness", help="Installed plugin directory name")
    a = ap.parse_args(argv)
    dest = install_plugin(target_root=a.target_dir, name=a.name)
    print(f"Installed cad-harness plugin to: {dest}")
    print("Next step: open Customizations -> Plugins in Antigravity and enable 'cad-harness'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

STANDALONE_README_MD = '''# Fusion 3D CAD Harness (`cad-harness` v{version})

Standalone, zero-dependency 3-stage CAD harness & MCP server for Autodesk Fusion (macOS & Windows).

## Prerequisites (Target PC)
1. **Python 3.10+** (pure stdlib for CLI; no `pip install` needed).
2. **`uv`** (only needed for the MCP server — auto-provisions `mcp` & `pydantic`).
3. **Autodesk Fusion** with the **Fusion MCP Add-in** running on `http://localhost:9100`.
4. Optional for PNG verification sheets: `rsvg-convert` (macOS Homebrew) or local Edge/Chrome (Windows & macOS automatic fallback).

## 3-Minute Setup

### 1. Run Preflight Check
*(On Windows PowerShell, use `python` or `py -3` instead of `python3`.)*
```bash
# Offline check (works without Fusion running)
python3 bin/fusion_harness.py doctor --offline

# Live check (with Fusion MCP Add-in running)
python3 bin/fusion_harness.py doctor
```

### 2. Validate & Build Sample Frame
```bash
python3 bin/fusion_harness.py validate examples/ferrus_parametric_frame.json
python3 bin/fusion_harness.py build examples/ferrus_parametric_frame.json --new-doc --sheet auto
python3 bin/fusion_harness.py verify
```

### 3. Install as an Antigravity Plugin (macOS & Windows)
```bash
python3 scripts/install_plugin.py
```
Then open **Customizations -> Plugins** in Antigravity and enable `cad-harness`.

### 4. Use with Claude Code / Cursor / Any MCP Client
Add to your MCP config (replace `<PATH_TO_BUNDLE>` with the unzipped folder path):
```json
{{
  "mcpServers": {{
    "cad-harness-fusion": {{
      "command": "uv",
      "args": ["run", "<PATH_TO_BUNDLE>/bin/fusion_harness_mcp.py"]
    }}
  }}
}}
```

### 5. Optional Environment Overrides
- `FUSION_MCP_URL` — Fusion add-in URL (default `http://localhost:9100`)
- `CAD_HARNESS_CATALOG` — custom Ferrus catalog JSON path (defaults to bundled `data/ferrus_index.json`)
- `CAD_HARNESS_EXPORT_DIR` — custom exports folder (defaults to `<bundle>/exports/cad_harness`)
- `FUSION_HARNESS_LOG` — custom JSONL log path (set empty string `""` to disable)

### 6. Run Offline Self-Tests
```bash
python3 -m unittest discover -s tests -v
```
'''

STANDALONE_SMOKE_TEST_PY = '''"""Offline self-test bundled inside standalone cad-harness package."""
from __future__ import annotations

import json
import os
import sys
import unittest

BUNDLE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BUNDLE_ROOT not in sys.path:
    sys.path.insert(0, BUNDLE_ROOT)

from cad_harness import catalog, runner, validator  # noqa: E402


class TestStandaloneBundle(unittest.TestCase):
    def test_bundled_catalog_loads_without_parent_repo(self) -> None:
        cat_path = catalog.resolve_catalog_path()
        self.assertTrue(os.path.isfile(cat_path))
        self.assertTrue(cat_path.startswith(BUNDLE_ROOT))
        items = catalog.load_index()
        self.assertGreater(len(items), 100)

    def test_sample_spec_validates(self) -> None:
        sample = os.path.join(BUNDLE_ROOT, "examples", "ferrus_parametric_frame.json")
        with open(sample, encoding="utf-8") as f:
            spec = json.load(f)
        summary = validator.validate_summary(spec)
        self.assertTrue(summary["valid"])
        self.assertGreater(summary["part_count"], 0)

    def test_doctor_offline_passes(self) -> None:
        rep = runner.run_doctor(offline=True)
        self.assertTrue(rep["ok"])


if __name__ == "__main__":
    unittest.main()
'''


def _scan_bundle_for_leaks(bundle_dir: str, forbidden_substrings: list[str]) -> list[str]:
    violations: list[str] = []
    text_exts = {".py", ".json", ".md", ".toml", ".txt", ".yml", ".yaml", ".svg"}
    for root, dirs, files in os.walk(bundle_dir):
        for d in dirs:
            if d in ("__pycache__", ".git"):
                violations.append(f"forbidden directory: {os.path.relpath(os.path.join(root, d), bundle_dir)}")
        for fn in files:
            rel = os.path.relpath(os.path.join(root, fn), bundle_dir).replace("\\", "/")
            if any(pat in rel for pat in FORBIDDEN_ARCHIVE_PATTERNS):
                violations.append(f"forbidden file: {rel}")
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext not in text_exts:
                continue
            full = os.path.join(root, fn)
            try:
                with open(full, "r", encoding="utf-8") as f:
                    content = f.read()
            except UnicodeDecodeError:
                continue
            for needle in forbidden_substrings:
                if needle and needle in content:
                    violations.append(f"leaked path '{needle}' in {rel}")
    return violations


def _build_standalone_mcp_source(src_mcp_path: str) -> str:
    with open(src_mcp_path, "r", encoding="utf-8") as f:
        src = f.read()
    src = src.replace("from tools.cad_harness import", "from cad_harness import")
    src = src.replace("uv run tools/fusion_harness_mcp.py", "uv run bin/fusion_harness_mcp.py")
    return src


def _rewrite_skill_for_bundle(skill_text: str) -> str:
    return skill_text.replace("python3 tools/fusion_harness.py", "python3 bin/fusion_harness.py")


def build_standalone_bundle(
    out_dir: str | None = None,
    version: str = DEFAULT_VERSION,
    make_zip: bool = False,
    check_leaks: bool = True,
) -> dict[str, Any]:
    """Build a self-contained `cad-harness/` standalone bundle and optional `.zip` archive."""
    src_repo = _catalog.REPO_ROOT
    default_dist = os.path.join(src_repo, "exports", "cad_harness_dist", "cad-harness")
    bundle_dir = os.path.abspath(out_dir) if out_dir else default_dist
    os.makedirs(os.path.dirname(bundle_dir), exist_ok=True)
    if os.path.exists(bundle_dir):
        shutil.rmtree(bundle_dir)
    os.makedirs(bundle_dir, exist_ok=True)

    # 1. Copy cad_harness Python package cleanly (excluding caches)
    src_pkg = _catalog.PKG_DIR
    shutil.copytree(
        src_pkg,
        os.path.join(bundle_dir, "cad_harness"),
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
    )

    # 2. Bundle read-only Ferrus catalog under data/ferrus_index.json
    cat_src = _catalog.resolve_catalog_path()
    data_dir = os.path.join(bundle_dir, "data")
    os.makedirs(data_dir, exist_ok=True)
    cat_dst = os.path.join(data_dir, "ferrus_index.json")
    shutil.copy2(cat_src, cat_dst)
    sku_count = len(_catalog.load_ferrus_index_readonly(cat_dst))

    # 3. Entrypoints: bin/fusion_harness.py + bin/fusion_harness_mcp.py
    bin_dir = os.path.join(bundle_dir, "bin")
    os.makedirs(bin_dir, exist_ok=True)
    cli_dst = os.path.join(bin_dir, "fusion_harness.py")
    with open(cli_dst, "w", encoding="utf-8") as f:
        f.write(STANDALONE_CLI_PY)
    os.chmod(cli_dst, 0o755)

    src_mcp = os.path.join(src_repo, "tools", "fusion_harness_mcp.py")
    mcp_dst = os.path.join(bin_dir, "fusion_harness_mcp.py")
    with open(mcp_dst, "w", encoding="utf-8") as f:
        f.write(_build_standalone_mcp_source(src_mcp))
    os.chmod(mcp_dst, 0o755)

    # 4. Antigravity plugin manifest (strictly allowed top-level fields) & portable mcp_config.json
    plugin_manifest = {
        "name": "cad-harness",
        "displayName": "Fusion 3D CAD Harness",
        "version": version,
        "description": (
            "Code-enforced 3-stage Autodesk Fusion 3D CAD harness with Ferrus 762-SKU "
            "parametric builders, 3D clash/sketch verification, annotated sheets, and STEP/F3D/DXF exports."
        ),
        "suggestedPrompts": [
            "Design a galvanized steel frame 4000x3000x2000 mm in Fusion and verify it",
            "Convert this dimensioned drawing PNG into a verified parametric Fusion assembly",
            "Run Stage 3 detail_design to export STEP, F3D, and laser DXF files",
        ],
    }
    with open(os.path.join(bundle_dir, "plugin.json"), "w", encoding="utf-8") as f:
        json.dump(plugin_manifest, f, indent=2)
        f.write("\n")

    mcp_config = {
        "mcpServers": {
            "cad-harness-fusion": {
                "command": "uv",
                "args": ["run", "bin/fusion_harness_mcp.py"],
            }
        }
    }
    with open(os.path.join(bundle_dir, "mcp_config.json"), "w", encoding="utf-8") as f:
        json.dump(mcp_config, f, indent=2)
        f.write("\n")

    # 5. Skills & Rules
    skill_src = os.path.join(src_repo, ".agents", "skills", "cad-from-png", "SKILL.md")
    if os.path.isfile(skill_src):
        skill_dir = os.path.join(bundle_dir, "skills", "cad-from-png")
        os.makedirs(skill_dir, exist_ok=True)
        with open(skill_src, "r", encoding="utf-8") as f:
            skill_txt = _rewrite_skill_for_bundle(f.read())
        with open(os.path.join(skill_dir, "SKILL.md"), "w", encoding="utf-8") as f:
            f.write(skill_txt)

    rules_dir = os.path.join(bundle_dir, "rules")
    os.makedirs(rules_dir, exist_ok=True)
    with open(os.path.join(rules_dir, "AGENTS.md"), "w", encoding="utf-8") as f:
        f.write(STANDALONE_RULES_MD)

    # 6. pyproject.toml, README.md, CAD-QUESTIONAIR.md, docs/, scripts/install_plugin.py
    with open(os.path.join(bundle_dir, "pyproject.toml"), "w", encoding="utf-8") as f:
        f.write(STANDALONE_PYPROJECT_TOML.format(version=version))

    with open(os.path.join(bundle_dir, "README.md"), "w", encoding="utf-8") as f:
        f.write(STANDALONE_README_MD.format(version=version))

    q_src = os.path.join(src_repo, "CAD-QUESTIONAIR.md")
    if os.path.isfile(q_src):
        with open(q_src, "r", encoding="utf-8") as f:
            q_txt = _rewrite_skill_for_bundle(f.read())
        with open(os.path.join(bundle_dir, "CAD-QUESTIONAIR.md"), "w", encoding="utf-8") as f:
            f.write(q_txt)

    docs_dir = os.path.join(bundle_dir, "docs")
    os.makedirs(docs_dir, exist_ok=True)
    for doc_name in ("FUSION_MCP_HARNESS.md", "PNG_INPUT_GUIDE.md"):
        d_src = os.path.join(src_repo, "docs", doc_name)
        if os.path.isfile(d_src):
            with open(d_src, "r", encoding="utf-8") as f:
                d_txt = _rewrite_skill_for_bundle(f.read())
            with open(os.path.join(docs_dir, doc_name), "w", encoding="utf-8") as f:
                f.write(d_txt)

    scripts_dir = os.path.join(bundle_dir, "scripts")
    os.makedirs(scripts_dir, exist_ok=True)
    inst_dst = os.path.join(scripts_dir, "install_plugin.py")
    with open(inst_dst, "w", encoding="utf-8") as f:
        f.write(STANDALONE_INSTALL_PLUGIN_PY)
    os.chmod(inst_dst, 0o755)

    # 7. Example spec + standalone smoke test
    examples_dir = os.path.join(bundle_dir, "examples")
    os.makedirs(examples_dir, exist_ok=True)
    sample_candidates = (
        os.path.join(src_repo, "exports", "cad_harness", "roof_structure_4000x3000_h2000.json"),
        os.path.join(src_repo, "tools", "fusion_smoke_test", "ferrus_parametric_frame.json"),
    )
    for cand in sample_candidates:
        if os.path.isfile(cand):
            shutil.copy2(cand, os.path.join(examples_dir, os.path.basename(cand)))

    tests_dir = os.path.join(bundle_dir, "tests")
    os.makedirs(tests_dir, exist_ok=True)
    with open(os.path.join(tests_dir, "test_standalone_smoke.py"), "w", encoding="utf-8") as f:
        f.write(STANDALONE_SMOKE_TEST_PY)

    # 8. Collect file list & write BUNDLE_MANIFEST.json
    rel_files: list[str] = []
    for root, _dirs, files in os.walk(bundle_dir):
        for fn in files:
            rel = os.path.relpath(os.path.join(root, fn), bundle_dir).replace("\\", "/")
            rel_files.append(rel)
    rel_files.append("BUNDLE_MANIFEST.json")
    rel_files = sorted(set(rel_files))

    manifest = {
        "name": "cad-harness",
        "version": version,
        "created_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "catalog_sku_count": sku_count,
        "file_count": len(rel_files),
        "files": rel_files,
    }
    with open(os.path.join(bundle_dir, "BUNDLE_MANIFEST.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")

    # 9. Leak & hygiene verification
    leak_violations: list[str] = []
    if check_leaks:
        home_dir = os.path.expanduser("~")
        needles = [src_repo]
        if home_dir and len(home_dir) > 3:
            needles.append(home_dir)
        leak_violations = _scan_bundle_for_leaks(bundle_dir, needles)

    # 10. Optional .zip archive
    zip_path: str | None = None
    if make_zip and not leak_violations:
        zip_path = os.path.join(os.path.dirname(bundle_dir), f"cad-harness-{version}.zip")
        if os.path.exists(zip_path):
            os.remove(zip_path)
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel in rel_files:
                full = os.path.join(bundle_dir, rel)
                zf.write(full, arcname=f"cad-harness/{rel}")

    return {
        "ok": len(leak_violations) == 0,
        "bundle_dir": bundle_dir,
        "zip_path": zip_path,
        "version": version,
        "file_count": len(rel_files),
        "catalog_sku_count": sku_count,
        "leak_violations": leak_violations,
    }
