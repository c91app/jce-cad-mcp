"""Offline planner, backend dry-run, AST safety and PDF release-gate tests."""
from __future__ import annotations

import _bootstrap  # noqa: F401  (sys.path + temp export dir)

import ast
import json
import py_compile
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = _bootstrap.ROOT

from unittest import mock

from drawing_harness.pdfcheck import report as _pdf_report
from pdfmake import Sheet, write as write_pdf
from drawing_harness import models, planner, runner
from drawing_harness.backends import fusion as fusion_be
from drawing_harness.backends import get_backend, list_backend_capabilities

ASM_SAMPLE = REPO_ROOT / "drawing_harness" / "samples" / "assembly_request.json"
STEP_SAMPLE = REPO_ROOT / "drawing_harness" / "samples" / "step_plate_request.json"


class TestAgnosticPlannerAndModels(unittest.TestCase):
    def test_assembly_plans_a4_portrait_fast_with_clearance(self):
        req = json.loads(ASM_SAMPLE.read_text(encoding="utf-8"))
        t0 = time.perf_counter()
        plan = planner.plan_drawing(req)
        dt = time.perf_counter() - t0
        self.assertLess(dt, 0.2, f"Offline planning took {dt:.3f}s (> 200ms)")
        self.assertEqual(plan["family"], "assembly")
        self.assertEqual(plan["sheet_format"], "A4_PORTRAIT")
        self.assertEqual(plan["projection"], "FIRST_ANGLE")
        self.assertEqual(plan["backend"], "fusion")
        self.assertFalse(plan["skip_drawing"])
        self.assertGreaterEqual(plan["table_spec"]["clearance_to_views_mm"], 5.0)
        self.assertEqual(len(plan["views"]), 4)
        self.assertEqual(plan["capability_warnings"], [])

    def test_step_input_auto_routes_to_solidcraft(self):
        req = json.loads(STEP_SAMPLE.read_text(encoding="utf-8"))
        plan = planner.plan_drawing(req)
        self.assertEqual(plan["family"], "plate")
        self.assertEqual(plan["backend"], "solidcraft")
        self.assertEqual(plan["capability_warnings"], [])

    def test_forced_fusion_with_balloons_and_section_emits_explicit_warnings(self):
        req = {
            "source": {
                "source_kind": "fusion",
                "name": "ZZ2_CP000_MONT_Corpo",
                "size_mm": [2000.0, 2000.0, 6000.0],
                "up_axis": "z",
                "bom_rows": [
                    {"tag": "C1", "id": "ZZ2_CP001_CH", "descricao": "Corpo", "material": "Chapa 4mm", "dimensoes": "2000", "qtd": 1},
                ],
            },
            "backend": "fusion",
            "require_balloons": True,
            "require_section": True,
        }
        plan = planner.plan_drawing(req)
        self.assertEqual(plan["backend"], "fusion")
        joined = "\n".join(plan["capability_warnings"]).lower()
        self.assertIn("balloons", joined)
        self.assertIn("section", joined)

    def test_enlarged_scale_and_decimal_comma_rejected_offline(self):
        bad_scale = {
            "source": {"source_kind": "descriptor", "name": "PartA", "size_mm": [50.0, 30.0, 10.0]},
            "primary_scale": "2:1",
        }
        with self.assertRaises(ValueError):
            planner.plan_drawing(bad_scale)

        bad_comma = {
            "source": {
                "source_kind": "descriptor",
                "name": "PartB",
                "size_mm": [100.0, 50.0, 10.0],
                "bom_rows": [{"id": "P1", "descricao": "Chapa", "dimensoes": "100,5x50", "qtd": 1}],
            }
        }
        with self.assertRaises(ValueError):
            planner.plan_drawing(bad_comma)

    def test_purchased_cmp_skips_drawing_and_long_bar_respects_max_breaks(self):
        cmp_req = {
            "source": {"source_kind": "descriptor", "name": "ZZ2_AC001_CMP_Motor", "size_mm": [300.0, 200.0, 200.0]}
        }
        cmp_plan = planner.plan_drawing(cmp_req)
        self.assertEqual(cmp_plan["family"], "none")
        self.assertTrue(cmp_plan["skip_drawing"])
        self.assertEqual(cmp_plan["views"], [])

        bar_req = {
            "source": {"source_kind": "descriptor", "name": "ZZ3_028_BA_Barra", "size_mm": [2000.0, 25.0, 5.0]}
        }
        bar_plan = planner.plan_drawing(bar_req)
        self.assertEqual(bar_plan["family"], "long")
        for v in bar_plan["views"]:
            self.assertLessEqual(v["break_count"], 2)


class TestPluggableBackendsAndSafety(unittest.TestCase):
    def test_both_backends_dry_run_and_fusion_runtime_has_zero_document_save(self):
        caps = list_backend_capabilities()
        self.assertIn("solidcraft", caps)
        self.assertIn("fusion", caps)
        self.assertTrue(caps["solidcraft"]["supports_step_direct"])
        self.assertFalse(caps["fusion"]["supports_sections"])

        # AST gate: fusion_runtime_drawing.py must never call .save()
        rt_src = fusion_be.RUNTIME_PATH.read_text(encoding="utf-8")
        tree = ast.parse(rt_src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                self.assertNotEqual(node.func.attr, "save", "Forbidden Document.save() in Fusion runtime!")

        with tempfile.TemporaryDirectory() as td:
            log_file = Path(td) / "runs.jsonl"
            es_req = json.loads(ASM_SAMPLE.read_text(encoding="utf-8"))
            f_res = runner.execute_build_drawing(
                es_req, backend="fusion", dry_run=True, out_dir=Path(td) / "fusion_out", log_path=log_file
            )
            self.assertTrue(f_res["ok"])
            self.assertEqual(f_res["backend"], "fusion")
            compiled_py = Path(f_res["compiled_script_path"])
            self.assertTrue(compiled_py.exists())
            py_compile.compile(str(compiled_py), doraise=True)

            st_req = json.loads(STEP_SAMPLE.read_text(encoding="utf-8"))
            s_res = runner.execute_build_drawing(
                st_req, backend="solidcraft", dry_run=True, out_dir=Path(td) / "sc_out", log_path=log_file
            )
            self.assertTrue(s_res["ok"])
            self.assertEqual(s_res["backend"], "solidcraft")
            recipe = json.loads(Path(s_res["compiled_script_path"]).read_text(encoding="utf-8"))
            self.assertEqual(recipe["schema"], "jce.solidcraft.drawing_recipe.v1")
            self.assertIn("jce_a4_vertical.scdwgt", recipe["template"])
            self.assertEqual(recipe["steps"][0]["tool"], "doc.open")

            # Verify JSONL audit log wrote both dry-run records
            lines = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertEqual(len(lines), 2)

    def test_backends_fail_fast_when_runtime_unreachable(self):
        with tempfile.TemporaryDirectory() as td:
            es_req = json.loads(ASM_SAMPLE.read_text(encoding="utf-8"))
            f_res = runner.execute_build_drawing(
                es_req,
                backend="fusion",
                dry_run=False,
                out_dir=Path(td) / "f",
                fusion_url="http://127.0.0.1:19999",
                log_path=Path(td) / "runs.jsonl",
            )
            self.assertFalse(f_res["ok"])
            self.assertIn("unreachable", (f_res["error"] or "").lower())

            st_req = json.loads(STEP_SAMPLE.read_text(encoding="utf-8"))
            s_res = runner.execute_build_drawing(
                st_req,
                backend="solidcraft",
                dry_run=False,
                out_dir=Path(td) / "s",
                cli_exe="/nonexistent/solidcraft-cli",
                log_path=Path(td) / "runs.jsonl",
            )
            self.assertFalse(s_res["ok"])
            self.assertIn("not found", (s_res["error"] or "").lower())


class TestPdfVerificationAndReleaseGate(unittest.TestCase):
    @staticmethod
    def _clean_sheet() -> Sheet:
        s = Sheet().border().table([("001", "1", "Chapa", "Chapa 8 mm", "58x28 mm")])
        s.line(50, 60, 108, 60, 0.5).text(74, 55, "58").text(120, 80, "28")
        return s

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_release_promotes_passing_pdf_and_protects_final_on_failure(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            log_file = td_p / "runs.jsonl"
            good_staged = td_p / "good_staged.pdf"
            bad_staged = td_p / "bad_staged.pdf"
            final_pdf = td_p / "JCE_TEST_A4.pdf"

            write_pdf(good_staged, self._clean_sheet())
            bad_sheet = self._clean_sheet()
            bad_sheet.text(40, 180, "ID a8a2625a556b | Unsigned")
            write_pdf(bad_staged, bad_sheet)

            with mock.patch.object(_pdf_report, "OUT_ROOT", td_p / "reports"):
                ver_good = runner.execute_verify_drawing(good_staged, log_path=log_file)
                self.assertTrue(ver_good["ok"])
                self.assertEqual(ver_good["result"], "PASSED")

                rel_good = runner.execute_release_drawing(good_staged, final_pdf, make_editable=True, log_path=log_file)
                self.assertTrue(rel_good["released"])
                self.assertTrue(final_pdf.exists())
                good_bytes = final_pdf.read_bytes()

                # Attempting to release a failing PDF to the SAME final path must NOT overwrite final_pdf!
                rel_bad = runner.execute_release_drawing(bad_staged, final_pdf, make_editable=False, log_path=log_file)
                self.assertFalse(rel_bad["released"])
                self.assertEqual(rel_bad["result"], "FAILED")
                self.assertIsNotNone(rel_bad["draft_pdf"])
                self.assertTrue(Path(rel_bad["draft_pdf"]).exists())
                self.assertEqual(final_pdf.read_bytes(), good_bytes)


class TestCliInterface(unittest.TestCase):
    def test_cli_backends_and_plan_return_valid_json(self):
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "bin" / "drawing_harness.py"), "backends"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertIn("solidcraft", data)
        self.assertIn("fusion", data)

        with tempfile.TemporaryDirectory() as td:
            out_plan = Path(td) / "plan.json"
            proc2 = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "bin" / "drawing_harness.py"),
                    "--log", str(Path(td) / "runs.jsonl"),
                    "plan", str(ASM_SAMPLE),
                    "--out", str(out_plan),
                ],
                capture_output=True,
                text=True,
            encoding="utf-8",
                check=True,
            )
            p_data = json.loads(proc2.stdout)
            self.assertEqual(p_data["backend"], "fusion")
            self.assertTrue(out_plan.exists())

    def test_fusion_benchmark_records_scoreboard_json_and_md(self):
        from drawing_harness.benchmark_fusion import benchmark_fusion_drawing

        req = json.loads(ASM_SAMPLE.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as td:
            bj = Path(td) / "bench.json"
            bm = Path(td) / "bench.md"
            res = benchmark_fusion_drawing(req, dry_run=True, bench_json=bj, bench_md=bm)
            self.assertTrue(res["entry"]["build_ok"])
            self.assertEqual(res["total_benchmarked_runs"], 1)
            self.assertTrue(bj.exists())
            self.assertTrue(bm.exists())
            self.assertIn("Autodesk Fusion 2D Drawing Benchmark Scoreboard", bm.read_text(encoding="utf-8"))

    def test_generic_part_classifier_handles_wbs_and_shape_fallback(self):
        from drawing_harness import part_classifier as pc

        prov = pc.StepAndSidecarProvider()
        # 1. CMP always skipped
        m_cmp = prov.get_metadata("ZZ1_AC101_CMP_Wheel_X1")
        c_cmp = pc.classify_part_rule("ZZ1_AC101_CMP_Wheel_X1", None, m_cmp, body_count=5)
        self.assertEqual(c_cmp["rule_type"], "SKIP_CMP")

        # 2. Pure cylindrical round bar topology
        bar_topo = {
            "faces": [
                {"surface_type": "cylinder", "cylinder": {"axis": [1.0, 0.0, 0.0], "radius": 8.0, "origin": [0, 0, 0]}},
                {"surface_type": "plane", "plane_normal": [1.0, 0.0, 0.0], "area": 201.0},
                {"surface_type": "plane", "plane_normal": [-1.0, 0.0, 0.0], "area": 201.0},
            ],
            "edges": [
                {"start": [0.0, 8.0, 0.0], "end": [0.0, 8.0, 0.0], "mid": [0.0, -8.0, 0.0], "length": 50.265},
                {"start": [1200.0, 8.0, 0.0], "end": [1200.0, 8.0, 0.0], "mid": [1200.0, -8.0, 0.0], "length": 50.265},
            ],
        }
        g_bar = pc.PartGeometry(bar_topo)
        self.assertTrue(g_bar.is_round_bar)
        self.assertAlmostEqual(g_bar.length, 1200.0, places=1)
        self.assertAlmostEqual(g_bar.bar_diameter_mm, 16.0, places=1)
        c_bar = pc.classify_part_rule("Unnamed_Rod", g_bar, prov.get_metadata("Unnamed_Rod"))
        self.assertEqual(c_bar["rule_type"], "ROUND_BAR")
        self.assertEqual(c_bar["confidence"], "high")
        self.assertEqual(pc.infer_default_material(g_bar, "ROUND_BAR", "BA"), "Varão Maciço Ø16 mm")


class TestHardcodedRulesAndGateACompleteness(unittest.TestCase):
    """Regression suite for hardcoded CAD-agnostic rules & Gate A completeness."""

    def test_gate_a_catches_known_sheet_defects(self):
        from drawing_harness.completeness import evaluate_pack_completeness, evaluate_sheet_completeness
        from drawing_harness.part_rules import (
            BendFeature,
            CutoutFeature,
            EmittedSheetLedger,
            HoleFeature,
            MiterEndFeature,
            PartGeometryFacts,
        )

        # 1. TITLE-01: '(QTD: 2)' in title block MUST fail Gate A
        f_t1 = PartGeometryFacts(part_id="ZZ1_CN001", component_name="ZZ1_CN001", rule_type="T1", length_mm=200, width_mm=50, thickness_mm=4)
        l_qtd = EmittedSheetLedger(
            sheet_index=2, sheet_name="02_CN001", part_id="ZZ1_CN001", rule_type="T1",
            views_created=["face", "side", "iso"], overall_dims_count=3, table_row_count=1,
            material_text="Chapa 4 mm", title_block_text="ZZ1_CN001\nTravessa\nChapa 4 mm (QTD: 2)",
        )
        rules_hit = {f["rule"] for f in evaluate_sheet_completeness(f_t1, l_qtd)}
        self.assertIn("TITLE-01", rules_hit)

        # 2. T9 bent sheet of ANY thickness missing flat pattern / bend lines / bend note / Chapa thickness
        f_t9 = PartGeometryFacts(
            part_id="ZZ1_CN203", component_name="ZZ1_CN203", rule_type="T9",
            length_mm=2800, width_mm=966, thickness_mm=15, wall_thickness_mm=2.0,
            is_bent_sheet=True,
            bends=[BendFeature(1, 90.0, 2.0, 4.0), BendFeature(2, 90.0, 2.0, 4.0)],
        )
        l_t9_bad = EmittedSheetLedger(
            sheet_index=9, sheet_name="09_CN203", part_id="ZZ1_CN203", rule_type="T9",
            views_created=["face", "side", "iso"], overall_dims_count=2, table_row_count=1,
            material_text="Chapa quinada", title_block_text="ZZ1_CN203\nCobertura\nChapa quinada",
        )
        t9_hits = {f["rule"] for f in evaluate_sheet_completeness(f_t9, l_t9_bad)}
        self.assertTrue({"BEND-01", "BEND-02", "BEND-03", "MAT-01"}.issubset(t9_hits))

        # 3. T11 drilled + notched + mitered tube missing wall thickness, miters, inner L, holes & cutouts
        f_t11 = PartGeometryFacts(
            part_id="ZZ1_CN201", component_name="ZZ1_CN201", rule_type="T11",
            length_mm=966, width_mm=40, thickness_mm=60, wall_thickness_mm=2.0, inner_length_mm=886.0,
            is_hollow_tube=True,
            miter_ends=[MiterEndFeature("start", 45.0), MiterEndFeature("end", 45.0)],
            holes=[HoleFeature(45.0, 20.0, 7.0), HoleFeature(135.0, 20.0, 7.0)],
            cutouts=[CutoutFeature(57.0, 123.0, 7.0, 33.0, 66.0, 26.0)],
        )
        l_t11_bad = EmittedSheetLedger(
            sheet_index=7, sheet_name="07_CN201", part_id="ZZ1_CN201", rule_type="T11",
            views_created=["face", "side", "end", "iso"], overall_dims_count=1, section_dims_count=2,
            table_row_count=1, material_text="Tubo 60x40 mm", title_block_text="ZZ1_CN201\nLongarina\nTubo 60x40 mm",
        )
        t11_hits = {f["rule"] for f in evaluate_sheet_completeness(f_t11, l_t11_bad)}
        self.assertTrue({"MAT-01", "MITER-01", "MITER-02", "HOLE-01", "HOLE-02", "HOLE-03", "CUTOUT-01"}.issubset(t11_hits))

        # 4. ROUND_BAR missing 'Varão Maciço' & radial Ø + center mark
        f_bar = PartGeometryFacts(
            part_id="ZZ1_CN102", component_name="ZZ1_CN102", rule_type="ROUND_BAR",
            length_mm=4600, width_mm=16, thickness_mm=16, is_round_bar=True, bar_diameter_mm=16.0,
        )
        l_bar_bad = EmittedSheetLedger(
            sheet_index=4, sheet_name="04_CN102", part_id="ZZ1_CN102", rule_type="ROUND_BAR",
            views_created=["face", "end", "iso"], overall_dims_count=1, table_row_count=1,
            material_text="Varão Ø16 mm", title_block_text="ZZ1_CN102\nVarao\nVarão Ø16 mm",
        )
        bar_hits = {f["rule"] for f in evaluate_sheet_completeness(f_bar, l_bar_bad)}
        self.assertTrue({"BAR-01", "BAR-02"}.issubset(bar_hits))

        # 5. ASM-01: Multi-part assembly missing Sheet 01 = T13 overview MUST fail Gate A
        pack = evaluate_pack_completeness([f_t1, f_bar], [l_qtd, l_bar_bad], is_assembly=True)
        self.assertFalse(pack["ok"])
        self.assertIn("ASM-01", {f["rule"] for f in pack["faults"]})

        # 6. ASM-02: Invalid assembly sheet format MUST fail Gate A; default assembly format is ALWAYS A4_PORTRAIT
        from drawing_harness.part_rules import sheet_format_for_assembly

        self.assertEqual(sheet_format_for_assembly(17), "A4_PORTRAIT")
        f_asm = PartGeometryFacts(part_id="ZZ1", component_name="ZZ1", rule_type="T13", assembly_bom_rows=17)
        l_asm_bad_fmt = EmittedSheetLedger(
            sheet_index=1, sheet_name="01_ASM", part_id="ZZ1", rule_type="T13",
            sheet_format="LETTER_LANDSCAPE", views_created=["main", "side", "iso"],
            overall_dims_count=3, table_row_count=17, balloons_count=17,
            title_block_text="ZZ1\nConjunto Geral\nMontagem",
        )
        asm_hits = {f["rule"] for f in evaluate_sheet_completeness(f_asm, l_asm_bad_fmt)}
        self.assertIn("ASM-02", asm_hits)

    def test_classifier_en10219_rounded_tube_not_bent_sheet_and_miter_orient(self):
        from drawing_harness import part_classifier as pc

        # Synthetic EN 10219 60x30x3 tube with 4 longitudinal corner-radius cylinders (NO WBS tag!)
        # Must classify as T11 Tubo 60x30x3 mm, NEVER as T9 bent sheet!
        planes = [
            # Outer/inner Y walls (height 60, wall 3: y=0, 3, 57, 60)
            {"surface_type": "plane", "index": 0, "area": 24000.0, "plane_normal": [0.0, -1.0, 0.0], "centroid": [200.0, 0.0, 15.0]},
            {"surface_type": "plane", "index": 1, "area": 21000.0, "plane_normal": [0.0, 1.0, 0.0], "centroid": [200.0, 3.0, 15.0]},
            {"surface_type": "plane", "index": 2, "area": 21000.0, "plane_normal": [0.0, -1.0, 0.0], "centroid": [200.0, 57.0, 15.0]},
            {"surface_type": "plane", "index": 3, "area": 24000.0, "plane_normal": [0.0, 1.0, 0.0], "centroid": [200.0, 60.0, 15.0]},
            # Outer/inner Z walls (width 30, wall 3: z=0, 3, 27, 30)
            {"surface_type": "plane", "index": 4, "area": 12000.0, "plane_normal": [0.0, 0.0, -1.0], "centroid": [200.0, 30.0, 0.0]},
            {"surface_type": "plane", "index": 5, "area": 10000.0, "plane_normal": [0.0, 0.0, 1.0], "centroid": [200.0, 30.0, 3.0]},
            {"surface_type": "plane", "index": 6, "area": 10000.0, "plane_normal": [0.0, 0.0, -1.0], "centroid": [200.0, 30.0, 27.0]},
            {"surface_type": "plane", "index": 7, "area": 12000.0, "plane_normal": [0.0, 0.0, 1.0], "centroid": [200.0, 30.0, 30.0]},
            # Straight start end + 45 deg miter far end (visible along Z, hidden along Y!)
            {"surface_type": "plane", "index": 8, "area": 500.0, "plane_normal": [-1.0, 0.0, 0.0], "centroid": [0.0, 30.0, 15.0]},
            {"surface_type": "plane", "index": 9, "area": 700.0, "plane_normal": [0.7071, 0.7071, 0.0], "centroid": [380.0, 30.0, 15.0]},
        ]
        # 4 corner-radius cylinders coaxial with length X
        cyls = [
            {"surface_type": "cylinder", "index": 10 + i, "area": 1800.0,
             "cylinder": {"axis": [1.0, 0.0, 0.0], "radius": 3.0, "origin": [0.0, cy, cz]}}
            for i, (cy, cz) in enumerate(((3.0, 3.0), (57.0, 3.0), (3.0, 27.0), (57.0, 27.0)))
        ]
        edges = [
            {"start": [0.0, 0.0, 0.0], "end": [400.0, 0.0, 0.0], "mid": [200.0, 0.0, 0.0], "length": 400.0},
            {"start": [0.0, 60.0, 0.0], "end": [340.0, 60.0, 0.0], "mid": [170.0, 60.0, 0.0], "length": 340.0},
            {"start": [0.0, 0.0, 30.0], "end": [400.0, 0.0, 30.0], "mid": [200.0, 0.0, 30.0], "length": 400.0},
            {"start": [0.0, 60.0, 30.0], "end": [340.0, 60.0, 30.0], "mid": [170.0, 60.0, 30.0], "length": 340.0},
        ]
        g = pc.PartGeometry({"faces": planes + cyls, "edges": edges})
        self.assertTrue(g.is_hollow_tube)
        self.assertFalse(g.is_bent_sheet)
        self.assertAlmostEqual(g.wall_thickness_mm or 0.0, 3.0, places=1)
        self.assertAlmostEqual(g.inner_length_mm or 0.0, 340.0, places=1)
        self.assertEqual(len(g.miter_ends), 1)
        self.assertAlmostEqual(g.miter_ends[0]["cut_angle_deg"], 45.0, places=1)
        # ORIENT-01 must pick ±Z (miter visible) over larger-area ±Y (miter hidden)
        self.assertGreater(abs(g.n[2]), 0.99)
        cls = pc.classify_part_rule("Unnamed 005", g, pc.StepAndSidecarProvider().get_metadata("Unnamed 005"))
        self.assertEqual(cls["rule_type"], "T11")
        self.assertEqual(pc.infer_default_material(g, "T11", None), "Tubo 60x30x3 mm")

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_release_pdf_blocks_promotion_when_gate_a_fails_even_if_gate_b_passes(self):
        from drawing_harness.verifier import release_pdf

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            clean_staged = td_p / "clean_staged.pdf"
            final_pdf = td_p / "PROTECTED_FINAL.pdf"
            final_pdf.write_bytes(b"ORIGINAL_PASSED_FINAL")
            write_pdf(clean_staged, TestPdfVerificationAndReleaseGate._clean_sheet())

            with mock.patch.object(_pdf_report, "OUT_ROOT", td_p / "reports"):
                rel = release_pdf(
                    clean_staged,
                    final_pdf,
                    make_editable=False,
                    extra_gate_ok=False,
                    gate_a_report={"ok": False, "result": "FAILED", "faults": [{"rule": "BEND-01"}]},
                )
                self.assertFalse(rel["released"])
                self.assertTrue(rel["gate_b_ok"])
                self.assertFalse(rel["gate_a_ok"])
                self.assertEqual(rel["result"], "FAILED")
                self.assertIsNotNone(rel["draft_pdf"])
                self.assertTrue(Path(rel["draft_pdf"]).exists())
                # Existing _FINAL must remain 100% untouched!
                self.assertEqual(final_pdf.read_bytes(), b"ORIGINAL_PASSED_FINAL")

    def test_drawing_settings_decimals_title_block_view_scale_gate_and_nesting_export(self):
        from drawing_harness.completeness import evaluate_sheet_completeness
        from drawing_harness.nesting_export import export_nesting_and_cut_list
        from drawing_harness.part_classifier import normalize_pt_label
        from drawing_harness.part_rules import DrawingSettings, EmittedSheetLedger, PartGeometryFacts

        # 1. DrawingSettings decimals modes ("auto", 0, 1, 2) & TitleBlockMetadata pre-wiring
        s_auto = DrawingSettings()
        self.assertEqual(s_auto.resolve_decimals(100.0), 0)
        self.assertEqual(s_auto.resolve_decimals(1080.5), 1)
        s_fixed = DrawingSettings.from_dict({
            "decimals": "2",
            "master_bom_mode": "flat_parts",
            "shaded_dpi": 600,
            "title_block": {"dept": "Engenharia", "rev": "A", "material_grade": "S235JR"},
        })
        self.assertEqual(s_fixed.resolve_decimals(100.0), 2)
        self.assertEqual(s_fixed.title_block.dept, "Engenharia")
        self.assertEqual(s_fixed.title_block.rev, "A")
        self.assertEqual(normalize_pt_label("Reforco Varao Centro"), "Reforço Varão Centro")

        # 2. Gate A VIEW-SCL-01 catches unlabeled differing-scale secondary views
        f_t1 = PartGeometryFacts(part_id="P1", component_name="P1", rule_type="T1", length_mm=150, width_mm=60, thickness_mm=6)
        l_unlabeled = EmittedSheetLedger(
            sheet_index=2, sheet_name="02_P1", part_id="P1", rule_type="T1",
            views_created=["face", "side", "iso"], unlabeled_diff_scale_views=["iso(1:3)"],
            overall_dims_count=3, table_row_count=1, material_text="Chapa 6 mm", title_block_text="P1\nChapa\nChapa 6 mm",
        )
        self.assertIn("VIEW-SCL-01", {f["rule"] for f in evaluate_sheet_completeness(f_t1, l_unlabeled)})

        # 3. Nesting BOM CSV + Cut List JSON/MD exporter
        with tempfile.TemporaryDirectory() as td:
            res = export_nesting_and_cut_list(
                job_name="TEST_ASM",
                parts=[
                    {"short_id": "T1", "descricao": "Longarina", "qty": 4, "material": "Tubo 60x40x2 mm", "dimensoes": "2000 mm", "rule_type": "T11", "length_mm": 2000.0, "width_mm": 60.0, "miter_angles_deg": [45.0, 45.0]},
                    {"short_id": "C1", "descricao": "Cobertura", "qty": 2, "material": "Chapa 2 mm", "dimensoes": "2800x1000 mm", "rule_type": "T9", "blank_w_mm": 2800.0, "blank_h_mm": 1000.0, "bend_count": 2},
                ],
                purchased_items=[{"short_id": "AC1", "descricao": "Wheel X1", "qty": 8, "material": "Comercial (CMP)", "dimensoes": "-"}],
                out_dir=Path(td),
            )
            self.assertTrue(Path(res["files"]["nesting_bom_csv"]).exists())
            self.assertTrue(Path(res["files"]["cut_list_json"]).exists())
            self.assertTrue(Path(res["files"]["cut_list_md"]).exists())
            self.assertEqual(res["linear_stock"][0]["estimated_bars_6m"], 2)
            self.assertEqual(res["sheet_stock"][0]["estimated_sheets"], 2)
            self.assertEqual(res["commercial_items"][0]["qty"], 8)


if __name__ == "__main__":
    unittest.main()
