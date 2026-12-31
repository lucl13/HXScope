"""Unified backend client for HXScope MCP server (in-process ASGI or live HTTP server)."""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional


class HxscopeApiError(RuntimeError):
    """Raised when an HXScope API call returns an HTTP error status."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"HXScope API {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class HxscopeBackendClient:
    """Abstract client supporting both in-process FastAPI ASGI and remote HTTP server."""

    def request(
        self,
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        query: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def get(self, path: str, query: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        return self.request("GET", path, query=query)

    def post(
        self,
        path: str,
        body: Optional[dict[str, Any]] = None,
        query: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        return self.request("POST", path, body=body, query=query)


class AsgiBackendClient(HxscopeBackendClient):
    """Zero-dependency in-process ASGI 3.0 client calling FastAPI routes directly."""

    def __init__(self, app: Any) -> None:
        self._app = app

    @property
    def session(self):
        return self._app.state.session

    async def _call_async(
        self,
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        query: Optional[dict[str, Any]] = None,
    ) -> tuple[int, bytes]:
        payload = (
            json.dumps(body, separators=(",", ":")).encode("utf-8")
            if body is not None
            else b""
        )
        qs = (
            urllib.parse.urlencode(
                [(k, str(v)) for k, v in query.items() if v is not None]
            ).encode("ascii")
            if query
            else b""
        )
        headers: list[tuple[bytes, bytes]] = [
            (b"host", b"127.0.0.1"),
            (b"accept", b"application/json"),
        ]
        if payload:
            headers.append((b"content-type", b"application/json"))
            headers.append((b"content-length", str(len(payload)).encode("ascii")))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": qs,
            "headers": headers,
            "client": ("127.0.0.1", 0),
            "server": ("127.0.0.1", 8765),
        }

        sent = False

        async def receive() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": payload, "more_body": False}
            return {"type": "http.disconnect"}

        status_code = 500
        chunks: list[bytes] = []

        async def send(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        await self._app(scope, receive, send)
        return status_code, b"".join(chunks)

    def request(
        self,
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        query: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        # Support being called from either sync (stdio) or an active asyncio loop (FastAPI /mcp)
        try:
            asyncio.get_running_loop()
            in_loop = True
        except RuntimeError:
            in_loop = False

        if in_loop:
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                from contextvars import copy_context
                status, raw = pool.submit(
                    copy_context().run, lambda: asyncio.run(self._call_async(method, path, body, query))
                ).result()
        else:
            status, raw = asyncio.run(self._call_async(method, path, body, query))

        text = raw.decode("utf-8", errors="replace")
        try:
            parsed = json.loads(text) if text else {}
        except json.JSONDecodeError:
            parsed = {"raw": text}

        if status >= 400:
            detail = (
                parsed.get("detail", text) if isinstance(parsed, dict) else text
            )
            raise HxscopeApiError(status, str(detail))
        return parsed if isinstance(parsed, dict) else {"data": parsed}


class HttpBackendClient(HxscopeBackendClient):
    """Stdlib HTTP client targeting a live running `hxscope serve` instance."""

    def __init__(self, base_url: str, timeout: float = 30.0) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = float(timeout)

    def request(
        self,
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        query: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        url = f"{self._base}{path}"
        if query:
            qs = urllib.parse.urlencode(
                [(k, str(v)) for k, v in query.items() if v is not None]
            )
            if qs:
                url = f"{url}?{qs}"

        data = (
            json.dumps(body, separators=(",", ":")).encode("utf-8")
            if body is not None
            else None
        )
        headers = {"Accept": "application/json", "User-Agent": "HXScope-MCP/0.1"}
        if data is not None:
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(
            url, data=data, headers=headers, method=method.upper()
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            err_txt = exc.read().decode("utf-8", errors="replace")
            try:
                err_obj = json.loads(err_txt)
                detail = err_obj.get("detail", err_txt) if isinstance(err_obj, dict) else err_txt
            except json.JSONDecodeError:
                detail = err_txt
            raise HxscopeApiError(exc.code, str(detail)) from exc
        except urllib.error.URLError as exc:
            raise HxscopeApiError(
                503,
                f"Cannot reach HXScope server at {self._base} ({exc.reason}). "
                "Ensure `hxscope serve` is running.",
            ) from exc
