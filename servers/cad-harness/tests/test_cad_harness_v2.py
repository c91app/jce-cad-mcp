"""Comprehensive offline unit tests for Spec 014 (`cad_harness/`)."""
import json
import os
import sys
import tempfile
import unittest

SERVER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_ROOT not in sys.path:
    sys.path.insert(0, SERVER_ROOT)

from cad_harness import catalog, compiler, runner, validator, wbs  # noqa: E402


class TestFerrusCatalogReadOnly(unittest.TestCase):
    def test_reads_762_skus_without_modifying_index_file(self):
        before_mtime = os.path.getmtime(catalog.DEFAULT_INDEX_PATH)
        items = catalog.load_ferrus_index_readonly()
        after_mtime = os.path.getmtime(catalog.DEFAULT_INDEX_PATH)
        self.assertGreaterEqual(len(items), 700)
        self.assertEqual(before_mtime, after_mtime)

    def test_channel_u_parses_three_legs_distinctly(self):
        a = catalog.resolve_sku("Calha U 28x32x28x2 mm")
        b = catalog.resolve_sku("Calha U 32x28x32x2 mm")
        self.assertEqual(a["canonical_shape"], "CHANNEL_U")
        self.assertEqual((a["flange1_mm"], a["web_mm"], a["flange2_mm"]), (28.0, 32.0, 28.0))
        self.assertEqual((b["flange1_mm"], b["web_mm"], b["flange2_mm"]), (32.0, 28.0, 32.0))

    def test_upn_split_from_i_beam(self):
        upn = catalog.resolve_sku("UPN 100")
        ipe = catalog.resolve_sku("IPE 100")
        self.assertEqual(upn["canonical_shape"], "UPN")
        self.assertEqual(ipe["canonical_shape"], "BEAM")

    def test_unknown_sku_gives_fuzzy_suggestions_and_special_is_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            catalog.resolve_sku("Tubo 60x40x33 mm")
        self.assertIn("Did you mean", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx2:
            catalog.resolve_sku("Calha Omega 100x50x1.5 mm")
        self.assertIn("extrude_profile", str(ctx2.exception))

    def test_alloy_isolation_aluminum_never_falls_back_to_steel(self):
        alu_mats = catalog.FINISH_PROFILES["Aluminio"]["material_candidates"]
        for m in alu_mats:
            self.assertNotIn("steel", m.lower())
        galv_apps = catalog.FINISH_PROFILES["Galv"]["appearance_candidates"]
        self.assertTrue(any("galvanized" in a.lower() for a in galv_apps))

    def test_dimensional_auto_match_on_custom_part(self):
        hit = catalog.match_dimensions("RHS", h_mm=60, w_mm=40, t_mm=3)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["material"], "Tubo 60x40x3 mm")


class TestValidatorAndGeometry(unittest.TestCase):
    def test_ferrus_showcase_validates_all_13_parts(self):
        with open(runner.SHOWCASE_SPEC, encoding="utf-8") as f:
            spec = json.load(f)
        summary = validator.validate_summary(spec)
        self.assertTrue(summary["valid"])
        self.assertEqual(summary["units"], "mm")
        self.assertEqual(summary["part_count"], 13)
        shapes = {p["shape"] for p in summary["parts"]}
        for required in (
            "CHS", "RHS", "SHS", "FLAT_BAR", "ROUND_BAR", "SQUARE_BAR",
            "ANGLE", "TEE", "BEAM", "UPN", "CHANNEL_U", "SHEET", "EXTRUDE_PROFILE",
        ):
            self.assertIn(required, shapes)

    def test_custom_non_catalog_dimensions_allowed_without_sku(self):
        spec = {
            "name": "custom_tube",
            "units": "mm",
            "parts": [
                {"name": "MyTube", "type": "ferrus_profile", "shape": "RHS", "h": 73, "w": 37, "t": 2.5, "length": 300, "finish": "Aluminio"}
            ],
        }
        summary = validator.validate_summary(spec)
        self.assertTrue(summary["valid"])
        self.assertIsNone(summary["parts"][0]["sku"])
        # Aluminum density 2.70 g/cm^3 check
        vol = summary["parts"][0]["expected_cm3"]
        self.assertAlmostEqual(summary["parts"][0]["estimated_kg"], vol * 2.70 / 1000.0, places=3)

    def test_rejects_bad_wall_thickness_and_prefix_collision(self):
        bad_wall = {
            "name": "bad_w",
            "units": "mm",
            "parts": [{"name": "T1", "type": "ferrus_profile", "shape": "CHS", "h": 20, "t": 10, "length": 100}],
        }
        with self.assertRaises(ValueError):
            validator.validate_spec(bad_wall)

        prefix_col = {
            "name": "col",
            "units": "mm",
            "parts": [
                {"name": "Part-1", "type": "block", "w": 10, "d": 10, "h": 10},
                {"name": "Part 1", "type": "block", "w": 10, "d": 10, "h": 10},
            ],
        }
        with self.assertRaises(ValueError) as ctx:
            validator.validate_spec(prefix_col)
        self.assertIn("prefix collision", str(ctx.exception).lower())

    def test_extrude_profile_rejects_self_intersecting_and_escaping_cutout(self):
        bowtie = {
            "name": "bowtie",
            "units": "mm",
            "parts": [{
                "name": "BadPoly",
                "type": "extrude_profile",
                "outer": [[0, 0], [100, 100], [100, 0], [0, 100]],
                "height": 10,
            }],
        }
        with self.assertRaises(ValueError) as ctx:
            validator.validate_spec(bowtie)
        self.assertIn("self-intersecting", str(ctx.exception).lower())

        bad_hole = {
            "name": "bad_hole",
            "units": "mm",
            "parts": [{
                "name": "PlateX",
                "type": "extrude_profile",
                "outer": [[0, 0], [50, 0], [50, 50], [0, 50]],
                "height": 5,
                "cutouts": [{"type": "circle", "cx": 48, "cy": 25, "dia": 10}],
            }],
        }
        with self.assertRaises(ValueError):
            validator.validate_spec(bad_hole)

    def test_optional_wbs_naming_validator(self):
        ok, _ = wbs.validate_wbs_name("M1_A100_TB_GALV_Poste")
        self.assertTrue(ok)
        ok2, _ = wbs.validate_wbs_name("bad_name")
        self.assertFalse(ok2)

        spec = {
            "name": "wbs_test",
            "wbs_check": True,
            "units": "mm",
            "parts": [{"name": "not_wbs", "type": "block", "w": 10, "d": 10, "h": 10}],
        }
        with self.assertRaises(ValueError):
            validator.validate_spec(spec)

    def test_compiled_build_and_verify_scripts_are_valid_python(self):
        with open(runner.SHOWCASE_SPEC, encoding="utf-8") as f:
            spec = json.load(f)
        build_src = compiler.compile_build_script(spec)
        verify_src = compiler.compile_verify_script(wbs_check=True)
        compile(build_src, "<compiled_build>", "exec")
        compile(verify_src, "<compiled_verify>", "exec")
        self.assertIn("def run(context):", build_src)
        self.assertIn("def run(context):", verify_src)
        self.assertIn("isComputeDeferred", build_src)
        self.assertIn("analyzeInterference", verify_src)

    def test_default_log_path_is_under_exports_cad_harness(self):
        self.assertIn(os.path.join("exports", "cad_harness"), runner.DEFAULT_LOG)


if __name__ == "__main__":
    unittest.main()
