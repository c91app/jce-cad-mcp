"""Live SolidCraft runs on the synthetic parts. Skipped without `solidcraft-cli` and Poppler.

These open documents in SolidCraft: set DRAWING_HARNESS_LIVE_TESTS=1 to run them.
"""

import _bootstrap  # noqa: F401  (sys.path + temp export dir)
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from drawing_harness.sc_helpers import resolve_solidcraft_cli

ROOT = _bootstrap.ROOT
FIXTURES = ROOT / "tests" / "fixtures" / "drawing_synth"


def _has_cli() -> bool:
    cli = resolve_solidcraft_cli()
    return cli is not None and Path(cli).is_file()


@unittest.skipUnless(
    os.environ.get("DRAWING_HARNESS_LIVE_TESTS") == "1" and _has_cli() and _bootstrap.HAS_POPPLER,
    "set DRAWING_HARNESS_LIVE_TESTS=1 with solidcraft-cli and Poppler installed",
)
class SyntheticPartLiveTests(unittest.TestCase):
    def _run(self, name: str) -> tuple[dict, dict]:
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, str(ROOT / "bin" / "drawing_harness.py"), "assembly-2d",
                 str(FIXTURES / f"{name}.step"), "--out-dir", tmp],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=300,
            )
            self.assertTrue(proc.stdout.strip(), proc.stderr)
            summary = json.loads(proc.stdout[proc.stdout.index("{"):])
            perf = json.loads((Path(tmp) / "perf_log.json").read_text(encoding="utf-8"))
        return summary, perf

    def _assert_clean(self, name: str, holes: int | None = None) -> None:
        summary, perf = self._run(name)
        self.assertEqual((summary["gate_a_fails"], summary["fail_count"]), (0, 0), summary)
        if holes is not None:
            self.assertEqual(perf["parts"][0]["geometry"]["hole_count"], holes)

    def test_bent_channel_with_split_circle_holes(self) -> None:
        self._assert_clean("ZZ1_CN010_CH_Calha", holes=2)

    def test_tube_drilled_on_two_walls(self) -> None:
        self._assert_clean("ZZ1_CN011_TU_Tubo")

    def test_tube_with_detail_and_side_views(self) -> None:
        self._assert_clean("ZZ1_CN012_TU_Detalhe")

    def test_bent_sheet_holes_on_web_and_flange(self) -> None:
        self._assert_clean("ZZ1_CN013_CH_Aba", holes=3)

    @unittest.expectedFailure  # open: two stacked vertical "20" cut-out dimensions collide (TXT-01)
    def test_tube_with_stacked_cutout_dimensions(self) -> None:
        self._assert_clean("ZZ1_CN014_TU_Rasgos")

    def test_short_tube(self) -> None:
        self._assert_clean("ZZ1_CN015_TU_Curto")


if __name__ == "__main__":
    unittest.main()
