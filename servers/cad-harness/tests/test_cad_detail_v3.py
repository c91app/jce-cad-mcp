"""Offline unit tests for Spec 015 (`detail_level: "detailed"`, K-factor R12 DXF writer, Stage 3 `detail_design`)."""
import json
import math
import os
import sys
import tempfile
import unittest

SERVER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_ROOT not in sys.path:
    sys.path.insert(0, SERVER_ROOT)

from cad_harness import compiler, dxf_writer, runner, validator  # noqa: E402


class TestDetailedGeometryAndDXF(unittest.TestCase):
    def test_detailed_spec_computes_exact_filleted_volumes(self):
        with open(runner.DETAILED_SPEC, encoding="utf-8") as f:
            spec = json.load(f)
        resolved = validator.resolve_and_validate_spec(spec)
        self.assertEqual(resolved["detail_level"], "detailed")
        self.assertEqual(len(resolved["parts"]), 8)

        by_name = {p["name"]: p for p in resolved["parts"]}
        # Detailed RHS 60x40x3 must have slightly smaller volume than sharp-cornered RHS
        rhs = by_name["RHS_Detailed"]
        self.assertEqual(rhs["dims"]["r_out_mm"], 6.0)
        self.assertEqual(rhs["dims"]["r_in_mm"], 3.0)
        sharp_area = 60 * 40 - 54 * 34
        detailed_area = sharp_area - (4 - math.pi) * (6.0 ** 2) + (4 - math.pi) * (3.0 ** 2)
        self.assertAlmostEqual(rhs["expected_cm3"], detailed_area * 180 / 1000.0, places=3)

        # Detailed IPE 100 must have slightly larger volume than straight-flange IPE 100 (4 inner root fillets)
        ipe = by_name["IPE_Detailed"]
        self.assertGreater(ipe["dims"]["r_root_mm"], 0)
        self.assertIsNotNone(by_name["Bend_Bracket"]["dxf_spec"])
        self.assertIsNotNone(by_name["Gusset_Plate"]["dxf_spec"])

    def test_kfactor_sheet_metal_bend_dxf_layers_and_math(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "bend_flat.dxf")
            meta = dxf_writer.write_sheet_metal_bend_dxf(out, 60.0, 50.0, 2.0, 2.0, 80.0, k_factor=0.44)
            # L_flat = (60 - 4) + (50 - 4) + (pi/2)*(2 + 0.44*2) = 102 + 4.5239 = 106.5239 mm
            self.assertAlmostEqual(meta["flat_length_mm"], 106.5239, places=3)
            self.assertEqual(meta["flat_width_mm"], 80.0)
            self.assertTrue(os.path.isfile(out))
            with open(out, encoding="ascii") as f:
                txt = f.read()
            self.assertIn("\nCUT\n", txt)
            self.assertIn("\nBEND\n", txt)
            self.assertIn("EOF", txt)

    def test_extrude_profile_and_plate_dxf_generation(self):
        with tempfile.TemporaryDirectory() as td:
            p1 = os.path.join(td, "gusset.dxf")
            m1 = dxf_writer.write_extrude_profile_dxf(
                p1,
                [(0, 0), (100, 0), (100, 30), (40, 80), (0, 80)],
                cutouts_mm=[{"type": "circle", "cx_mm": 30, "cy_mm": 35, "dia_mm": 20}],
            )
            self.assertGreater(m1["size_bytes"], 200)
            with open(p1, encoding="ascii") as f:
                txt1 = f.read()
            self.assertIn("CIRCLE", txt1)

            p2 = os.path.join(td, "plate.dxf")
            m2 = dxf_writer.write_plate_dxf(p2, 100, 100, holes_mm={"inset_mm": 10, "dia_mm": 8})
            with open(p2, encoding="ascii") as f:
                self.assertEqual(f.read().count("CIRCLE"), 4)
            self.assertEqual(m2["flat_length_mm"], 100.0)

    def test_detail_runtime_compiles_cleanly(self):
        src = compiler.compile_detail_script("rel1", "/tmp/rel1", formats=["step", "f3d", "dxf"], chamfer_mm=0.5)
        compile(src, "<compiled_detail>", "exec")
        self.assertIn("def run(context):", src)
        self.assertIn("createSTEPExportOptions", src)
        self.assertIn("createFusionArchiveExportOptions", src)
        # Ensure we NEVER call unstable preview FlangeFeatures creation APIs
        self.assertNotIn("createBaseFlangeInput", src)
        self.assertNotIn("createEdgeFlangeInput", src)


if __name__ == "__main__":
    unittest.main()
