"""FastAPI application wiring API routes and optional built React frontend static assets."""

from __future__ import annotations

import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from hxscope import __version__
from hxscope.api.analysis import build_analysis_router
from hxscope.api.imports import build_import_router
from hxscope.api.mcp import build_mcp_router, initialize_mcp
from hxscope.api.pfnet import build_pfnet_router
from hxscope.api.state import BACKEND_ID, ProjectBusyError, ProjectSession
from hxscope.api.structure import build_structure_router
from hxscope.core import native
from hxscope.jobs.runner import JobManager, ProjectInUseError
from hxscope.mcp.local import LocalAccess, advertised_server
from hxscope.storage.slice_store import SliceArchiveError


class _ProjectAccess:
    """Keep readers and edits out of the archive publication window."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "").rstrip("/")
        if (
            scope["type"] != "http"
            or (not path.startswith("/api/") and path != "/mcp")
            or path in {"/api/health", "/api/jobs", "/api/mcp/live"}
            or path.startswith("/api/jobs/")
        ):
            return await self.app(scope, receive, send)
        try:
            with scope["app"].state.jobs.project_request():
                await self.app(scope, receive, send)
        except ProjectInUseError as exc:
            await JSONResponse({"detail": str(exc)}, status_code=409)(scope, receive, send)


def _resolve_default_frontend_dist() -> Optional[Path]:
    for env_key in ("HXSCOPE_FRONTEND_DIST", "OPEN_HDE_FRONTEND_DIST"):
        env_dir = os.environ.get(env_key)
        if env_dir:
            p = Path(env_dir)
            if (p / "index.html").exists():
                return p
    # 1. Monorepo sibling (editable dev install): <repo>/frontend/dist
    monorepo_candidate = Path(__file__).resolve().parents[3] / "frontend" / "dist"
    if (monorepo_candidate / "index.html").exists():
        return monorepo_candidate
    # 2. Bundled wheel static assets: hxscope/_frontend_dist
    bundled_candidate = Path(__file__).resolve().parent.parent / "_frontend_dist"
    if (bundled_candidate / "index.html").exists():
        return bundled_candidate
    return None


def create_app(
    project_dir: Optional[str | Path] = None,
    frontend_dist: Optional[str | Path] = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        url = os.getenv("HXSCOPE_SERVE_URL")
        try:
            if url:
                with advertised_server(app, url):
                    yield
            else:
                yield
        finally:
            app.state.mcp_server.close()

    app = FastAPI(title="HXScope API", version=__version__, lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=4)
    app.add_middleware(_ProjectAccess)
    app.add_middleware(LocalAccess)
    app.state.mcp_instance = secrets.token_hex(16)

    initial_proj = project_dir or os.environ.get("HXSCOPE_PROJECT")
    app.state.session = ProjectSession(initial_proj)
    app.state.jobs = JobManager()
    initialize_mcp(app)

    dist_path = Path(frontend_dist) if frontend_dist else _resolve_default_frontend_dist()
    ui_available = dist_path is not None and (dist_path / "index.html").exists()

    @app.exception_handler(ProjectBusyError)
    async def project_busy(_request, exc: ProjectBusyError):
        return JSONResponse(status_code=409, content={"detail": str(exc), "owner": exc.owner})

    @app.exception_handler(SliceArchiveError)
    async def slice_error(_request, exc: SliceArchiveError):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.get("/api/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "backend_id": BACKEND_ID,
            "version": __version__,
            "project_loaded": app.state.session.project_dir is not None,
            "ui_available": ui_available,
            "native": native.status(),
        }

    app.include_router(build_analysis_router())
    app.include_router(build_import_router())
    app.include_router(build_pfnet_router())
    app.include_router(build_structure_router())
    app.include_router(build_mcp_router())

    if ui_available and dist_path is not None:
        assets_dir = dist_path / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/", include_in_schema=False)
        def serve_index() -> FileResponse:
            return FileResponse(str(dist_path / "index.html"))

    return app


app = create_app()
