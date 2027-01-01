"""Cross-PC packager: copies this server folder into a clean bundle and optional `.zip`.

This folder is the source of truth, so the bundle is a filtered copy of it with the
requested version stamped in and a generated `BUNDLE_MANIFEST.json`. Pure stdlib only.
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

# Everything a target PC needs. Of the tests, only the self-contained smoke test ships.
BUNDLE_ENTRIES = (
    "CAD-QUESTIONAIR.md",
    "README.md",
    "bin",
    "cad_harness",
    "data",
    "docs",
    "examples",
    "mcp_config.json",
    "plugin.json",
    "pyproject.toml",
    "rules",
    "scripts",
    "skills",
    "tests/test_standalone_smoke.py",
)

# Files carrying the version, with the exact text that holds it.
VERSION_MARKERS = (
    ("plugin.json", '"version": "{version}"'),
    ("pyproject.toml", 'version = "{version}"'),
    ("README.md", "`cad-harness` v{version}"),
)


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


def _stamp_version(bundle_dir: str, version: str) -> None:
    with open(os.path.join(bundle_dir, "plugin.json"), encoding="utf-8") as f:
        current = json.load(f)["version"]
    for rel, marker in VERSION_MARKERS:
        path = os.path.join(bundle_dir, rel)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        old = marker.format(version=current)
        if old not in text:
            raise ValueError(f"{rel} does not carry version {current}; expected {old!r}")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text.replace(old, marker.format(version=version), 1))


def build_standalone_bundle(
    out_dir: str | None = None,
    version: str = DEFAULT_VERSION,
    make_zip: bool = False,
    check_leaks: bool = True,
) -> dict[str, Any]:
    """Build a self-contained `cad-harness/` bundle and optional `.zip` archive."""
    source = os.path.realpath(_catalog.BUNDLE_ROOT)
    default_dist = os.path.join(source, "exports", "cad_harness_dist", "cad-harness")
    bundle_dir = os.path.abspath(out_dir) if out_dir else default_dist

    # The output directory is replaced, so it must never contain the source or its files.
    target = os.path.realpath(bundle_dir)
    exports_root = os.path.join(source, "exports") + os.sep
    if (source + os.sep).startswith(target.rstrip(os.sep) + os.sep) or (
        target.startswith(source + os.sep) and not target.startswith(exports_root)
    ):
        raise ValueError(f"Output directory overlaps the server source: {bundle_dir}")

    if os.path.exists(bundle_dir):
        shutil.rmtree(bundle_dir)
    os.makedirs(bundle_dir)

    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")
    for entry in BUNDLE_ENTRIES:
        src = os.path.join(source, *entry.split("/"))
        dst = os.path.join(bundle_dir, *entry.split("/"))
        if os.path.isdir(src):
            shutil.copytree(src, dst, ignore=ignore)
        else:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)

    _stamp_version(bundle_dir, version)
    sku_count = len(_catalog.load_ferrus_index_readonly(os.path.join(bundle_dir, "data", "ferrus_index.json")))

    rel_files = ["BUNDLE_MANIFEST.json"]
    for root, _dirs, files in os.walk(bundle_dir):
        for fn in files:
            rel_files.append(os.path.relpath(os.path.join(root, fn), bundle_dir).replace("\\", "/"))
    rel_files.sort()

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

    leak_violations: list[str] = []
    if check_leaks:
        needles = [source]
        home_dir = os.path.expanduser("~")
        if home_dir and len(home_dir) > 3:
            needles.append(home_dir)
        leak_violations = _scan_bundle_for_leaks(bundle_dir, needles)

    zip_path: str | None = None
    if make_zip and not leak_violations:
        zip_path = os.path.join(os.path.dirname(bundle_dir), f"cad-harness-{version}.zip")
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel in rel_files:
                zf.write(os.path.join(bundle_dir, rel), arcname=f"cad-harness/{rel}")

    return {
        "ok": len(leak_violations) == 0,
        "bundle_dir": bundle_dir,
        "zip_path": zip_path,
        "version": version,
        "file_count": len(rel_files),
        "catalog_sku_count": sku_count,
        "leak_violations": leak_violations,
    }
