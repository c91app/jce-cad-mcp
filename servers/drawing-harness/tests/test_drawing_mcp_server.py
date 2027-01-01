"""Contract tests for the drawing MCP server (bin/drawing_harness_mcp.py). Skipped without mcp/pydantic."""
from __future__ import annotations

import _bootstrap  # noqa: F401  (sys.path + temp export dir)

import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = _bootstrap.ROOT

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from pydantic import ValidationError
    import drawing_harness_mcp as srv

    _HAS_MCP = True
except ImportError:
    _HAS_MCP = False
    ClientSession = None  # type: ignore[assignment,misc]
    StdioServerParameters = None  # type: ignore[assignment,misc]
    stdio_client = None  # type: ignore[assignment]
    ValidationError = Exception  # type: ignore[assignment,misc]
    srv = None  # type: ignore[assignment]

from drawing_harness.pdfcheck import report as _pdf_report  # noqa: E402
from pdfmake import Sheet, write as write_pdf  # noqa: E402

ASM_SAMPLE = REPO_ROOT / "drawing_harness" / "samples" / "assembly_request.json"
MCP_SERVER_SCRIPT = REPO_ROOT / "bin" / "drawing_harness_mcp.py"


@unittest.skipUnless(_HAS_MCP, "optional mcp/pydantic dependencies not installed in plain Python")
class TestDrawingMcpServer(unittest.TestCase):
    def test_exposes_bounded_tools_with_valid_schemas(self):
        tools = asyncio.run(srv.mcp.list_tools())
        names = [t.name for t in tools]
        self.assertEqual(
            sorted(names),
            [
                "build_assembly_drawings",
                "build_drawing",
                "get_drawing_settings_schema",
                "plan_drawing",
                "release_drawing",
                "verify_drawing",
            ],
        )
        for t in tools:
            schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", {})
            self.assertIsInstance(schema, dict)
            self.assertEqual(schema.get("type"), "object")

    def test_pydantic_rejects_invalid_drawing_requests_locally(self):
        with self.assertRaises(ValidationError):
            srv.DrawingRequestSpec(
                source=srv.DrawingSourceSpec(source_kind="descriptor", name="BadScale", size_mm=[50.0, 50.0, 10.0]),
                primary_scale="2:1",
            )
        with self.assertRaises(ValidationError):
            srv.DrawingRequestSpec(
                source=srv.DrawingSourceSpec(source_kind="step", name="MissingPath"),
            )
        # Settings schema tool returns A4_PORTRAIT default & global rules
        schema = srv.get_drawing_settings_schema()
        self.assertEqual(schema["defaults"]["assembly_sheet_format"], "A4_PORTRAIT")
        self.assertEqual(schema["defaults"]["decimals"], "auto")
        self.assertIn("TITLE-01", schema["global_rules"])
        self.assertIn("MITER-03", schema["global_rules"])

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_plan_build_dry_run_verify_and_release_end_to_end(self):
        req_dict = json.loads(ASM_SAMPLE.read_text(encoding="utf-8"))
        req_model = srv.DrawingRequestSpec(**req_dict)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            plan = srv.plan_drawing(req_model, out_path=str(td_p / "assembly_plan.json"))
            self.assertEqual(plan["backend"], "fusion")
            self.assertEqual(plan["sheet_format"], "A4_PORTRAIT")

            build = srv.build_drawing(plan, out_dir=str(td_p / "out"))
            self.assertTrue(build["ok"])
            self.assertTrue(Path(build["compiled_script_path"]).exists())

            staged = td_p / "staged.pdf"
            final_pdf = td_p / "released.pdf"
            s = Sheet().border().table([("001", "1", "Chapa", "Chapa 8 mm", "58x28 mm")])
            s.line(50, 60, 108, 60, 0.5).text(74, 55, "58").text(120, 80, "28")
            write_pdf(staged, s)

            with mock.patch.object(_pdf_report, "OUT_ROOT", td_p / "reports"):
                ver = srv.verify_drawing(str(staged))
                self.assertTrue(ver["ok"])
                self.assertEqual(ver["result"], "PASSED")

                rel = srv.release_drawing(str(staged), str(final_pdf), make_editable=True, dry_run=False)
                self.assertTrue(rel["released"])
                self.assertTrue(final_pdf.exists())

    @unittest.skipUnless(_bootstrap.HAS_POPPLER, "Poppler not installed")
    def test_release_drawing_blocks_promotion_on_gate_a_failure(self):
        tools = {t.name: t for t in asyncio.run(srv.mcp.list_tools())}
        rel_schema = getattr(tools["release_drawing"], "input_schema", None) or getattr(
            tools["release_drawing"], "inputSchema", {}
        )
        props = rel_schema.get("properties") or {}
        self.assertIn("extra_gate_ok", props)
        self.assertIn("gate_a_report", props)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            staged = td_p / "staged.pdf"
            final_pdf = td_p / "released.pdf"
            final_pdf.write_bytes(b"KEEP_EXISTING_FINAL")
            s = Sheet().border().table([("001", "1", "Chapa", "Chapa 8 mm", "58x28 mm")])
            s.line(50, 60, 108, 60, 0.5).text(74, 55, "58").text(120, 80, "28")
            write_pdf(staged, s)

            gate_a = {"ok": False, "result": "FAILED", "faults": [{"rule": "BEND-01"}]}
            with mock.patch.object(_pdf_report, "OUT_ROOT", td_p / "reports"):
                rel = srv.release_drawing(
                    str(staged),
                    str(final_pdf),
                    make_editable=False,
                    extra_gate_ok=False,
                    gate_a_report=gate_a,
                    dry_run=False,
                )

            self.assertFalse(rel["released"])
            self.assertFalse(rel["gate_a_ok"])
            self.assertTrue(rel["gate_b_ok"])
            self.assertEqual(rel["result"], "FAILED")
            self.assertIsNone(rel["final_pdf"])
            self.assertTrue(Path(rel["draft_pdf"]).exists())
            self.assertEqual(final_pdf.read_bytes(), b"KEEP_EXISTING_FINAL")

            # The report alone blocks: `extra_gate_ok` left at its default
            with mock.patch.object(_pdf_report, "OUT_ROOT", td_p / "reports"):
                rel = srv.release_drawing(str(staged), str(final_pdf), make_editable=False, gate_a_report=gate_a, dry_run=False)
            self.assertFalse(rel["released"])
            self.assertFalse(rel["gate_a_ok"])
            self.assertEqual(final_pdf.read_bytes(), b"KEEP_EXISTING_FINAL")

    def test_build_assembly_drawings_passes_settings_and_returns_compact_summary(self):
        fake_res = {
            "job_name": "DEMO_ASM",
            "sheet_count": 5,
            "subassembly_count": 1,
            "mfg_part_count": 3,
            "skipped_count": 0,
            "settings": {"decimals": 1, "assembly_sheet_format": "A4_PORTRAIT"},
            "gate_a": {"result": "PASSED", "fail_count": 0, "warn_count": 0, "faults": []},
            "verification": {"result": "PASSED", "fail_count": 0, "warn_count": 0, "faults": []},
            "release": {
                "released": True,
                "final_pdf": "/tmp/DEMO_ASM.pdf",
                "draft_pdf": None,
                "editable_pdf": "/tmp/DEMO_ASM_editable.pdf",
            },
            "nesting": {"files": {"nesting_bom_csv": "/tmp/DEMO_ASM_nesting_bom.csv"}},
            "sheet_pngs": ["/tmp/sheet-01.png"],
            "stages_s": {"total_pipeline_s": 4.2},
            "perf_log_path": "/tmp/perf_log.json",
        }
        with mock.patch.object(srv._asm_engine, "build_step_assembly_drawings", return_value=fake_res) as mocked:
            out = srv.build_assembly_drawings(
                "/tmp/DEMO_ASM.step",
                dry_run=False,
                settings=srv.DrawingSettingsSpec(
                    decimals=1,
                    title_block=srv.TitleBlockMetadataSpec(dept="Engenharia", rev="A"),
                ),
            )
            self.assertTrue(out["ok"])
            self.assertEqual(out["sheet_count"], 5)
            self.assertEqual(out["gate_a"]["result"], "PASSED")
            self.assertEqual(out["output_pdf"], "/tmp/DEMO_ASM.pdf")
            passed_cfg = mocked.call_args.kwargs["settings"]
            self.assertEqual(passed_cfg.decimals, 1)
            self.assertEqual(passed_cfg.assembly_sheet_format, "A4_PORTRAIT")
            self.assertEqual(passed_cfg.title_block.dept, "Engenharia")
            self.assertEqual(passed_cfg.title_block.rev, "A")

    def test_mutating_tools_default_to_dry_run(self):
        tools = {t.name: t for t in asyncio.run(srv.mcp.list_tools())}
        for name in ("build_drawing", "build_assembly_drawings", "release_drawing"):
            schema = getattr(tools[name], "input_schema", None) or tools[name].inputSchema
            self.assertIs(schema["properties"]["dry_run"]["default"], True, name)

    def test_assembly_dry_run_returns_structured_result_without_writing(self):
        with tempfile.TemporaryDirectory() as td:
            out = srv.build_assembly_drawings(str(Path(td) / "missing.step"), out_dir=str(Path(td) / "out"))
            self.assertFalse((Path(td) / "out").exists())
        self.assertFalse(out["ok"])
        self.assertTrue(out["dry_run"])
        for key in ("ok", "warnings", "artifacts", "timings"):
            self.assertIn(key, out)

    def test_tool_errors_are_structured(self):
        out = srv.verify_drawing("does-not-exist.pdf")
        self.assertFalse(out["ok"])
        self.assertIn("FileNotFoundError", out["error"])
        self.assertEqual(out["artifacts"], [])

    def test_live_stdio_subprocess_handshake(self):
        uv_exe = shutil.which("uv")
        if uv_exe:
            params = StdioServerParameters(
                command=uv_exe,
                args=["run", str(MCP_SERVER_SCRIPT)],
                cwd=str(REPO_ROOT),
                env=dict(os.environ),
            )
        else:
            params = StdioServerParameters(
                command=sys.executable,
                args=[str(MCP_SERVER_SCRIPT)],
                cwd=str(REPO_ROOT),
                env=dict(os.environ),
            )

        async def _handshake() -> tuple[str, list[str], dict]:
            async with stdio_client(params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    init = await session.initialize()
                    listed = await session.list_tools()
                    tool_names = sorted(t.name for t in listed.tools)
                    call = await session.call_tool("get_drawing_settings_schema", {})
                    if getattr(call, "is_error", getattr(call, "isError", False)):
                        raise AssertionError(f"get_drawing_settings_schema returned error: {call}")
                    raw_text = "".join(getattr(c, "text", "") for c in call.content)
                    info = getattr(init, "server_info", None) or init.serverInfo
                    return info.name, tool_names, json.loads(raw_text)

        server_name, tool_names, schema = asyncio.run(asyncio.wait_for(_handshake(), timeout=30.0))
        self.assertEqual(server_name, "jce-drawing-harness")
        self.assertEqual(
            tool_names,
            [
                "build_assembly_drawings",
                "build_drawing",
                "get_drawing_settings_schema",
                "plan_drawing",
                "release_drawing",
                "verify_drawing",
            ],
        )
        self.assertEqual(schema["defaults"]["assembly_sheet_format"], "A4_PORTRAIT")
        self.assertEqual(schema["defaults"]["decimals"], "auto")
        self.assertIn("TITLE-01", schema["global_rules"])
        self.assertIn("MITER-03", schema["global_rules"])


if __name__ == "__main__":
    unittest.main()
