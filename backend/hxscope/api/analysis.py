"""FastAPI analysis, interactive curation, and CSV export endpoints."""

from __future__ import annotations

import asyncio
import dataclasses
import io
import logging
import sqlite3
import tempfile
import uuid
import weakref
from collections import Counter
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import unquote

import numpy as np
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from hxscope.api.state import ProjectSession
from hxscope.core.chemistry import max_exchangeable_amides
from hxscope.core.deuterated import evaluate_window_override, reference_centroid
from hxscope.core.fitting import fit_deuterated_envelope, fit_natural_envelope
from hxscope.core.pfnet_runner import (
    predict_pfnet_uptake_curve,
    reconstruct_pfnet_envelope,
    resolve_pfnet_environment,
    summarize_pfnet_result,
)
from hxscope.core.reference import best_references, file_reference_sources
from hxscope.core.uptake import (
    build_raw_uptake_series,
    compute_raw_uptake,
    fd_control_centroid,
    normalize_peptide_uptake as _normalize_display,
)
from hxscope.io.hxms_export import HxmsExportOptions, build_hxms_text
from hxscope.io import mobility
from hxscope.io.vendor_readers import check_ms_path_readable
from hxscope.pipeline import (
    InputFileEntry,
    add_runs_to_project,
    append_peptides_to_project,
    delete_run_from_project,
    recalculate_project,
    replace_run_in_project,
)
from hxscope.core.xic import (
    PeptideSlice,
    WindowIntegralCache,
    extend_peptide_slice_rt,
    slice_xic_trace,
    sum_raw_spectrum_in_rt_window,
)
from hxscope.models import (
    AnalysisConfig,
    ConfidenceLevel,
    EnvelopeFitResult,
    FitMode,
    MSFileSpec,
    MeasurementResult,
    PeptideTarget,
)
from hxscope.storage.project_db import ProjectDB, derive_peptide_qc
from hxscope.storage.slice_store import (
    DEFAULT_SLICE_CACHE_MB,
    MAX_SLICE_CACHE_MB,
    MIN_SLICE_CACHE_MB,
    SliceStore,
)


class OpenProjectRequest(BaseModel):
    project_dir: str


class EvaluateWindowRequest(BaseModel):
    mobility_window: Optional[tuple[float, float]] = None
    rt_start_min: float
    rt_end_min: float
    fit_mode: FitMode = "unimodal"
    masked_channels: list[int] = Field(default_factory=list)
    confidence_override: Optional[ConfidenceLevel] = None
    commit: bool = True
    fast_patch: bool = False


class ExtendRTRequest(BaseModel):
    direction: Literal["left", "right"]
    extend_min: float = Field(default=3.0, gt=0.0, le=30.0)
    current_rt_range: Optional[list[float]] = None
    fast_patch: bool = False


class ConfidenceRequest(BaseModel):
    confidence: ConfidenceLevel
    fast_patch: bool = False


class PeptideQCRequest(BaseModel):
    confidence: Optional[ConfidenceLevel] = None


class SyncRTRequest(BaseModel):
    rt_start_min: float
    rt_end_min: float
    reference_group: Optional[str] = None


class SyncMaskRequest(BaseModel):
    masked_channels: list[int] = Field(default_factory=list)
    reference_group: Optional[str] = None
    include_reference: bool = False


class PeptideReviewedRequest(BaseModel):
    reviewed: bool


class RevertHistoryRequest(BaseModel):
    peptide_id: int
    created: str
    project_dir: Optional[str] = None


class SampleMetadataUpdate(BaseModel):
    file_id: int
    role: Literal["reference", "deuterated", "fully_deuterated"]
    state: str
    timepoint_sec: float
    replicate: int = 1
    reference_group: str = "default"


class HistoryLimitRequest(BaseModel):
    max_history: int = Field(strict=True, ge=1, le=2**53 - 1)


class SliceCacheRequest(BaseModel):
    slice_cache_mb: int = Field(strict=True, ge=MIN_SLICE_CACHE_MB, le=MAX_SLICE_CACHE_MB)


class ProjectSettingsRequest(BaseModel):
    name: Optional[str] = None
    protein_name: Optional[str] = None
    protein_sequence: Optional[str] = None
    d2o_fraction: Optional[float] = None
    ppm_tolerance: Optional[float] = None
    nterm_fast_exchange: Optional[int] = None
    default_fit_mode: Optional[FitMode] = None
    ref_rt_search_half_width_min: Optional[float] = None
    deut_rt_search_half_width_min: Optional[float] = None
    files: Optional[list[SampleMetadataUpdate]] = None


class RecalculateProjectRequest(BaseModel):
    settings: Optional[ProjectSettingsRequest] = None
    preserve_manual: bool = True
    reextract_raw: bool = False


class AddRunPayload(BaseModel):
    path: str
    role: Literal["reference", "deuterated", "fully_deuterated"]
    state: str = "Apo"
    timepoint_sec: float = 0.0
    replicate: int = 1
    reference_group: str = "default"
    name: Optional[str] = None


class AddRunsRequest(BaseModel):
    files: list[AddRunPayload]


class ReplaceRunRequest(BaseModel):
    path: str
    role: Optional[Literal["reference", "deuterated", "fully_deuterated"]] = None
    state: Optional[str] = None
    timepoint_sec: Optional[float] = None
    replicate: Optional[int] = None
    reference_group: Optional[str] = None
    preserve_manual: bool = False


class AppendPeptidesRequest(BaseModel):
    sequences_text: Optional[str] = None
    default_charges: list[int] = Field(default_factory=lambda: [1, 2, 3])
    peptide_list_path: Optional[str] = None


class PlotColorsRequest(BaseModel):
    states: dict[str, str] = Field(default_factory=dict)
    pfnet: Optional[str] = None
    fit: Optional[str] = None
    fd_line: Optional[str] = None


def _sanitize_hex_color(val: Optional[str]) -> Optional[str]:
    if not isinstance(val, str):
        return None
    s = val.strip()
    if len(s) == 7 and s.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in s[1:]):
        return s.lower()
    return None


def _sanitize_plot_colors(raw: object) -> dict:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, object] = {}
    states_in = raw.get("states")
    if isinstance(states_in, dict):
        clean_states = {}
        for k, v in states_in.items():
            key = str(k).strip()
            col = _sanitize_hex_color(v)
            if key and col:
                clean_states[key] = col
        if clean_states:
            out["states"] = clean_states
    for field in ("pfnet", "fit", "fd_line"):
        col = _sanitize_hex_color(raw.get(field))
        if col:
            out[field] = col
    return out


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
        base = f"{int(t) if t == int(t) else t}s"
    if dup_index is not None:
        base = f"{base} #{dup_index}"
    if multi_state:
        return f"{f.state} · {base}"
    return base


def _build_file_labels(files: list[MSFileSpec]) -> dict[int, str]:
    """Generate unique, readable row labels across multi-state and duplicate FD files."""
    states = {f.state for f in files if f.role != "fully_deuterated"}
    shared = {f.file_id for f in files if f.role == "fully_deuterated" and f.state not in states}
    multi_state = len(states) > 1 or bool(shared and any(
        f.role == "fully_deuterated" and f.file_id not in shared for f in files
    ))
    keys = {
        f.file_id: ("" if f.file_id in shared else f.state, f.role, f.timepoint_sec)
        for f in files
    }
    counts = Counter(keys.values())
    seen: dict[tuple[str, str, float], int] = {}
    labels: dict[int, str] = {}
    for f in files:
        key = keys[f.file_id]
        dup_idx: Optional[int] = None
        if counts[key] > 1:
            seen[key] = seen.get(key, 0) + 1
            dup_idx = seen[key]
        labels[f.file_id] = _format_tp_label(
            f, multi_state=multi_state and f.file_id not in shared, dup_index=dup_idx
        )
    return labels


def _sources(db: ProjectDB, files: list[MSFileSpec]) -> dict[str, str]:
    return file_reference_sources(files, fallback=db.get_meta("source_type") != "hxms")


def _linked_references(
    db: ProjectDB, files: list[MSFileSpec], measurements: dict[int, MeasurementResult]
) -> dict[str, MeasurementResult]:
    best = best_references(files, measurements)
    return {g: best[src] for g, src in _sources(db, files).items() if src in best}


def _find_linked_fd_centroid(
    file_spec: MSFileSpec,
    files: list[MSFileSpec],
    meas_by_fid: dict[int, MeasurementResult],
) -> Optional[float]:
    values = [fd_control_centroid(meas_by_fid[f.file_id]) for f in files
              if f.role == "fully_deuterated" and f.reference_group == file_spec.reference_group
              and f.file_id in meas_by_fid]
    valid = [v for v in values if v is not None]
    return float(np.mean(valid)) if valid else None


_MAX_DISPLAY_XIC_POINTS = 900


def _compact_xic(
    rts: np.ndarray, y: np.ndarray, max_points: int = _MAX_DISPLAY_XIC_POINTS
) -> tuple[list[float], list[float]]:
    n = len(rts)
    if n <= max_points:
        return (
            [round(float(x), 4) for x in rts],
            [round(float(v), 1) for v in y],
        )
    # Peak-preserving min/max decimation: keeps endpoints plus the min and max of each bucket.
    buckets = max(1, (max_points - 2) // 2)
    edges = np.linspace(1, n - 1, buckets + 1, dtype=int)
    indices = [0]
    for b in range(buckets):
        lo, hi = int(edges[b]), int(edges[b + 1])
        if hi <= lo:
            continue
        seg = y[lo:hi]
        i_min = lo + int(np.argmin(seg))
        i_max = lo + int(np.argmax(seg))
        if i_min < i_max:
            indices.append(i_min)
            indices.append(i_max)
        elif i_max < i_min:
            indices.append(i_max)
            indices.append(i_min)
        else:
            indices.append(i_min)
    indices.append(n - 1)
    idx = np.asarray(indices, dtype=int)
    return (
        [round(float(x), 4) for x in rts[idx]],
        [round(float(v), 1) for v in y[idx]],
    )


def _xic_for_slice(
    target: PeptideTarget, slc: Optional[PeptideSlice], is_reference: bool
) -> tuple[list[float], list[float]]:
    if slc is None or len(slc.scan_rts) <= 1:
        return [], []
    if is_reference:
        p0 = target.natural_envelope
        top_ch = [i for i, v in enumerate(p0) if v >= 0.05] or list(range(min(3, len(p0))))
        y = slice_xic_trace(slc, channel_indices=top_ch)
    else:
        y = slice_xic_trace(slc)
    return _compact_xic(slc.scan_rts, y)


def _resolve_target_coords(
    target: PeptideTarget, protein_sequence: str
) -> Optional[tuple[int, int]]:
    if target.start is not None and target.end is not None and target.start >= 1 and target.end >= target.start:
        return int(target.start), int(target.end)
    if protein_sequence:
        idx = protein_sequence.upper().find(target.sequence.upper())
        if idx >= 0:
            return idx + 1, idx + len(target.sequence)
    return None


def _normalized_t0_from_slice(
    target: PeptideTarget,
    slc: Optional[PeptideSlice],
    ref_m: Optional[MeasurementResult],
    integral_cache: WindowIntegralCache,
) -> np.ndarray:
    if slc is not None and ref_m is not None and len(slc.isotope_mzs) > 0:
        ch_sum, _, _ = integral_cache(
            slc, ref_m.rt_start_min, ref_m.rt_end_min, target=target, is_reference=True
        )
        obs = np.maximum(np.asarray(ch_sum, dtype=np.float64), 0.0)
        for ch in ref_m.masked_channels:
            if 0 <= ch < len(obs):
                obs[ch] = 0.0
        s = float(obs.sum())
        if s > 0.0:
            return obs / s
    p0 = np.maximum(np.asarray(target.natural_envelope, dtype=np.float64), 0.0)
    s0 = float(p0.sum())
    return (p0 / s0) if s0 > 0.0 else p0


def _envelope_payload(
    target: PeptideTarget,
    slc: Optional[PeptideSlice],
    meas: MeasurementResult,
    is_reference: bool,
    integral_cache: WindowIntegralCache,
    include_raw_spectrum: bool = True,
    pfnet_result: Optional[dict] = None,
    protein_sequence: str = "",
    file_spec: Optional[MSFileSpec] = None,
    t0_env: Optional[np.ndarray] = None,
    precomputed_fit: Optional[EnvelopeFitResult] = None,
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
            "pfnet": None,
        }

    if precomputed_fit is not None:
        fit = precomputed_fit
        ch_sum = np.asarray(fit.observed_intensities, dtype=np.float64)
    else:
        ch_sum, _, _ = integral_cache(
            slc, meas.rt_start_min, meas.rt_end_min, target=target, is_reference=is_reference
        )
        if is_reference and meas.fit_mode != "centroid":
            fit = fit_natural_envelope(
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

    pfnet_overlay = None
    if (
        isinstance(pfnet_result, dict)
        and pfnet_result.get("log_kex")
        and meas.confidence != "excluded"
        and file_spec is not None
        and file_spec.role == "deuterated"
        and file_spec.timepoint_sec > 0.0
    ):
        coords = _resolve_target_coords(target, protein_sequence)
        if coords is not None:
            pfnet_overlay = reconstruct_pfnet_envelope(
                start_pos=coords[0],
                end_pos=coords[1],
                time_sec=float(file_spec.timepoint_sec),
                t0_env=(t0_env if t0_env is not None else p0),
                isotope_mzs=slc.isotope_mzs,
                obs_intensities=ch_sum,
                masked_channels=meas.masked_channels,
                pfnet_result=pfnet_result,
                obs_uptake_da=meas.uptake_da,
            )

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
        "pfnet": pfnet_overlay,
    }


def _apply_mobility(
    run, target, slc, cfg, window, *, rt_window: Optional[tuple[float, float]] = None
):
    if not (0 < window[0] < window[1] and np.isfinite(window[1])):
        raise HTTPException(422, "Invalid inverse mobility window.")
    try:
        if slc.tims_sparse is not None:
            return mobility.gate_from_tims_sparse(
                slc, window, cfg.ppm_tolerance, rt_window=rt_window
            )
        if rt_window is not None and getattr(mobility.gated_slice, "__module__", "") == mobility.__name__:
            return mobility.gated_slice(
                run.path, target, slc, cfg.ppm_tolerance, window, rt_window=rt_window
            )
        return mobility.gated_slice(run.path, target, slc, cfg.ppm_tolerance, window)
    except (ValueError, OSError, RuntimeError, ImportError) as exc:
        raise HTTPException(422, f"Cannot apply mobility window. {exc}") from exc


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
    fd_summary = _normalize_display(measurements, files_by_id, target, cfg)
    meas_by_fid = {m.file_id: m for m in measurements}
    refs = _linked_references(db, files, meas_by_fid)
    present_files = [f for f in files if f.file_id in meas_by_fid]
    slices = slice_store.read_peptide_selected_slices(
        peptide_id, [meas_by_fid[f.file_id] for f in present_files], ppm=cfg.ppm_tolerance
    )

    # Pre-compute reference XIC traces and normalized t0 envelopes by file_id
    peptide_qc, peptide_qc_manual = derive_peptide_qc(target, measurements, files_by_id)
    raw_pfnet_result = db.get_meta("pfnet_result")
    pfnet_result = (
        raw_pfnet_result
        if (isinstance(raw_pfnet_result, dict) and peptide_qc != "excluded")
        else None
    )
    protein_seq = str(db.get_meta("protein_sequence") or "")
    ref_xic_cache: dict[int, tuple[list[float], list[float]]] = {}
    ref_t0_cache: dict[int, np.ndarray] = {}
    for f in present_files:
        if f.role == "reference":
            ref_xic_cache[f.file_id] = _xic_for_slice(target, slices.get(f.file_id), is_reference=True)
            if pfnet_result and pfnet_result.get("log_kex"):
                ref_t0_cache[f.file_id] = _normalized_t0_from_slice(
                    target, slices.get(f.file_id), meas_by_fid.get(f.file_id), slice_store.integral_cache
                )

    def _compute_group_rt_range(group_files: list[MSFileSpec]) -> tuple[list[float], float]:
        anchor_rts: list[float] = []
        window_bounds: list[float] = []
        max_win_width = 0.0
        s_min = float("inf")
        s_max = float("-inf")
        max_slice_span = 0.0
        for gf in group_files:
            slc = slices.get(gf.file_id)
            if slc is not None and len(slc.scan_rts) > 0:
                lo_s = float(slc.scan_rts[0])
                hi_s = float(slc.scan_rts[-1])
                s_min = min(s_min, lo_s)
                s_max = max(s_max, hi_s)
                max_slice_span = max(max_slice_span, hi_s - lo_s)
            gm = meas_by_fid.get(gf.file_id)
            if gm is not None and gm.apex_rt_min > 0:
                if gf.role == "reference":
                    anchor_rts.append(gm.apex_rt_min)
                window_bounds.extend([gm.rt_start_min, gm.rt_end_min])
                if gm.rt_end_min > gm.rt_start_min:
                    max_win_width = max(max_win_width, gm.rt_end_min - gm.rt_start_min)
        span = max(4.0, max_win_width + 0.5)
        if max_slice_span > 0.05:
            span = min(span, max_slice_span)
        if anchor_rts:
            c = float(np.median(anchor_rts))
            r_min = max(0.0, c - 0.5 * span)
            r_max = r_min + span
        elif window_bounds:
            c = 0.5 * (min(window_bounds) + max(window_bounds))
            r_min = max(0.0, c - 0.5 * span)
            r_max = r_min + span
        elif target.input_rt_min is not None and target.input_rt_min > 0:
            c = float(target.input_rt_min)
            r_min = max(0.0, c - 0.5 * span)
            r_max = r_min + span
        elif s_min < s_max:
            r_min, r_max = s_min, s_max
            span = max(0.5, r_max - r_min)
        else:
            r_min, r_max = 0.0, 10.0
            span = 10.0
        if s_min < s_max:
            if r_min < s_min:
                r_min = s_min
                r_max = min(s_max, r_min + span)
            if r_max > s_max:
                r_max = s_max
                r_min = max(s_min, r_max - span)
        if r_max <= r_min + 0.05:
            r_max = r_min + 1.0
        return [float(r_min), float(r_max)], float(r_max - r_min)

    files_by_group: dict[str, list[MSFileSpec]] = {}
    for f in present_files:
        files_by_group.setdefault(f.reference_group, []).append(f)
    rt_range_by_group: dict[str, list[float]] = {}
    rt_span_by_group: dict[str, float] = {}
    for grp, gfiles in files_by_group.items():
        rng, gspan = _compute_group_rt_range(gfiles)
        rt_range_by_group[grp] = rng
        rt_span_by_group[grp] = gspan
    (shared_rt_min, shared_rt_max), shared_rt_span = _compute_group_rt_range(present_files)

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

    for f in present_files:
        m = meas_by_fid.get(f.file_id)
        if m is None:
            continue
        slc = slices.get(f.file_id)
        is_ref = f.role == "reference"
        if is_ref and m.observed_centroid_mz > 0:
            ref_centroid_mz = m.observed_centroid_mz
            ref_apex_rt = m.apex_rt_min

        xic_rts, xic_int = (
            ref_xic_cache[f.file_id] if is_ref else _xic_for_slice(target, slc, is_reference=False)
        )
        ref_m = refs.get(f.reference_group)
        ref_file = files_by_id[ref_m.file_id] if ref_m else None
        ref_rts, ref_int = (
            ref_xic_cache.get(ref_file.file_id, ([], []))
            if (ref_file is not None and not is_ref)
            else ([], [])
        )
        row_ref_centroid = reference_centroid(target, ref_m)
        row_ref_apex = (
            ref_m.apex_rt_min if (ref_m is not None and ref_m.apex_rt_min > 0) else None
        )
        row_input_rt = m.expected_rt_min if is_ref else None

        row_t0_env = (
            ref_t0_cache.get(ref_file.file_id)
            if (ref_file is not None and not is_ref)
            else None
        )
        env = _envelope_payload(
            target,
            slc,
            m,
            is_reference=is_ref,
            integral_cache=slice_store.integral_cache,
            include_raw_spectrum=True,
            pfnet_result=pfnet_result if isinstance(pfnet_result, dict) else None,
            protein_sequence=protein_seq,
            file_spec=f,
            t0_env=row_t0_env,
        )
        base_lo, base_hi = rt_range_by_group.get(
            f.reference_group, [float(shared_rt_min), float(shared_rt_max)]
        )
        group_span = rt_span_by_group.get(f.reference_group, float(shared_rt_span))
        row_lo, row_hi = float(base_lo), float(base_hi)
        cached_rt_range: Optional[list[float]] = None
        if slc is not None and len(slc.scan_rts) > 0:
            slc_lo = float(slc.scan_rts[0])
            slc_hi = float(slc.scan_rts[-1])
            cached_rt_range = [slc_lo, slc_hi]
            # If this row's active RT window lies outside the group's default viewport,
            # pan this row's viewport while keeping the exact same time span across TPs.
            if m.rt_end_min > m.rt_start_min and (
                m.rt_start_min < row_lo + 0.15 or m.rt_end_min > row_hi - 0.15
            ):
                win_c = 0.5 * (m.rt_start_min + m.rt_end_min)
                row_lo = win_c - 0.5 * group_span
                row_hi = win_c + 0.5 * group_span
            if slc_hi - slc_lo >= group_span:
                if row_lo < slc_lo:
                    row_lo = slc_lo
                    row_hi = row_lo + group_span
                if row_hi > slc_hi:
                    row_hi = slc_hi
                    row_lo = row_hi - group_span
            else:
                row_lo, row_hi = slc_lo, max(slc_hi, slc_lo + 0.5)
        can_extend_rt = bool(f.ms1_count > 0 and f.path and Path(f.path).exists())
        rows.append(
            {
                "file": dataclasses.asdict(f),
                "label": file_labels.get(f.file_id, _format_tp_label(f)),
                "rt_range": [float(row_lo), float(row_hi)],
                "cached_rt_range": cached_rt_range,
                "can_extend_rt": can_extend_rt,
                "ref_centroid_mz": float(row_ref_centroid),
                "ref_apex_rt": row_ref_apex,
                "reference_file_id": ref_file.file_id if ref_file else None,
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

    project_finite_ts = [
        float(f.timepoint_sec)
        for f in files
        if f.role == "deuterated" and f.timepoint_sec > 0
    ]
    project_time_range = (
        [min(project_finite_ts), max(project_finite_ts)] if project_finite_ts else None
    )

    pfnet_curve: list[dict] = []
    row_aes: list[float] = []
    if isinstance(pfnet_result, dict) and pfnet_result.get("log_kex"):
        coords = _resolve_target_coords(target, protein_seq)
        finite_ts = (
            project_finite_ts
            if project_finite_ts
            else [p.timepoint_sec for p in raw_pts if p.role == "deuterated" and p.timepoint_sec > 0]
        )
        if coords is not None:
            t_lo = max(1.0, min(finite_ts) * 0.6) if finite_ts else 10.0
            t_hi = max(max(finite_ts) * 1.5, t_lo * 10.0) if finite_ts else 60000.0
            pfnet_curve = predict_pfnet_uptake_curve(
                coords[0], coords[1], pfnet_result, t_min=t_lo, t_max=t_hi
            )
        allowed_confs = set(
            (pfnet_result.get("options") or {}).get("include_confidences")
            or ["high", "medium", "low"]
        )
        for r in rows:
            pf_obj = r["envelope"].get("pfnet")
            r_conf = r["measurement"]["confidence"]
            if (
                pf_obj is not None
                and pf_obj.get("ae") is not None
                and r_conf != "excluded"
                and r_conf in allowed_confs
            ):
                row_aes.append(float(pf_obj["ae"]))

    pfnet_mean_ae = round(float(np.mean(row_aes)), 4) if row_aes else None
    pfnet_max_ae = round(float(np.max(row_aes)), 4) if row_aes else None

    return {
        "peptide": dataclasses.asdict(target),
        "peptide_qc": peptide_qc,
        "peptide_qc_manual": peptide_qc_manual,
        "reviewed": bool(target.reviewed),
        "pfnet_mean_ae": pfnet_mean_ae,
        "pfnet_max_ae": pfnet_max_ae,
        "pfnet_summary": summarize_pfnet_result(raw_pfnet_result),
        "config": dataclasses.asdict(cfg),
        "shared_rt_range": [float(shared_rt_min), float(shared_rt_max)],
        "shared_mz_range": [float(shared_mz_min), float(shared_mz_max)],
        "project_time_range": project_time_range,
        "ref_centroid_mz": float(ref_centroid_mz),
        "ref_apex_rt": ref_apex_rt,
        "input_rt_min": target.input_rt_min,
        "can_undo": db.has_undo_history(peptide_id),
        **fd_summary,
        "rows": rows,
        "raw_uptake": {
            "points": [dataclasses.asdict(p) for p in raw_pts],
            "summaries": [dataclasses.asdict(s) for s in raw_summaries],
            "pfnet_curve": pfnet_curve,
        },
        "confidence_counts": db.confidence_summary(),
    }


def _uptake_links(db: ProjectDB, files: list[MSFileSpec]) -> dict[int, tuple]:
    sources = _sources(db, files)
    links = {}
    for f in files:
        source = sources[f.reference_group]
        refs = tuple(sorted(r.file_id for r in files if r.role == "reference" and r.reference_group == source))
        controls = tuple(sorted(r.file_id for r in files
                                if r.role == "fully_deuterated" and r.reference_group == f.reference_group))
        links[f.file_id] = (f.role, f.reference_group, refs, controls)
    return links


def _recompute_uptake(
    db: ProjectDB,
    target: PeptideTarget,
    files: list[MSFileSpec],
    cfg: AnalysisConfig,
    affected: set[int],
) -> None:
    meas_by_fid = {m.file_id: m for m in db.get_peptide_measurements(target.peptide_id)}
    refs = _linked_references(db, files, meas_by_fid)
    updated = []
    for f in files:
        m = meas_by_fid.get(f.file_id)
        if m is None or f.file_id not in affected:
            continue
        if f.role == "reference":
            uptake = (0.0, 0.0)
        else:
            ref = refs.get(f.reference_group)
            fd = _find_linked_fd_centroid(f, files, meas_by_fid) if f.role == "deuterated" else None
            uptake = compute_raw_uptake(
                sample_centroid_mz=m.observed_centroid_mz if m.fit_mode == "centroid" else m.fitted_centroid_mz,
                ref_centroid_mz=reference_centroid(target, ref),
                charge=target.charge,
                max_exchangeable=target.max_exchangeable,
                d2o_fraction=cfg.d2o_fraction,
                fd_centroid_mz=fd,
            )
        if uptake == (m.uptake_da, m.uptake_pct):
            continue
        m.uptake_da, m.uptake_pct = uptake
        if m.is_manual:
            db.apply_manual_override(m, action="ref_or_fd_cascade")
        else:
            updated.append(m)
    if updated:
        db.save_auto_measurements(updated)


def _control_dependents(db: ProjectDB, changed: MSFileSpec, files: list[MSFileSpec]) -> set[int]:
    if changed.role == "reference":
        sources = _sources(db, files)
        return {f.file_id for f in files if f.role != "reference"
                and sources[f.reference_group] == changed.reference_group}
    if changed.role == "fully_deuterated":
        return {f.file_id for f in files if f.role == "deuterated"
                and f.reference_group == changed.reference_group}
    return set()


def _recompute_group_uptake_after_ref_or_fd_change(
    db: ProjectDB,
    target: PeptideTarget,
    changed_file: MSFileSpec,
    files: list[MSFileSpec],
    cfg: AnalysisConfig,
) -> None:
    _recompute_uptake(db, target, files, cfg, _control_dependents(db, changed_file, files))


def _session(request: Request) -> ProjectSession:
    session = request.app.state.session
    expected = request.headers.get("x-hxscope-project")
    if expected and unquote(expected) != str(session.project_dir):
        raise HTTPException(409, "The active project changed. Reopen it before editing.")
    return session


def _apply_project_settings(db: ProjectDB, payload: ProjectSettingsRequest) -> None:
    if payload.name is not None and payload.name.strip():
        db.set_meta("name", payload.name.strip())
    if payload.protein_name is not None:
        db.set_meta("protein_name", payload.protein_name.strip())
    if payload.protein_sequence is not None:
        seq_clean = "".join(payload.protein_sequence.upper().split())
        db.set_meta("protein_sequence", seq_clean)

    cfg = db.load_config()
    uptake_params_changed = False
    if payload.d2o_fraction is not None and 0.01 <= payload.d2o_fraction <= 1.0:
        if abs(cfg.d2o_fraction - payload.d2o_fraction) > 1e-6:
            cfg.d2o_fraction = float(payload.d2o_fraction)
            uptake_params_changed = True
    if payload.ppm_tolerance is not None and 0.5 <= payload.ppm_tolerance <= 100.0:
        cfg.ppm_tolerance = float(payload.ppm_tolerance)
    if payload.default_fit_mode is not None:
        cfg.default_fit_mode = payload.default_fit_mode
    if (
        payload.ref_rt_search_half_width_min is not None
        and 0.1 <= payload.ref_rt_search_half_width_min <= 15.0
    ):
        cfg.ref_rt_search_half_width_min = float(payload.ref_rt_search_half_width_min)
    if (
        payload.deut_rt_search_half_width_min is not None
        and 0.1 <= payload.deut_rt_search_half_width_min <= 15.0
    ):
        cfg.deut_rt_search_half_width_min = float(payload.deut_rt_search_half_width_min)
    nterm_changed = False
    if payload.nterm_fast_exchange is not None and 0 <= payload.nterm_fast_exchange <= 4:
        if int(cfg.nterm_fast_exchange) != int(payload.nterm_fast_exchange):
            cfg.nterm_fast_exchange = int(payload.nterm_fast_exchange)
            nterm_changed = True
            uptake_params_changed = True
    db.save_config(cfg)

    if nterm_changed:
        for p in db.list_peptides():
            new_max = max_exchangeable_amides(p.sequence, cfg.nterm_fast_exchange)
            db.update_peptide_max_exchangeable(p.peptide_id, new_max)

    previous = _uptake_links(db, db.list_files())
    if payload.files:
        for item in payload.files:
            t_sec = (
                0.0
                if item.role == "reference"
                else (-1.0 if item.role == "fully_deuterated" else float(item.timepoint_sec))
            )
            db.update_file_metadata(
                item.file_id,
                role=item.role,
                state=item.state.strip() or "default",
                timepoint_sec=t_sec,
                replicate=max(1, int(item.replicate)),
                reference_group=item.reference_group.strip() or "default",
            )

    files = _sort_files(db.list_files())
    affected = {fid for fid, links in _uptake_links(db, files).items()
                if uptake_params_changed or previous.get(fid) != links}
    if affected:
        for target in db.list_peptides():
            _recompute_uptake(db, target, files, cfg, affected)


def build_analysis_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["analysis"])

    @router.get("/project")
    def get_project(request: Request) -> dict:
        return project_summary(request.app.state.session)

    def project_summary(session: ProjectSession) -> dict:
        if session.project_dir is None:
            return {"loaded": False, "project_dir": None}

        with session.open_db() as db:
            files = _sort_files(db.list_files())
            file_labels = _build_file_labels(files)
            files_by_id = {f.file_id: f for f in files}
            peptides = db.list_peptides()
            meas_by_key = db.measurement_index()
            pfnet_result = db.get_meta("pfnet_result")
            pfnet_ae_map = (
                pfnet_result.get("peptide_ae", {})
                if isinstance(pfnet_result, dict)
                else {}
            )
            pfnet_root, pfnet_py = resolve_pfnet_environment()

            peptide_items = []
            for p in peptides:
                statuses = []
                pep_meas = []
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
                ae_info = pfnet_ae_map.get(str(p.peptide_id)) or {}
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
                        "reviewed": bool(p.reviewed),
                        "pfnet_mean_ae": ae_info.get("mean_ae"),
                        "pfnet_max_ae": ae_info.get("max_ae"),
                        "statuses": statuses,
                    }
                )

            manual_counts = db.manual_counts_by_file()
            return {
                "loaded": True,
                "supports_recalculation_settings": True,
                "name": db.get_meta("name", Path(session.project_dir).stem),
                "project_dir": str(session.project_dir),
                "protein_name": db.get_meta("protein_name"),
                "protein_sequence": db.get_meta("protein_sequence", ""),
                "config": dataclasses.asdict(db.load_config()),
                "confidence_counts": db.confidence_summary(),
                "reviewed_count": sum(1 for p in peptides if p.reviewed),
                "pfnet_available": pfnet_py is not None and pfnet_py.exists(),
                "pfnet_root": str(pfnet_root) if pfnet_root else None,
                "pfnet_summary": summarize_pfnet_result(pfnet_result),
                "plot_colors": _sanitize_plot_colors(db.get_meta("plot_colors")),
                "files": [
                    {
                        **dataclasses.asdict(f),
                        "label": file_labels.get(f.file_id, _format_tp_label(f)),
                        "manual_count": manual_counts.get(f.file_id, 0),
                        "path_exists": Path(f.path).exists(),
                        "has_mobility": (
                            (session.slice_store is not None and session.slice_store.file_has_tims(f.file_id))
                            or mobility.source_revision(f.path) is not None
                        ),
                    }
                    for f in files
                ],
                "peptides": peptide_items,
            }

    @router.get("/project/history")
    def history(
        request: Request, summary: bool = False, actor: Literal["all", "human", "agent"] = "all",
        limit: Optional[int] = Query(None, ge=1, le=100), offset: int = Query(0, ge=0),
    ) -> dict:
        from hxscope.storage.history import history_page, history_status
        session = _session(request)
        with session.open_db() as db:
            db.conn.execute("BEGIN")
            if summary:
                return history_status(db.conn)
            return {
                "project_dir": str(db.project_dir),
                **(history_status(db.conn) if limit is not None else {}),
                **history_page(db.conn, actor, limit, offset),
                "backups": sorted(
                    str(p) for p in (db.project_dir / ".hxscope-backups").glob("review-*.sqlite")
                ),
            }

    @router.put("/project/history/limit")
    def set_history_limit(payload: HistoryLimitRequest, request: Request) -> dict:
        with _session(request).open_db() as db:
            db.set_meta("max_history", payload.max_history)
        return {"max_history": payload.max_history}

    @router.get("/project/cache")
    def get_slice_cache(request: Request) -> dict:
        session = _session(request)
        try:
            _, slice_store = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        with session.open_db() as db:
            stored = db.get_meta("slice_cache_mb", DEFAULT_SLICE_CACHE_MB)
        if not isinstance(stored, int) or isinstance(stored, bool):
            stored = DEFAULT_SLICE_CACHE_MB
        stored = max(MIN_SLICE_CACHE_MB, min(MAX_SLICE_CACHE_MB, stored))
        stats = slice_store.cache_stats()
        return {
            "slice_cache_mb": stored,
            "default_mb": DEFAULT_SLICE_CACHE_MB,
            "min_mb": MIN_SLICE_CACHE_MB,
            "max_mb": MAX_SLICE_CACHE_MB,
            **stats,
        }

    @router.put("/project/cache")
    def set_slice_cache(payload: SliceCacheRequest, request: Request) -> dict:
        session = _session(request)
        try:
            session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        with session.open_db() as db:
            db.set_meta("slice_cache_mb", payload.slice_cache_mb)
        stats = session.set_slice_cache_mb(payload.slice_cache_mb)
        return {
            "slice_cache_mb": payload.slice_cache_mb,
            "default_mb": DEFAULT_SLICE_CACHE_MB,
            "min_mb": MIN_SLICE_CACHE_MB,
            "max_mb": MAX_SLICE_CACHE_MB,
            **stats,
        }

    @router.post("/project/history/revert")
    def revert_history_entry(payload: RevertHistoryRequest, request: Request) -> dict:
        from hxscope.storage.history import revert_peptide
        session = _session(request)
        if not payload.created:
            raise HTTPException(422, "created is required.")
        if payload.project_dir and str(session.project_dir) != str(payload.project_dir):
            raise HTTPException(409, "Project changed.")
        mcp_server = getattr(request.app.state, "mcp_server", None)
        if mcp_server and mcp_server.progress.data.get("state") in {"running", "paused"}:
            raise HTTPException(409, "Stop the active QC run before undoing an edit.")
        with session.open_db(f"Revert edit · peptide {payload.peptide_id}") as db:
            try:
                db.edit.reverted = revert_peptide(
                    db.conn, payload.peptide_id, created=payload.created, ai_only=False
                )
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
        return project_summary(session)

    @router.post("/project/history/{direction}")
    def move_history(direction: Literal["undo", "redo"], request: Request) -> dict:
        from hxscope.storage.history import backup, move
        session = _session(request)
        mcp_server = getattr(request.app.state, "mcp_server", None)
        if mcp_server and mcp_server.progress.data.get("state") in {"running", "paused"}:
            raise HTTPException(409, "Stop the active QC run before changing edit history.")
        with session.open_db() as db:
            backup(db.project_dir)
            try:
                move(db.conn, direction == "undo")
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
        return project_summary(session)

    @router.get("/uptake-grid")
    def get_uptake_grid(request: Request) -> dict:
        """Batch-return lightweight uptake curves for all peptides without touching SliceStore."""
        session = _session(request)
        session.require_open()
        with session.open_db() as db:
            files = _sort_files(db.list_files())
            files_by_id = {f.file_id: f for f in files}
            peptides = db.list_peptides()
            all_meas = db.get_all_measurements()
            meas_by_pep: dict[int, list[MeasurementResult]] = {}
            for m in all_meas:
                meas_by_pep.setdefault(m.peptide_id, []).append(m)

            cfg = db.load_config()
            protein_seq = str(db.get_meta("protein_sequence", "") or "")
            raw_pfnet = db.get_meta("pfnet_result")
            pfnet_ae_map = (
                raw_pfnet.get("peptide_ae", {}) if isinstance(raw_pfnet, dict) else {}
            )
            has_pfnet = isinstance(raw_pfnet, dict) and bool(raw_pfnet.get("log_kex"))

            project_finite_ts = [
                float(f.timepoint_sec)
                for f in files
                if f.role == "deuterated" and f.timepoint_sec > 0
            ]
            project_time_range = (
                [min(project_finite_ts), max(project_finite_ts)]
                if project_finite_ts
                else None
            )
            t_lo = max(1.0, min(project_finite_ts) * 0.6) if project_finite_ts else 10.0
            t_hi = (
                max(max(project_finite_ts) * 1.5, t_lo * 10.0)
                if project_finite_ts
                else 60000.0
            )

            seen_states: list[str] = []
            for f in files:
                if f.role == "deuterated" and f.state and f.state not in seen_states:
                    seen_states.append(f.state)

            sorted_peptides = sorted(
                peptides,
                key=lambda p: (
                    p.start if p.start is not None else 999999,
                    p.end if p.end is not None else 999999,
                    p.charge,
                    p.peptide_id,
                ),
            )

            items = []
            for p in sorted_peptides:
                pep_meas = meas_by_pep.get(p.peptide_id, [])
                fd_summary = _normalize_display(pep_meas, files_by_id, p, cfg)
                pep_qc, pep_qc_manual = derive_peptide_qc(p, pep_meas, files_by_id)
                pts: list[dict] = []
                for m in pep_meas:
                    f = files_by_id.get(m.file_id)
                    if f is None or m.confidence == "excluded":
                        continue
                    if f.role == "deuterated" and f.timepoint_sec > 0:
                        if m.uptake_da is None and m.uptake_pct is None:
                            continue
                        pts.append(
                            {
                                "file_id": f.file_id,
                                "state": f.state,
                                "timepoint_sec": float(f.timepoint_sec),
                                "replicate": int(f.replicate),
                                "uptake_da": float(m.uptake_da) if m.uptake_da is not None else None,
                                "uptake_pct": float(m.uptake_pct) if m.uptake_pct is not None else None,
                                "confidence": m.confidence,
                                "is_manual": bool(m.is_manual),
                                "r2": float(m.r2),
                            }
                        )
                pts.sort(key=lambda x: (x["state"], x["timepoint_sec"], x["replicate"], x["file_id"]))

                pfnet_curve: list[dict] = []
                if has_pfnet and pep_qc != "excluded":
                    coords = _resolve_target_coords(p, protein_seq)
                    if coords is not None:
                        pfnet_curve = predict_pfnet_uptake_curve(
                            coords[0],
                            coords[1],
                            raw_pfnet,
                            t_min=t_lo,
                            t_max=t_hi,
                            n_points=24,
                        )

                ae_info = pfnet_ae_map.get(str(p.peptide_id)) or {}
                items.append(
                    {
                        "peptide_id": p.peptide_id,
                        "sequence": p.sequence,
                        "charge": p.charge,
                        "start": p.start,
                        "end": p.end,
                        "max_exchangeable": p.max_exchangeable,
                        "peptide_qc": pep_qc,
                        "peptide_qc_manual": pep_qc_manual,
                        "reviewed": bool(p.reviewed),
                        "pfnet_mean_ae": ae_info.get("mean_ae"),
                        "pfnet_max_ae": ae_info.get("max_ae"),
                        **fd_summary,
                        "points": pts,
                        "pfnet_curve": pfnet_curve,
                    }
                )

            return {
                "project_time_range": project_time_range,
                "d2o_fraction": float(cfg.d2o_fraction),
                "states": seen_states,
                "has_pfnet": has_pfnet,
                "peptides": items,
            }

    def read_project(payload: OpenProjectRequest, previous: ProjectSession) -> tuple[ProjectSession, dict]:
        try:
            candidate = ProjectSession()
            candidate.open(payload.project_dir, previous=previous)
            summary = project_summary(candidate)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (OSError, ValueError, sqlite3.Error, KeyError, TypeError) as exc:
            raise HTTPException(422, f"Cannot read this HX-MS project. {exc}") from exc
        return candidate, summary

    @router.post("/project/open")
    def open_project(payload: OpenProjectRequest, request: Request) -> dict:
        candidate, summary = read_project(payload, request.app.state.session)
        request.app.state.session = candidate
        return summary

    prepared = {}

    @router.post("/project/prepare")
    async def prepare_project(payload: OpenProjectRequest, request: Request) -> dict:
        previous = request.app.state.session
        candidate, summary = await run_in_threadpool(read_project, payload, previous)
        token = uuid.uuid4().hex
        prepared[token] = (weakref.ref(previous), candidate, summary)
        # Release the candidate lock if the client disconnects before activation.
        asyncio.get_running_loop().call_later(60, prepared.pop, token, None)
        return {"token": token}

    @router.post("/project/prepare/{token}/{action}")
    async def finish_project(token: str, action: Literal["activate", "discard"], request: Request) -> dict:
        entry = prepared.pop(token, None)
        if action == "discard":
            return {}
        if not entry or entry[0]() is not request.app.state.session:
            raise HTTPException(409, "The workspace changed. Open the project again.")
        _, candidate, summary = entry
        request.app.state.session = candidate
        return summary

    @router.put("/project/settings")
    def update_project_settings(
        payload: ProjectSettingsRequest, request: Request
    ) -> dict:
        session = _session(request)
        session.require_open()
        with session.open_db("Project settings") as db:
            _apply_project_settings(db, payload)

        session.invalidate_slice_cache()
        return get_project(request)

    @router.put("/project/colors")
    def update_project_colors(payload: PlotColorsRequest, request: Request) -> dict:
        session = _session(request)
        try:
            session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        clean = _sanitize_plot_colors(payload.model_dump())
        with session.open_db("Plot colors") as db:
            db.set_meta("plot_colors", clean if clean else None)
        return {"plot_colors": clean}

    @router.post("/project/recalculate")
    def start_recalculate_project(
        payload: RecalculateProjectRequest, request: Request
    ) -> dict:
        session = _session(request)
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        progress = request.app.state.mcp_server.progress
        if progress.store is session.slice_store and progress.data.get("state") in {"running", "paused"}:
            raise HTTPException(409, "Stop the active QC run before recalculating.")
        settings = payload.settings
        if settings and settings.ppm_tolerance is not None and not payload.reextract_raw:
            with session.open_db() as db:
                if settings.ppm_tolerance != db.load_config().ppm_tolerance:
                    raise HTTPException(409, "Changing ppm tolerance requires re-extraction from original MS files.")

        if payload.reextract_raw:
            with session.open_db() as db:
                for f in db.list_files():
                    try:
                        check_ms_path_readable(f.path)
                    except FileNotFoundError as exc:
                        raise HTTPException(
                            status_code=404,
                            detail=f"Original MS acquisition not found for {f.name}: {f.path}. Use Replace in MS Runs to locate it.",
                        ) from exc
                    except (ValueError, RuntimeError) as exc:
                        raise HTTPException(status_code=400, detail=str(exc)) from exc

        def worker(on_progress):
            res = recalculate_project(
                proj_dir,
                preserve_manual=payload.preserve_manual,
                reextract_raw=payload.reextract_raw,
                apply_settings=(lambda db: _apply_project_settings(db, settings)) if settings else None,
                progress_callback=on_progress,
            )
            session.invalidate_slice_cache()
            return res

        job = request.app.state.jobs.submit(worker, exclusive=True)
        return {"job_id": job.job_id, "status": job.status}

    @router.post("/project/files/add")
    def start_add_runs(payload: AddRunsRequest, request: Request) -> dict:
        session = _session(request)
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if not payload.files:
            raise HTTPException(status_code=400, detail="At least one MS acquisition is required.")

        entries: list[InputFileEntry] = []
        for f in payload.files:
            fp = Path(f.path).expanduser()
            try:
                check_ms_path_readable(fp)
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            t_sec = (
                0.0
                if f.role == "reference"
                else (-1.0 if f.role == "fully_deuterated" else float(f.timepoint_sec))
            )
            entries.append(
                InputFileEntry(
                    path=str(fp.resolve()),
                    role=f.role,
                    state=f.state.strip() or "Apo",
                    timepoint_sec=t_sec,
                    replicate=max(1, int(f.replicate)),
                    reference_group=f.reference_group.strip() or f.state.strip() or "default",
                    name=f.name or fp.name,
                )
            )

        def worker(on_progress):
            res = add_runs_to_project(proj_dir, entries, progress_callback=on_progress)
            session.invalidate_slice_cache()
            return res

        job = request.app.state.jobs.submit(worker)
        return {"job_id": job.job_id, "status": job.status}

    @router.post("/project/files/{file_id}/replace")
    def start_replace_run(
        file_id: int, payload: ReplaceRunRequest, request: Request
    ) -> dict:
        session = _session(request)
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        fp = Path(payload.path).expanduser()
        try:
            check_ms_path_readable(fp)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        with session.open_db() as db:
            existing = next((f for f in db.list_files() if f.file_id == file_id), None)
            if existing is None:
                raise HTTPException(status_code=404, detail=f"MS file {file_id} not found.")

        role = payload.role or existing.role
        state = (payload.state.strip() if payload.state is not None else existing.state) or "Apo"
        t_sec = (
            0.0
            if role == "reference"
            else (
                -1.0
                if role == "fully_deuterated"
                else float(payload.timepoint_sec if payload.timepoint_sec is not None else existing.timepoint_sec)
            )
        )
        rep = max(1, int(payload.replicate if payload.replicate is not None else existing.replicate))
        ref_grp = (
            payload.reference_group.strip()
            if payload.reference_group is not None
            else existing.reference_group
        ) or state

        entry = InputFileEntry(
            path=str(fp.resolve()),
            role=role,
            state=state,
            timepoint_sec=t_sec,
            replicate=rep,
            reference_group=ref_grp,
            name=fp.name,
        )

        def worker(on_progress):
            res = replace_run_in_project(
                proj_dir,
                file_id,
                entry,
                preserve_manual=payload.preserve_manual,
                progress_callback=on_progress,
            )
            session.invalidate_slice_cache(file_id)
            return res

        job = request.app.state.jobs.submit(worker)
        return {"job_id": job.job_id, "status": job.status}

    @router.delete("/project/files/{file_id}")
    def remove_run(file_id: int, request: Request) -> dict:
        session = _session(request)
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            delete_run_from_project(proj_dir, file_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        session.invalidate_slice_cache(file_id)
        return project_summary(session)

    @router.post("/project/peptides/append")
    def start_append_peptides(payload: AppendPeptidesRequest, request: Request) -> dict:
        session = _session(request)
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if not (payload.sequences_text and payload.sequences_text.strip()) and not payload.peptide_list_path:
            raise HTTPException(
                status_code=400,
                detail="Provide pasted peptide sequences or select a peptide list file.",
            )
        if payload.peptide_list_path:
            pp = Path(payload.peptide_list_path).expanduser()
            if not pp.is_file():
                raise HTTPException(status_code=404, detail=f"Peptide list not found: {pp}")

        with session.open_db() as db:
            for f in db.list_files():
                try:
                    check_ms_path_readable(f.path)
                except FileNotFoundError as exc:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Original MS acquisition not found for {f.name}: {f.path}. Use Replace in MS Runs to locate it.",
                    ) from exc
                except (ValueError, RuntimeError) as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc

        def worker(on_progress):
            res = append_peptides_to_project(
                proj_dir,
                sequences_text=payload.sequences_text,
                default_charges=payload.default_charges,
                peptide_list_path=payload.peptide_list_path,
                progress_callback=on_progress,
            )
            session.invalidate_slice_cache()
            return res

        job = request.app.state.jobs.submit(worker)
        return {"job_id": job.job_id, "status": job.status}

    @router.get("/peptides/{peptide_id}")
    def get_peptide_detail(peptide_id: int, request: Request) -> dict:
        session = _session(request)
        try:
            _, slice_store = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        with session.open_db() as db:
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.get("/peptides/{peptide_id}/mobilograms")
    def get_mobilograms(
        peptide_id: int,
        request: Request,
        file_id: Optional[int] = Query(None),
    ) -> dict:
        session = _session(request)
        slice_store = session.slice_store
        with session.open_db() as db:
            target = db.get_peptide(peptide_id)
            if target is None:
                raise HTTPException(status_code=404, detail="Peptide not found")
            project = db.project_dir
            ppm = db.load_config().ppm_tolerance
            runs = {f.file_id: f for f in db.list_files()}
            rows = db.get_peptide_measurements(peptide_id)
            refs = _linked_references(db, list(runs.values()), {m.file_id: m for m in rows})

        partial = False
        rows_to_process = sorted(rows, key=lambda m: runs[m.file_id].role != "reference")
        if file_id is not None and file_id in runs and runs[file_id].role != "reference":
            selected_rows = [r for r in rows_to_process if r.file_id == file_id]
            if selected_rows:
                rows_to_process = selected_rows
                partial = True

        def _read_row_profile(run: MSFileSpec, row: MeasurementResult, window: mobility.Window):
            if slice_store is not None and slice_store.file_has_tims(run.file_id):
                slc = slice_store.read_slice(run.file_id, peptide_id)
                if slc is not None and slc.tims_sparse is not None:
                    return mobility.profile_from_tims_sparse(
                        slc, window.start, window.end, ppm, np.asarray(window.channels, dtype=np.float64)
                    )
            return mobility.read_profile(project, run.path, window)

        axes: list[list[float]] = []
        traces = {}
        ref_suggested_cache: dict[int, Optional[list[float]]] = {}
        for row in rows_to_process:
            run = runs[row.file_id]
            window = mobility.Window.for_row(target, run, row, ppm)
            try:
                profile = _read_row_profile(run, row, window)
            except (ImportError, RuntimeError, ValueError, OSError, AttributeError) as exc:
                logging.getLogger(__name__).warning("Cannot read mobility for %s: %s", run.name, exc)
                continue
            if profile is None:
                continue
            axis = profile["axis"]
            if axis not in axes:
                axes.append(axis)
            ref = refs.get(run.reference_group) if run.role != "reference" else None
            ref_window = None
            if ref:
                ref_window = ref.mobility_window or traces.get(ref.file_id, {}).get("suggested")
                if ref_window is None and partial:
                    if ref.file_id not in ref_suggested_cache:
                        ref_run = runs[ref.file_id]
                        ref_w = mobility.Window.for_row(target, ref_run, ref, ppm)
                        try:
                            ref_prof = _read_row_profile(ref_run, ref, ref_w)
                        except (ImportError, RuntimeError, ValueError, OSError, AttributeError):
                            ref_prof = None
                        ref_suggested_cache[ref.file_id] = (
                            mobility.pick_mobility_window(ref_prof, None) if ref_prof else None
                        )
                    ref_window = ref_suggested_cache[ref.file_id]
            anchor = sum(ref_window) / 2 if ref_window else None
            traces[run.file_id] = {
                "axis": axes.index(axis),
                "intensity": profile["intensity"],
                "suggested": mobility.pick_mobility_window(profile, anchor),
                "start": window.start,
                "end": window.end,
            }
        return {"axes": axes, "traces": traces, **({"partial": True} if partial else {})}

    @router.post("/peptides/{peptide_id}/files/{file_id}/extend-rt")
    def extend_file_rt_cache(
        peptide_id: int,
        file_id: int,
        payload: ExtendRTRequest,
        request: Request,
    ) -> dict:
        session = _session(request)
        try:
            _, slice_store = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        with session.open_db("") as db:
            target = db.get_peptide(peptide_id)
            if target is None:
                raise HTTPException(status_code=404, detail=f"Peptide {peptide_id} not found")
            files = _sort_files(db.list_files())
            file_spec = next((f for f in files if f.file_id == file_id), None)
            if file_spec is None:
                raise HTTPException(status_code=404, detail=f"File {file_id} not found")

            slc = slice_store.read_slice(file_id, peptide_id)
            if slc is None:
                raise HTTPException(status_code=404, detail="Pre-extracted slice not found")

            cfg = db.load_config()
            cached_before = (
                [float(slc.scan_rts[0]), float(slc.scan_rts[-1])]
                if len(slc.scan_rts) > 0
                else None
            )

            # Determine current displayed viewport so panning preserves identical time span across TPs
            cur_view: Optional[tuple[float, float]] = None
            if (
                payload.current_rt_range is not None
                and len(payload.current_rt_range) == 2
                and payload.current_rt_range[1] > payload.current_rt_range[0] + 0.05
            ):
                cur_view = (float(payload.current_rt_range[0]), float(payload.current_rt_range[1]))
            else:
                pre_detail = _build_peptide_detail(db, slice_store, peptide_id)
                pre_row = next(
                    (r for r in pre_detail.get("rows", []) if r["file"]["file_id"] == file_id),
                    None,
                )
                if pre_row and pre_row.get("rt_range"):
                    cur_view = (float(pre_row["rt_range"][0]), float(pre_row["rt_range"][1]))
                elif cached_before is not None:
                    cur_view = (cached_before[0], cached_before[1])

            step = float(payload.extend_min)
            view_span = max(0.5, (cur_view[1] - cur_view[0]) if cur_view else 4.0)
            pan_step = min(step, max(0.5, view_span * 0.75))
            desired_lo = max(0.0, cur_view[0] - pan_step) if cur_view else 0.0
            desired_hi = (cur_view[1] + pan_step) if cur_view else step

            already_covered = False
            if cached_before is not None:
                if payload.direction == "left":
                    already_covered = cached_before[0] <= desired_lo + 0.05
                else:
                    already_covered = cached_before[1] >= desired_hi - 0.05

            final_slice = slc
            if already_covered:
                ext_payload = {
                    "file_id": file_id,
                    "direction": payload.direction,
                    "added_scans": 0,
                    "cached_rt_range": cached_before,
                    "reached_boundary": False,
                    "source_available": True,
                }
            else:
                source_ok = False
                source_msg = ""
                if file_spec.ms1_count > 0 and file_spec.path:
                    try:
                        check_ms_path_readable(file_spec.path)
                        source_ok = True
                    except (OSError, ValueError) as exc:
                        source_msg = str(exc)
                else:
                    source_msg = "Original MS file is unavailable for this project."

                if source_ok:
                    anchor_range = (
                        (cached_before[0], cached_before[1])
                        if cached_before is not None
                        else cur_view
                    )
                    merged, ext_info = extend_peptide_slice_rt(
                        file_spec.path,
                        target=target,
                        existing_slice=slc,
                        direction=payload.direction,
                        extend_min=step,
                        ppm_tolerance=cfg.ppm_tolerance,
                        is_reference=(file_spec.role == "reference"),
                        anchor_rt_range=anchor_range,
                    )
                    final_slice = merged
                    if ext_info["added_scans"] > 0:
                        slice_store.append_peptides_to_file_slices(file_id, {peptide_id: merged})
                    ext_payload = {
                        "file_id": file_id,
                        "direction": payload.direction,
                        "added_scans": ext_info["added_scans"],
                        "cached_rt_range": ext_info["cached_rt_range"],
                        "reached_boundary": ext_info["reached_boundary"],
                        "source_available": True,
                    }
                else:
                    ext_payload = {
                        "file_id": file_id,
                        "direction": payload.direction,
                        "added_scans": 0,
                        "cached_rt_range": cached_before,
                        "reached_boundary": False,
                        "source_available": False,
                        "message": source_msg,
                    }

            # Compute the panned fixed-span viewport for the target row
            cached_after = ext_payload["cached_rt_range"]
            panned_range: Optional[list[float]] = None
            if cached_after is not None and cur_view is not None:
                c_lo, c_hi = float(cached_after[0]), float(cached_after[1])
                if c_hi - c_lo >= view_span:
                    if payload.direction == "left":
                        new_lo = max(c_lo, desired_lo)
                        new_hi = new_lo + view_span
                        if new_hi > c_hi:
                            new_hi = c_hi
                            new_lo = max(c_lo, new_hi - view_span)
                    else:
                        new_hi = min(c_hi, desired_hi)
                        new_lo = new_hi - view_span
                        if new_lo < c_lo:
                            new_lo = c_lo
                            new_hi = min(c_hi, new_lo + view_span)
                else:
                    new_lo, new_hi = c_lo, max(c_hi, c_lo + 0.5)
                panned_range = [float(new_lo), float(new_hi)]
                if ext_payload["reached_boundary"]:
                    if payload.direction == "left" and new_lo > c_lo + 0.05:
                        ext_payload["reached_boundary"] = False
                    elif payload.direction == "right" and new_hi < c_hi - 0.05:
                        ext_payload["reached_boundary"] = False

            current = db.get_measurement(peptide_id, file_id)
            if current and current.mobility_window is not None:
                final_slice = _apply_mobility(file_spec, target, final_slice, cfg, current.mobility_window)

            # Fast single-row patch avoids reloading all other files' slices, envelopes, and PFNet
            if payload.fast_patch and file_spec.role != "reference":
                xic_rts, xic_int = _xic_for_slice(target, final_slice, is_reference=False)
                return {
                    "fast_patch": True,
                    "peptide_id": peptide_id,
                    "file_id": file_id,
                    "rt_range": panned_range or (
                        [float(cur_view[0]), float(cur_view[1])] if cur_view else None
                    ),
                    "cached_rt_range": cached_after,
                    "can_extend_rt": bool(
                        file_spec.ms1_count > 0 and file_spec.path and Path(file_spec.path).exists()
                    ),
                    "xic": {
                        "rts": xic_rts,
                        "intensities": xic_int,
                    },
                    "rt_extension": ext_payload,
                }

            detail = _build_peptide_detail(db, slice_store, peptide_id)
            if panned_range is not None:
                for row in detail.get("rows", []):
                    if row["file"]["file_id"] == file_id:
                        row["rt_range"] = panned_range
                        break
            detail["rt_extension"] = ext_payload
            return detail

    @router.post("/peptides/{peptide_id}/files/{file_id}/evaluate")
    def evaluate_window(
        peptide_id: int,
        file_id: int,
        payload: EvaluateWindowRequest,
        request: Request,
    ) -> dict:
        session = _session(request)
        try:
            _, slice_store = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        change_mobility = "mobility_window" in payload.model_fields_set
        action = "Edit mobility" if change_mobility else "Edit window or fit"
        with session.open_db(f"{action} · peptide {peptide_id}" if payload.commit else "") as db:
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
            ref_m = _linked_references(db, files, meas_by_fid).get(file_spec.reference_group)
            ref_file = files_by_id[ref_m.file_id] if ref_m else None
            is_ref = file_spec.role == "reference"
            fd_cent = (
                None
                if file_spec.role in {"reference", "fully_deuterated"}
                else _find_linked_fd_centroid(file_spec, files, meas_by_fid)
            )
            expected_rt = cur_m.expected_rt_min if cur_m is not None else None

            window = cur_m.mobility_window if cur_m else None
            digest = cur_m.mobility_slice if cur_m else None
            has_v3_tims = slc.tims_sparse is not None
            need_gate = False
            if change_mobility:
                window = list(payload.mobility_window) if payload.mobility_window is not None else None
                digest = None
                need_gate = window is not None
            elif window is not None:
                selected = slice_store.selected_slice(cur_m, slc, ppm=cfg.ppm_tolerance)
                if has_v3_tims:
                    slc = selected
                    digest = None
                elif np.array_equal(selected.scan_rts, slc.scan_rts):
                    slc = selected
                else:
                    digest = None
                    need_gate = True
            if need_gate:
                preview_rt = (
                    (payload.rt_start_min, payload.rt_end_min) if not payload.commit else None
                )
                slc = _apply_mobility(file_spec, target, slc, cfg, window, rt_window=preview_rt)
                if payload.commit and not has_v3_tims:
                    digest = slice_store.save_mobility_slice(slc)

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
                integral_cache=slice_store.integral_cache,
            )
            new_m.mobility_window = window
            new_m.mobility_slice = digest
            if payload.confidence_override is not None:
                new_m.confidence = payload.confidence_override
                new_m.status_note = f"Manual override ({payload.confidence_override})"
            elif cur_m is not None and cur_m.confidence == "excluded":
                new_m.confidence = "excluded"
                new_m.status_note = cur_m.status_note

            meas_by_fid[file_id] = new_m
            _normalize_display(meas_by_fid.values(), files_by_id, target, cfg)
            if payload.commit:
                if db.edit.ai and db.edit.ai.get("preview") != dataclasses.asdict(new_m):
                    raise HTTPException(409, "Fit changed since preview. Preview again.")
                db.apply_manual_override(new_m, action="evaluate_override")
                cascaded = False
                if file_spec.role in {"reference", "fully_deuterated"}:
                    _recompute_group_uptake_after_ref_or_fd_change(
                        db, target, file_spec, files, cfg
                    )
                    cascaded = True
                if is_ref or change_mobility:
                    # Refresh the filtered XIC and any linked reference overlays.
                    return _build_peptide_detail(db, slice_store, peptide_id)
                if payload.fast_patch:
                    all_pep_meas = (
                        db.get_peptide_measurements(peptide_id)
                        if cascaded
                        else [
                            new_m if m.file_id == file_id else m
                            for m in meas_by_fid.values()
                        ]
                    )
                    if not any(m.file_id == file_id for m in all_pep_meas):
                        all_pep_meas.append(new_m)
                    fd_summary = _normalize_display(all_pep_meas, files_by_id, target, cfg)
                    raw_pts, raw_summaries = build_raw_uptake_series(
                        all_pep_meas, files_by_id, include_low_confidence=True
                    )
                    pep_qc, pep_qc_manual = derive_peptide_qc(target, all_pep_meas, files_by_id)

                    raw_pfnet = db.get_meta("pfnet_result")
                    pfnet_result = (
                        raw_pfnet
                        if (isinstance(raw_pfnet, dict) and pep_qc != "excluded")
                        else None
                    )
                    protein_seq = str(db.get_meta("protein_sequence") or "")
                    t0_env = (
                        _normalized_t0_from_slice(
                            target,
                            slice_store.selected_slice(
                                ref_m,
                                slice_store.read_slice(ref_file.file_id, peptide_id),
                                ppm=cfg.ppm_tolerance,
                            ),
                            ref_m,
                            slice_store.integral_cache,
                        )
                        if (
                            not is_ref
                            and ref_file is not None
                            and file_spec.role == "deuterated"
                            and isinstance(pfnet_result, dict)
                            and pfnet_result.get("log_kex")
                        )
                        else None
                    )
                    env = _envelope_payload(
                        target,
                        slc,
                        new_m,
                        is_reference=is_ref,
                        integral_cache=slice_store.integral_cache,
                        include_raw_spectrum=False,
                        pfnet_result=pfnet_result,
                        protein_sequence=protein_seq,
                        file_spec=file_spec,
                        t0_env=t0_env,
                        precomputed_fit=fit,
                    )
                    patch_resp: dict = {
                        "patch": True,
                        "peptide_id": peptide_id,
                        "file_id": file_id,
                        "measurement": dataclasses.asdict(new_m),
                        "envelope": env,
                        "peptide_qc": pep_qc,
                        "peptide_qc_manual": pep_qc_manual,
                        "can_undo": db.has_undo_history(peptide_id),
                        **fd_summary,
                        "raw_uptake": {
                            "points": [dataclasses.asdict(p) for p in raw_pts],
                            "summaries": [dataclasses.asdict(s) for s in raw_summaries],
                        },
                        "confidence_counts": db.confidence_summary(),
                    }
                    if cascaded:
                        patch_resp["updated_measurements"] = {
                            str(m_item.file_id): dataclasses.asdict(m_item)
                            for m_item in all_pep_meas
                        }
                    return patch_resp
                return _build_peptide_detail(db, slice_store, peptide_id)

            # Fast preview mode: return updated row + preview uptake without writing SQLite
            raw_pts, raw_summaries = build_raw_uptake_series(
                list(meas_by_fid.values()), files_by_id, include_low_confidence=True
            )
            pfnet_result = db.get_meta("pfnet_result")
            protein_seq = str(db.get_meta("protein_sequence") or "")
            t0_env = (
                _normalized_t0_from_slice(
                    target,
                    slice_store.selected_slice(
                        ref_m,
                        slice_store.read_slice(ref_file.file_id, peptide_id),
                        ppm=cfg.ppm_tolerance,
                    ),
                    ref_m,
                    slice_store.integral_cache,
                )
                if (ref_file is not None and not is_ref and isinstance(pfnet_result, dict) and pfnet_result.get("log_kex"))
                else None
            )
            env = _envelope_payload(
                target,
                slc,
                new_m,
                is_reference=is_ref,
                integral_cache=slice_store.integral_cache,
                include_raw_spectrum=change_mobility,
                pfnet_result=pfnet_result if isinstance(pfnet_result, dict) else None,
                protein_sequence=protein_seq,
                file_spec=file_spec,
                t0_env=t0_env,
                precomputed_fit=fit,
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
        session = _session(request)
        _, slice_store = session.require_open()
        with session.open_db(f"Confidence · peptide {peptide_id}") as db:
            m = db.get_measurement(peptide_id, file_id)
            if m is None:
                raise HTTPException(status_code=404, detail="Measurement not found")
            m.confidence = payload.confidence
            m.status_note = f"Manual confidence ({payload.confidence})"
            db.apply_manual_override(m, action="confidence_override")
            files = _sort_files(db.list_files())
            files_by_id = {f.file_id: f for f in files}
            file_spec = files_by_id.get(file_id)
            target = db.get_peptide(peptide_id)
            cascaded = False
            if target is not None and file_spec is not None and file_spec.role in {"reference", "fully_deuterated"}:
                _recompute_group_uptake_after_ref_or_fd_change(
                    db, target, file_spec, files, db.load_config()
                )
                cascaded = True
            if payload.fast_patch and target is not None and file_spec is not None:
                all_pep_meas = db.get_peptide_measurements(peptide_id)
                fd_summary = _normalize_display(all_pep_meas, files_by_id, target, db.load_config())
                m = next(item for item in all_pep_meas if item.file_id == file_id)
                raw_pts, raw_summaries = build_raw_uptake_series(
                    all_pep_meas, files_by_id, include_low_confidence=True
                )
                pep_qc, pep_qc_manual = derive_peptide_qc(target, all_pep_meas, files_by_id)
                resp_conf: dict = {
                    "patch": True,
                    "peptide_id": peptide_id,
                    "file_id": file_id,
                    "measurement": dataclasses.asdict(m),
                    "envelope": None,
                    "peptide_qc": pep_qc,
                    "peptide_qc_manual": pep_qc_manual,
                    "can_undo": db.has_undo_history(peptide_id),
                    **fd_summary,
                    "raw_uptake": {
                        "points": [dataclasses.asdict(p) for p in raw_pts],
                        "summaries": [dataclasses.asdict(s) for s in raw_summaries],
                    },
                    "confidence_counts": db.confidence_summary(),
                }
                if cascaded:
                    resp_conf["updated_measurements"] = {
                        str(m_item.file_id): dataclasses.asdict(m_item)
                        for m_item in all_pep_meas
                    }
                return resp_conf
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.post("/peptides/{peptide_id}/files/{file_id}/reset")
    def reset_single_measurement(
        peptide_id: int, file_id: int, request: Request
    ) -> dict:
        session = _session(request)
        _, slice_store = session.require_open()
        with session.open_db(f"Reset measurement · peptide {peptide_id}") as db:
            restored = db.reset_to_auto(peptide_id, file_id)
            if restored is None:
                raise HTTPException(status_code=404, detail="Measurement not found")
            target = db.get_peptide(peptide_id)
            files = _sort_files(db.list_files())
            fspec = next((f for f in files if f.file_id == file_id), None)
            if target and fspec:
                affected = {file_id} | _control_dependents(db, fspec, files)
                _recompute_uptake(db, target, files, db.load_config(), affected)
            return _build_peptide_detail(db, slice_store, peptide_id)

    def _sync_across_peptide(
        peptide_id: int, payload: SyncRTRequest | SyncMaskRequest, request: Request
    ) -> dict:
        session = _session(request)
        _, slice_store = session.require_open()
        sync_rt = isinstance(payload, SyncRTRequest)
        label = "Sync RT" if sync_rt else "Sync mask"
        with session.open_db(f"{label} · peptide {peptide_id}") as db:
            target = db.get_peptide(peptide_id)
            if target is None:
                raise HTTPException(status_code=404, detail="Peptide not found")
            files = _sort_files(db.list_files())
            cfg = db.load_config()
            clean_mask = [] if sync_rt else sorted({k for k in payload.masked_channels if k >= 0})
            # Update controls before samples so each phase sees the new centroids.
            phases = ("reference", "fully_deuterated", "deuterated")
            if not sync_rt and not payload.include_reference:
                phases = phases[1:]
            shared = set()
            for role_phase in phases:
                meas_by_fid = {m.file_id: m for m in db.get_peptide_measurements(peptide_id)}
                refs = _linked_references(db, files, meas_by_fid)
                for f in files:
                    if f.role != role_phase:
                        continue
                    if payload.reference_group and f.reference_group != payload.reference_group:
                        continue
                    slc = slice_store.read_slice(f.file_id, peptide_id)
                    cur_m = meas_by_fid.get(f.file_id)
                    if slc is None or cur_m is None:
                        continue
                    if sync_rt and len(slc.scan_rts) > 0 and f.ms1_count > 0 and f.path:
                        slc_lo = float(slc.scan_rts[0])
                        slc_hi = float(slc.scan_rts[-1])
                        updated_slc = slc
                        changed = False
                        if payload.rt_start_min < slc_lo and slc_lo > 0.05:
                            try:
                                check_ms_path_readable(f.path)
                                need = max(3.0, slc_lo - payload.rt_start_min + 0.5)
                                updated_slc, ext = extend_peptide_slice_rt(
                                    f.path,
                                    target=target,
                                    existing_slice=updated_slc,
                                    direction="left",
                                    extend_min=need,
                                    ppm_tolerance=cfg.ppm_tolerance,
                                    is_reference=(f.role == "reference"),
                                )
                                if ext["added_scans"] > 0:
                                    changed = True
                            except (OSError, ValueError):
                                pass
                        if payload.rt_end_min > slc_hi:
                            try:
                                check_ms_path_readable(f.path)
                                need = max(3.0, payload.rt_end_min - slc_hi + 0.5)
                                updated_slc, ext = extend_peptide_slice_rt(
                                    f.path,
                                    target=target,
                                    existing_slice=updated_slc,
                                    direction="right",
                                    extend_min=need,
                                    ppm_tolerance=cfg.ppm_tolerance,
                                    is_reference=(f.role == "reference"),
                                )
                                if ext["added_scans"] > 0:
                                    changed = True
                            except (OSError, ValueError):
                                pass
                        if changed:
                            slice_store.append_peptides_to_file_slices(
                                f.file_id, {peptide_id: updated_slc}
                            )
                            slc = updated_slc
                    ref_m = refs.get(f.reference_group)
                    fd_cent = (
                        None
                        if f.role in {"reference", "fully_deuterated"}
                        else _find_linked_fd_centroid(f, files, meas_by_fid)
                    )
                    selection = cur_m.mobility_slice
                    if cur_m.mobility_window is not None:
                        saved = slice_store.selected_slice(cur_m, slc, ppm=cfg.ppm_tolerance)
                        if slc.tims_sparse is not None:
                            slc = saved
                            selection = None
                        elif np.array_equal(saved.scan_rts, slc.scan_rts):
                            slc = saved
                        else:
                            slc = _apply_mobility(f, target, slc, cfg, cur_m.mobility_window)
                            selection = slice_store.save_mobility_slice(slc)
                    new_m, _ = evaluate_window_override(
                        target=target,
                        slc=slc,
                        rt_start_min=payload.rt_start_min if sync_rt else cur_m.rt_start_min,
                        rt_end_min=payload.rt_end_min if sync_rt else cur_m.rt_end_min,
                        fit_mode=cur_m.fit_mode,
                        masked_channels=cur_m.masked_channels if sync_rt else clean_mask,
                        ref_result=ref_m,
                        expected_rt_min=cur_m.expected_rt_min,
                        config=cfg,
                        fd_centroid_mz=fd_cent,
                        is_reference=(f.role == "reference"),
                        is_manual=True,
                        integral_cache=slice_store.integral_cache,
                    )
                    new_m.mobility_window = cur_m.mobility_window
                    new_m.mobility_slice = selection
                    if cur_m.confidence == "excluded":
                        new_m.confidence = "excluded"
                        new_m.status_note = cur_m.status_note
                    db.apply_manual_override(new_m, action="sync_rt" if sync_rt else "sync_mask")
                    if payload.reference_group and f.role == "reference":
                        shared.update(_control_dependents(db, f, files))
            if shared:
                outside = {f.file_id for f in files if f.reference_group != payload.reference_group}
                _recompute_uptake(db, target, files, cfg, shared & outside)
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.post("/peptides/{peptide_id}/sync-rt")
    def sync_rt_across_peptide(
        peptide_id: int, payload: SyncRTRequest, request: Request
    ) -> dict:
        return _sync_across_peptide(peptide_id, payload, request)

    @router.post("/peptides/{peptide_id}/sync-mask")
    def sync_mask_across_peptide(
        peptide_id: int, payload: SyncMaskRequest, request: Request
    ) -> dict:
        return _sync_across_peptide(peptide_id, payload, request)

    @router.post("/peptides/{peptide_id}/reviewed")
    def set_peptide_reviewed(
        peptide_id: int, payload: PeptideReviewedRequest, request: Request
    ) -> dict:
        session = _session(request)
        _, slice_store = session.require_open()
        with session.open_db(f"Review · peptide {peptide_id}") as db:
            ok = db.set_peptide_reviewed(peptide_id, payload.reviewed)
            if not ok:
                raise HTTPException(status_code=404, detail="Peptide not found")
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.post("/peptides/{peptide_id}/qc")
    def set_peptide_qc(
        peptide_id: int, payload: PeptideQCRequest, request: Request
    ) -> dict:
        session = _session(request)
        _, slice_store = session.require_open()
        with session.open_db(f"Peptide QC · peptide {peptide_id}") as db:
            ok = db.set_peptide_qc(peptide_id, payload.confidence)
            if not ok:
                raise HTTPException(status_code=404, detail="Peptide not found")
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.post("/peptides/{peptide_id}/reset")
    def reset_all_peptide_measurements(peptide_id: int, request: Request) -> dict:
        session = _session(request)
        _, slice_store = session.require_open()
        with session.open_db(f"Reset peptide · peptide {peptide_id}") as db:
            db.set_peptide_qc(peptide_id, None)
            for m in db.get_peptide_measurements(peptide_id):
                db.reset_to_auto(peptide_id, m.file_id)
            target = db.get_peptide(peptide_id)
            if target:
                files = _sort_files(db.list_files())
                _recompute_uptake(db, target, files, db.load_config(), {f.file_id for f in files})
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.post("/peptides/{peptide_id}/undo")
    def undo_peptide_override(peptide_id: int, request: Request) -> dict:
        session = _session(request)
        _, slice_store = session.require_open()
        with session.open_db(f"Revert override · peptide {peptide_id}") as db:
            from hxscope.storage.history import ai_edit, revert_peptide
            ctx = ai_edit.get()
            try:
                db.edit.reverted = revert_peptide(
                    db.conn, peptide_id, ctx.get("created") if ctx else None, ai_only=ctx is not None
                )
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            return _build_peptide_detail(db, slice_store, peptide_id)

    @router.get("/export/hxms")
    def export_hxms(
        request: Request,
        protein_name: Optional[str] = None,
        protein_state: str = "APO",
        temperature_k: float = 293.15,
        ph_read: float = 6.17,
        d2o_saturation: Optional[float] = None,
        include_confidences: str = "high,medium,low",
        respect_peptide_qc: bool = True,
        envelope_source: Literal["observed", "fitted"] = "observed",
        match_mode: Literal["fine", "centroid", "none"] = "fine",
    ) -> StreamingResponse:
        session = _session(request)
        try:
            proj_dir, slice_store = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        valid_levels = {"high", "medium", "low"}
        parsed_confs = tuple(
            c.strip().lower()
            for c in include_confidences.split(",")
            if c.strip().lower() in valid_levels
        )
        if not parsed_confs:
            raise HTTPException(422, "Select at least one timepoint QC level.")

        opts = HxmsExportOptions(
            protein_name=protein_name,
            protein_state=protein_state,
            temperature_k=temperature_k,
            ph_read=ph_read,
            d2o_saturation=d2o_saturation,
            include_confidences=parsed_confs,  # type: ignore[arg-type]
            respect_peptide_qc=respect_peptide_qc,
            envelope_source=envelope_source,
            match_mode=match_mode,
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
        session = _session(request)
        try:
            proj_dir, _ = session.require_open()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        with session.open_db() as db:
            proj_name = str(db.get_meta("name", proj_dir.stem))
            with tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "uptake.csv"
                db.export_uptake_csv(str(output))
                csv_bytes = output.read_bytes()

        safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in proj_name)
        return StreamingResponse(
            io.BytesIO(csv_bytes),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}_uptake.csv"'},
        )

    return router
