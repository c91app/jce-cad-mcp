#!/usr/bin/env python3
"""Run the standard checks over the repository and every server under servers/.

Repository: the private-data scan (check_public.py) and the tests in scripts/tests.

Per server: py_compile all .py files, run its unit tests, and run `doctor --offline`
for every bin/*.py CLI that has a doctor command. Pure stdlib.

MCP contract tests need the mcp and pydantic packages. Without them, the tests run
through `uv`; without `uv`, they are skipped and the summary says so.
"""
from __future__ import annotations

import importlib.util
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVERS = ROOT / "servers"
MCP_DEPS = ("mcp>=1.9.0", "pydantic>=2")


def run(cmd: list[str], cwd: pathlib.Path) -> bool:
    print(f"  $ {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stdout[-2000:])
        print(proc.stderr[-2000:], file=sys.stderr)
    return proc.returncode == 0


def unittest_command() -> tuple[list[str], bool]:
    """Return the command that runs a test suite, and whether MCP tests will be skipped."""
    discover = ["-m", "unittest", "discover", "-s", "tests"]
    if all(importlib.util.find_spec(name) for name in ("mcp", "pydantic")):
        return [sys.executable, *discover], False
    uv = shutil.which("uv")
    if uv:
        # --no-project stops uv from writing a uv.lock into the server folder
        with_deps = [arg for dep in MCP_DEPS for arg in ("--with", dep)]
        return [uv, "run", "--no-project", *with_deps, "python", *discover], False
    return [sys.executable, *discover], True


def check_repo() -> bool:
    print("== repository")
    ok = run([sys.executable, "scripts/check_public.py"], ROOT)
    ok &= run([sys.executable, "-m", "unittest", "discover", "-s", "scripts/tests"], ROOT)
    return ok


def check_server(path: pathlib.Path) -> bool:
    print(f"== {path.name}")
    ok = True
    files = sorted(str(p.relative_to(path)) for p in path.rglob("*.py") if "__pycache__" not in p.parts)
    if files:
        ok &= run([sys.executable, "-m", "py_compile", *files], path)
    if (path / "tests").is_dir():
        ok &= run(unittest_command()[0], path)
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
    results = {"repository": check_repo()}
    results.update({d.name: check_server(d) for d in dirs})
    print()
    for name, ok in results.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    if unittest_command()[1]:
        print("WARNING: MCP contract tests SKIPPED (install uv, or mcp and pydantic)")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
