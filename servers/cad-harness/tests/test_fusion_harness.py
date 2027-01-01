"""Unit tests for cad_harness/runner.py using an in-process mock MCP HTTP server."""
import base64
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

SERVER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_ROOT not in sys.path:
    sys.path.insert(0, SERVER_ROOT)

from cad_harness import runner as fh  # noqa: E402
from cad_harness import validator as fjob  # noqa: E402

# Minimal valid 1x1 PNG
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xdb\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _MockMCPHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send(self, code, payload):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, {"status": "healthy", "server": "MockMCP"})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        req = json.loads(self.rfile.read(length).decode("utf-8"))
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params", {})

        if method == "tools/list":
            self._send(200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "tools": [
                        {"name": "execute_api_script"},
                        {"name": "get_screenshot"},
                        {"name": "get_api_documentation"},
                        {"name": "get_best_practices"},
                    ]
                },
            })
            return

        if method == "tools/call":
            name = params.get("name")
            args = params.get("arguments", {})
            if name == "execute_api_script":
                script = args.get("script", "")
                if not re.search(r"def\s+run\s*\(\s*(\w+)\s*\):", script):
                    self._send(200, {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "isError": True,
                            "message": "Script does not have a run function that takes a single argument",
                            "content": [{"type": "text", "text": "missing run(context)"}],
                        },
                    })
                    return
                buf = io.StringIO()
                ns = {}
                try:
                    with contextlib.redirect_stdout(buf):
                        exec(compile(script + "\nrun(None)\n", "<mock>", "exec"), ns)
                    self._send(200, {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "isError": False,
                            "message": "Script executed successfully",
                            "content": [{"type": "text", "text": buf.getvalue()}],
                        },
                    })
                except Exception as exc:
                    self._send(200, {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "isError": True,
                            "message": "Script execution failed",
                            "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                        },
                    })
                return

            if name == "get_screenshot":
                self._send(200, {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": False,
                        "message": "Screenshot captured",
                        "content": [{
                            "type": "image",
                            "data": base64.b64encode(TINY_PNG).decode("ascii"),
                            "mimeType": "image/png",
                        }],
                    },
                })
                return

            if name == "get_best_practices":
                self._send(200, {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": False,
                        "content": [{"type": "text", "text": "# Best Practices\nUse cm."}],
                    },
                })
                return

        self._send(200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Unknown method: {method}"},
        })


class TestFusionHarness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _MockMCPHandler)
        cls.port = cls.server.server_address[1]
        cls.url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _cli(self, *argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = fh.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_base_url_normalization(self):
        self.assertEqual(fh.base_url("http://localhost:9100/"), "http://localhost:9100")
        self.assertEqual(fh.base_url("http://localhost:9100"), "http://localhost:9100")

    def test_health_and_tools(self):
        rc, out, _ = self._cli("--url", self.url + "/", "health")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["status"], "healthy")

        rc, out, _ = self._cli("--url", self.url, "tools")
        self.assertEqual(rc, 0)
        self.assertIn("execute_api_script", out)
        self.assertIn("get_screenshot", out)

    def test_exec_and_json_output(self):
        rc, out, _ = self._cli("--url", self.url, "--json", "exec", "print('hello-fusion')")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertIn("hello-fusion", data["text"])
        self.assertIn("elapsed_s", data)

    def test_batch_order_and_dry_run(self):
        with tempfile.TemporaryDirectory() as td:
            a = os.path.join(td, "01_a.py")
            b = os.path.join(td, "02_b.py")
            with open(a, "w", encoding="utf-8") as f:
                f.write("def run(context):\n    print('step-A')\n")
            with open(b, "w", encoding="utf-8") as f:
                f.write("def run(context):\n    print('step-B')\n")

            rc, dry, _ = self._cli("batch", "--dry-run", a, b)
            self.assertEqual(rc, 0)
            self.assertIn("def run(context):", dry)
            self.assertIn("01_a.py", dry)

            rc, out, _ = self._cli("--url", self.url, "batch", a, b)
            self.assertEqual(rc, 0)
            self.assertLess(out.index("step-A"), out.index("step-B"))
            self.assertIn("### 01_a.py OK", out)
            self.assertIn("### 02_b.py OK", out)

    def test_batch_propagates_error_for_atomic_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            a = os.path.join(td, "01_ok.py")
            b = os.path.join(td, "02_fail.py")
            with open(a, "w", encoding="utf-8") as f:
                f.write("def run(context):\n    print('ok')\n")
            with open(b, "w", encoding="utf-8") as f:
                f.write("def run(context):\n    raise RuntimeError('boom')\n")

            rc, out, _ = self._cli("--url", self.url, "batch", a, b)
            self.assertEqual(rc, 1)
            self.assertIn("RuntimeError: boom", out)

    def test_shot_saves_png(self):
        with tempfile.TemporaryDirectory() as td:
            png = os.path.join(td, "nested", "shot.png")
            rc, out, _ = self._cli("--url", self.url, "shot", "--view", "iso-top-right", "--out", png)
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.isfile(png))
            with open(png, "rb") as f:
                self.assertEqual(f.read(), TINY_PNG)

    def test_smoke_test_scripts_compile_and_have_run(self):
        for path in fh.SMOKE_FILES:
            self.assertTrue(os.path.isfile(path), f"Missing {path}")
            with open(path, encoding="utf-8") as f:
                src = f.read()
            compile(src, path, "exec")
            self.assertRegex(src, r"def\s+run\s*\(\s*\w+\s*\):")

    def test_inspect_script_compiles_and_has_run(self):
        compile(fh.INSPECT_SCRIPT, "<inspect>", "exec")
        self.assertRegex(fh.INSPECT_SCRIPT, r"def\s+run\s*\(\s*\w+\s*\):")

    def test_unreachable_server_returns_nonzero(self):
        rc, _, err = self._cli("--url", "http://127.0.0.1:1", "--timeout", "1", "health")
        self.assertEqual(rc, 1)
        self.assertIn("Falha:", err)

    def test_jsonl_execution_log(self):
        with tempfile.TemporaryDirectory() as td:
            log_file = os.path.join(td, "runs.jsonl")
            rc, _, _ = self._cli("--url", self.url, "--log", log_file, "exec", "print('logged')")
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.isfile(log_file))
            with open(log_file, encoding="utf-8") as f:
                lines = [json.loads(ln) for ln in f if ln.strip()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["cmd"], "exec")
            self.assertTrue(lines[0]["ok"])
            self.assertIn("elapsed_s", lines[0])
            self.assertIn("ts", lines[0])

    def test_job_spec_validation_and_dry_run(self):
        with open(fh.SMOKE_SPEC, encoding="utf-8") as f:
            spec = json.load(f)
        self.assertTrue(fjob.validate_spec(spec))
        self.assertEqual(len(spec["parts"]), 7)

        # CLI offline validate command
        rc, val_out, _ = self._cli("validate", fh.SMOKE_SPEC)
        self.assertEqual(rc, 0)
        val_data = json.loads(val_out)
        self.assertTrue(val_data["valid"])
        self.assertEqual(val_data["part_count"], 7)
        self.assertIn("SheetMetal_Bend_Body", val_data["expected_cm3"])

        # Reject invalid hole clearance before ever touching Fusion
        bad = {"name": "bad", "parts": [{"name": "P1", "type": "plate", "w": 2, "d": 2, "h": 1, "holes": {"inset": 0.2, "dia": 0.6}}]}
        with self.assertRaises(ValueError):
            fjob.validate_spec(bad)

        # Reject invalid hole count & non-positive tolerance
        bad_count = {"name": "bad_c", "parts": [{"name": "P1", "type": "plate", "w": 10, "d": 10, "h": 1, "holes": {"inset": 1, "dia": 0.5, "count": 2}}]}
        with self.assertRaises(ValueError):
            fjob.validate_spec(bad_count)
        bad_tol = {"name": "bad_t", "volume_tolerance_cm3": 0, "parts": [{"name": "B1", "type": "block", "w": 1, "d": 1, "h": 1}]}
        with self.assertRaises(ValueError):
            fjob.validate_spec(bad_tol)

        # Reject duplicate part names
        dup = {"name": "dup", "parts": [
            {"name": "B1", "type": "block", "w": 1, "d": 1, "h": 1},
            {"name": "B1", "type": "block", "w": 2, "d": 2, "h": 2},
        ]}
        with self.assertRaises(ValueError):
            fjob.validate_spec(dup)

        # Dry run compiles Y-up XZ-floor script
        rc, dry, _ = self._cli("job", "--dry-run", fh.SMOKE_SPEC)
        self.assertEqual(rc, 0)
        compile(dry, "<compiled_job>", "exec")
        self.assertIn("def run(context):", dry)
        self.assertIn("xZConstructionPlane", dry)
        self.assertIn("SheetMetal_Bend", dry)

    def test_job_hard_fail_skips_screenshot_and_logs(self):
        with tempfile.TemporaryDirectory() as td:
            log_file = os.path.join(td, "runs.jsonl")
            shot_file = os.path.join(td, "should_not_exist.png")
            # Mock Fusion has no `adsk` module -> execute fails -> hard fail, no screenshot, log written
            with open(fh.SMOKE_SPEC, encoding="utf-8") as f:
                spec = json.load(f)
            summary = fh.execute_job_spec(spec, shot_path=shot_file, url=self.url, log_path=log_file)
            self.assertFalse(summary["ok"])
            self.assertIsNone(summary["shot"])
            self.assertFalse(os.path.exists(shot_file))
            with open(log_file, encoding="utf-8") as f:
                entries = [json.loads(ln) for ln in f if ln.strip()]
            self.assertEqual(len(entries), 1)
            self.assertIn(entries[0]["cmd"], ("job", "build_design"))
            self.assertEqual(entries[0]["job_name"], "smoke_7parts")
            self.assertFalse(entries[0]["ok"])
            self.assertIn("elapsed_s", entries[0])


if __name__ == "__main__":
    unittest.main()
