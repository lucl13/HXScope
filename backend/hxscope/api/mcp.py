"""FastAPI endpoints for built-in Streamable HTTP MCP server and one-click AI app setup."""

from __future__ import annotations

import secrets
import shlex
import time
from dataclasses import asdict
from typing import Any, Literal
from hxscope.storage.history import journal

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from hxscope.mcp.client import AsgiBackendClient
from hxscope.mcp.installer import (
    SKILL_NAME,
    ClientId,
    SkillTarget,
    build_stdio_entry,
    connect_ai_client,
    disconnect_ai_client,
    install_skill,
    list_ai_clients_status,
    resolve_bundled_skill_dir,
)
from hxscope.mcp.local import token_path
from hxscope.mcp.scan_pool import MAX_WORKERS
from hxscope.mcp.server import HxscopeMCPServer


class RevertAI(BaseModel):
    peptide_id: int
    created: str
    project_dir: str


class ToggleMcpRequest(BaseModel):
    enabled: bool


class ScanWorkers(BaseModel):
    workers: int = Field(strict=True, ge=1, le=MAX_WORKERS)


class ClientActionRequest(BaseModel):
    client_id: ClientId
    include_skill: bool = True
    remove_skill: bool = False


class InstallSkillRequest(BaseModel):
    target: SkillTarget = "all"


def _server_base_url(request: Request) -> str:
    if url := getattr(request.app.state, "mcp_url", None):
        return url
    host = request.headers.get("host") or "127.0.0.1:8765"
    scheme = request.url.scheme or "http"
    return f"{scheme}://{host}"


def initialize_mcp(app: Any) -> None:
    app.state.mcp_enabled = True
    app.state.mcp_server = HxscopeMCPServer(AsgiBackendClient(app))


def build_mcp_router() -> APIRouter:
    router = APIRouter(tags=["mcp"])

    @router.get("/mcp/instance")
    async def instance(request: Request) -> Response:
        return PlainTextResponse(request.app.state.mcp_instance)

    @router.delete("/mcp")
    async def end_session(request: Request) -> Response:
        server = request.app.state.mcp_server
        server.end_session(request.headers.get("mcp-session-id", ""))
        return Response(status_code=204)

    @router.post("/mcp")
    async def mcp_http_endpoint(request: Request) -> Response:
        server = request.app.state.mcp_server
        if not request.app.state.mcp_enabled:
            raise HTTPException(403, "MCP is paused in HXScope.")
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Expected application/json.")
        try:
            payload = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "Invalid JSON body.") from exc

        headers = {}
        sid = request.headers.get("mcp-session-id") or request.headers.get("x-hxscope-bridge")
        if isinstance(payload, dict) and payload.get("method") == "initialize":
            sid = secrets.token_hex(16)
            headers["Mcp-Session-Id"] = sid
        key = sid or "stateless:" + request.headers.get("user-agent", "unknown")[:120]
        server.touch_session(key)
        messages = payload if isinstance(payload, list) else [payload]
        responses = []
        for msg in messages:
            result = await run_in_threadpool(server.handle_jsonrpc, msg)
            if result is not None:
                responses.append(result)
        if not responses:
            return Response(status_code=202)
        return JSONResponse(responses if isinstance(payload, list) else responses[0], headers=headers)

    def live_focus(request: Request):
        state = request.app.state
        focus = state.mcp_server.focus
        if not state.mcp_enabled or not focus or focus["project_dir"] != str(state.session.project_dir):
            return None
        trial = focus.get("_trial")
        if trial and (trial["session"] is not state.session or time.monotonic() > trial["expires"]):
            return None
        return focus

    @router.get("/api/mcp/preview/{event_id}")
    def get_preview(event_id: str, request: Request):
        focus = live_focus(request)
        if not focus or focus["id"] != event_id or "_trial" not in focus:
            raise HTTPException(404, "Preview no longer active.")
        return JSONResponse(focus["_trial"]["data"], headers={"Cache-Control": "no-store"})

    @router.get("/api/mcp/live")
    def get_mcp_live(request: Request) -> dict[str, Any]:
        server = request.app.state.mcp_server
        enabled = request.app.state.mcp_enabled
        focus = live_focus(request)
        return {
            "enabled": enabled,
            "qc_workers": server.scan_pool.limit,
            "qc": server.progress.data.copy() if server.progress.store is request.app.state.session.slice_store
                  and server.progress.data else None,
            "active_sessions": server.active_sessions() if enabled else 0,
            "focus": {k: v for k, v in focus.items() if k != "_trial"} if focus else None,
            "instance": request.app.state.mcp_instance,
            "revision": server.revision,
        }

    @router.post("/api/mcp/scan-workers")
    def set_scan_workers(payload: ScanWorkers, request: Request):
        pool = request.app.state.mcp_server.scan_pool
        pool.limit = payload.workers
        return {"workers": pool.limit, "effective": min(pool.limit, pool.capacity)}

    @router.post("/api/mcp/qc/{action}")
    def control_qc(action: Literal["pause", "resume", "stop"], request: Request):
        server = request.app.state.mcp_server
        try:
            return server.progress.control(action)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/api/mcp/revert")
    def revert_ai(payload: RevertAI, request: Request):
        state = request.app.state
        if str(state.session.project_dir) != payload.project_dir:
            raise HTTPException(409, "Project changed")
        if state.mcp_server.progress.data.get("state") in {"running", "paused"}:
            raise HTTPException(409, "Stop the active QC run before undoing an edit")
        result = state.mcp_server.call_tool("undo_or_reset", {
            "peptide_id": payload.peptide_id, "created": payload.created,
            "action": "undo_last_override", "reason": "Reverted from AI history"})
        if result["isError"]:
            raise HTTPException(409, result["content"][0]["text"])
        return get_mcp_status(request)

    @router.get("/api/mcp/status")
    def get_mcp_status(request: Request) -> dict[str, Any]:
        server = request.app.state.mcp_server
        base_url = _server_base_url(request)
        stdio_entry = build_stdio_entry(base_url)
        session = request.app.state.session
        edits = []
        if session.project_dir:
            with session.open_db() as db:
                edits = journal(db.conn)
        return {
            **get_mcp_live(request),
            "edits": edits, "project_dir": str(session.project_dir or ""),
            "session_ttl_sec": server.session_ttl,
            "token_path": str(token_path()),
            "endpoint_url": f"{base_url}/mcp",
            "base_url": base_url,
            "total_calls": server.total_calls,
            "tool_count": len(server.list_tools()),
            "skill_name": SKILL_NAME,
            "skill_available": resolve_bundled_skill_dir(SKILL_NAME) is not None,
            "clients": list_ai_clients_status(base_url),
            "activity": [asdict(entry) for entry in list(server.activity)[:12]],
            "config_snippet": {
                "mcpServers": {
                    "hxscope": stdio_entry,
                }
            },
            "claude_cli_command": (
                "claude mcp add hxscope -- " + shlex.join([stdio_entry["command"], *stdio_entry["args"]])
            ),
            "http_config_snippet": {
                "mcpServers": {
                    "hxscope": {
                        "type": "http",
                        "headers": {"Authorization": "Bearer <read from local mcp_token file>"},
                        "url": f"{base_url}/mcp",
                    }
                }
            },
        }

    @router.post("/api/mcp/toggle")
    def toggle_mcp(payload: ToggleMcpRequest, request: Request) -> dict[str, Any]:
        request.app.state.mcp_enabled = payload.enabled
        if not payload.enabled:
            progress = request.app.state.mcp_server.progress
            if progress.data.get("state") in {"running", "paused"}:
                progress.control("stop")
            request.app.state.mcp_server.end_session()
            request.app.state.mcp_server.focus = None
        return get_mcp_status(request)

    @router.post("/api/mcp/connect")
    def connect_client(payload: ClientActionRequest, request: Request) -> dict[str, Any]:
        base_url = _server_base_url(request)
        try:
            res = connect_ai_client(payload.client_id, base_url, include_skill=payload.include_skill)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record = getattr(request.app.state, "mcp_record", None)
        if record:
            record.touch(exist_ok=True)
        return {**res, "status": get_mcp_status(request)}

    @router.post("/api/mcp/disconnect")
    def disconnect_client(payload: ClientActionRequest, request: Request) -> dict[str, Any]:
        try:
            res = disconnect_ai_client(payload.client_id, remove_skill=payload.remove_skill)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {**res, "status": get_mcp_status(request)}

    @router.post("/api/mcp/install-skill")
    def install_skill_route(payload: InstallSkillRequest, request: Request) -> dict[str, Any]:
        try:
            res = install_skill(payload.target)
        except (FileNotFoundError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {**res, "status": get_mcp_status(request)}

    return router
