"""Fusion MCP Add-in transport seam: HttpFusionAdapter (prod) + FakeFusionAdapter (tests).

Pure Python 3 stdlib only. Two real adapters justify the seam:
  - HttpFusionAdapter: live JSON-RPC over HTTP to Fusion MCP Add-in (`localhost:9100`)
  - FakeFusionAdapter: in-memory deterministic adapter for offline tests & dry-runs
"""
from __future__ import annotations

import base64
import json
import os
import urllib.request
from typing import Any, Callable

DEFAULT_URL = "http://localhost:9100"


def base_url(url: str | None = None) -> str:
    return (url or os.environ.get("FUSION_MCP_URL") or DEFAULT_URL).rstrip("/")


class FusionTransport:
    """Seam interface for communicating with Autodesk Fusion."""

    def __init__(self, url: str | None = None) -> None:
        self.url = base_url(url)

    def health(self, timeout: int = 5) -> dict[str, Any]:
        raise NotImplementedError

    def rpc(self, method: str, params: dict[str, Any] | None = None, timeout: int = 45) -> dict[str, Any]:
        raise NotImplementedError

    def call_tool(self, name: str, arguments: dict[str, Any], timeout: int = 45) -> dict[str, Any]:
        return self.rpc("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)

    def run_script(self, src: str, timeout: int = 45) -> dict[str, Any]:
        return self.call_tool("execute_api_script", {"script": src}, timeout=timeout)

    def get_screenshot(
        self,
        view: str = "iso-top-right",
        width: int = 800,
        height: int = 600,
        timeout: int = 45,
    ) -> dict[str, Any]:
        return self.call_tool(
            "get_screenshot",
            {"view": view, "width": width, "height": height},
            timeout=timeout,
        )


class HttpFusionAdapter(FusionTransport):
    """Live HTTP JSON-RPC adapter for Autodesk Fusion MCP Add-in."""

    def health(self, timeout: int = 5) -> dict[str, Any]:
        with urllib.request.urlopen(f"{self.url}/health", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def rpc(self, method: str, params: dict[str, Any] | None = None, timeout: int = 45) -> dict[str, Any]:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).encode("utf-8")
        req = urllib.request.Request(
            f"{self.url}/",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            resp = json.loads(r.read().decode("utf-8"))
        if "error" in resp:
            err = resp["error"]
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            raise RuntimeError(msg)
        return resp["result"]


class FakeFusionAdapter(FusionTransport):
    """In-memory Fusion transport adapter for offline unit tests (zero sockets)."""

    def __init__(
        self,
        *,
        url: str = "http://fake-fusion:9100",
        health_response: dict[str, Any] | Exception | None = None,
        script_responses: list[dict[str, Any]] | None = None,
        script_handler: Callable[[str], dict[str, Any]] | None = None,
        screenshot_png_bytes: bytes | None = None,
        screenshot_error: str | None = None,
    ) -> None:
        super().__init__(url=url)
        self._health_response = (
            health_response if health_response is not None else {"status": "healthy", "server": "FakeMCP"}
        )
        self._script_responses = list(script_responses or [])
        self._script_handler = script_handler
        self._screenshot_png_bytes = (
            screenshot_png_bytes if screenshot_png_bytes is not None else b"\x89PNG\r\n\x1a\nFAKEPNG"
        )
        self._screenshot_error = screenshot_error
        self.calls: list[dict[str, Any]] = []

    def health(self, timeout: int = 5) -> dict[str, Any]:
        self.calls.append({"op": "health", "timeout": timeout})
        if isinstance(self._health_response, Exception):
            raise self._health_response
        return dict(self._health_response)

    def rpc(self, method: str, params: dict[str, Any] | None = None, timeout: int = 45) -> dict[str, Any]:
        self.calls.append({"op": "rpc", "method": method, "params": params or {}, "timeout": timeout})
        return {"tools": []}

    def run_script(self, src: str, timeout: int = 45) -> dict[str, Any]:
        self.calls.append({"op": "run_script", "src": src, "timeout": timeout})
        if self._script_handler is not None:
            return self._script_handler(src)
        if self._script_responses:
            return self._script_responses.pop(0)
        return {"isError": False, "content": [{"type": "text", "text": ""}]}

    def get_screenshot(
        self,
        view: str = "iso-top-right",
        width: int = 800,
        height: int = 600,
        timeout: int = 45,
    ) -> dict[str, Any]:
        self.calls.append({"op": "get_screenshot", "view": view, "width": width, "height": height})
        if self._screenshot_error:
            return {"isError": True, "message": self._screenshot_error, "content": []}
        b64 = base64.b64encode(self._screenshot_png_bytes).decode("ascii")
        return {"isError": False, "content": [{"type": "image", "data": b64}]}


def rpc(method: str, params: dict[str, Any] | None = None, timeout: int = 45, url: str | None = None) -> dict[str, Any]:
    return HttpFusionAdapter(url=url).rpc(method, params, timeout=timeout)


def call_tool(name: str, arguments: dict[str, Any], timeout: int = 45, url: str | None = None) -> dict[str, Any]:
    return HttpFusionAdapter(url=url).call_tool(name, arguments, timeout=timeout)


def health_check(timeout: int = 5, url: str | None = None) -> dict[str, Any]:
    return HttpFusionAdapter(url=url).health(timeout=timeout)


def run_source(src: str, timeout: int = 45, url: str | None = None) -> dict[str, Any]:
    return HttpFusionAdapter(url=url).run_script(src, timeout=timeout)
