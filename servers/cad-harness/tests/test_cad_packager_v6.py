"""Offline end-to-end tests for Spec 018: Standalone CAD Harness Bundle & Antigravity Plugin."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout

SERVER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_ROOT not in sys.path:
    sys.path.insert(0, SERVER_ROOT)

from cad_harness import packager, runner


class TestStandalonePackager(unittest.TestCase):
    def test_build_bundle_and_run_isolated_doctor_and_validate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "cad-harness")
            res = packager.build_standalone_bundle(out_dir=out_dir, version="1.2.3", make_zip=True)
            self.assertTrue(res["ok"], f"Leak violations: {res['leak_violations']}")
            self.assertEqual(res["leak_violations"], [])
            self.assertEqual(res["version"], "1.2.3")
            self.assertGreater(res["catalog_sku_count"], 700)
            self.assertTrue(res["zip_path"] and os.path.isfile(res["zip_path"]))

            # Verify Antigravity plugin.json schema (strictly allowed top-level keys)
            with open(os.path.join(out_dir, "plugin.json"), encoding="utf-8") as f:
                pjson = json.load(f)
            self.assertTrue(set(pjson.keys()).issubset(packager.ALLOWED_PLUGIN_JSON_KEYS))
            self.assertEqual(pjson["name"], "cad-harness")
            self.assertEqual(pjson["version"], "1.2.3")
            self.assertEqual(len(pjson["suggestedPrompts"]), 3)

            # Verify portable mcp_config.json uses prefixed server name and relative path
            with open(os.path.join(out_dir, "mcp_config.json"), encoding="utf-8") as f:
                mcfg = json.load(f)
            self.assertIn("cad-harness-fusion", mcfg["mcpServers"])
            self.assertEqual(mcfg["mcpServers"]["cad-harness-fusion"]["args"], ["run", "bin/fusion_harness_mcp.py"])

            # Verify zip hygiene (no caches, no fusion.db, valid relative entries)
            with zipfile.ZipFile(res["zip_path"], "r") as zf:
                names = zf.namelist()
                self.assertIn("cad-harness/plugin.json", names)
                self.assertIn("cad-harness/data/ferrus_index.json", names)
                self.assertIn("cad-harness/bin/fusion_harness_mcp.py", names)
                for n in names:
                    self.assertNotIn("__pycache__", n)
                    self.assertNotIn("fusion.db", n)
                    self.assertFalse(n.endswith(".pyc"))

            # Execute standalone CLI from completely isolated CWD (no fusion-db on PYTHONPATH)
            env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "CAD_HARNESS_CATALOG", "CAD_HARNESS_EXPORT_DIR")}
            doc_proc = subprocess.run(
                [sys.executable, os.path.join(out_dir, "bin", "fusion_harness.py"), "doctor", "--offline", "--json"],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(doc_proc.returncode, 0, doc_proc.stderr + doc_proc.stdout)
            doc_rep = json.loads(doc_proc.stdout)
            self.assertTrue(doc_rep["ok"])
            self.assertTrue(os.path.realpath(doc_rep["paths"]["catalog"]).startswith(os.path.realpath(out_dir)))
            self.assertTrue(os.path.realpath(doc_rep["paths"]["exports_dir"]).startswith(os.path.realpath(out_dir)))

            # Execute bundled standalone unittest suite inside the isolated bundle
            test_proc = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                cwd=out_dir,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(test_proc.returncode, 0, test_proc.stderr + test_proc.stdout)

    def test_install_plugin_helper_wires_local_mcp_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = os.path.join(tmp, "dist", "cad-harness")
            plugins_root = os.path.join(tmp, "fake_plugins")
            res = packager.build_standalone_bundle(out_dir=bundle_dir, make_zip=False)
            self.assertTrue(res["ok"])

            proc = subprocess.run(
                [sys.executable, os.path.join(bundle_dir, "scripts", "install_plugin.py"), "--target-dir", plugins_root],
                cwd=tmp,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            installed_dir = os.path.join(plugins_root, "cad-harness")
            self.assertTrue(os.path.isfile(os.path.join(installed_dir, "plugin.json")))
            with open(os.path.join(installed_dir, "mcp_config.json"), encoding="utf-8") as f:
                mcfg = json.load(f)
            mcp_arg = mcfg["mcpServers"]["cad-harness-fusion"]["args"][1]
            self.assertTrue(os.path.isabs(mcp_arg))
            self.assertTrue(os.path.isfile(mcp_arg))

    def test_cli_package_subcommand_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "cad-harness")
            for _ in range(2):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = runner.main(["package", "--out", out_dir, "--zip", "--json"])
                self.assertEqual(rc, 0)
                rep = json.loads(buf.getvalue())
                self.assertTrue(rep["ok"])
                self.assertEqual(rep["leak_violations"], [])

    def test_refuses_output_that_overlaps_the_source(self) -> None:
        root = packager._catalog.BUNDLE_ROOT
        for bad in (root, os.path.dirname(root), os.path.join(root, "data")):
            with self.assertRaises(ValueError):
                packager.build_standalone_bundle(out_dir=bad)
        self.assertTrue(os.path.isfile(os.path.join(root, "data", "ferrus_index.json")))


if __name__ == "__main__":
    unittest.main()
