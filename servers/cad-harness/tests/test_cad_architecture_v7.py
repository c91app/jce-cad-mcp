"""Offline unit tests for Architecture Deepening (Candidates 1, 2, 3):
- Transport seam (`FakeFusionAdapter` — zero sockets) & Pipeline (`execute_build_spec`, `execute_verify_design`, `execute_detail_design`, `run_doctor`)
- Spec domain (`expr_eval`, `geometry2d`, `validator` custom dim expressions + `TEE` cm fix, `dxf_writer.write_dxf_for_spec`)
- Host Stage 2 audit (`audit.audit_verify_report` WBS, `SHEET` area mass, floor alignment)
- `rsvg-convert` graceful `svg-only` fallback
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SERVER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_ROOT not in sys.path:
    sys.path.insert(0, SERVER_ROOT)

from cad_harness import (
    audit,
    compiler,
    dxf_writer,
    expr_eval,
    geometry2d,
    pipeline,
    sheet_renderer,
    transport,
    validator,
)


def _marked(begin: str, end: str, payload: dict) -> dict:
    return {
        "isError": False,
        "content": [{"type": "text", "text": f"{begin}\n{json.dumps(payload)}\n{end}"}],
    }


class TestTransportAndPipelineSeam(unittest.TestCase):
    def test_build_with_sheet_propagates_verify_failure_into_ok(self) -> None:
        spec = {
            "name": "sheet_fail_prop",
            "units": "mm",
            "parts": [{"tag": "B1", "name": "Plate1", "type": "plate", "w": 100, "d": 100, "h": 10}],
        }
        build_rep = {
            "ok": True,
            "body_count": 1,
            "parameter_count": 4,
            "bodies": {"Plate1_Body": {"volume_cm3": 100.0, "mass_kg": 0.785}},
            "checks": {"Plate1_Body": {"ok": True}},
        }
        verify_rep = {
            "ok": False,
            "interference_count": 1,
            "unconstrained_sketch_count": 0,
            "bodies": [],
            "hygiene_errors": [],
            "wbs_errors": [],
            "warnings": [],
        }
        tx = transport.FakeFusionAdapter(
            script_responses=[
                _marked(compiler.REPORT_BEGIN, compiler.REPORT_END, build_rep),
                _marked(compiler.VERIFY_BEGIN, compiler.VERIFY_END, verify_rep),
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            sheet_png = os.path.join(tmp, "out_sheet.png")
            summary = pipeline.execute_build_spec(
                spec, sheet_path=sheet_png, log_path="", transport=tx
            )
            self.assertFalse(summary["ok"])
            self.assertEqual(summary["stage"], "verify")
            self.assertIsNotNone(summary["sheet"])
            self.assertTrue(os.path.isfile(summary["sheet"]["svg_path"]))
            ops = [c["op"] for c in tx.calls]
            self.assertEqual(ops, ["health", "run_script", "get_screenshot", "health", "run_script"])

    def test_doctor_uses_fake_transport_adapter(self) -> None:
        ok_tx = transport.FakeFusionAdapter(health_response={"status": "healthy", "server": "Fake"})
        rep = pipeline.run_doctor(offline=False, transport=ok_tx)
        self.assertTrue(rep["ok"])

        bad_tx = transport.FakeFusionAdapter(health_response=OSError("refused"))
        rep_bad = pipeline.run_doctor(offline=False, transport=bad_tx)
        self.assertFalse(rep_bad["ok"])

    def test_detail_design_uses_unified_dxf_writer_via_fake_transport(self) -> None:
        detail_rep = {
            "ok": True,
            "document": "FakeDoc",
            "exported_files": [],
            "chamfers": [],
            "warnings": [],
            "errors": [],
            "dxf_specs": [
                {
                    "component": "Baseplate_1",
                    "dxf_spec": {"kind": "plate", "w_mm": 200.0, "d_mm": 200.0, "holes_mm": {"inset_mm": 30.0, "dia_mm": 14.0}},
                }
            ],
        }
        tx = transport.FakeFusionAdapter(
            script_responses=[_marked(compiler.DETAIL_BEGIN, compiler.DETAIL_END, detail_rep)]
        )
        with tempfile.TemporaryDirectory() as tmp:
            summary = pipeline.execute_detail_design(
                release_name="rel_fake", formats=["dxf"], out_dir=tmp, log_path="", transport=tx
            )
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["file_count"], 1)
            self.assertTrue(os.path.isfile(summary["manifest"]))
            self.assertTrue(os.path.isfile(os.path.join(tmp, "dxf", "Baseplate_1.dxf")))


class TestSpecDomainAndFixes(unittest.TestCase):
    def test_expr_eval_and_geometry2d_direct_interfaces(self) -> None:
        env, params = expr_eval.resolve_global_parameters({"a": 100, "b": "a * 2 + 10"}, "mm")
        self.assertEqual(env["b"], 210.0)
        self.assertEqual([p["name"] for p in params], ["a", "b"])

        pts = geometry2d.validate_polygon([[0, 0], [100, 0], [100, 50], [0, 50]], "rect")
        self.assertEqual(abs(geometry2d.polygon_signed_area(pts)), 5000.0)
        self.assertTrue(geometry2d.point_in_polygon((50, 25), pts))
        self.assertFalse(geometry2d.point_in_polygon((150, 25), pts))

    def test_custom_ferrus_dim_expressions_and_tee_cm_no_double_conversion(self) -> None:
        spec = {
            "name": "custom_expr_tee",
            "units": "cm",
            "parameters": {"h_tee": 5, "wall_t": 0.6, "beam_l": 100},
            "parts": [
                {
                    "tag": "T1",
                    "name": "Tee_Beam",
                    "type": "ferrus_profile",
                    "shape": "TEE",
                    "h": "h_tee",
                    "t": "wall_t",
                    "length": "beam_l",
                }
            ],
        }
        resolved = validator.resolve_and_validate_spec(spec)
        part = resolved["parts"][0]
        # 5 cm -> 50 mm (NOT 500 mm from double _to_mm!)
        self.assertEqual(part["dims"]["h_mm"], 50.0)
        self.assertEqual(part["dims"]["w_mm"], 50.0)
        self.assertEqual(part["dims"]["t_mm"], 6.0)
        self.assertEqual(part["param_exprs"]["H"], "h_tee")
        self.assertEqual(part["param_exprs"]["T"], "wall_t")

    def test_write_dxf_for_spec_unified_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            entry = dxf_writer.write_dxf_for_spec(
                {"kind": "sheet_metal_bend", "l1_mm": 60, "l2_mm": 40, "t_mm": 3, "r_in_mm": 3, "width_mm": 80},
                tmp,
                "Bracket1",
                "Bracket1",
                k_factor=0.44,
            )
            self.assertIsNotNone(entry)
            self.assertEqual(entry["type"], "dxf_kfactor_flat_pattern")
            self.assertTrue(os.path.isfile(entry["path"]))


class TestHostStage2Audit(unittest.TestCase):
    def test_host_audit_wbs_sheet_area_mass_and_floor_alignment(self) -> None:
        raw_report = {
            "ok": True,
            "interference_count": 0,
            "unconstrained_sketch_count": 0,
            "bodies": [
                {
                    "occurrence": "BadName:1",
                    "component": "BadName",
                    "body": "BadName_Body",
                    "world_bbox_min_cm": [0.0, -0.5, 0.0],
                    "world_bbox_max_cm": [10.0, 10.0, 10.0],
                },
                {
                    "occurrence": "VP1_AA101_CH:1",
                    "component": "VP1_AA101_CH",
                    "body": "VP1_AA101_CH_Body",
                    "world_bbox_min_cm": [0.0, 0.0, 0.0],
                    "world_bbox_max_cm": [400.0, 0.2, 300.0],
                },
            ],
            "occurrence_meta": [
                {
                    "occurrence": "VP1_AA101_CH:1",
                    "sku": "Chapa 2mm",
                    "shape": "SHEET",
                    "finish": "Galv",
                    "kg_m": 15.7,
                    "length_mm": 4000.0,
                    "width_mm": 3000.0,
                    "actual_kg": 188.4,
                }
            ],
            "hygiene_errors": [],
            "wbs_errors": [],
            "warnings": [],
        }
        audited = audit.audit_verify_report(raw_report, wbs_check=True)
        # WBS rejects BadName, accepts VP1_AA101_CH
        self.assertEqual(audited["wbs_errors"], ["wbs_invalid:BadName"])
        self.assertFalse(audited["ok"])
        # Floor check flags BadName sinking to -0.5 cm
        self.assertEqual(len(audited["floor_issues"]), 1)
        self.assertEqual(audited["floor_issues"][0]["occurrence"], "BadName:1")
        # SHEET area mass = 15.7 * 4m * 3m = 188.4 kg -> 0.0% delta (ok!)
        self.assertEqual(len(audited["mass_checks"]), 1)
        self.assertEqual(audited["mass_checks"][0]["expected_kg"], 188.4)
        self.assertEqual(audited["mass_checks"][0]["status"], "ok")


class TestRasterizerResilience(unittest.TestCase):
    def test_rsvg_convert_failure_degrades_to_svg_only(self) -> None:
        resolved = {
            "job_name": "rsvg_fail",
            "units": "mm",
            "detail_level": "simplified",
            "global_parameters": [],
            "parts": [],
        }
        build_summary = {"ok": True, "build_elapsed_s": 0.5, "report": {"parameter_count": 0, "bodies": {}, "checks": {}}}
        with tempfile.TemporaryDirectory() as tmp:
            out_png = os.path.join(tmp, "sheet.png")
            with (
                mock.patch.object(sheet_renderer, "_find_rsvg_convert", return_value="/fake/rsvg-convert"),
                mock.patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, "rsvg-convert")),
            ):
                res = sheet_renderer.render_engineering_sheet(resolved, build_summary, out_png)
                self.assertIsNone(res["png_path"])
                self.assertIn("svg-only", res["renderer"])
                self.assertTrue(os.path.isfile(res["svg_path"]))


if __name__ == "__main__":
    unittest.main()
