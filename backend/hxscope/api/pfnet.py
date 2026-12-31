"""FastAPI endpoints for running PFNet prediction and inspecting stored results."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from hxscope.core.pfnet_runner import (
    PFNET_REPO_URL,
    PfnetRunOptions,
    resolve_pfnet_environment,
    run_pfnet_for_project,
    summarize_pfnet_result,
)
from hxscope.models import ConfidenceLevel


class RunPfnetRequest(BaseModel):
    protein_name: Optional[str] = None
    protein_state: str = "APO"
    temperature_k: float = 293.15
    ph_read: float = 6.17
    d2o_saturation: Optional[float] = None
    include_confidences: list[ConfidenceLevel] = Field(
        default_factory=lambda: ["high", "medium", "low"]
    )
    respect_peptide_qc: bool = True
    model_type: Literal["envelope", "centroid"] = "envelope"
    pfnet_root: Optional[str] = None


def build_pfnet_router() -> APIRouter:
    router = APIRouter(prefix="/api/pfnet", tags=["pfnet"])

    @router.get("/status")
    def pfnet_status(request: Request) -> dict:
        root, py = resolve_pfnet_environment()
        session = request.app.state.session
        summary = None
        if session.project_dir is not None:
            with session.open_db() as db:
                summary = summarize_pfnet_result(db.get_meta("pfnet_result"))
        return {
            "available": py is not None and py.exists(),
            "pfnet_root": str(root) if root else None,
            "pfnet_python": str(py) if py else None,
            "pfnet_repo_url": PFNET_REPO_URL,
            "result": summary,
        }

    @router.post("/run")
    def run_pfnet(payload: RunPfnetRequest, request: Request) -> dict:
        session = request.app.state.session
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        root, py = resolve_pfnet_environment(payload.pfnet_root)
        if py is None or not py.exists():
            checked = f" (checked {root})" if root else ""
            raise HTTPException(
                status_code=400,
                detail=(
                    f"PFNet environment not found{checked}. "
                    f"Install PFNet from {PFNET_REPO_URL} (pixi install) and set "
                    "HXSCOPE_PFNET_ROOT or enter your PFNet directory path."
                ),
            )

        valid_confs = tuple(
            c for c in payload.include_confidences if c in {"high", "medium", "low"}
        ) or ("high", "medium")
        opts = PfnetRunOptions(
            protein_name=payload.protein_name,
            protein_state=payload.protein_state,
            temperature_k=payload.temperature_k,
            ph_read=payload.ph_read,
            d2o_saturation=payload.d2o_saturation,
            include_confidences=valid_confs,  # type: ignore[arg-type]
            respect_peptide_qc=payload.respect_peptide_qc,
            model_type=payload.model_type,
            pfnet_root=payload.pfnet_root,
        )

        with session.open_db() as db:
            before = (summarize_pfnet_result(db.get_meta("pfnet_result")) or {}).get("ae_mean")
        state = request.app.state

        def worker(on_progress):
            res = run_pfnet_for_project(proj_dir, options=opts, progress_callback=on_progress)
            summary = summarize_pfnet_result(res) or {}
            after = summary.get("ae_mean")
            summary["previous_ae_mean"] = before
            summary["delta_ae_mean"] = after - before if before is not None and after is not None else None
            if state.session is session and hasattr(state, "mcp_server"):
                state.mcp_server.revision += 1
            return summary

        job = request.app.state.jobs.submit(worker, f"PFNet · {proj_dir.name}")
        return {"job_id": job.job_id, "status": job.status}

    @router.delete("")
    def clear_pfnet(request: Request) -> dict:
        session = request.app.state.session
        try:
            session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        with session.open_db() as db:
            db.set_meta("pfnet_result", None)
        return {"cleared": True}

    return router
