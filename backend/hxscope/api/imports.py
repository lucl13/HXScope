"""FastAPI endpoints for the visual Import Wizard: peptide preview, file browsing, metadata guessing, and async builds."""

from __future__ import annotations

import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field, StrictBool

from hxscope.io.fasta import project_protein
from hxscope.io.hxms_import import load_hxms_to_project
from hxscope.io.peptide_list import (
    DuplicatePolicy,
    PeptideColumnMapping,
    RTUnit,
    preview_peptide_list,
)
from hxscope.io.vendor_readers import (
    check_ms_path_readable,
    detect_ms_format,
    get_baf2sql_status,
    install_baf2sql_library,
    is_ms_bundle_dir,
    ms_path_size_bytes,
)
from hxscope.models import AnalysisConfig, FileRole, FitMode
from hxscope.pipeline import InputFileEntry, build_project

def _upload_directory() -> Path:
    if not hasattr(os, "getuid"):
        return Path(tempfile.mkdtemp(prefix="hxscope-uploads-"))
    path = Path(tempfile.gettempdir()) / f"hxscope-uploads-{os.getuid()}"
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f"Expected a private upload directory: {path}")
    return path


_UPLOAD_DIR = _upload_directory()


@contextmanager
def _staged_project(destination: Path):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(destination):
        raise FileExistsError(f"Choose a new project path. Already exists: {destination}")
    with tempfile.TemporaryDirectory(prefix=".hxscope-build-", dir=destination.parent) as tmp:
        staged = Path(tmp) / destination.name
        yield staged
        if not (staged / "project.sqlite").is_file():
            raise ValueError("The project database is missing.")
        if os.path.lexists(destination):
            raise FileExistsError(f"Project already exists: {destination}")
        staged.rename(destination)


def _import_hxms(source: Path, output_project_dir: Path, project_name: str) -> dict:
    dest = output_project_dir
    if dest.suffix != ".hdxproj":
        dest = dest.with_name(f"{dest.name}.hdxproj")
    with _staged_project(dest) as staged:
        summary = load_hxms_to_project(source, staged, project_name=project_name)
    summary["project_dir"] = str(dest)
    return summary


class PreviewPathRequest(BaseModel):
    path: str
    sheet_name: Optional[str] = None
    delimiter: Optional[str] = None
    max_rows: int = 15


class BrowseFilesRequest(BaseModel):
    directory: Optional[str] = None
    extensions: list[str] = Field(default_factory=list)


class SuggestMSMetadataRequest(BaseModel):
    paths: list[str]


class InstallBaf2SqlRequest(BaseModel):
    accepted_terms: StrictBool


class BuildColumnMappingPayload(BaseModel):
    sequence: str
    start: Optional[str] = None
    end: Optional[str] = None
    charge: Optional[str] = None
    rt: Optional[str] = None
    protein: Optional[str] = None
    rt_unit: RTUnit = "auto"
    default_charges: list[int] = Field(default_factory=lambda: [1, 2, 3])
    duplicate_policy: DuplicatePolicy = "keep_first"
    sheet_name: Optional[str] = None
    delimiter: Optional[str] = None


class BuildFilePayload(BaseModel):
    path: str
    role: FileRole
    state: str = "Apo"
    timepoint_sec: float = 0.0
    replicate: int = 1
    reference_group: str = "default"
    name: Optional[str] = None


class BuildConfigPayload(BaseModel):
    ppm_tolerance: float = 10.0
    d2o_fraction: float = 0.90
    nterm_fast_exchange: int = 1
    ref_rt_search_half_width_min: float = 1.5
    deut_rt_search_half_width_min: float = 0.75
    default_fit_mode: FitMode = "unimodal"


class BuildProjectRequest(BaseModel):
    project_name: str
    output_dir: str
    peptide_list_path: str
    fasta_path: Optional[str] = None
    protein_sequence: Optional[str] = None
    column_mapping: BuildColumnMappingPayload
    files: list[BuildFilePayload]
    config: BuildConfigPayload = Field(default_factory=BuildConfigPayload)
    auto_open: bool = True


class LoadHxmsRequest(BaseModel):
    hxms_path: str
    output_dir: Optional[str] = None
    project_name: Optional[str] = None
    auto_open: bool = True


_TIME_RE = re.compile(
    r"(?:^|[_\-\s])(\d+(?:\.\d+)?)\s*(ks|sec|s|min|m|hr|h)(?:$|[_\-\s\.])",
    re.IGNORECASE,
)
_REP_RE = re.compile(r"(?:^|[_\-\s])(?:rep|r|replicate)[_\-]?(\d+)(?:$|[_\-\s\.])", re.IGNORECASE)


def guess_ms_file_metadata(path_str: str) -> dict:
    """Heuristically guess role, timepoint (sec), state, and replicate from an MS filename."""
    p = Path(path_str)
    stem = p.stem
    low = stem.lower()

    role: FileRole = "deuterated"
    timepoint_sec = 60.0

    # Check fully deuterated tokens first
    if re.search(r"(?:^|[_\-\s])(fd|full_?deut|fully_?deuterated|maxd|100pct)(?:$|[_\-\s\.])", low):
        role = "fully_deuterated"
        timepoint_sec = -1.0
    elif re.search(r"(?:^|[_\-\s])(0s|0sec|0min|allh|nd|non_?deut|undeut|msms|ref|ctrl)(?:$|[_\-\s\.])", low):
        role = "reference"
        timepoint_sec = 0.0
    else:
        m = _TIME_RE.search(stem)
        if m:
            val = float(m.group(1))
            unit = m.group(2).lower()
            if unit == "ks":
                timepoint_sec = val * 1000.0
            elif unit in {"s", "sec"}:
                timepoint_sec = val
            elif unit in {"m", "min"}:
                timepoint_sec = val * 60.0
            elif unit in {"h", "hr"}:
                timepoint_sec = val * 3600.0
            if timepoint_sec == 0.0:
                role = "reference"

    rep = 1
    rm = _REP_RE.search(stem)
    if rm:
        rep = max(1, int(rm.group(1)))

    condition = re.search(r"(?:^|[_\-\s])(np|ap|fp)(?:$|[_\-\s\.])", low)
    group = condition or re.search(r"(?:^|[_\-\s])(rep\d+)(?:$|[_\-\s\.])", low)
    ref_group = group.group(1) if group else "default"
    state = condition.group(1).upper() if condition else "Apo"
    if "holo" in low:
        state = "Holo"
    elif "mut" in low:
        state = "Mutant"
    elif "wt" in low:
        state = "WT"

    fmt = detect_ms_format(p) if p.exists() else None
    return {
        "path": str(p),
        "name": p.name,
        "role": role,
        "state": state,
        "timepoint_sec": timepoint_sec,
        "replicate": rep,
        "reference_group": ref_group,
        "format_label": fmt.label if fmt and fmt.format_id != "unknown" else None,
    }


def _preview_dict(path: Path, sheet_name: Optional[str], delimiter: Optional[str], max_rows: int) -> dict:
    delim = None if delimiter in (None, "", "auto") else ("\t" if delimiter == "\\t" else delimiter)
    prev = preview_peptide_list(path, max_rows=max_rows, sheet_name=sheet_name, delimiter=delim)
    return {
        "path": str(path.resolve()),
        "file_name": path.name,
        "columns": prev.columns,
        "sample_rows": prev.sample_rows,
        "total_rows": prev.total_rows,
        "suggested_mapping": prev.suggested_mapping,
        "suggested_rt_unit": prev.suggested_rt_unit,
        "sheet_names": prev.sheet_names,
        "detected_delimiter": prev.detected_delimiter,
    }


def build_import_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["import"])

    @router.get("/import/baf2sql/status")
    def baf2sql_status() -> dict:
        return get_baf2sql_status()

    @router.post("/import/baf2sql/install")
    def install_baf2sql(payload: InstallBaf2SqlRequest) -> dict:
        try:
            return install_baf2sql_library(accepted_terms=payload.accepted_terms)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.post("/import/upload-peptides")
    async def upload_peptide_file(
        file: UploadFile = File(...),
        sheet_name: Optional[str] = Form(default=None),
        delimiter: Optional[str] = Form(default=None),
    ) -> dict:
        orig_name = Path(file.filename or "peptides.csv").name
        safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in orig_name)
        dest = _UPLOAD_DIR / f"{uuid.uuid4().hex[:8]}_{safe_name}"
        content = await file.read()
        dest.write_bytes(content)
        try:
            return _preview_dict(dest, sheet_name=sheet_name, delimiter=delimiter, max_rows=15)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to parse peptide list: {exc}") from exc

    @router.post("/import/preview-peptides")
    def preview_peptide_path(payload: PreviewPathRequest) -> dict:
        p = Path(payload.path).expanduser()
        if not p.is_file():
            raise HTTPException(status_code=404, detail=f"File not found: {p}")
        try:
            return _preview_dict(
                p,
                sheet_name=payload.sheet_name,
                delimiter=payload.delimiter,
                max_rows=payload.max_rows,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to parse peptide list: {exc}") from exc

    @router.post("/import/browse")
    def browse_directory(payload: BrowseFilesRequest) -> dict:
        base_str = payload.directory or os.getcwd()
        base = Path(base_str).expanduser().resolve()
        if not base.exists() or not base.is_dir():
            raise HTTPException(status_code=404, detail=f"Directory not found: {base}")

        ext_filter = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in payload.extensions}
        dirs: list[dict] = []
        files: list[dict] = []

        try:
            entries = sorted(base.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=f"Permission denied: {base}") from exc

        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_dir():
                    if is_ms_bundle_dir(entry) and ext_filter and entry.suffix.lower() in ext_filter:
                        fmt = detect_ms_format(entry)
                        size_mb = ms_path_size_bytes(entry) / (1024 * 1024)
                        files.append(
                            {
                                "name": entry.name,
                                "path": str(entry),
                                "ext": entry.suffix.lower(),
                                "size_mb": round(size_mb, 2),
                                "is_bundle": True,
                                "format_label": fmt.label,
                            }
                        )
                    else:
                        dirs.append(
                            {
                                "name": entry.name,
                                "path": str(entry),
                                "is_project": (entry / "project.sqlite").exists(),
                            }
                        )
                elif entry.is_file():
                    if ext_filter and entry.suffix.lower() not in ext_filter:
                        continue
                    size_mb = entry.stat().st_size / (1024 * 1024)
                    fmt = detect_ms_format(entry)
                    files.append(
                        {
                            "name": entry.name,
                            "path": str(entry),
                            "ext": entry.suffix.lower(),
                            "size_mb": round(size_mb, 2),
                            "is_bundle": False,
                            "format_label": fmt.label if fmt.supported else None,
                        }
                    )
            except OSError:
                continue

        parent = str(base.parent) if base.parent != base else None
        return {
            "current_dir": str(base),
            "parent_dir": parent,
            "directories": dirs[:200],
            "files": files[:400],
        }

    @router.post("/import/suggest-ms-metadata")
    def suggest_ms_metadata(payload: SuggestMSMetadataRequest) -> dict:
        items = [guess_ms_file_metadata(p) for p in payload.paths]
        return {"files": items}

    @router.post("/import/build")
    def start_project_build(payload: BuildProjectRequest, request: Request) -> dict:
        try:
            protein = project_protein(payload.fasta_path, payload.protein_sequence)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if not payload.files:
            raise HTTPException(
                status_code=400,
                detail="At least one MS acquisition (.mzML, .mzXML, .raw, or .d) is required.",
            )
        pep_path = Path(payload.peptide_list_path).expanduser()
        if not pep_path.is_file():
            raise HTTPException(status_code=404, detail=f"Peptide list not found: {pep_path}")
        for f in payload.files:
            fp = Path(f.path).expanduser()
            try:
                check_ms_path_readable(fp)
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        out_dir = Path(payload.output_dir).expanduser().resolve()
        if out_dir.suffix != ".hdxproj":
            out_dir = out_dir.with_name(f"{out_dir.name}.hdxproj")
        if out_dir.exists():
            raise HTTPException(status_code=409, detail=f"Choose a new project path. Already exists: {out_dir}")

        cm = payload.column_mapping
        delim = None if cm.delimiter in (None, "", "auto") else ("\t" if cm.delimiter == "\\t" else cm.delimiter)
        col_map = PeptideColumnMapping(
            sequence=cm.sequence,
            start=cm.start or None,
            end=cm.end or None,
            charge=cm.charge or None,
            rt=cm.rt or None,
            protein=cm.protein or None,
            rt_unit=cm.rt_unit,
            default_charges=cm.default_charges or [1, 2, 3],
            duplicate_policy=cm.duplicate_policy,
            sheet_name=cm.sheet_name or None,
            delimiter=delim,
        )

        cfg = AnalysisConfig(
            ppm_tolerance=payload.config.ppm_tolerance,
            d2o_fraction=payload.config.d2o_fraction,
            nterm_fast_exchange=payload.config.nterm_fast_exchange,
            ref_rt_search_half_width_min=payload.config.ref_rt_search_half_width_min,
            deut_rt_search_half_width_min=payload.config.deut_rt_search_half_width_min,
            default_fit_mode=payload.config.default_fit_mode,
        )

        entries = [
            InputFileEntry(
                path=str(Path(f.path).expanduser().resolve()),
                role=f.role,
                state=f.state,
                timepoint_sec=0.0 if f.role == "reference" else (-1.0 if f.role == "fully_deuterated" else f.timepoint_sec),
                replicate=f.replicate,
                reference_group=f.reference_group or "default",
                name=f.name or Path(f.path).name,
            )
            for f in payload.files
        ]

        session = request.app.state.session
        jobs = request.app.state.jobs

        def worker(progress_cb) -> dict:
            with _staged_project(out_dir) as staged:
                summary = build_project(
                    project_dir=staged,
                    project_name=payload.project_name.strip() or out_dir.stem,
                    peptide_list_path=pep_path,
                    column_mapping=col_map,
                    input_files=entries,
                    protein=protein,
                    config=cfg,
                    progress_callback=progress_cb,
                )
            if payload.auto_open:
                session.open(out_dir)
            return {
                "project_dir": str(out_dir),
                "peptides_count": summary.peptides_count,
                "files_count": summary.files_count,
                "confidence_counts": summary.confidence_counts,
                "resolved_rt_unit": summary.import_report.resolved_rt_unit,
                "warnings": summary.import_report.warnings,
            }

        job_state = jobs.submit(worker, out_dir.name)
        return job_state.to_dict()

    @router.post("/import/load-hxms")
    def load_hxms_from_path(payload: LoadHxmsRequest, request: Request) -> dict:
        hxms_p = Path(payload.hxms_path).expanduser().resolve()
        if not hxms_p.is_file():
            raise HTTPException(status_code=404, detail=f"HXMS file not found: {hxms_p}")

        if payload.output_dir:
            out_dir = Path(payload.output_dir).expanduser().resolve()
        else:
            out_dir = _UPLOAD_DIR / f"{hxms_p.stem}_{uuid.uuid4().hex[:6]}.hdxproj"

        try:
            summary = _import_hxms(
                hxms_p,
                output_project_dir=out_dir,
                project_name=payload.project_name or hxms_p.stem,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to load HXMS file: {exc}") from exc

        if payload.auto_open:
            request.app.state.session.open(summary["project_dir"])
        return summary

    @router.post("/import/upload-hxms")
    async def upload_and_load_hxms(
        request: Request,
        file: UploadFile = File(...),
        project_name: Optional[str] = Form(default=None),
        auto_open: bool = Form(default=True),
    ) -> dict:
        suffix = Path(file.filename or "data.hxms").suffix or ".hxms"
        stem = Path(file.filename or "hxms_project").stem
        safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("_") or "hxms_project"
        dest_hxms = _UPLOAD_DIR / f"{uuid.uuid4().hex[:8]}_{safe_stem}{suffix}"
        raw = await file.read()
        if not raw:
            raise HTTPException(status_code=400, detail="Uploaded HXMS file is empty.")
        dest_hxms.write_bytes(raw)

        out_dir = _UPLOAD_DIR / f"{safe_stem}_{uuid.uuid4().hex[:6]}.hdxproj"
        try:
            summary = _import_hxms(
                dest_hxms,
                output_project_dir=out_dir,
                project_name=(project_name or "").strip() or safe_stem,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to parse HXMS file: {exc}") from exc

        if auto_open:
            request.app.state.session.open(summary["project_dir"])
        return summary

    @router.get("/jobs")
    def list_jobs(request: Request) -> list[dict]:
        return request.app.state.jobs.recent()

    @router.get("/jobs/{job_id}")
    def get_job_status(job_id: str, request: Request) -> dict:
        job = request.app.state.jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        return job

    return router
