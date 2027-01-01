"""Every automatic rule must catch its faulty example and accept the correct one."""

from __future__ import annotations

import _bootstrap  # noqa: F401  (sys.path + temp export dir)

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from drawing_harness.pdfcheck import __main__ as cli
from drawing_harness.pdfcheck import editable, pdfread, report
from drawing_harness.pdfcheck.checks import CHECKS
from pdfmake import Sheet, write

ROW = ("001", "1", "Chapa", "Chapa 8 mm", "58x28 mm")


def good() -> Sheet:
    s = Sheet().border().table([ROW])
    s.line(50, 60, 108, 60, 0.5).text(74, 55, "58").text(120, 80, "28")
    return s


class HarnessTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(report, "OUT_ROOT", self.dir / "reports")
        patch.start()
        self.addCleanup(patch.stop)

    def check(self, *sheets: Sheet, name: str = "set.pdf", rules: dict | None = None) -> dict:
        return report.check(write(self.dir / name, *sheets), rules)

    def rules_hit(self, *sheets: Sheet) -> set[str]:
        return {f["rule"] for f in self.check(*sheets)["faults"]}

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_correct_sheet_passes(self) -> None:
        result = self.check(good())
        self.assertEqual((result["result"], result["faults"], result["problems"]), (report.PASSED, [], []))

    def test_every_automatic_rule_has_a_check(self) -> None:
        rules = report.load_rules()["rule"]
        ids = [r["id"] for r in rules]
        self.assertEqual(len(ids), len(set(ids)))
        for rule in rules:
            if rule["level"] != "eye":
                self.assertIn(rule["check"], CHECKS, rule["id"])

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_text_rules(self) -> None:
        cases = {
            "OUT-01": "ID a8a2625a556b | Unsigned",
            "DIM-02": "3× 20×45°",
            "DIM-03": "18,3",
            "SCL-01": "2:1",
            "DIM-04": "2× Ø13",
        }
        for rule, text in cases.items():
            with self.subTest(rule):
                self.assertIn(rule, self.rules_hit(good().text(40, 100, text)))
        self.assertEqual(self.rules_hit(good().text(40, 100, "20×45°").text(40, 110, "1:35")
                                        .text(40, 120, "18.3").text(40, 130, "Ø12")), set())

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_text_on_line(self) -> None:
        self.assertIn("TXT-01", self.rules_hit(good().line(30, 99, 80, 99).text(40, 100, "B1 DOWN 90")))
        self.assertNotIn("TXT-01", self.rules_hit(good().line(30, 102, 80, 102).text(40, 100, "B1 DOWN")))

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_text_on_text(self) -> None:
        self.assertIn("TXT-03", self.rules_hit(good().text(40, 100, "27.5").text(42, 100, "45")))
        self.assertNotIn("TXT-03", self.rules_hit(good().text(40, 100, "27.5").text(40, 108, "45")))

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_breaks_per_view(self) -> None:
        def view(breaks: int) -> Sheet:
            sheet = good()
            for n in range(breaks):
                sheet.zigzag(60 + 20 * n, 150, 165).zigzag(64 + 20 * n, 150, 165)
            return sheet

        self.assertIn("BRK-01", self.rules_hit(view(3)))
        self.assertNotIn("BRK-01", self.rules_hit(view(2)))

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_number_clear_of_part(self) -> None:
        def part() -> Sheet:
            sheet = good()
            for a in ((60, 100, 120, 100), (120, 100, 120, 140), (120, 140, 60, 140), (60, 140, 60, 100)):
                sheet.line(*a, width=0.5)
            return sheet

        self.assertIn("TXT-04", self.rules_hit(part().text(85, 122, "13")))   # inside the part
        self.assertIn("TXT-04", self.rules_hit(part().text(85, 142.8, "13")))  # hugging the outline
        self.assertNotIn("TXT-04", self.rules_hit(part().text(85, 148, "13")))

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_number_that_is_not_a_dimension(self) -> None:
        listing = good().text(70, 40, "2").text(90, 40, "ZZ1_Calha").text(150, 40, "Aco S235JR")
        for y in (37, 43):
            listing.line(60, y, 190, y, 0.5)
        self.assertNotIn("TXT-04", self.rules_hit(listing))                  # parts list row
        balloon = good().circle(100, 120, 4).text(99, 121, "3")
        self.assertNotIn("TXT-04", self.rules_hit(balloon.line(95, 120.5, 96, 120.5, 0.5)))
        self.assertNotIn("TXT-04", self.rules_hit(good().line(60, 122, 120, 122, 0.5).text(85, 122, "B1 DOWN 90° R4")))
        self.assertNotIn("TXT-04", self.rules_hit(good().line(100, 7, 100, 3, 0.5).text(100, 6, "5")))

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_number_in_a_round_opening(self) -> None:
        ring = good().circle(110, 120, 40, width=0.5).circle(110, 120, 30, width=0.5)
        self.assertNotIn("TXT-04", self.rules_hit(ring.text(108, 110, "450")))  # in the bore: empty space
        ring = good().circle(110, 120, 40, width=0.5).circle(110, 120, 30, width=0.5)
        self.assertIn("TXT-04", self.rules_hit(ring.text(108, 86, "450")))      # on the ring itself
        self.assertIn("TXT-04", self.rules_hit(good().circle(110, 120, 40, width=0.5).text(108, 110, "450")))

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_view_clear_of_table(self) -> None:
        self.assertIn("LAY-01", self.rules_hit(good().line(120, 226, 150, 226, 0.5)))
        self.assertNotIn("LAY-01", self.rules_hit(good().line(120, 215, 150, 215, 0.5)))

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_one_label_is_one_fault(self) -> None:
        faults = self.check(good().line(30, 99, 90, 99).text(40, 100, "B1 DOWN 90 R4"))["faults"]
        self.assertEqual(len([f for f in faults if f["rule"] == "TXT-01"]), 1)

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_balloon(self) -> None:
        def balloon() -> Sheet:
            return good().circle(150, 120, 5).text(149, 121.5, "4")

        self.assertNotIn("BAL-01", self.rules_hit(balloon()))
        self.assertIn("BAL-01", self.rules_hit(balloon().line(130, 123, 170, 123)))

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_tube_radius(self) -> None:
        def tube(label: str) -> Sheet:
            s = Sheet().border().table([("005", "1", "Tubo", "Tubo 60x30x3 mm", "450 mm")])
            return s.line(50, 60, 108, 60, 0.5).text(74, 55, "450").text(40, 100, label)

        self.assertIn("DIM-01", self.rules_hit(tube("4× R3")))
        self.assertNotIn("DIM-01", self.rules_hit(tube("R225")))

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_table_size(self) -> None:
        def sheet(second: str) -> Sheet:
            s = Sheet().border().table([("004", "4", "Chapa", "Chapa 6 mm", "127x50 mm")])
            return s.line(50, 60, 108, 60, 0.5).text(74, 55, "127").text(120, 80, second)

        self.assertIn("TAB-01", self.rules_hit(sheet("60")))
        self.assertNotIn("TAB-01", self.rules_hit(sheet("50")))
        self.assertNotIn("TAB-01", self.rules_hit(sheet("49.75")))

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_slanted_number_is_one_number(self) -> None:
        s = good()
        s.ops.append("BT /F1 9 Tf 0.866 0.5 -0.5 0.866 200 600 Tm (127) Tj ET")
        page = pdfread.read(write(self.dir / "slant.pdf", s))[0]
        self.assertIn("127", [r.text for r in page.runs])

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_extension_line(self) -> None:
        def sheet(top: float, bottom: float) -> Sheet:
            s = good().line(100, 100, 100, 140).line(60, 130, 100, 130).arrow(100, 130, 1)
            return s.line(90, top, 110, top, 0.5).line(90, bottom, 110, bottom, 0.5)

        self.assertIn("EXT-01", self.rules_hit(sheet(110, 120)))
        self.assertNotIn("EXT-01", self.rules_hit(sheet(145, 150)))

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_sheet_order(self) -> None:
        def sheet(label: str) -> Sheet:
            return good().text(185, 260, label)

        self.assertNotIn("OUT-02", self.rules_hit(sheet("1/2"), sheet("2/2")))
        self.assertIn("OUT-02", self.rules_hit(sheet("2/2"), sheet("1/2")))
        self.assertIn("OUT-02", self.rules_hit(sheet("1/3"), sheet("2/3")))

    def test_unreadable_never_passes(self) -> None:
        self.assertEqual(self.check(good(), Sheet())["result"], report.UNCHECKED)
        broken = self.dir / "broken.pdf"
        broken.write_bytes(b"not a pdf")
        self.assertEqual(report.check(broken)["result"], report.UNCHECKED)

    def test_broken_rule_never_passes(self) -> None:
        rules = {"rule": [{"id": "X-01", "level": "fail", "check": "missing", "sentence": "x"}]}
        self.assertEqual(self.check(good(), rules=rules)["result"], report.UNCHECKED)

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_exception_applies_to_one_sheet_and_unused_is_listed(self) -> None:
        rules = report.load_rules()
        rules["exception"] = [
            {"rule": "DIM-03", "set": "set", "sheet": 1, "reason": "accepted"},
            {"rule": "TXT-01", "set": "set", "sheet": 1, "reason": "stale"},
        ]
        result = self.check(good().text(40, 100, "18,3"), good().text(40, 100, "18,3"), rules=rules)
        self.assertEqual([bool(f["excepted"]) for f in result["faults"]], [True, False])
        self.assertEqual([e["rule"] for e in result["unused_exceptions"]], ["TXT-01"])

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_marked_picture(self) -> None:
        pdf = write(self.dir / "set.pdf", good().text(40, 100, "18,3"))
        _, folder = report.run(pdf)
        self.assertEqual((folder / "sheet_01.png").read_bytes()[:4], b"\x89PNG")

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_export_keeps_good_file_and_status_goes_stale(self) -> None:
        final = self.dir / "set.pdf"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.export(write(self.dir / "new.pdf", good()), final), 0)
            kept = final.read_bytes()
            self.assertEqual(cli.status(final), 0)
            self.assertEqual(cli.export(write(self.dir / "bad.pdf", good().text(40, 100, "18,3")), final), 1)
            self.assertEqual(final.read_bytes(), kept)
            self.assertTrue(cli.draft_path(final).exists())
            self.assertEqual(cli.export(write(self.dir / "new.pdf", good()), final), 0)
            self.assertFalse(cli.draft_path(final).exists())
            write(final, good().text(40, 100, "7"))
            self.assertEqual(cli.status(final), 1)

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_editable_fields_and_edit_is_listed(self) -> None:
        source = write(self.dir / "set.pdf", good())
        out = self.dir / "edit.pdf"
        self.assertGreaterEqual(editable.make_editable(source, out), 6)
        names = [f["value"] for f in pdfread.fields(out)]
        self.assertIn("Chapa 8 mm", names)
        self.assertNotIn("74", names)
        self.assertEqual(report.check(out)["edits"], [])
        data = out.read_bytes()
        old = editable._hex("Chapa 8 mm")
        at = data.index(b"/V " + old) + 3
        out.write_bytes(data[:at] + editable._hex("Chapa 6 mm") + data[at + len(old):])
        self.assertEqual(report.check(out)["edits"], [{"sheet": 1, "old": "Chapa 8 mm", "new": "Chapa 6 mm"}])


if __name__ == "__main__":
    unittest.main()
