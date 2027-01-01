"""Structured results, per-call logging, offline doctor and the release backup."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _bootstrap
from pdfmake import Sheet, write

from drawing_harness import doctor, envelope, runner
from drawing_harness.pdfcheck import report


class TestEnvelope(unittest.TestCase):
    def test_result_and_error_are_structured_and_logged(self):
        def boom():
            raise ValueError("nope")

        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "runs.jsonl"
            good = envelope.run_tool("t", lambda: {"final_pdf": "a.pdf"}, log_path=log)
            bad = envelope.run_tool("t", boom, logged_by_core=True, log_path=log)
            lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        for out in (good, bad):
            self.assertTrue({"ok", "warnings", "artifacts", "timings"} <= set(out))
        self.assertEqual(good["artifacts"], ["a.pdf"])
        self.assertFalse(bad["ok"])
        self.assertEqual([line["ok"] for line in lines], [True, False])


class TestDoctor(unittest.TestCase):
    def test_offline_passes_without_cad_or_optional_tools(self):
        with mock.patch.object(doctor.shutil, "which", return_value=None):
            res = doctor.run_doctor(offline=True)
        self.assertTrue(res["ok"], res["checks"])
        self.assertTrue(res["warnings"])


class TestReleaseBackup(unittest.TestCase):
    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_replaced_final_pdf_is_kept_as_backup(self):
        sheet = Sheet().border().table([("001", "1", "Chapa", "Chapa 8 mm", "58x28 mm")])
        sheet.line(50, 60, 108, 60, 0.5).text(74, 55, "58").text(120, 80, "28")
        with tempfile.TemporaryDirectory() as td, mock.patch.object(report, "OUT_ROOT", Path(td) / "reports"):
            staged, final = write(Path(td) / "staged.pdf", sheet), Path(td) / "part.pdf"
            final.write_bytes(b"PREVIOUS")
            rel = runner.execute_release_drawing(staged, final, make_editable=False, log_path=None)
            self.assertTrue(rel["released"])
            self.assertEqual((Path(td) / "part_BACKUP.pdf").read_bytes(), b"PREVIOUS")


if __name__ == "__main__":
    unittest.main()
