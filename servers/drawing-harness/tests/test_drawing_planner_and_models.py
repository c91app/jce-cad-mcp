"""Planner routing, backend capabilities, plan validation and report counts."""
from __future__ import annotations

import _bootstrap  # noqa: F401  (sys.path + temp export dir)

import sys
import unittest
from pathlib import Path

REPO_ROOT = _bootstrap.ROOT

from drawing_harness import models, planner
from drawing_harness.backends import FusionBackend, SolidCraftBackend


class TestFusionAutoRouting(unittest.TestCase):
    def test_fusion_assembly_with_bom_rows_omitted_balloons_routes_to_fusion_with_warning(self):
        req = {
            "source": {
                "source_kind": "fusion",
                "name": "ZZ2_FR000_MONT_Estrutura",
                "fusion_doc_ref": "ZZ2_FR000_MONT_Estrutura",
                "size_mm": [1500.0, 1500.0, 3000.0],
                "up_axis": "z",
                "part_type_code": "MONT",
                "bom_rows": [
                    {
                        "tag": "P1",
                        "id": "ZZ2_FR001_TU",
                        "descricao": "Coluna Principal",
                        "material": "Tubo 100x100x4 mm",
                        "dimensoes": "3000",
                        "qtd": 4,
                    },
                    {
                        "tag": "P2",
                        "id": "ZZ2_FR002_TU",
                        "descricao": "Travessa Superior",
                        "material": "Tubo 100x50x3 mm",
                        "dimensoes": "1500",
                        "qtd": 4,
                    },
                ],
            },
            "backend": "auto",
            # require_balloons intentionally omitted -> defaults to True for assembly with BOM
        }
        plan = planner.plan_drawing(req)
        self.assertEqual(plan["backend"], "fusion")
        self.assertTrue(plan["require_balloons"])
        joined = "\n".join(plan["capability_warnings"]).lower()
        self.assertIn("balloon", joined)

    def test_fusion_auto_routing_never_falls_back_to_solidcraft_even_with_section_or_detail(self):
        req = {
            "source": {
                "source_kind": "fusion",
                "name": "ZZ2_CP001_CH_Placa",
                "fusion_doc_ref": "ZZ2_CP001_CH_Placa",
                "size_mm": [300.0, 150.0, 10.0],
                "up_axis": "y",
            },
            "backend": "auto",
            "require_section": True,
            "require_detail": True,
        }
        plan = planner.plan_drawing(req)
        self.assertEqual(plan["backend"], "fusion")
        joined = "\n".join(plan["capability_warnings"]).lower()
        self.assertIn("section", joined)
        self.assertIn("detail", joined)

    def test_step_and_solidcraft_sources_auto_route_to_solidcraft(self):
        step_plan = planner.plan_drawing({
            "source": {
                "source_kind": "step",
                "name": "ZZ1_CN001_CH_Placa",
                "path": "exports/sample.step",
                "size_mm": [200.0, 100.0, 8.0],
            },
            "backend": "auto",
        })
        self.assertEqual(step_plan["backend"], "solidcraft")

        sc_plan = planner.plan_drawing({
            "source": {
                "source_kind": "solidcraft",
                "name": "ZZ1_CN002_CH_Placa",
                "path": "exports/sample.sc",
                "size_mm": [200.0, 100.0, 8.0],
            },
            "backend": "auto",
        })
        self.assertEqual(sc_plan["backend"], "solidcraft")


class TestBackendCheckPlanWarnings(unittest.TestCase):
    def test_fusion_source_paired_with_non_fusion_native_backend_warns(self):
        req = {
            "source": {
                "source_kind": "fusion",
                "name": "ZZ2_CP002_CH_Tampa",
                "fusion_doc_ref": "ZZ2_CP002_CH_Tampa",
                "size_mm": [200.0, 100.0, 8.0],
            },
            "backend": "solidcraft",
        }
        plan = planner.plan_drawing(req)
        self.assertEqual(plan["backend"], "solidcraft")
        joined = "\n".join(plan["capability_warnings"]).lower()
        self.assertIn("fusion", joined)

        # Also directly via SolidCraftBackend.check_plan()
        direct_warnings = SolidCraftBackend().check_plan(plan)
        self.assertTrue(any("fusion" in w.lower() for w in direct_warnings))

    def test_fusion_backend_without_fusion_doc_ref_warns_and_with_ref_does_not(self):
        req_no_ref = {
            "source": {
                "source_kind": "fusion",
                "name": "ZZ2_CP003_CH_Suporte",
                "size_mm": [150.0, 80.0, 6.0],
            },
            "backend": "fusion",
        }
        plan_no_ref = planner.plan_drawing(req_no_ref)
        joined = "\n".join(plan_no_ref["capability_warnings"]).lower()
        self.assertIn("fusion_doc_ref", joined)

        req_with_ref = {
            "source": {
                "source_kind": "fusion",
                "name": "ZZ2_CP003_CH_Suporte",
                "fusion_doc_ref": "ZZ2_CP003_CH_Suporte",
                "size_mm": [150.0, 80.0, 6.0],
            },
            "backend": "fusion",
        }
        plan_with_ref = planner.plan_drawing(req_with_ref)
        self.assertEqual(plan_with_ref["capability_warnings"], [])


class TestSolidCraftCapabilitiesHonesty(unittest.TestCase):
    def test_solidcraft_single_sheet_capabilities_match_recipe_compiler(self):
        caps = SolidCraftBackend().capabilities()
        self.assertTrue(caps["supports_step_direct"])
        self.assertFalse(caps["supports_fusion_native"])
        self.assertFalse(caps["supports_balloons"])
        self.assertFalse(caps["supports_sections"])
        self.assertFalse(caps["supports_details"])
        self.assertFalse(caps["supports_breaks"])
        self.assertIn("build_assembly_drawings", caps["notes"])

    def test_solidcraft_plan_with_balloons_section_detail_emits_warnings_no_silent_drop(self):
        req = {
            "source": {
                "source_kind": "step",
                "name": "ZZ1_CN000_MONT_Conjunto",
                "path": "exports/sample.step",
                "size_mm": [1000.0, 600.0, 400.0],
                "bom_rows": [
                    {"tag": "P1", "id": "ZZ1_CN001", "descricao": "Tubo", "material": "Tubo 60x40x2 mm", "dimensoes": "1000", "qtd": 2},
                ],
            },
            "backend": "auto",
            "require_balloons": True,
            "require_section": True,
            "require_detail": True,
        }
        plan = planner.plan_drawing(req)
        self.assertEqual(plan["backend"], "solidcraft")
        joined = "\n".join(plan["capability_warnings"]).lower()
        self.assertIn("balloon", joined)
        self.assertIn("section", joined)
        self.assertIn("detail", joined)


class TestDrawingSettingsValidationAndPropagation(unittest.TestCase):
    def test_valid_settings_are_validated_and_preserved_in_drawing_plan(self):
        req = {
            "source": {
                "source_kind": "descriptor",
                "name": "ZZ1_CN001_CH_Placa",
                "size_mm": [200.0, 100.0, 6.0],
            },
            "settings": {
                "decimals": "2",
                "master_bom_mode": "flat_parts",
                "shaded_dpi": 300,
                "title_block": {
                    "dept": "Engenharia",
                    "rev": "B",
                    "material_grade": "S235JR",
                    "surface_finish": "Galvanizado a Quente",
                },
            },
        }
        plan = planner.plan_drawing(req)
        self.assertIn("settings", plan)
        self.assertEqual(plan["settings"]["decimals"], 2)
        self.assertEqual(plan["settings"]["master_bom_mode"], "flat_parts")
        self.assertEqual(plan["settings"]["shaded_dpi"], 300)
        self.assertEqual(plan["settings"]["title_block"]["dept"], "Engenharia")
        self.assertEqual(plan["settings"]["title_block"]["rev"], "B")
        self.assertEqual(plan["settings"]["title_block"]["material_grade"], "S235JR")
        self.assertEqual(plan["settings"]["title_block"]["surface_finish"], "Galvanizado a Quente")

    def test_skipped_cmp_plan_also_carries_validated_settings(self):
        req = {
            "source": {
                "source_kind": "descriptor",
                "name": "ZZ1_AC001_CMP_Motor",
                "size_mm": [200.0, 150.0, 150.0],
            },
            "settings": {"decimals": 1, "title_block": {"rev": "A"}},
        }
        plan = planner.plan_drawing(req)
        self.assertTrue(plan["skip_drawing"])
        self.assertIn("settings", plan)
        self.assertEqual(plan["settings"]["decimals"], 1)
        self.assertEqual(plan["settings"]["title_block"]["rev"], "A")

    def test_invalid_settings_rejected_by_validate_drawing_request(self):
        base_src = {"source_kind": "descriptor", "name": "PartX", "size_mm": [100.0, 50.0, 10.0]}
        with self.assertRaises(ValueError):
            models.validate_drawing_request({"source": base_src, "settings": {"decimals": 99}})
        with self.assertRaises(ValueError):
            models.validate_drawing_request({"source": base_src, "settings": {"master_bom_mode": "unknown"}})
        with self.assertRaises(ValueError):
            models.validate_drawing_request({"source": base_src, "settings": "not-a-dict"})

    def test_validate_drawing_plan_rejects_invalid_settings(self):
        plan = planner.plan_drawing({
            "source": {"source_kind": "descriptor", "name": "PartY", "size_mm": [100.0, 50.0, 10.0]},
        })
        plan["settings"] = {"decimals": 42}
        with self.assertRaises(ValueError):
            models.validate_drawing_plan(plan)


class TestScaleCapAndSheetAnchors(unittest.TestCase):
    def test_approved_scales_capped_at_1_to_80_and_supports_fractional_scale(self):
        self.assertEqual(models.APPROVED_SCALES[0], "1:1")
        self.assertEqual(models.APPROVED_SCALES[-1], "1:80")
        self.assertNotIn("1:100", models.APPROVED_SCALES)
        self.assertNotIn("1:125", models.APPROVED_SCALES)

        self.assertEqual(models.validate_approved_scale("1:80"), "1:80")
        self.assertEqual(models.validate_approved_scale("1:2.5"), "1:2.5")
        self.assertAlmostEqual(models.parse_scale_ratio("1:2.5"), 0.4, places=6)

        with self.assertRaises(ValueError):
            models.validate_approved_scale("1:100")
        with self.assertRaises(ValueError):
            models.validate_approved_scale("1:125")

        req = {
            "source": {"source_kind": "descriptor", "name": "ZZ1_CN010_CH_Chapa", "size_mm": [120.0, 60.0, 8.0]},
            "primary_scale": "1:2.5",
        }
        plan = planner.plan_drawing(req)
        self.assertEqual(plan["primary_scale"], "1:2.5")

    def test_sheet_formats_table_anchor_y_is_49_mm(self):
        self.assertEqual(models.SHEET_FORMATS["A4_PORTRAIT"]["table_anchor_y"], 49.0)
        self.assertEqual(models.SHEET_FORMATS["A3_LANDSCAPE"]["table_anchor_y"], 49.0)

        req = {
            "source": {
                "source_kind": "descriptor",
                "name": "ZZ1_CN011_CH_Base",
                "size_mm": [200.0, 100.0, 8.0],
                "bom_rows": [
                    {"tag": "P1", "id": "ZZ1_CN011", "descricao": "Base", "material": "Chapa 8 mm", "dimensoes": "200x100", "qtd": 1},
                ],
            },
        }
        plan = planner.plan_drawing(req)
        self.assertEqual(plan["table_spec"]["anchor_mm"][1], 49.0)


class TestValidateDrawingPlanInvariants(unittest.TestCase):
    @staticmethod
    def _valid_plan() -> dict:
        return planner.plan_drawing({
            "source": {
                "source_kind": "descriptor",
                "name": "ZZ1_CN020_CH_Placa",
                "size_mm": [200.0, 100.0, 8.0],
            },
            "primary_scale": "1:5",
        })

    def test_rejects_missing_or_invalid_job_name_and_plan_id(self):
        for bad_name in (None, "", "   ", "bad name with spaces!"):
            plan = self._valid_plan()
            plan["job_name"] = bad_name
            with self.assertRaises(ValueError, msg=f"Should reject job_name={bad_name!r}"):
                models.validate_drawing_plan(plan)

        plan_no_name = self._valid_plan()
        del plan_no_name["job_name"]
        with self.assertRaises(ValueError):
            models.validate_drawing_plan(plan_no_name)

        for bad_id in (None, "", "   ", "bad id!"):
            plan = self._valid_plan()
            plan["plan_id"] = bad_id
            with self.assertRaises(ValueError, msg=f"Should reject plan_id={bad_id!r}"):
                models.validate_drawing_plan(plan)

        plan_no_id = self._valid_plan()
        del plan_no_id["plan_id"]
        with self.assertRaises(ValueError):
            models.validate_drawing_plan(plan_no_id)

    def test_rejects_out_of_frame_center_mm_and_view_bounds(self):
        # A4_PORTRAIT frame: x in [20, 200], y in [10, 287]
        for bad_center in ([10.0, 150.0], [205.0, 150.0], [110.0, 5.0], [110.0, 295.0], [110.0], None):
            plan = self._valid_plan()
            plan["views"][0]["center_mm"] = bad_center
            with self.assertRaises(ValueError, msg=f"Should reject center_mm={bad_center!r}"):
                models.validate_drawing_plan(plan)

        # Center inside frame (25, 150) but extents [40, 20] pushes left edge to 5 < 20
        plan_overflow = self._valid_plan()
        plan_overflow["views"][0]["center_mm"] = [25.0, 150.0]
        plan_overflow["views"][0]["extents_mm"] = [40.0, 20.0]
        with self.assertRaises(ValueError):
            models.validate_drawing_plan(plan_overflow)

    def test_rejects_non_positive_or_invalid_extents_mm(self):
        for bad_ext in ([0.0, 20.0], [20.0, 0.0], [-5.0, 20.0], [20.0, -1.0], [20.0], None, [True, 10.0]):
            plan = self._valid_plan()
            plan["views"][0]["extents_mm"] = bad_ext
            with self.assertRaises(ValueError, msg=f"Should reject extents_mm={bad_ext!r}"):
                models.validate_drawing_plan(plan)

    def test_rejects_iso_scale_larger_than_primary_scale(self):
        # Top-level iso_scale (1:2 -> 0.5) > primary_scale (1:5 -> 0.2)
        plan = self._valid_plan()
        plan["primary_scale"] = "1:5"
        plan["iso_scale"] = "1:2"
        with self.assertRaises(ValueError):
            models.validate_drawing_plan(plan)

        # Fractional comparison: iso_scale 1:2 (0.5) > primary_scale 1:2.5 (0.4)
        plan_frac = self._valid_plan()
        plan_frac["primary_scale"] = "1:2.5"
        plan_frac["iso_scale"] = "1:2"
        with self.assertRaises(ValueError):
            models.validate_drawing_plan(plan_frac)

        # Per-view iso view scale > primary_scale even if top-level iso_scale matches
        plan_view_iso = self._valid_plan()
        plan_view_iso["primary_scale"] = "1:5"
        plan_view_iso["iso_scale"] = "1:5"
        for v in plan_view_iso["views"]:
            if v["kind"] == "iso":
                v["scale"] = "1:2"
        with self.assertRaises(ValueError):
            models.validate_drawing_plan(plan_view_iso)

        # Smaller iso_scale (1:10 < 1:5) is valid
        plan_ok = self._valid_plan()
        plan_ok["primary_scale"] = "1:5"
        plan_ok["iso_scale"] = "1:10"
        self.assertIs(models.validate_drawing_plan(plan_ok), plan_ok)


class TestVerificationReportCounts(unittest.TestCase):
    def test_make_verification_report_excludes_excepted_faults_from_counts(self):
        faults = [
            {"rule": "DIM-01", "level": "fail", "excepted": "Approved shop exception"},
            {"rule": "DIM-02", "level": "warn", "excepted": "Known legacy drawing"},
            {"rule": "TXT-01", "level": "fail", "excepted": True},
        ]
        rep = models.make_verification_report(
            result="PASSED",
            pdf="/tmp/demo.pdf",
            pdf_sha256="aaa",
            rules_sha256="bbb",
            sheet_count=2,
            faults=faults,
            report_dir="/tmp/rep",
            marked_images=[],
        )
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["fail_count"], 0)
        self.assertEqual(rep["warn_count"], 0)
        self.assertEqual(len(rep["faults"]), 3)

    def test_make_verification_report_counts_only_non_excepted_fail_and_warn(self):
        faults = [
            {"rule": "R1", "level": "fail", "excepted": None},
            {"rule": "R2", "level": "fail", "excepted": "Waived"},
            {"rule": "R3", "level": "fail"},
            {"rule": "R4", "level": "warn", "excepted": None},
            {"rule": "R5", "level": "warn", "excepted": "Waived"},
            {"rule": "R6", "level": "warn", "excepted": ""},
        ]
        rep = models.make_verification_report(
            result="FAILED",
            pdf="/tmp/demo.pdf",
            pdf_sha256="aaa",
            rules_sha256="bbb",
            sheet_count=1,
            faults=faults,
            report_dir="/tmp/rep",
            marked_images=[],
        )
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["fail_count"], 2)
        self.assertEqual(rep["warn_count"], 2)


if __name__ == "__main__":
    unittest.main()
