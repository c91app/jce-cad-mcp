#!/usr/bin/env python3
"""Run the standard checks over every server under servers/.

Per server: py_compile all .py files, run its unit tests, and run `doctor --offline`
for every bin/*.py CLI that has a doctor command. Pure stdlib.
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVERS = ROOT / "servers"


def run(cmd: list[str], cwd: pathlib.Path) -> bool:
    print(f"  $ {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stdout[-2000:])
        print(proc.stderr[-2000:], file=sys.stderr)
    return proc.returncode == 0


def check_server(path: pathlib.Path) -> bool:
    print(f"== {path.name}")
    ok = True
    files = sorted(str(p.relative_to(path)) for p in path.rglob("*.py") if "__pycache__" not in p.parts)
    if files:
        ok &= run([sys.executable, "-m", "py_compile", *files], path)
    if (path / "tests").is_dir():
        ok &= run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], path)
    for cli in sorted((path / "bin").glob("*.py")):
        # MCP adapters are stdio servers, not CLIs
        if not cli.stem.endswith("_mcp") and "doctor" in cli.read_text(encoding="utf-8"):
            ok &= run([sys.executable, str(cli), "doctor", "--offline"], path)
    return ok


def main() -> int:
    dirs = sorted(p for p in SERVERS.iterdir() if p.is_dir()) if SERVERS.is_dir() else []
    if not dirs:
        print("No servers found.")
        return 1
    results = {d.name: check_server(d) for d in dirs}
    print()
    for name, ok in results.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
