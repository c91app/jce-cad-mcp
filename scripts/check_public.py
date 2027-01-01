#!/usr/bin/env python3
"""Fail if a file that git would publish holds private data. Pure stdlib.

Looks for home-folder paths, personal email addresses, and database or CAD files
(synthetic ones are allowed under tests/fixtures/). Ignored files are not scanned.
"""
from __future__ import annotations

import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent

HOME_PATH = re.compile(r"(?:/Users/|/home/|[A-Za-z]:\\{1,2}Users\\{1,2})([A-Za-z0-9._-]+)")
PLACEHOLDER_USERS = {"example", "name", "runner", "shared", "test", "user", "username", "you"}
PERSONAL_EMAIL = re.compile(
    r"[\w.+-]+@(?:gmail|googlemail|icloud|me|mac|outlook|hotmail|live|yahoo|proton|protonmail)\.(?:com|me)\b",
    re.IGNORECASE,
)
DATA_SUFFIXES = {
    ".db", ".sqlite", ".sqlite3", ".f3d", ".f3z", ".step", ".stp", ".iges", ".igs", ".stl", ".3mf",
    ".dwg", ".dxf", ".sldprt", ".sldasm", ".slddrw", ".ipt", ".iam",
}


def find_problems(root: pathlib.Path) -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root, capture_output=True, check=True,
    ).stdout.decode("utf-8")
    problems = []
    for name in sorted(filter(None, listed.split("\0"))):
        path = root / name
        if not path.is_file():
            continue
        if path.suffix.lower() in DATA_SUFFIXES and "tests/fixtures/" not in name:
            problems.append(f"{name}: database or CAD file")
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue
        for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if any(m.group(1).lower() not in PLACEHOLDER_USERS for m in HOME_PATH.finditer(line)):
                problems.append(f"{name}:{number}: home-folder path")
            if PERSONAL_EMAIL.search(line):
                problems.append(f"{name}:{number}: personal email address")
    return problems


def main() -> int:
    problems = find_problems(ROOT)
    for problem in problems:
        print(f"  {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
