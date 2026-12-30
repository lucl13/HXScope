"""FastAPI endpoints for 3D protein structure loading, persistence, and residue-level metadata."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from pydantic import BaseModel

from hxscope.core.intrinsic_rates import compute_pfnet_dg_kj_mol
from hxscope.core.structure import (
    MAX_STRUCTURE_BYTES,
    analyze_structure_metadata,
    detect_structure_format,
    fetch_remote_structure,
    remove_project_structure_files,
    write_project_structure_file,
)


class LoadStructurePathRequest(BaseModel):
    path: str


class FetchStructureRequest(BaseModel):
    source: Literal["rcsb", "alphafold"] = "rcsb"
    identifier: str


class StructureSettingsRequest(BaseModel):
    chain: Optional[str] = None
    residue_offset: Optional[int] = None


def _build_structure_response(session, proj_dir: Path) -> dict:
    with session.open_db() as db:
        meta = db.get_meta("structure")
        protein_seq = str(db.get_meta("protein_sequence") or "")
        pfnet = db.get_meta("pfnet_result")

    pfnet_log_kex = None
    pfnet_dg_kj_mol = None
    pfnet_log_pf = None
    pfnet_confidence = None
    pfnet_sequence = None
    if isinstance(pfnet, dict) and isinstance(pfnet.get("log_kex"), list):
        pfnet_log_kex = pfnet.get("log_kex")
        pfnet_confidence = pfnet.get("confidence")
        pfnet_sequence = pfnet.get("protein_sequence")
        if isinstance(pfnet.get("dg_kj_mol"), list):
            pfnet_dg_kj_mol = pfnet.get("dg_kj_mol")
            pfnet_log_pf = pfnet.get("log_pf")
        else:
            seq_for_kint = str(pfnet_sequence or protein_seq or "")
            if seq_for_kint:
                pfnet_dg_kj_mol, pfnet_log_pf = compute_pfnet_dg_kj_mol(
                    sequence=seq_for_kint,
                    log_kex=pfnet_log_kex,
                    temperature_k=float(pfnet.get("temperature_k") or 293.15),
                    ph_read=float(pfnet.get("ph_read") or 7.0),
                    d2o_saturation=float(pfnet.get("d2o_saturation") or 1.0),
                )

    if not isinstance(meta, dict) or not meta.get("filename"):
        return {
            "loaded": False,
            "meta": None,
            "content": None,
            "protein_sequence": protein_seq,
            "pfnet_log_kex": pfnet_log_kex,
            "pfnet_dg_kj_mol": pfnet_dg_kj_mol,
            "pfnet_log_pf": pfnet_log_pf,
            "pfnet_confidence": pfnet_confidence,
            "pfnet_sequence": pfnet_sequence,
        }

    struct_path = proj_dir / str(meta["filename"])
    if not struct_path.is_file():
        return {
            "loaded": False,
            "meta": None,
            "content": None,
            "protein_sequence": protein_seq,
            "pfnet_log_kex": pfnet_log_kex,
            "pfnet_dg_kj_mol": pfnet_dg_kj_mol,
            "pfnet_log_pf": pfnet_log_pf,
            "pfnet_confidence": pfnet_confidence,
            "pfnet_sequence": pfnet_sequence,
        }

    content = struct_path.read_text(encoding="utf-8", errors="replace")
    return {
        "loaded": True,
        "meta": meta,
        "content": content,
        "protein_sequence": protein_seq,
        "pfnet_log_kex": pfnet_log_kex,
        "pfnet_dg_kj_mol": pfnet_dg_kj_mol,
        "pfnet_log_pf": pfnet_log_pf,
        "pfnet_confidence": pfnet_confidence,
        "pfnet_sequence": pfnet_sequence,
    }


def _persist_structure(
    session,
    proj_dir: Path,
    *,
    content: str,
    fmt: Literal["pdb", "cif"],
    name: str,
    source: str,
) -> dict:
    with session.open_db() as db:
        protein_seq = str(db.get_meta("protein_sequence") or "")
    meta = analyze_structure_metadata(
        content=content,
        fmt=fmt,
        name=name,
        source=source,
        protein_sequence=protein_seq,
    )
    write_project_structure_file(proj_dir, fmt, content)
    with session.open_db() as db:
        db.set_meta("structure", meta)
    return _build_structure_response(session, proj_dir)


def build_structure_router() -> APIRouter:
    router = APIRouter(prefix="/api/structure", tags=["structure"])

    @router.get("")
    def get_structure(request: Request) -> dict:
        session = request.app.state.session
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _build_structure_response(session, proj_dir)

    @router.post("/upload")
    async def upload_structure(
        request: Request, file: UploadFile = File(...)
    ) -> dict:
        session = request.app.state.session
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        raw = await file.read(MAX_STRUCTURE_BYTES + 1)
        if len(raw) > MAX_STRUCTURE_BYTES:
            raise HTTPException(
                status_code=413, detail="Structure file exceeds 25 MB limit."
            )
        if not raw:
            raise HTTPException(status_code=400, detail="Uploaded structure file is empty.")

        filename = file.filename or "structure.pdb"
        text = raw.decode("utf-8", errors="replace")
        try:
            fmt = detect_structure_format(filename, text)
            stem = Path(filename).stem or "Structure"
            return _persist_structure(
                session,
                proj_dir,
                content=text,
                fmt=fmt,
                name=stem,
                source=f"upload:{filename}",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/load-path")
    def load_structure_path(
        payload: LoadStructurePathRequest, request: Request
    ) -> dict:
        session = request.app.state.session
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        fp = Path(payload.path).expanduser()
        if not fp.is_file():
            raise HTTPException(status_code=404, detail=f"Structure file not found: {fp}")
        if fp.stat().st_size > MAX_STRUCTURE_BYTES:
            raise HTTPException(
                status_code=413, detail="Structure file exceeds 25 MB limit."
            )
        text = fp.read_text(encoding="utf-8", errors="replace")
        try:
            fmt = detect_structure_format(fp.name, text)
            return _persist_structure(
                session,
                proj_dir,
                content=text,
                fmt=fmt,
                name=fp.stem or fp.name,
                source=f"file:{fp.name}",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/fetch")
    def fetch_structure(payload: FetchStructureRequest, request: Request) -> dict:
        session = request.app.state.session
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            text, fmt, display_name, source_tag = fetch_remote_structure(
                payload.source, payload.identifier
            )
            return _persist_structure(
                session,
                proj_dir,
                content=text,
                fmt=fmt,
                name=display_name,
                source=source_tag,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @router.put("/settings")
    def update_structure_settings(
        payload: StructureSettingsRequest, request: Request
    ) -> dict:
        session = request.app.state.session
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        with session.open_db() as db:
            meta = db.get_meta("structure")
            if not isinstance(meta, dict):
                raise HTTPException(status_code=404, detail="No structure is loaded.")
            updated = dict(meta)
            if payload.chain is not None:
                valid_ids = {c["id"] for c in updated.get("chains", [])}
                if valid_ids and payload.chain not in valid_ids:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Chain '{payload.chain}' not found in loaded structure.",
                    )
                updated["chain"] = payload.chain
                matched = next(
                    (c for c in updated.get("chains", []) if c["id"] == payload.chain),
                    None,
                )
                if matched is not None:
                    updated["match_fraction"] = matched.get("match_fraction", 0.0)
            if payload.residue_offset is not None:
                updated["residue_offset"] = int(payload.residue_offset)
            db.set_meta("structure", updated)

        return _build_structure_response(session, proj_dir)

    @router.delete("")
    def delete_structure(request: Request) -> dict:
        session = request.app.state.session
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        remove_project_structure_files(proj_dir)
        with session.open_db() as db:
            db.set_meta("structure", None)
        return _build_structure_response(session, proj_dir)

    return router
