"""Serve isolated demo workspaces using the production analysis router.

Default seed priority:
1. Explicit `seed` argument (used by tests / custom embedding)
2. `HXSCOPE_DEMO_PROJECT` environment variable (pointing to any `.hdxproj` dir)
3. Bundled curated GR1 real-data demo (`site/demo_data/gr1_demo.hdxproj`)
4. Synthetic Apo/Bound comparison demo generated in a temporary directory

Each visitor session copies only `project.sqlite` (~0.5 MB) and shares the
read-only `slices/` directory via symlink for millisecond startup and low
memory/disk overhead under concurrent public traffic.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import uuid

from fastapi import FastAPI, HTTPException
from starlette.responses import JSONResponse

from hxscope.api.analysis import build_analysis_router
from hxscope.api.state import ProjectSession
from comparison_demo import create_comparison_demo

DEFAULT_GR1_DEMO = Path(__file__).resolve().parents[1] / "demo_data" / "gr1_demo.hdxproj"


def _resolve_default_seed() -> Path | None:
    env_path = os.environ.get("HXSCOPE_DEMO_PROJECT", "").strip()
    if env_path:
        candidate = Path(env_path).expanduser().resolve()
        if (candidate / "project.sqlite").is_file():
            return candidate
        raise FileNotFoundError(
            f"HXSCOPE_DEMO_PROJECT does not contain project.sqlite: {candidate}"
        )
    if (DEFAULT_GR1_DEMO / "project.sqlite").is_file():
        return DEFAULT_GR1_DEMO.resolve()
    return None


def _clone_session_project(seed: Path, dest: Path) -> None:
    """Create an isolated writable project copy sharing read-only slices/."""
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(seed / "project.sqlite", dest / "project.sqlite")
    seed_slices = seed / "slices"
    if seed_slices.exists():
        os.symlink(seed_slices.resolve(), dest / "slices", target_is_directory=True)


@dataclass
class DemoSession:
    app: FastAPI
    path: Path
    touched: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def create_demo_app(seed: Path | None = None, ttl: float = 1800, capacity: int = 32) -> FastAPI:
    sessions: dict[str, DemoSession] = {}

    @asynccontextmanager
    async def lifespan(app):
        with tempfile.TemporaryDirectory(prefix="hxscope_website_") as directory:
            app.state.directory = Path(directory)
            resolved = seed if seed is not None else _resolve_default_seed()
            if resolved is not None:
                app.state.seed = resolved
            else:
                app.state.seed = app.state.directory / "seed.hdxproj"
                await asyncio.to_thread(create_comparison_demo, app.state.seed)
            yield
            sessions.clear()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/demo-api/health")
    def health():
        return {"status": "ok"}

    @app.post("/demo-api/session")
    async def new_session():
        # No awaits during capacity check / insertion; requests cannot oversubscribe the pool.
        now = time.monotonic()
        for key, session in list(sessions.items()):
            if now - session.touched > ttl and not session.lock.locked():
                shutil.rmtree(session.path)
                del sessions[key]
        if len(sessions) >= capacity:
            raise HTTPException(503, "The demo is busy. Please try again later.")
        key = uuid.uuid4().hex
        directory = app.state.directory / f"{key}.hdxproj"
        _clone_session_project(app.state.seed, directory)
        child = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        child.state.session = ProjectSession(directory)
        child.include_router(build_analysis_router())
        sessions[key] = DemoSession(child, directory)
        return {"base_url": f"/demo-api/s/{key}"}

    class SessionDispatcher:
        async def __call__(self, scope, receive, send):
            path = scope["path"][len(scope.get("root_path", "")) :]
            parts = path.strip("/").split("/", 1)
            key = parts[0]
            endpoint = "/" + parts[1] if len(parts) > 1 else "/"
            method = scope["method"]
            # Deliberately expose only curation and export. No filesystem browsing,
            # arbitrary project opening, import jobs, or model execution.
            allowed = (
                (
                    method == "GET"
                    and (
                        endpoint in ("/api/project", "/api/uptake-grid")
                        or re.fullmatch(r"/api/peptides/\d+", endpoint)
                        or endpoint in ("/api/export/csv", "/api/export/hxms")
                    )
                )
                or (method == "PUT" and endpoint == "/api/project/settings")
                or (
                    method == "POST"
                    and re.fullmatch(
                        r"/api/peptides/\d+/(?:reviewed|qc|undo|reset|sync-rt|sync-mask|files/\d+/(?:evaluate|confidence|reset))",
                        endpoint,
                    )
                )
            )
            if not allowed:
                await JSONResponse(
                    {"detail": "This action is not available in the website demo."},
                    status_code=403,
                )(scope, receive, send)
                return
            session = sessions.get(key)
            if session is None or time.monotonic() - session.touched > ttl:
                await JSONResponse(
                    {"detail": "Demo session expired. Reload the demo to start again."},
                    status_code=410,
                )(scope, receive, send)
                return
            async with session.lock:
                session.touched = time.monotonic()
                child_scope = dict(scope, root_path=scope.get("root_path", "") + "/" + key)
                try:
                    await session.app(child_scope, receive, send)
                finally:
                    session.touched = time.monotonic()

    app.mount("/demo-api/s", SessionDispatcher())
    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(create_demo_app(), host="127.0.0.1", port=8766)
