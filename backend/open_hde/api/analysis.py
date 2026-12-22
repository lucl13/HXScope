"""FastAPI analysis, interactive curation, and CSV export endpoints."""

from __future__ import annotations

import dataclasses
import io
import tempfile
from pathlib import Path
from typing import Literal, Optional

import numpy as np
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from open_hde.core.deuterated import evaluate_window_override
from open_hde.core.fitting import fit_deuterated_envelope, fit_natural_envelope
from open_hde.core.uptake import build_raw_uptake_series, compute_raw_uptake
from open_hde.io.hxms_export import HxmsExportOptions, build_hxms_text
from open_hde.core.xic import (
    PeptideSlice,
    slice_xic_trace,
    sum_raw_spectrum_in_rt_window,
    sum_slice_in_rt_window,
)
from open_hde.models import (
    AnalysisConfig,
    ConfidenceLevel,
    EnvelopeFitResult,
    FitMode,
    MSFileSpec,
    MeasurementResult,
    PeptideTarget,
)
from open_hde.storage.project_db import ProjectDB, derive_peptide_qc
from open_hde.storage.slice_store import SliceStore


class OpenProjectRequest(BaseModel):
    project_dir: str


class EvaluateWindowRequest(BaseModel):
    rt_start_min: float
    rt_end_min: float
    fit_mode: FitMode = "unimodal"
    masked_channels: list[int] = Field(default_factory=list)
    confidence_override: Optional[ConfidenceLevel] = None
    commit: bool = True


class ConfidenceRequest(BaseModel):
    confidence: ConfidenceLevel


class PeptideQCRequest(BaseModel):
    confidence: Optional[ConfidenceLevel] = None


class SyncRTRequest(BaseModel):
    rt_start_min: float
    rt_end_min: float
    reference_group: Optional[str] = None


def _sort_files(files: list[MSFileSpec]) -> list[MSFileSpec]:
    """Order files cleanly: reference -> finite deuterated timepoints -> fully deuterated."""
    role_rank = {"reference": 0, "deuterated": 1, "fully_deuterated": 2}
    return sorted(
        files,
        key=lambda f: (
            f.state,
            role_rank.get(f.role, 3),
            f.timepoint_sec if f.role == "deuterated" else 0.0,
            f.replicate,
            f.file_id,
        ),
    )


def _format_tp_label(
    f: MSFileSpec,
    multi_state: bool = False,
    dup_index: Optional[int] = None,
) -> str:
    if f.role == "reference":
        base = "0s Ref"
    elif f.role == "fully_deuterated":
        base = "FD"
    else:
        t = f.timepoint_sec
        if t >= 1000 and t % 1000 == 0:
            base = f"{int(t // 1000)}ks"
        elif t == int(t):
            base = f"{int(t)}s"
        else:
            base = f"{t:g}s"
    if dup_index is not None:
        base = f"{base} #{dup_index}"
    if multi_state:
        return f"{f.state} · {base}"
    return base


def _build_file_labels(files: list[MSFileSpec]) -> dict[int, str]:
    """Generate unique, readable row labels across multi-state and duplicate FD files."""
    states = {f.state for f in files}
    multi_state = len(states) > 1
    counts: dict[tuple[str, str, float], int] = {}
    for f in files:
        key = (f.state, f.role, f.timepoint_sec)
        counts[key] = counts.get(key, 0) + 1
    seen: dict[tuple[str, str, float], int] = {}
    labels: dict[int, str] = {}
    for f in files:
        key = (f.state, f.role, f.timepoint_sec)
        dup_idx: Optional[int] = None
        if counts[key] > 1:
            seen[key] = seen.get(key, 0) + 1
            dup_idx = seen[key]
        labels[f.file_id] = _format_tp_label(f, multi_state=multi_state, dup_index=dup_idx)
    return labels


def _find_linked_reference(
    file_spec: MSFileSpec,
    files: list[MSFileSpec],
    meas_by_fid: dict[int, MeasurementResult],
) -> tuple[Optional[MSFileSpec], Optional[MeasurementResult]]:
    """Return the non-deuterated reference file and measurement linked to ``file_spec``."""
    refs = [f for f in files if f.role == "reference"]
    for r in refs:
        if r.reference_group == file_spec.reference_group and r.file_id in meas_by_fid:
            return r, meas_by_fid[r.file_id]
    for r in refs:
        if r.file_id in meas_by_fid:
            return r, meas_by_fid[r.file_id]
    return None, None


def _find_linked_fd_centroid(
    file_spec: MSFileSpec,
    files: list[MSFileSpec],
    meas_by_fid: dict[int, MeasurementResult],
) -> Optional[float]:
    fds = [f for f in files if f.role == "fully_deuterated"]
    for fd in fds:
        if fd.reference_group == file_spec.reference_group:
            m = meas_by_fid.get(fd.file_id)
            if m and m.confidence != "excluded" and m.fitted_centroid_mz > 0:
                return m.observed_centroid_mz if m.fit_mode == "centroid" else m.fitted_centroid_mz
    return None


def _xic_for_slice(
    target: PeptideTarget, slc: Optional[PeptideSlice], is_reference: bool
) -> tuple[list[float], list[float]]:
    if slc is None or len(slc.scan_rts) == 0:
        return [], []
    if is_reference:
        p0 = target.natural_envelope
        top_ch = [i for i, v in enumerate(p0) if v >= 0.05] or list(range(min(3, len(p0))))
        y = slice_xic_trace(slc, channel_indices=top_ch)
    else:
        y = slice_xic_trace(slc)
    return [float(x) for x in slc.scan_rts], [float(v) for v in y]


def _envelope_payload(
    target: PeptideTarget,
    slc: Optional[PeptideSlice],
    meas: MeasurementResult,
    is_reference: bool,
    include_raw_spectrum: bool = True,
) -> dict:
    p0 = np.asarray(target.natural_envelope, dtype=np.float64)
    if slc is None or len(slc.isotope_mzs) == 0:
        return {
            "fit_mode": meas.fit_mode,
            "isotope_mzs": [],
            "observed_intensities": [],
            "fitted_intensities": [],
            "residuals": [],
            "masked_channels": meas.masked_channels,
            "observed_centroid_mz": meas.observed_centroid_mz,
            "fitted_centroid_mz": meas.fitted_centroid_mz,
            "r2": meas.r2,
            "cosine": meas.cosine,
            "raw_mz": [],
            "raw_intensity": [],
            "bimodal_low_d": None,
            "bimodal_high_d": None,
            "bimodal_high_fraction": None,
        }

    ch_sum, _, _ = sum_slice_in_rt_window(slc, meas.rt_start_min, meas.rt_end_min)
    if is_reference:
        fit: EnvelopeFitResult = fit_natural_envelope(
            ch_sum, slc.isotope_mzs, p0, masked_channels=meas.masked_channels
        )
    else:
        fit = fit_deuterated_envelope(
            ch_sum,
            slc.isotope_mzs,
            p0,
            target.max_exchangeable,
            fit_mode=meas.fit_mode,
            masked_channels=meas.masked_channels,
        )

    raw_mz: list[float] = []
    raw_int: list[float] = []
    if include_raw_spectrum:
        rmz, rint = sum_raw_spectrum_in_rt_window(slc, meas.rt_start_min, meas.rt_end_min)
        # Keep top 400 display peaks if very dense profile spectrum
        if len(rmz) > 400:
            top_idx = np.argsort(rint)[-400:]
            top_idx.sort()
            rmz = rmz[top_idx]
            rint = rint[top_idx]
        raw_mz = [float(x) for x in rmz]
        raw_int = [float(x) for x in rint]

    return {
        "fit_mode": fit.fit_mode,
        "isotope_mzs": fit.isotope_mzs,
        "observed_intensities": fit.observed_intensities,
        "fitted_intensities": fit.fitted_intensities,
        "residuals": fit.residuals,
        "masked_channels": fit.masked_channels,
        "observed_centroid_mz": fit.observed_centroid_mz,
        "fitted_centroid_mz": fit.fitted_centroid_mz,
        "r2": fit.r2,
        "cosine": fit.cosine,
        "raw_mz": raw_mz,
        "raw_intensity": raw_int,
        "bimodal_low_d": fit.bimodal_low_d,
        "bimodal_high_d": fit.bimodal_high_d,
        "bimodal_high_fraction": fit.bimodal_high_fraction,
    }


def _build_peptide_detail(
    db: ProjectDB, slice_store: SliceStore, peptide_id: int
) -> dict:
    target = db.get_peptide(peptide_id)
    if target is None:
        raise HTTPException(status_code=404, detail=f"Peptide {peptide_id} not found")

    cfg = db.load_config()
    files = _sort_files(db.list_files())
    file_labels = _build_file_labels(files)
    files_by_id = {f.file_id: f for f in files}
    measurements = db.get_peptide_measurements(peptide_id)
    meas_by_fid = {m.file_id: m for m in measurements}
    present_files = [f for f in files if f.file_id in meas_by_fid]
    slices = slice_store.read_peptide_across_files(peptide_id, [f.file_id for f in present_files])

    # Pre-compute reference XIC traces by file_id
    ref_xic_cache: dict[int, tuple[list[float], list[float]]] = {}
    for f in present_files:
        if f.role == "reference":
            ref_xic_cache[f.file_id] = _xic_for_slice(target, slices.get(f.file_id), is_reference=True)

    def _compute_group_rt_range(group_files: list[MSFileSpec]) -> list[float]:
        anchor_rts: list[float] = []
        window_bounds: list[float] = []
        s_min = float("inf")
        s_max = float("-inf")
        for gf in group_files:
            slc = slices.get(gf.file_id)
            if slc is not None and len(slc.scan_rts) > 0:
                s_min = min(s_min, float(slc.scan_rts[0]))
                s_max = max(s_max, float(slc.scan_rts[-1]))
            gm = meas_by_fid.get(gf.file_id)
            if gm is not None and gm.apex_rt_min > 0:
                if gf.role == "reference":
                    anchor_rts.append(gm.apex_rt_min)
                window_bounds.extend([gm.rt_start_min, gm.rt_end_min])
        if anchor_rts:
            c = float(np.median(anchor_rts))
            r_min = min([max(0.0, c - 2.0)] + [b - 0.25 for b in window_bounds])
            r_max = max([c + 2.0] + [b + 0.25 for b in window_bounds])
        elif window_bounds:
            c = 0.5 * (min(window_bounds) + max(window_bounds))
            r_min = max(0.0, c - 2.0)
            r_max = c + 2.0
        elif target.input_rt_min is not None and target.input_rt_min > 0:
            c = float(target.input_rt_min)
            r_min = max(0.0, c - 2.0)
            r_max = c + 2.0
        elif s_min < s_max:
            r_min, r_max = s_min, s_max
        else:
            r_min, r_max = 0.0, 10.0
        if s_min < s_max:
            r_min = max(s_min, r_min)
            r_max = min(s_max, r_max)
        if r_max <= r_min + 0.05:
            r_max = r_min + 1.0
        return [float(r_min), float(r_max)]

    files_by_group: dict[str, list[MSFileSpec]] = {}
    for f in present_files:
        files_by_group.setdefault(f.reference_group, []).append(f)
    rt_range_by_group = {
        grp: _compute_group_rt_range(gfiles) for grp, gfiles in files_by_group.items()
    }
    shared_rt_min, shared_rt_max = _compute_group_rt_range(present_files)

    # Shared m/z axis across all timepoints
    all_iso_mzs = [
        float(x)
        for slc in slices.values()
        if len(slc.isotope_mzs) > 0
        for x in (slc.isotope_mzs[0], slc.isotope_mzs[-1])
    ]
    if all_iso_mzs:
        shared_mz_min = min(all_iso_mzs) - 0.6 / target.charge
        shared_mz_max = max(all_iso_mzs) + 0.6 / target.charge
    else:
        shared_mz_min = target.monoisotopic_mz - 0.6 / target.charge
        shared_mz_max = target.monoisotopic_mz + (target.max_exchangeable + 6) / target.charge

    rows: list[dict] = []
    ref_centroid_mz = target.natural_centroid_mz
    ref_apex_rt: Optional[float] = None
    fd_uptake_da: Optional[float] = None
    fd_uptake_pct: Optional[float] = None

    for f in present_files:
        m = meas_by_fid.get(f.file_id)
        if m is None:
            continue
        slc = slices.get(f.file_id)
        is_ref = f.role == "reference"
        if is_ref and m.observed_centroid_mz > 0:
            ref_centroid_mz = m.observed_centroid_mz
            ref_apex_rt = m.apex_rt_min
        if f.role == "fully_deuterated" and m.confidence != "excluded" and m.uptake_da is not None:
            fd_uptake_da = m.uptake_da
            fd_uptake_pct = m.uptake_pct

        xic_rts, xic_int = _xic_for_slice(target, slc, is_reference=is_ref)
        ref_file, ref_m = _find_linked_reference(f, present_files, meas_by_fid)
        ref_rts, ref_int = (
            ref_xic_cache.get(ref_file.file_id, ([], []))
            if (ref_file is not None and not is_ref)
            else ([], [])
        )
        row_ref_centroid = (
            ref_m.observed_centroid_mz
            if (ref_m is not None and ref_m.observed_centroid_mz > 0)
            else target.natural_centroid_mz
        )
        row_ref_apex = (
            ref_m.apex_rt_min if (ref_m is not None and ref_m.apex_rt_min > 0) else None
        )
        row_input_rt = m.expected_rt_min if is_ref else None

        env = _envelope_payload(target, slc, m, is_reference=is_ref, include_raw_spectrum=True)
        rows.append(
            {
                "file": dataclasses.asdict(f),
                "label": file_labels.get(f.file_id, _format_tp_label(f)),
                "rt_range": rt_range_by_group.get(f.reference_group, [float(shared_rt_min), float(shared_rt_max)]),
                "ref_centroid_mz": float(row_ref_centroid),
                "ref_apex_rt": row_ref_apex,
                "input_rt_min": row_input_rt if row_input_rt is not None else target.input_rt_min,
                "measurement": dataclasses.asdict(m),
                "xic": {
                    "rts": xic_rts,
                    "intensities": xic_int,
                    "ref_rts": ref_rts,
                    "ref_intensities": ref_int,
                },
                "envelope": env,
            }
        )

    raw_pts, raw_summaries = build_raw_uptake_series(
        measurements, files_by_id, include_low_confidence=True
    )
    peptide_qc, peptide_qc_manual = derive_peptide_qc(target, measurements, files_by_id)

    return {
        "peptide": dataclasses.asdict(target),
        "peptide_qc": peptide_qc,
        "peptide_qc_manual": peptide_qc_manual,
        "config": dataclasses.asdict(cfg),
        "shared_rt_range": [float(shared_rt_min), float(shared_rt_max)],
        "shared_mz_range": [float(shared_mz_min), float(shared_mz_max)],
        "ref_centroid_mz": float(ref_centroid_mz),
        "ref_apex_rt": ref_apex_rt,
        "input_rt_min": target.input_rt_min,
        "can_undo": db.has_undo_history(peptide_id),
        "fd_uptake_da": fd_uptake_da,
        "fd_uptake_pct": fd_uptake_pct,
        "rows": rows,
        "raw_uptake": {
            "points": [dataclasses.asdict(p) for p in raw_pts],
            "summaries": [dataclasses.asdict(s) for s in raw_summaries],
        },
        "confidence_counts": db.confidence_summary(),
    }


def _recompute_group_uptake_after_ref_or_fd_change(
    db: ProjectDB,
    target: PeptideTarget,
    changed_file: MSFileSpec,
    files: list[MSFileSpec],
    cfg: AnalysisConfig,
) -> None:
    """Propagate updated M_ND or M_FD centroids to linked deuterated measurements."""
    meas_by_fid = {m.file_id: m for m in db.get_peptide_measurements(target.peptide_id)}
    for f in files:
        if f.role == "reference":
            continue
        if f.reference_group != changed_file.reference_group:
            continue
        if f.file_id == changed_file.file_id:
            continue
        m = meas_by_fid.get(f.file_id)
        if m is None:
            continue
        _, ref_m = _find_linked_reference(f, files, meas_by_fid)
        ref_cent = (
            ref_m.observed_centroid_mz
            if (ref_m is not None and ref_m.observed_centroid_mz > 0)
            else target.natural_centroid_mz
        )
        fd_cent = (
            None
            if f.role == "fully_deuterated"
            else _find_linked_fd_centroid(f, files, meas_by_fid)
        )
        sample_cent = (
            m.observed_centroid_mz if m.fit_mode == "centroid" else m.fitted_centroid_mz
        )
        u_da, u_pct = compute_raw_uptake(
            sample_centroid_mz=sample_cent,
            ref_centroid_mz=ref_cent,
            charge=target.charge,
            max_exchangeable=target.max_exchangeable,
            d2o_fraction=cfg.d2o_fraction,
            fd_centroid_mz=fd_cent,
        )
        m.uptake_da = u_da
        m.uptake_pct = u_pct
        if m.is_manual:
            db.apply_manual_override(m, action="ref_or_fd_cascade")
        else:
            db.save_auto_measurements([m])


def build_analysis_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["analysis"])

    @router.get("/project")
    def get_project(request: Request) -> dict:
        session = request.app.state.session
        if session.project_dir is None:
            return {"loaded": False, "project_dir": None}

        with session.open_db() as db:
            files = _sort_files(db.list_files())
            file_labels = _build_file_labels(files)
            files_by_id = {f.file_id: f for f in files}
            peptides = db.list_peptides()
            all_meas = db.get_all_measurements()
            meas_by_key = {(m.peptide_id, m.file_id): m for m in all_meas}

            peptide_items = []
            for p in peptides:
                statuses = []
                pep_meas: list[MeasurementResult] = []
                for f in files:
                    m = meas_by_key.get((p.peptide_id, f.file_id))
                    if m is None:
                        continue
                    pep_meas.append(m)
                    statuses.append(
                        {
                            "file_id": f.file_id,
                            "label": file_labels.get(f.file_id, _format_tp_label(f)),
                            "role": f.role,
                            "timepoint_sec": f.timepoint_sec,
                            "confidence": m.confidence,
                            "is_manual": m.is_manual,
                            "r2": m.r2,
                            "uptake_da": m.uptake_da,
                        }
                    )
                pep_qc, pep_qc_manual = derive_peptide_qc(p, pep_meas, files_by_id)
                peptide_items.append(
                    {
                        "peptide_id": p.peptide_id,
                        "sequence": p.sequence,
                        "charge": p.charge,
                        "start": p.start,
                        "end": p.end,
                        "max_exchangeable": p.max_exchangeable,
                        "monoisotopic_mz": p.monoisotopic_mz,
                        "peptide_qc": pep_qc,
                        "peptide_qc_manual": pep_qc_manual,
                        "statuses": statuses,
                    }
                )

            return {
                "loaded": True,
                "name": db.get_meta("name", Path(session.project_dir).stem),
                "project_dir": str(session.project_dir),
                "protein_name": db.get_meta("protein_name"),
                "config": dataclasses.asdict(db.load_config()),
                "confidence_counts": db.confidence_summary(),
                "files": [
                    {**dataclasses.asdict(f), "label": file_labels.get(f.file_id, _format_tp_label(f))}
                    for f in files
                ],
                "peptides": peptide_items,
            }

    @router.post("/project/open")
    def open_project(payload: OpenProjectRequest, request: Request) -> dict:
        session = request.app.state.session
        try:
            session.open(payload.project_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return get_project(request)

    @router.get("/peptides/{peptide_id}")
    def get_peptide_detail(peptide_id: int, request: Request) -> dict:
        session = request.app.state.session
        try:
            _, slice_store = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        with session.open_db() as db:
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.post("/peptides/{peptide_id}/files/{file_id}/evaluate")
    def evaluate_window(
        peptide_id: int,
        file_id: int,
        payload: EvaluateWindowRequest,
        request: Request,
    ) -> dict:
        session = request.app.state.session
        try:
            _, slice_store = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        with session.open_db() as db:
            target = db.get_peptide(peptide_id)
            if target is None:
                raise HTTPException(status_code=404, detail=f"Peptide {peptide_id} not found")
            files = _sort_files(db.list_files())
            files_by_id = {f.file_id: f for f in files}
            file_spec = files_by_id.get(file_id)
            if file_spec is None:
                raise HTTPException(status_code=404, detail=f"File {file_id} not found")

            slc = slice_store.read_slice(file_id, peptide_id)
            if slc is None:
                raise HTTPException(status_code=404, detail="Pre-extracted slice not found")

            cfg = db.load_config()
            meas_by_fid = {m.file_id: m for m in db.get_peptide_measurements(peptide_id)}
            cur_m = meas_by_fid.get(file_id)
            _, ref_m = _find_linked_reference(file_spec, files, meas_by_fid)
            is_ref = file_spec.role == "reference"
            fd_cent = (
                None
                if file_spec.role in {"reference", "fully_deuterated"}
                else _find_linked_fd_centroid(file_spec, files, meas_by_fid)
            )
            expected_rt = cur_m.expected_rt_min if cur_m is not None else None

            new_m, fit = evaluate_window_override(
                target=target,
                slc=slc,
                rt_start_min=payload.rt_start_min,
                rt_end_min=payload.rt_end_min,
                fit_mode=payload.fit_mode,
                masked_channels=payload.masked_channels,
                ref_result=ref_m,
                expected_rt_min=expected_rt,
                config=cfg,
                fd_centroid_mz=fd_cent,
                is_reference=is_ref,
                is_manual=True,
            )
            if payload.confidence_override is not None:
                new_m.confidence = payload.confidence_override
                new_m.status_note = f"Manual override ({payload.confidence_override})"

            if payload.commit:
                db.apply_manual_override(new_m, action="evaluate_override")
                if file_spec.role in {"reference", "fully_deuterated"}:
                    _recompute_group_uptake_after_ref_or_fd_change(
                        db, target, file_spec, files, cfg
                    )
                return _build_peptide_detail(db, slice_store, peptide_id)

            # Fast preview mode: return updated row + preview uptake without writing SQLite
            meas_by_fid[file_id] = new_m
            raw_pts, raw_summaries = build_raw_uptake_series(
                list(meas_by_fid.values()), files_by_id, include_low_confidence=True
            )
            env = _envelope_payload(
                target, slc, new_m, is_reference=is_ref, include_raw_spectrum=False
            )
            return {
                "preview": True,
                "file_id": file_id,
                "measurement": dataclasses.asdict(new_m),
                "envelope": env,
                "raw_uptake": {
                    "points": [dataclasses.asdict(p) for p in raw_pts],
                    "summaries": [dataclasses.asdict(s) for s in raw_summaries],
                },
            }

    @router.post("/peptides/{peptide_id}/files/{file_id}/confidence")
    def override_confidence(
        peptide_id: int,
        file_id: int,
        payload: ConfidenceRequest,
        request: Request,
    ) -> dict:
        session = request.app.state.session
        _, slice_store = session.require_open()
        with session.open_db() as db:
            m = db.get_measurement(peptide_id, file_id)
            if m is None:
                raise HTTPException(status_code=404, detail="Measurement not found")
            m.confidence = payload.confidence
            m.status_note = f"Manual confidence ({payload.confidence})"
            db.apply_manual_override(m, action="confidence_override")
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.post("/peptides/{peptide_id}/files/{file_id}/reset")
    def reset_single_measurement(
        peptide_id: int, file_id: int, request: Request
    ) -> dict:
        session = request.app.state.session
        _, slice_store = session.require_open()
        with session.open_db() as db:
            restored = db.reset_to_auto(peptide_id, file_id)
            if restored is None:
                raise HTTPException(status_code=404, detail="Measurement not found")
            target = db.get_peptide(peptide_id)
            files = _sort_files(db.list_files())
            fspec = next((f for f in files if f.file_id == file_id), None)
            if target and fspec and fspec.role in {"reference", "fully_deuterated"}:
                _recompute_group_uptake_after_ref_or_fd_change(
                    db, target, fspec, files, db.load_config()
                )
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.post("/peptides/{peptide_id}/sync-rt")
    def sync_rt_across_peptide(
        peptide_id: int, payload: SyncRTRequest, request: Request
    ) -> dict:
        session = request.app.state.session
        _, slice_store = session.require_open()
        with session.open_db() as db:
            target = db.get_peptide(peptide_id)
            if target is None:
                raise HTTPException(status_code=404, detail="Peptide not found")
            files = _sort_files(db.list_files())
            cfg = db.load_config()
            # Update references first, then FD, then deuterated so centroids cascade properly
            for role_phase in ("reference", "fully_deuterated", "deuterated"):
                meas_by_fid = {m.file_id: m for m in db.get_peptide_measurements(peptide_id)}
                for f in files:
                    if f.role != role_phase:
                        continue
                    if payload.reference_group and f.reference_group != payload.reference_group:
                        continue
                    slc = slice_store.read_slice(f.file_id, peptide_id)
                    cur_m = meas_by_fid.get(f.file_id)
                    if slc is None or cur_m is None:
                        continue
                    _, ref_m = _find_linked_reference(f, files, meas_by_fid)
                    fd_cent = (
                        None
                        if f.role in {"reference", "fully_deuterated"}
                        else _find_linked_fd_centroid(f, files, meas_by_fid)
                    )
                    new_m, _ = evaluate_window_override(
                        target=target,
                        slc=slc,
                        rt_start_min=payload.rt_start_min,
                        rt_end_min=payload.rt_end_min,
                        fit_mode=cur_m.fit_mode,
                        masked_channels=cur_m.masked_channels,
                        ref_result=ref_m,
                        expected_rt_min=cur_m.expected_rt_min,
                        config=cfg,
                        fd_centroid_mz=fd_cent,
                        is_reference=(f.role == "reference"),
                        is_manual=True,
                    )
                    db.apply_manual_override(new_m, action="sync_rt")
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.post("/peptides/{peptide_id}/qc")
    def set_peptide_qc(
        peptide_id: int, payload: PeptideQCRequest, request: Request
    ) -> dict:
        session = request.app.state.session
        _, slice_store = session.require_open()
        with session.open_db() as db:
            ok = db.set_peptide_qc(peptide_id, payload.confidence)
            if not ok:
                raise HTTPException(status_code=404, detail="Peptide not found")
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.post("/peptides/{peptide_id}/reset")
    def reset_all_peptide_measurements(peptide_id: int, request: Request) -> dict:
        session = request.app.state.session
        _, slice_store = session.require_open()
        with session.open_db() as db:
            db.set_peptide_qc(peptide_id, None)
            for m in db.get_peptide_measurements(peptide_id):
                db.reset_to_auto(peptide_id, m.file_id)
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.post("/peptides/{peptide_id}/undo")
    def undo_peptide_override(peptide_id: int, request: Request) -> dict:
        session = request.app.state.session
        _, slice_store = session.require_open()
        with session.open_db() as db:
            undone = db.undo_last_override(peptide_id)
            if undone is not None:
                changed_fid, _ = undone
                target = db.get_peptide(peptide_id)
                files = _sort_files(db.list_files())
                fspec = next((f for f in files if f.file_id == changed_fid), None)
                if target and fspec and fspec.role in {"reference", "fully_deuterated"}:
                    _recompute_group_uptake_after_ref_or_fd_change(
                        db, target, fspec, files, db.load_config()
                    )
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.get("/export/hxms")
    def export_hxms(
        request: Request,
        protein_name: Optional[str] = None,
        protein_state: str = "APO",
        temperature_k: float = 293.15,
        ph_read: float = 6.17,
        d2o_saturation: Optional[float] = None,
        include_confidences: str = "high,medium",
        respect_peptide_qc: bool = True,
        envelope_source: Literal["observed", "fitted"] = "observed",
    ) -> StreamingResponse:
        session = request.app.state.session
        try:
            proj_dir, slice_store = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        valid_levels = {"high", "medium", "low"}
        parsed_confs = tuple(
            c.strip().lower()
            for c in include_confidences.split(",")
            if c.strip().lower() in valid_levels
        ) or ("high", "medium")

        opts = HxmsExportOptions(
            protein_name=protein_name,
            protein_state=protein_state,
            temperature_k=temperature_k,
            ph_read=ph_read,
            d2o_saturation=d2o_saturation,
            include_confidences=parsed_confs,  # type: ignore[arg-type]
            respect_peptide_qc=respect_peptide_qc,
            envelope_source=envelope_source,
        )

        with session.open_db() as db:
            proj_name = str(db.get_meta("name", proj_dir.stem))
            hxms_text, stats = build_hxms_text(db, slice_store, options=opts)

        safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in proj_name)
        return StreamingResponse(
            io.BytesIO(hxms_text.encode("utf-8")),
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{safe_name}.hxms"',
                "X-HXMS-Rows": str(stats["total_rows"]),
                "X-HXMS-Peptides": str(stats["unique_peptides"]),
            },
        )

    @router.get("/export/csv")
    def export_csv(request: Request) -> StreamingResponse:
        session = request.app.state.session
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        with session.open_db() as db:
            proj_name = str(db.get_meta("name", proj_dir.stem))
            with tempfile.NamedTemporaryFile(suffix=".csv", delete=True) as tmp:
                db.export_uptake_csv(tmp.name)
                csv_bytes = Path(tmp.name).read_bytes()

        safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in proj_name)
        return StreamingResponse(
            io.BytesIO(csv_bytes),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}_uptake.csv"'},
        )

    return router
