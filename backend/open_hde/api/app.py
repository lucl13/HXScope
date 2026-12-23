"""FastAPI application wiring API routes and optional built React frontend static assets."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from open_hde import __version__
from open_hde.api.analysis import build_analysis_router
from open_hde.api.imports import build_import_router
from open_hde.api.pfnet import build_pfnet_router
from open_hde.api.state import ProjectSession
from open_hde.jobs.runner import JobManager


def _resolve_default_frontend_dist() -> Optional[Path]:
    env_dir = os.environ.get("OPEN_HDE_FRONTEND_DIST")
    if env_dir:
        p = Path(env_dir)
        if (p / "index.html").exists():
            return p
    # Check monorepo sibling: open_hde/frontend/dist
    candidate = Path(__file__).resolve().parents[3] / "frontend" / "dist"
    if (candidate / "index.html").exists():
        return candidate
    return None


def create_app(
    project_dir: Optional[str | Path] = None,
    frontend_dist: Optional[str | Path] = None,
) -> FastAPI:
    app = FastAPI(title="OpenHDE API", version=__version__)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    initial_proj = project_dir or os.environ.get("OPEN_HDE_PROJECT")
    app.state.session = ProjectSession(initial_proj)
    app.state.jobs = JobManager()

    @app.get("/api/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "version": __version__,
            "project_loaded": app.state.session.project_dir is not None,
        }

    app.include_router(build_analysis_router())
    app.include_router(build_import_router())
    app.include_router(build_pfnet_router())

    dist_path = Path(frontend_dist) if frontend_dist else _resolve_default_frontend_dist()
    if dist_path is not None and (dist_path / "index.html").exists():
        assets_dir = dist_path / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/", include_in_schema=False)
        def serve_index() -> FileResponse:
            return FileResponse(str(dist_path / "index.html"))

    return app


app = create_app()
