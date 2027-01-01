"""Offline self-test bundled inside standalone cad-harness package."""
from __future__ import annotations

import json
import os
import sys
import unittest

BUNDLE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BUNDLE_ROOT not in sys.path:
    sys.path.insert(0, BUNDLE_ROOT)

from cad_harness import catalog, runner, validator  # noqa: E402


class TestStandaloneBundle(unittest.TestCase):
    def test_bundled_catalog_loads_without_parent_repo(self) -> None:
        cat_path = catalog.resolve_catalog_path()
        self.assertTrue(os.path.isfile(cat_path))
        self.assertTrue(cat_path.startswith(BUNDLE_ROOT))
        items = catalog.load_index()
        self.assertGreater(len(items), 100)

    def test_sample_spec_validates(self) -> None:
        sample = os.path.join(BUNDLE_ROOT, "examples", "ferrus_parametric_frame.json")
        with open(sample, encoding="utf-8") as f:
            spec = json.load(f)
        summary = validator.validate_summary(spec)
        self.assertTrue(summary["valid"])
        self.assertGreater(summary["part_count"], 0)

    def test_doctor_offline_passes(self) -> None:
        rep = runner.run_doctor(offline=True)
        self.assertTrue(rep["ok"])


if __name__ == "__main__":
    unittest.main()
