"""Release gates, opt-in read-only BOM lookup, Fusion benchmark guard and the 5-column table."""
from __future__ import annotations

import _bootstrap  # noqa: F401  (sys.path + temp export dir)

import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = _bootstrap.ROOT

from drawing_harness.pdfcheck import report as _pdf_report
from pdfmake import Sheet, write as write_pdf
from drawing_harness import benchmark_fusion, models, runner

_spec = importlib.util.spec_from_file_location("drawing_harness_cli", _bootstrap.ROOT / "bin" / "drawing_harness.py")
drawing_harness_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(drawing_harness_cli)


def _clean_sheet() -> Sheet:
    s = Sheet().border().table([("001", "1", "Chapa", "Chapa 8 mm", "58x28 mm")])
    s.line(50, 60, 108, 60, 0.5).text(74, 55, "58").text(120, 80, "28")
    return s


class TestDualGateReleaseRunner(unittest.TestCase):
    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_execute_release_drawing_blocks_promotion_when_gate_a_fails_and_preserves_final(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            staged = td_p / "part_staged.pdf"
            final_pdf = td_p / "PART_FINAL.pdf"
            log_file = td_p / "runs.jsonl"
            write_pdf(staged, _clean_sheet())
            final_pdf.write_bytes(b"PRIOR_APPROVED_FINAL")

            gate_a = {
                "ok": False,
                "result": "FAILED",
                "fail_count": 1,
                "faults": [{"rule": "BEND-01", "message": "Missing flat pattern"}],
            }

            with mock.patch.object(_pdf_report, "OUT_ROOT", td_p / "reports"):
                rel = runner.execute_release_drawing(
                    staged,
                    final_pdf,
                    make_editable=False,
                    extra_gate_ok=False,
                    gate_a_report=gate_a,
                    log_path=log_file,
                )

            self.assertFalse(rel["released"])
            self.assertFalse(rel["gate_a_ok"])
            self.assertTrue(rel["gate_b_ok"])
            self.assertEqual(rel["result"], "FAILED")
            self.assertIsNone(rel["final_pdf"])
            self.assertIsNotNone(rel["draft_pdf"])
            self.assertTrue(Path(rel["draft_pdf"]).exists())
            self.assertEqual(final_pdf.read_bytes(), b"PRIOR_APPROVED_FINAL")

            saved_gate_a = Path(rel["report_dir"]) / "gate_a_report.json"
            self.assertTrue(saved_gate_a.exists())
            self.assertEqual(json.loads(saved_gate_a.read_text(encoding="utf-8")), gate_a)


class TestSuppliedFailedGateAReportBlocks(unittest.TestCase):
    """`extra_gate_ok` left at its default must not override a failed Gate A report."""

    REPORT = {"ok": False, "result": "FAILED", "fail_count": 1, "faults": [{"rule": "HOLE-01"}]}

    def _release(self, call):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            staged, final_pdf = td_p / "part_staged.pdf", td_p / "PART_FINAL.pdf"
            write_pdf(staged, _clean_sheet())
            final_pdf.write_bytes(b"PRIOR_APPROVED_FINAL")
            with mock.patch.object(_pdf_report, "OUT_ROOT", td_p / "reports"):
                out = call(td_p, staged, final_pdf)
            return out, final_pdf.read_bytes()

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_runner_blocks_on_a_failed_report_alone(self):
        rel, final = self._release(
            lambda td, staged, dst: runner.execute_release_drawing(
                staged, dst, make_editable=False, gate_a_report=self.REPORT, log_path=td / "runs.jsonl"
            )
        )
        self.assertEqual((rel["released"], rel["gate_a_ok"], rel["result"]), (False, False, "FAILED"))
        self.assertEqual(final, b"PRIOR_APPROVED_FINAL")

    def _cli(self, report: dict) -> tuple[int, bytes]:
        def call(td, staged, dst):
            report_file = td / "gate_a.json"
            report_file.write_text(json.dumps(report), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                return drawing_harness_cli.main([
                    "--log", str(td / "runs.jsonl"), "release", str(staged), str(dst),
                    "--no-editable", "--gate-a-report", str(report_file),
                ])
        return self._release(call)

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_cli_release_gate_a_report_flag(self):
        self.assertEqual(self._cli(self.REPORT), (1, b"PRIOR_APPROVED_FINAL"))
        code, final = self._cli({"ok": True, "result": "PASSED", "fail_count": 0, "faults": []})
        self.assertEqual(code, 0)
        self.assertNotEqual(final, b"PRIOR_APPROVED_FINAL")


class TestReadOnlyBomLookup(unittest.TestCase):
    def test_lookup_is_off_without_a_configured_database(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DRAWING_HARNESS_BOM_DB", None)
            self.assertEqual(runner.load_bom_rows_readonly("ZZ2"), [])

    def test_queries_v_variant_flat_bom_and_normalizes_rows(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "bom.sqlite"
            self.assertEqual(runner.load_bom_rows_readonly("ZZ2", db_path=db_path), [])
            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                conn.execute(
                    "CREATE TABLE v_variant_flat_bom (product_code, variant_code, wbs_id, short_id, "
                    "descricao, material, dimensoes, qty)"
                )
                conn.executemany(
                    "INSERT INTO v_variant_flat_bom VALUES ('ZZ2', 'STD', ?, ?, ?, ?, ?, ?)",
                    [
                        ("ZZ2_FR001_TU", "FR001", "Coluna", "Tubo 100x100x4 mm", "1000,5", 4),
                        ("ZZ2_FR004_CH", "FR004", "Placa Base", "Chapa 10 mm", "250x250x10", 2),
                    ],
                )
                conn.commit()

            with mock.patch.dict(os.environ, {"DRAWING_HARNESS_BOM_DB": str(db_path)}):
                rows = runner.load_bom_rows_readonly("ZZ2")
            self.assertEqual(len(models.validate_bom_rows(rows)), 2)
            by_id = {r["id"]: r for r in rows}
            self.assertEqual(by_id["ZZ2_FR001_TU"]["descricao"], "Coluna")
            self.assertEqual(by_id["ZZ2_FR001_TU"]["dimensoes"], "1000.5")
            self.assertEqual(by_id["ZZ2_FR001_TU"]["qtd"], 4)
            self.assertEqual(by_id["ZZ2_FR004_CH"]["qtd"], 2)


class TestBenchmarkFusionGateAGuard(unittest.TestCase):
    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_benchmark_fusion_writes_draft_when_gate_a_fails_and_promotes_when_both_gates_pass(self):
        req = {
            "source": {
                "source_kind": "fusion",
                "name": "ZZ2_BENCH_TEST",
                "fusion_doc_ref": "ZZ2_BENCH_TEST",
                "size_mm": [200.0, 100.0, 10.0],
            },
            "backend": "fusion",
            "export_formats": ["pdf"],
        }
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            staged = td_p / "ZZ2_BENCH_TEST_staged.pdf"
            final_pdf = td_p / "ZZ2_BENCH_TEST_FINAL.pdf"
            write_pdf(staged, _clean_sheet())
            final_pdf.write_bytes(b"APPROVED_FINAL_DO_NOT_OVERWRITE")

            def _fake_build_fail_gate_a(plan, **kwargs):
                return {
                    "ok": True,
                    "backend": "fusion",
                    "dry_run": False,
                    "job_name": plan["job_name"],
                    "plan_id": plan["plan_id"],
                    "staged_pdf": str(staged),
                    "sheet_count": 1,
                    "drawing_doc_name": "ZZ2_BENCH_TEST Drawing",
                    "fusion_timings_s": {"create_s": 1.0, "views_s": 0.5, "table_s": 0.2, "export_s": 0.3},
                    "gate_a": {
                        "ok": False,
                        "result": "FAILED",
                        "fail_count": 1,
                        "warn_count": 0,
                        "faults": [{"rule": "DIM-01", "message": "No overall dims placed"}],
                    },
                    "error": None,
                }

            def _fake_build_pass_gate_a(plan, **kwargs):
                out = _fake_build_fail_gate_a(plan, **kwargs)
                out["gate_a"] = {"ok": True, "result": "PASSED", "fail_count": 0, "warn_count": 0, "faults": []}
                return out

            bench_json = td_p / "bench.json"
            bench_md = td_p / "bench.md"
            plan_file = td_p / "plan.json"

            real_plan = runner.execute_plan_drawing
            real_verify = runner.execute_verify_drawing
            real_release = runner.execute_release_drawing

            with (
                mock.patch.object(_pdf_report, "OUT_ROOT", td_p / "reports"),
                mock.patch.object(
                    runner,
                    "execute_plan_drawing",
                    side_effect=lambda r, **kw: real_plan(r, out_path=plan_file, log_path=td_p / "runs.jsonl"),
                ),
                mock.patch.object(
                    runner,
                    "execute_verify_drawing",
                    side_effect=lambda p, **kw: real_verify(p, log_path=td_p / "runs.jsonl"),
                ),
                mock.patch.object(
                    runner,
                    "execute_release_drawing",
                    side_effect=lambda s, f, **kw: real_release(s, f, log_path=td_p / "runs.jsonl", **kw),
                ),
            ):
                with mock.patch.object(runner, "execute_build_drawing", side_effect=_fake_build_fail_gate_a):
                    res_fail = benchmark_fusion.benchmark_fusion_drawing(
                        req, dry_run=False, bench_json=bench_json, bench_md=bench_md
                    )
                self.assertFalse(res_fail["entry"]["released"])
                self.assertTrue((res_fail["entry"]["output_pdf"] or "").endswith("_DRAFT.pdf"))
                self.assertTrue(Path(res_fail["entry"]["output_pdf"]).exists())
                self.assertEqual(final_pdf.read_bytes(), b"APPROVED_FINAL_DO_NOT_OVERWRITE")

                with mock.patch.object(runner, "execute_build_drawing", side_effect=_fake_build_pass_gate_a):
                    res_pass = benchmark_fusion.benchmark_fusion_drawing(
                        req, dry_run=False, bench_json=bench_json, bench_md=bench_md
                    )
                self.assertTrue(res_pass["entry"]["released"])
                self.assertEqual(Path(res_pass["entry"]["output_pdf"]).resolve(), final_pdf.resolve())
                self.assertNotEqual(final_pdf.read_bytes(), b"APPROVED_FINAL_DO_NOT_OVERWRITE")


class TestFusionRuntimeJceTableSchema(unittest.TestCase):
    def test_populate_jce_table_uses_canonical_5_column_portuguese_schema(self):
        runtime_path = REPO_ROOT / "drawing_harness" / "fusion_runtime_drawing.py"

        class _FakePoint2D:
            def __init__(self, x: float, y: float) -> None:
                self.x = x
                self.y = y

            @staticmethod
            def create(x: float, y: float) -> "_FakePoint2D":
                return _FakePoint2D(x, y)

        class _FakeTableInput:
            placementPoint = None
            rowCount = 0
            columnCount = 0

        class _FakeTable:
            def __init__(self, t_in: _FakeTableInput) -> None:
                self.placementPoint = t_in.placementPoint
                self.rowCount = t_in.rowCount
                self.columnCount = t_in.columnCount
                self.cells: dict[tuple[int, int], str] = {}

            def setCellData(self, r: int, c: int, val: str) -> None:
                self.cells[(r, c)] = val

        class _FakeCustomTables:
            def __init__(self) -> None:
                self.tables: list[_FakeTable] = []

            def createInput(self) -> _FakeTableInput:
                return _FakeTableInput()

            def add(self, t_in: _FakeTableInput) -> _FakeTable:
                t = _FakeTable(t_in)
                self.tables.append(t)
                return t

        class _FakeSheet:
            def __init__(self) -> None:
                self.customTables = _FakeCustomTables()

        fake_adsk = types.ModuleType("adsk")
        fake_core = types.ModuleType("adsk.core")
        fake_core.Point2D = _FakePoint2D
        fake_drawing = types.ModuleType("adsk.drawing")
        fake_fusion = types.ModuleType("adsk.fusion")
        fake_adsk.core = fake_core
        fake_adsk.drawing = fake_drawing
        fake_adsk.fusion = fake_fusion

        with mock.patch.dict(
            sys.modules,
            {
                "adsk": fake_adsk,
                "adsk.core": fake_core,
                "adsk.drawing": fake_drawing,
                "adsk.fusion": fake_fusion,
            },
        ):
            spec = importlib.util.spec_from_file_location("_test_fusion_runtime_drawing", runtime_path)
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)

            sheet = _FakeSheet()
            table_spec = {
                "enabled": True,
                "rows": [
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
                        "id": "ZZ2_FR004_CH",
                        "descricao": "Placa Base",
                        "material": "Chapa 10 mm",
                        "dimensoes": "250x250x10",
                        "qtd": 2,
                    },
                ],
            }
            created = mod._populate_jce_table(sheet, table_spec, "ZZ2_FR000_MONT")

        self.assertTrue(created)
        self.assertEqual(len(sheet.customTables.tables), 1)
        tbl = sheet.customTables.tables[0]
        self.assertEqual(tbl.columnCount, 5)
        self.assertEqual(tbl.rowCount, 4)
        self.assertAlmostEqual(tbl.placementPoint.x, 2.0, places=3)
        self.assertAlmostEqual(tbl.placementPoint.y, 4.9, places=3)
        self.assertEqual(tbl.cells[(0, 0)], "LISTA DE PEÇAS — ZZ2_FR000_MONT")
        self.assertEqual(
            [tbl.cells[(1, c)] for c in range(5)],
            ["ITEM", "QTD", "DESCRIÇÃO", "MATERIAL", "DIMENSÕES"],
        )
        self.assertEqual(
            [tbl.cells[(2, c)] for c in range(5)],
            ["P1", "4", "Coluna Principal", "Tubo 100x100x4 mm", "3000"],
        )
        self.assertEqual(
            [tbl.cells[(3, c)] for c in range(5)],
            ["P2", "2", "Placa Base", "Chapa 10 mm", "250x250x10"],
        )


if __name__ == "__main__":
    unittest.main()
