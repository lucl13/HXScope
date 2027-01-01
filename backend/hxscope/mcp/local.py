"""Private local MCP credentials, discovery and HTTP transport boundaries."""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import stat
import tempfile
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse

LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def _directory() -> Path:
    # Some shared filesystems grant group write access to existing app folders.
    for name in (".hxscope", ".hxscope-mcp"):
        root = Path.home() / name
        root.mkdir(mode=0o700, exist_ok=True)
        info = root.lstat()
        if stat.S_ISDIR(info.st_mode) and (
            os.name == "nt" or (info.st_uid == os.getuid() and not info.st_mode & 0o022)
        ):
            return root
    raise ValueError("Use an owner-controlled ~/.hxscope-mcp directory.")


def token_path() -> Path:
    return _directory() / "mcp_token"


def atomic_text(path: Path, text: str, *, exclusive: bool = False) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        if exclusive:
            os.link(tmp, path)
        else:
            os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def local_token() -> str:
    path = token_path()
    if not path.exists():
        try:
            atomic_text(path, secrets.token_urlsafe(32) + "\n", exclusive=True)
        except FileExistsError:
            pass
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or (
        os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077)
    ):
        raise ValueError("Expected a private mcp_token file (mode 0600).")
    token = path.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise ValueError("Invalid HXScope MCP token file.")
    return token


def loopback_url(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in LOOPBACK
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or not parsed.port
    ):
        raise ValueError("Use a loopback HTTP URL with a port, or an SSH tunnel.")
    host = "[::1]" if parsed.hostname == "::1" else parsed.hostname
    return f"http://{host}:{parsed.port}"


@contextmanager
def advertised_server(app, url: str):
    """Publish only this process's address. Never remove another instance's record."""
    local_token()
    url = loopback_url(url)
    path = _directory() / "servers" / f"{app.state.mcp_instance}.json"
    app.state.mcp_url = url
    app.state.mcp_record = path
    atomic_text(
        path, json.dumps({"url": url, "instance": app.state.mcp_instance, "host": socket.gethostname()})
    )
    try:
        yield
    finally:
        path.unlink(missing_ok=True)
        app.state.mcp_record = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def local_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def discover_server(opener, preferred: str = "") -> str:
    """Verify a live instance before sending credentials to a previously recorded port."""
    records = []
    for path in (_directory() / "servers").glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["host"] == socket.gethostname():
                url = loopback_url(data["url"])
                records.append((url == preferred, path.stat().st_mtime_ns, path, url, data["instance"]))
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            continue
    for _, _, path, url, instance in sorted(records, reverse=True):
        try:
            with opener.open(url + "/mcp/instance", timeout=1) as resp:
                if resp.read(128).decode() == instance == path.stem:
                    return url
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            continue
    raise ValueError("No active local HXScope server. Start hxscope serve or use --url.")


class LocalAccess:
    """Reject untrusted browser origins and DNS rebinding before routing requests."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        req = Request(scope)
        headers = req.headers
        host = headers.get("host", "").lower()
        test = req.client is not None and req.client.host == "testclient"
        local = test or req.client is None or req.client.host in LOOPBACK
        is_mcp = scope["path"].split("/")[1:2] == ["mcp"] or scope["path"].startswith("/api/mcp")
        allowed = set(LOOPBACK)
        if test:
            allowed.add("testserver")
        if not is_mcp and os.getenv("HXSCOPE_BIND_HOST"):
            allowed.add(os.environ["HXSCOPE_BIND_HOST"].lower())
        valid_host = re.fullmatch(r"(\[::1\]|[a-z0-9.-]+)(?::[0-9]{1,5})?", host)
        origin = headers.get("origin")
        if (
            not valid_host
            or valid_host[1].strip("[]") not in allowed
            or len(headers.getlist("host")) != 1
            or len(headers.getlist("origin")) > 1
            or (origin is not None and origin.lower() != f"{scope['scheme']}://{host}")
            or (headers.get("sec-fetch-site") in {"cross-site", "same-site"} and scope["path"] != "/")
            or (is_mcp and not local)
        ):
            return await JSONResponse({"detail": "Untrusted host or origin."}, 403)(scope, receive, send)
        if scope["path"].rstrip("/") == "/mcp":
            auth = headers.get("authorization", "")
            if (
                len(headers.getlist("authorization")) != 1
                or not auth.isascii()
                or not secrets.compare_digest(auth, "Bearer " + local_token())
            ):
                return await JSONResponse(
                    {"detail": "MCP bearer token required."},
                    401,
                    headers={"WWW-Authenticate": "Bearer"},
                )(scope, receive, send)

        async def secure_send(event):
            if event["type"] == "http.response.start":
                event["headers"].extend(
                    [
                        (b"x-frame-options", b"DENY"),
                        (b"x-content-type-options", b"nosniff"),
                        (b"cross-origin-resource-policy", b"same-origin"),
                    ]
                )
            await send(event)

        await self.app(scope, receive, secure_send)


@contextmanager
def desktop_mcp(app):
    """Expose only MCP on loopback. Keep the desktop API on its private transport."""
    import threading

    import uvicorn

    async def mcp_only(scope, receive, send):
        if scope.get("path") not in {"/mcp", "/mcp/instance"}:
            return await JSONResponse({"detail": "Not found."}, 404)(scope, receive, send)
        await app(scope, receive, send)

    server = uvicorn.Server(
        uvicorn.Config(
            mcp_only,
            host="127.0.0.1",
            port=0,
            lifespan="off",
            proxy_headers=False,
            ws="none",
            access_log=False,
            log_level="warning",
        )
    )
    with server.config.bind_socket() as listener:
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        with advertised_server(app, url):
            thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                yield
            finally:
                server.should_exit = True
                app.state.mcp_server.close()
                thread.join(timeout=3)
