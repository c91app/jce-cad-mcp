#!/usr/bin/env python3
"""Scaffold a new MCP server folder under servers/ following docs/MCP_SERVER_STANDARDS.md.

Usage: python3 scripts/new_server.py <kebab-name> "<one-line description>"
"""
from __future__ import annotations

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    if len(argv) != 3 or not re.fullmatch(r"[a-z][a-z0-9-]{1,40}", argv[1]):
        print(__doc__)
        return 2
    name, desc = argv[1], argv[2]
    pkg = name.replace("-", "_")
    dest = ROOT / "servers" / name
    if dest.exists():
        print(f"servers/{name} already exists")
        return 1

    for d in ("bin", pkg, "tests", "scripts"):
        (dest / d).mkdir(parents=True)

    (dest / pkg / "__init__.py").write_text(f'"""{desc}"""\n', encoding="utf-8")
    (dest / pkg / "engine.py").write_text(
        '"""Pure-stdlib engine. Put every rule here so it is testable offline."""\n'
        "from __future__ import annotations\n\n\n"
        "def ping() -> dict:\n"
        '    return {"ok": True, "warnings": [], "artifacts": []}\n',
        encoding="utf-8",
    )
    (dest / "bin" / f"{pkg}_mcp.py").write_text(
        "#!/usr/bin/env -S uv run --script\n"
        "# /// script\n"
        '# requires-python = ">=3.10"\n'
        '# dependencies = ["mcp>=1.9.0", "pydantic>=2.0.0"]\n'
        "# ///\n"
        f'"""MCP adapter for {name}."""\n'
        "import os\nimport sys\n\n"
        "sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))\n\n"
        "from mcp.server.fastmcp import FastMCP  # noqa: E402\n\n"
        f"from {pkg} import engine  # noqa: E402\n\n"
        f'mcp = FastMCP("{name}")\n\n\n'
        "@mcp.tool()\n"
        "def ping() -> dict:\n"
        '    """Health check for this server."""\n'
        "    return engine.ping()\n\n\n"
        'if __name__ == "__main__":\n'
        "    mcp.run()\n",
        encoding="utf-8",
    )
    (dest / "tests" / "test_engine.py").write_text(
        "import os\nimport sys\nimport unittest\n\n"
        "sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))\n\n"
        f"from {pkg} import engine\n\n\n"
        "class TestEngine(unittest.TestCase):\n"
        "    def test_ping(self):\n"
        '        self.assertTrue(engine.ping()["ok"])\n\n\n'
        'if __name__ == "__main__":\n'
        "    unittest.main()\n",
        encoding="utf-8",
    )
    (dest / "plugin.json").write_text(
        json.dumps({"name": name, "displayName": name, "version": "0.1.0", "description": desc}, indent=2) + "\n",
        encoding="utf-8",
    )
    (dest / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {name: {"command": "uv", "args": ["run", f"bin/{pkg}_mcp.py"]}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    (dest / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "0.1.0"\ndescription = "{desc}"\n'
        'requires-python = ">=3.10"\ndependencies = []\n',
        encoding="utf-8",
    )
    (dest / "README.md").write_text(
        f"# {name}\n\n{desc}\n\n## Prerequisites\n\n## Setup\n\n## Tools\n\n## Environment variables\n",
        encoding="utf-8",
    )
    print(f"Created servers/{name}. Next: add a doctor command, write tests, list it in README.md.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
