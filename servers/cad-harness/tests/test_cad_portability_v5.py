"""Offline unit tests for Spec 017: Cross-PC Portability, SVG Rasterizer Fallback & Doctor CLI."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

SERVER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_ROOT not in sys.path:
    sys.path.insert(0, SERVER_ROOT)

from cad_harness import catalog, runner, sheet_renderer


class TestPathPortability(unittest.TestCase):
    def test_catalog_env_override_and_load_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            custom_cat = os.path.join(tmp, "custom_ferrus.json")
            payload = {
                "items": [
                    {
                        "material": "Tubo 50x50x3 mm",
                        "family": "Tubo",
                        "shape": "SHS",
                        "h_mm": 50.0,
                        "w_mm": 50.0,
                        "t_mm": 3.0,
                        "kg_m": 4.39,
                    }
                ]
            }
            with open(custom_cat, "w", encoding="utf-8") as f:
                json.dump(payload, f)

            with mock.patch.dict(os.environ, {"CAD_HARNESS_CATALOG": custom_cat}):
                self.assertEqual(catalog.resolve_catalog_path(), os.path.abspath(custom_cat))
                items = catalog.load_index()
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["material"], "Tubo 50x50x3 mm")

    def test_catalog_whitespace_env_ignored(self) -> None:
        with mock.patch.dict(os.environ, {"CAD_HARNESS_CATALOG": "   "}):
            resolved = catalog.resolve_catalog_path()
            self.assertTrue(resolved.endswith("ferrus_index.json"))

    def test_exports_and_log_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"CAD_HARNESS_EXPORT_DIR": tmp}
            with mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("FUSION_HARNESS_LOG", None)
                self.assertEqual(runner.resolve_exports_dir(), os.path.abspath(tmp))
                self.assertEqual(runner.resolve_log_path(), os.path.join(os.path.abspath(tmp), "runs.jsonl"))

            with mock.patch.dict(os.environ, {"CAD_HARNESS_EXPORT_DIR": tmp, "FUSION_HARNESS_LOG": ""}):
                self.assertEqual(runner.resolve_log_path(), "")

    def test_resolve_addin_dir_darwin_and_win32(self) -> None:
        mac_dir = runner.resolve_addin_dir(platform="darwin")
        self.assertIn("Autodesk Fusion", mac_dir)
        self.assertTrue(mac_dir.endswith(os.path.join("API", "AddIns")))

        with mock.patch.dict(os.environ, {"APPDATA": r"C:\Users\Test\AppData\Roaming"}):
            win_dir = runner.resolve_addin_dir(platform="win32")
            self.assertIn("Autodesk Fusion 360", win_dir)
            self.assertTrue(win_dir.startswith(r"C:\Users\Test\AppData\Roaming"))


class TestSheetRasterizerFallback(unittest.TestCase):
    def _sample_inputs(self) -> tuple[dict, dict]:
        resolved = {
            "job_name": "portability_test",
            "units": "mm",
            "detail_level": "simplified",
            "global_parameters": [],
            "parts": [
                {
                    "tag": "B1",
                    "name": "Plate_1",
                    "body_name": "Plate_1_Body",
                    "type": "plate",
                    "dims": {"w_mm": 100, "d_mm": 100, "h_mm": 10},
                    "finish": "Steel",
                    "expected_cm3": 100.0,
                    "estimated_kg": 0.785,
                }
            ],
        }
        build_summary = {
            "ok": True,
            "build_elapsed_s": 1.23,
            "report": {"parameter_count": 4, "bodies": {}, "checks": {"Plate_1_Body": {"ok": True}}},
        }
        return resolved, build_summary

    def test_prefers_rsvg_convert(self) -> None:
        with mock.patch.object(sheet_renderer, "_find_rsvg_convert", return_value="/usr/bin/rsvg-convert"):
            info = sheet_renderer.find_svg_rasterizer()
            self.assertEqual(info["kind"], "rsvg-convert")
            self.assertEqual(info["name"], "rsvg-convert")
            self.assertEqual(info["path"], "/usr/bin/rsvg-convert")

    def test_falls_back_to_headless_browser(self) -> None:
        resolved, build_summary = self._sample_inputs()
        with tempfile.TemporaryDirectory() as tmp:
            out_png = os.path.join(tmp, "sheet.png")

            def fake_run(cmd, check=True, stdout=None, stderr=None):
                self.assertIn("--headless", cmd)
                self.assertTrue(any(arg.startswith("--screenshot=") for arg in cmd))
                with open(out_png, "wb") as f:
                    f.write(b"\x89PNG\r\n\x1a\nMOCK")
                return subprocess.CompletedProcess(cmd, 0)

            with (
                mock.patch.object(sheet_renderer, "_find_rsvg_convert", return_value=None),
                mock.patch.object(sheet_renderer, "_find_headless_browser", return_value=("msedge", "/fake/msedge.exe")),
                mock.patch.object(subprocess, "run", side_effect=fake_run),
            ):
                res = sheet_renderer.render_engineering_sheet(resolved, build_summary, out_png)
                self.assertEqual(res["png_path"], os.path.abspath(out_png))
                self.assertEqual(res["renderer"], "headless-msedge")
                self.assertTrue(os.path.isfile(res["svg_path"]))

    def test_browser_failure_degrades_to_svg_only(self) -> None:
        resolved, build_summary = self._sample_inputs()
        with tempfile.TemporaryDirectory() as tmp:
            out_png = os.path.join(tmp, "sheet.png")
            with (
                mock.patch.object(sheet_renderer, "_find_rsvg_convert", return_value=None),
                mock.patch.object(sheet_renderer, "_find_headless_browser", return_value=("chrome", "/fake/chrome")),
                mock.patch.object(subprocess, "run", side_effect=OSError("spawn failed")),
            ):
                res = sheet_renderer.render_engineering_sheet(resolved, build_summary, out_png)
                self.assertIsNone(res["png_path"])
                self.assertIn("svg-only", res["renderer"])
                self.assertTrue(os.path.isfile(res["svg_path"]))

    def test_no_rasterizer_degrades_to_svg_only(self) -> None:
        resolved, build_summary = self._sample_inputs()
        with tempfile.TemporaryDirectory() as tmp:
            out_png = os.path.join(tmp, "sheet.png")
            with (
                mock.patch.object(sheet_renderer, "_find_rsvg_convert", return_value=None),
                mock.patch.object(sheet_renderer, "_find_headless_browser", return_value=None),
            ):
                res = sheet_renderer.render_engineering_sheet(resolved, build_summary, out_png)
                self.assertIsNone(res["png_path"])
                self.assertIn("svg-only", res["renderer"])
                self.assertTrue(os.path.isfile(res["svg_path"]))


class TestDoctorDiagnostics(unittest.TestCase):
    def test_doctor_offline_pass_via_cli(self) -> None:
        for argv in (["--json", "doctor", "--offline"], ["doctor", "--offline", "--json"]):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = runner.main(argv)
            self.assertEqual(rc, 0)
            rep = json.loads(buf.getvalue())
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["offline"])
            names = {c["name"] for c in rep["checks"]}
            self.assertEqual(names, {"python", "uv", "catalog", "rasterizer", "exports_dir", "fusion_addin"})

    def test_doctor_missing_catalog_fails_with_exit_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_cat = os.path.join(tmp, "does_not_exist.json")
            buf = io.StringIO()
            with mock.patch.dict(os.environ, {"CAD_HARNESS_CATALOG": missing_cat}):
                with redirect_stdout(buf):
                    rc = runner.main(["--json", "doctor", "--offline"])
            self.assertEqual(rc, 1)
            rep = json.loads(buf.getvalue())
            self.assertFalse(rep["ok"])
            cat_chk = next(c for c in rep["checks"] if c["name"] == "catalog")
            self.assertFalse(cat_chk["ok"])

    def test_doctor_online_mocked_healthy_and_unreachable(self) -> None:
        with mock.patch.object(runner, "health_check", return_value={"status": "healthy", "server": "MCP"}):
            rep = runner.run_doctor(offline=False)
            self.assertTrue(rep["ok"])
            f_chk = next(c for c in rep["checks"] if c["name"] == "fusion_addin")
            self.assertTrue(f_chk["ok"])

        with mock.patch.object(runner, "health_check", side_effect=OSError("connection refused")):
            rep = runner.run_doctor(offline=False)
            self.assertFalse(rep["ok"])
            f_chk = next(c for c in rep["checks"] if c["name"] == "fusion_addin")
            self.assertFalse(f_chk["ok"])


if __name__ == "__main__":
    unittest.main()
