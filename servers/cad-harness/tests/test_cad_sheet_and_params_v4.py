"""Offline tests for Spec 016: shared global JSON parameters, annotated Engineering Sheet PNG, and /cad-from-png skill."""
import json
import os
import sys
import tempfile
import unittest

SERVER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_ROOT not in sys.path:
    sys.path.insert(0, SERVER_ROOT)

from cad_harness import sheet_renderer, validator  # noqa: E402

PARAM_FRAME_SPEC = os.path.join(SERVER_ROOT, "examples", "ferrus_parametric_frame.json")
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xdb\x00\x00\x00\x00IEND\xaeB`\x82"
)


class TestGlobalParametersAndSheet(unittest.TestCase):
    def test_global_parameters_resolve_and_bind_expressions(self):
        with open(PARAM_FRAME_SPEC, encoding="utf-8") as f:
            spec = json.load(f)
        resolved = validator.resolve_and_validate_spec(spec)
        gp_map = {g["name"]: g for g in resolved["global_parameters"]}
        self.assertEqual(gp_map["beam_l"]["value_mm"], 220.0)
        self.assertEqual(gp_map["short_l"]["value_mm"], 180.0)
        self.assertEqual(gp_map["short_l"]["expression"], "beam_l - 40")

        by_name = {p["name"]: p for p in resolved["parts"]}
        self.assertEqual(by_name["Longarina_RHS"]["dims"]["length_mm"], 220.0)
        self.assertEqual(by_name["Longarina_RHS"]["param_exprs"]["L"], "beam_l")
        self.assertEqual(by_name["Travessa_IPE"]["dims"]["length_mm"], 180.0)
        self.assertEqual(by_name["Travessa_IPE"]["param_exprs"]["L"], "short_l")
        self.assertEqual(by_name["Apoio_UPN"]["x_mm"], 180.0)
        self.assertEqual(by_name["Cartela_Alu"]["height_mm"], 8.0)
        self.assertEqual(by_name["Cartela_Alu"]["param_exprs"]["H"], "gusset_t")

    def test_rejects_unsafe_cyclic_and_undefined_expressions(self):
        base_part = [{"name": "B1", "type": "block", "w": 10, "d": 10, "h": 10}]

        # Undefined variable
        with self.assertRaises(ValueError):
            validator.validate_spec({
                "name": "undef",
                "units": "mm",
                "parameters": {"a": 10},
                "parts": [{"name": "B1", "type": "block", "w": "missing + 5", "d": 10, "h": 10}],
            })

        # Cycle
        with self.assertRaises(ValueError) as ctx:
            validator.validate_spec({
                "name": "cyc",
                "units": "mm",
                "parameters": {"a": "b + 1", "b": "a + 1"},
                "parts": base_part,
            })
        self.assertIn("circular", str(ctx.exception).lower())

        # Unsafe function call injection
        with self.assertRaises(ValueError):
            validator.validate_spec({
                "name": "unsafe",
                "units": "mm",
                "parameters": {"a": "__import__('os').system('echo hi')"},
                "parts": base_part,
            })

        # Reserved prefix p_
        with self.assertRaises(ValueError):
            validator.validate_spec({
                "name": "bad_pref",
                "units": "mm",
                "parameters": {"p_foo": 10},
                "parts": base_part,
            })

    def test_engineering_sheet_renders_valid_png_locally(self):
        rasterizer = sheet_renderer.find_svg_rasterizer()
        if rasterizer["kind"] is None:
            self.skipTest("no rsvg-convert or headless browser on this machine")
        expected_renderer = (
            "rsvg-convert" if rasterizer["kind"] == "rsvg-convert" else f"headless-{rasterizer['name']}"
        )
        with open(PARAM_FRAME_SPEC, encoding="utf-8") as f:
            spec = json.load(f)
        resolved = validator.resolve_and_validate_spec(spec)
        fake_build = {
            "ok": True,
            "build_elapsed_s": 0.95,
            "report": {
                "parameter_count": 32,
                "body_count": len(resolved["parts"]),
                "checks": {p["body_name"]: True for p in resolved["parts"]},
                "bodies": {
                    p["body_name"]: {"volume_cm3": p["expected_cm3"], "mass_kg": p["estimated_kg"]}
                    for p in resolved["parts"]
                },
            },
        }
        fake_verify = {
            "ok": True,
            "report": {"interference_count": 0, "sketch_count": 5, "unconstrained_sketch_count": 0},
        }
        with tempfile.TemporaryDirectory() as td:
            shot = os.path.join(td, "shot.png")
            with open(shot, "wb") as f:
                f.write(TINY_PNG)
            out_png = os.path.join(td, "frame_sheet.png")
            info = sheet_renderer.render_engineering_sheet(
                resolved, fake_build, out_png, shot_png_path=shot, verify_summary=fake_verify
            )
            self.assertEqual(info["renderer"], expected_renderer)
            self.assertTrue(os.path.isfile(out_png))
            self.assertGreater(info["size_bytes"], 5000)
            with open(out_png, "rb") as f:
                self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
            with open(info["svg_path"], encoding="utf-8") as f:
                svg = f.read()
            self.assertIn("ferrus_parametric_frame", svg)
            self.assertIn("Longarina_RHS", svg)
            self.assertIn("beam_l", svg)
            self.assertIn("PASS", svg)
            self.assertIn(">TAG<", svg)
            self.assertIn(">P1<", svg)

    def test_part_tags_and_uids_enforced_and_auto_assigned(self):
        spec = {
            "name": "tag_demo",
            "units": "mm",
            "parts": [
                {"tag": "c1", "name": "Col_Back_L", "type": "ferrus_profile", "sku": "Tubo 80x80x3 mm", "length": 2590},
                {"name": "Purlin_Auto", "type": "ferrus_profile", "sku": "Tubo 60x40x2 mm", "length": 3870},
                {"tag": "P1", "name": "Purlin_Explicit", "type": "ferrus_profile", "sku": "Tubo 60x40x2 mm", "length": 3870},
                {"name": "Base_Auto", "type": "plate", "w": 200, "d": 200, "h": 10},
                {"name": "Roof_Auto", "type": "ferrus_profile", "sku": "Chapa 2mm", "length": 4000, "width": 3007},
            ],
        }
        r = validator.resolve_and_validate_spec(spec)
        tags = {p["name"]: p["tag"] for p in r["parts"]}
        uids = {p["name"]: p["uid"] for p in r["parts"]}
        self.assertEqual(tags["Col_Back_L"], "C1")  # normalized uppercase
        self.assertEqual(tags["Purlin_Explicit"], "P1")
        self.assertEqual(tags["Purlin_Auto"], "P2")  # skips reserved explicit P1
        self.assertEqual(tags["Base_Auto"], "B1")
        self.assertEqual(tags["Roof_Auto"], "S1")
        self.assertEqual(len(set(uids.values())), 5)
        self.assertEqual(len(uids["Col_Back_L"]), 12)

        # Duplicate tag rejected
        dup_spec = {
            "name": "dup_tags",
            "units": "mm",
            "parts": [
                {"tag": "C1", "name": "A", "type": "block", "w": 10, "d": 10, "h": 10},
                {"tag": "c1", "name": "B", "type": "block", "w": 10, "d": 10, "h": 10},
            ],
        }
        with self.assertRaises(ValueError):
            validator.resolve_and_validate_spec(dup_spec)

        # Invalid tag format rejected
        bad_tag = {
            "name": "bad_tag",
            "units": "mm",
            "parts": [{"tag": "123 BAD!", "name": "A", "type": "block", "w": 10, "d": 10, "h": 10}],
        }
        with self.assertRaises(ValueError):
            validator.resolve_and_validate_spec(bad_tag)

        # Euler rotation rot_deg supports numeric values and global parameter expressions
        rot_spec = {
            "name": "rot_demo",
            "units": "mm",
            "parameters": {"slope_deg": 3.8141},
            "parts": [
                {"tag": "R1", "name": "Rafter", "type": "ferrus_profile", "sku": "Tubo 100x50x3 mm", "length": 3007, "rot_deg": ["slope_deg", 0, 0]},
            ],
        }
        rr = validator.resolve_and_validate_spec(rot_spec)
        self.assertEqual(rr["parts"][0]["rot_deg"], [3.8141, 0.0, 0.0])

        # new_doc defaults to False (active tab) and sets True only when requested
        from cad_harness import compiler
        src_default = compiler.compile_build_script(rot_spec)
        src_new = compiler.compile_build_script(rot_spec, new_doc=True)
        self.assertIn('\\"new_doc\\": false', src_default)
        self.assertIn('\\"new_doc\\": true', src_new)

    def test_cad_from_png_skill_and_guide_exist(self):
        skill_path = os.path.join(SERVER_ROOT, "skills", "cad-from-png", "SKILL.md")
        guide_path = os.path.join(SERVER_ROOT, "docs", "PNG_INPUT_GUIDE.md")
        self.assertTrue(os.path.isfile(skill_path))
        self.assertTrue(os.path.isfile(guide_path))
        with open(skill_path, encoding="utf-8") as f:
            txt = f.read()
        self.assertIn("validate_cad_spec", txt)
        self.assertIn("build_design", txt)
        self.assertIn("--sheet auto", txt)


if __name__ == "__main__":
    unittest.main()
