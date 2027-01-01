"""Contract tests for the official MCP SDK stdio server (bin/fusion_harness_mcp.py).

Run via uv:
  uv run --with "mcp>=1.9.0" --with "pydantic>=2" python3 -m unittest discover -s tests -p "test_fusion_mcp_server.py" -v
"""
import asyncio
import json
import os
import sys
import unittest

try:
    import mcp  # noqa: F401
    from pydantic import ValidationError
except ImportError as exc:
    raise unittest.SkipTest(f"MCP SDK not installed: {exc}")

SERVER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_ROOT not in sys.path:
    sys.path.insert(0, SERVER_ROOT)
sys.path.insert(0, os.path.join(SERVER_ROOT, "bin"))

from cad_harness import runner as fh  # noqa: E402
import fusion_harness_mcp as fhmcp  # noqa: E402


class TestOfficialMCPServerV2(unittest.TestCase):
    def test_exposes_strictly_four_bounded_tools_with_compact_schemas(self):
        tools = asyncio.run(fhmcp.mcp.list_tools())
        names = [t.name for t in tools]
        self.assertEqual(names, ["validate_cad_spec", "build_design", "verify_design", "detail_design"])

        by_name = {t.name: t for t in tools}
        for tool_name in ("validate_cad_spec", "build_design"):
            schema = getattr(by_name[tool_name], "input_schema", None) or getattr(by_name[tool_name], "inputSchema", {})
            self.assertIn("spec", schema.get("properties", {}))
            # Compactness guard: unified FerrusProfilePart should keep schema compact (< 20 KB)
            self.assertLess(len(json.dumps(schema)), 20000)

    def test_validate_cad_spec_accepts_ferrus_showcase_detailed_and_legacy_smoke(self):
        for spec_path, expected_count in ((fh.SHOWCASE_SPEC, 13), (fh.DETAILED_SPEC, 8), (fh.SMOKE_SPEC, 7)):
            with open(spec_path, encoding="utf-8") as f:
                raw = json.load(f)
            spec = fhmcp.CadJobSpec.model_validate(raw)
            res = fhmcp.validate_cad_spec(spec)
            self.assertTrue(res["valid"])
            self.assertEqual(res["part_count"], expected_count)

    def test_pydantic_rejects_invalid_ferrus_and_polygon_specs_locally(self):
        with self.assertRaises(ValidationError):
            fhmcp.CadJobSpec.model_validate({"name": "empty", "parts": []})

        with self.assertRaises(ValidationError):
            fhmcp.CadJobSpec.model_validate({
                "name": "bad_sku",
                "units": "mm",
                "parts": [{"name": "P1", "type": "ferrus_profile", "sku": "NonExistentSKU 999", "length": 100}],
            })

        with self.assertRaises(ValidationError):
            fhmcp.CadJobSpec.model_validate({
                "name": "self_intersect",
                "units": "mm",
                "parts": [{
                    "name": "Bowtie",
                    "type": "extrude_profile",
                    "outer": [[0, 0], [50, 50], [50, 0], [0, 50]],
                    "height": 5,
                }],
            })


if __name__ == "__main__":
    unittest.main()
