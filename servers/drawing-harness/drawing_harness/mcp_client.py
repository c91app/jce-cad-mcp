"""Pure Python 3 stdlib JSON-RPC 2.0 stdio client for `solidcraft-cli mcp`."""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any


class McpError(RuntimeError):
    """Raised on MCP protocol, timeout, or server-reported errors."""


class SolidCraftMcpClient:
    """Stdio JSON-RPC 2.0 client supporting both newline-delimited and Content-Length framing."""

    def __init__(
        self,
        cli_exe: str | Path,
        extra_args: list[str] | None = None,
        cwd: str | Path | None = None,
        use_content_length: bool = False,
    ) -> None:
        self.cli_exe = str(cli_exe)
        self.extra_args = list(extra_args) if extra_args is not None else ["mcp"]
        self.cwd = str(cwd) if cwd else None
        self.use_content_length = use_content_length
        self._proc: subprocess.Popen[bytes] | None = None
        self._next_id = 1
        self._msg_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._stderr_lines: deque[str] = deque(maxlen=100)
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self.server_info: dict[str, Any] = {}

    def __enter__(self) -> "SolidCraftMcpClient":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def start(self, init_timeout_s: float = 30.0) -> dict[str, Any]:
        """Launch `solidcraft-cli mcp` and perform the MCP initialize handshake."""
        cmd = [self.cli_exe, *self.extra_args]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=self.cwd,
        )
        self._reader_thread = threading.Thread(target=self._read_stdout_loop, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr_loop, daemon=True)
        self._reader_thread.start()
        self._stderr_thread.start()

        resp = self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "drawing-harness", "version": "1.0.0"},
            },
            timeout_s=init_timeout_s,
        )
        self.server_info = resp
        self.notify("notifications/initialized", {})
        return resp

    def close(self) -> None:
        """Cleanly terminate the MCP subprocess."""
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
        for pipe in (proc.stdout, proc.stderr):
            try:
                if pipe and not pipe.closed:
                    pipe.close()
            except OSError:
                pass

    def _read_stderr_loop(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        for raw in iter(self._proc.stderr.readline, b""):
            text = raw.decode("utf-8", errors="replace").rstrip()
            if text:
                self._stderr_lines.append(text)

    def _read_stdout_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        stream = self._proc.stdout
        try:
            while True:
                line = stream.readline()
                if not line:
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.lower().startswith(b"content-length:"):
                    length = int(stripped.split(b":", 1)[1].strip())
                    # Drain header block until blank line
                    while True:
                        hdr = stream.readline()
                        if not hdr or hdr in (b"\r\n", b"\n"):
                            break
                    payload = stream.read(length)
                    if not payload:
                        break
                    msg = json.loads(payload.decode("utf-8", errors="replace"))
                    self._msg_queue.put(msg)
                elif stripped.startswith(b"{"):
                    try:
                        msg = json.loads(stripped.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        self._stderr_lines.append(f"[stdout-nonjson] {stripped[:200]!r}")
                        continue
                    self._msg_queue.put(msg)
                else:
                    self._stderr_lines.append(f"[stdout-log] {stripped.decode('utf-8', errors='replace')[:200]}")
        finally:
            self._msg_queue.put(None)

    def _send(self, obj: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise McpError("MCP subprocess is not running")
        body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        if self.use_content_length:
            frame = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
        else:
            frame = body + b"\n"
        self._proc.stdin.write(frame)
        self._proc.stdin.flush()

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._send(payload)

    def request(self, method: str, params: dict[str, Any] | None = None, timeout_s: float = 60.0) -> Any:
        req_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        self._send(payload)

        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stderr_tail = "\n".join(list(self._stderr_lines)[-10:])
                raise McpError(f"Timeout ({timeout_s}s) waiting for {method} (id={req_id}). stderr:\n{stderr_tail}")
            try:
                msg = self._msg_queue.get(timeout=remaining)
            except queue.Empty as exc:
                stderr_tail = "\n".join(list(self._stderr_lines)[-10:])
                raise McpError(f"Timeout ({timeout_s}s) waiting for {method}. stderr:\n{stderr_tail}") from exc
            if msg is None:
                rc = self._proc.poll() if self._proc else None
                stderr_tail = "\n".join(list(self._stderr_lines)[-15:])
                raise McpError(f"MCP server closed stdout unexpectedly (rc={rc}) during {method}. stderr:\n{stderr_tail}")
            if msg.get("id") != req_id:
                # Notification or unsolicited server message; ignore and keep reading
                continue
            if "error" in msg and msg["error"] is not None:
                raise McpError(f"MCP JSON-RPC error in {method}: {json.dumps(msg['error'])}")
            return msg.get("result")

    def list_tools(self, timeout_s: float = 30.0) -> list[dict[str, Any]]:
        result = self.request("tools/list", {}, timeout_s=timeout_s)
        if isinstance(result, dict):
            return list(result.get("tools", []))
        return []

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None, timeout_s: float = 120.0) -> dict[str, Any]:
        result = self.request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            timeout_s=timeout_s,
        )
        return result if isinstance(result, dict) else {"raw": result}

    @staticmethod
    def extract_text_json(tool_result: dict[str, Any]) -> Any:
        """Extract first JSON object or plain text from an MCP tools/call result payload."""
        if "structuredContent" in tool_result and tool_result["structuredContent"] is not None:
            return tool_result["structuredContent"]
        content = tool_result.get("content")
        if isinstance(content, list):
            dec = json.JSONDecoder()
            texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
            for txt in texts:
                s = txt.lstrip()
                if s.startswith(("{", "[")):
                    try:
                        obj, _ = dec.raw_decode(s)
                        return obj
                    except json.JSONDecodeError:
                        pass
            joined = "\n".join(t for t in texts if t)
            if joined:
                return joined
        return tool_result

    def stderr_tail(self, limit: int = 20) -> list[str]:
        return list(self._stderr_lines)[-limit:]
