"""HXMS v1.0 exporter following the published HXMS specification (Weber et al., Bioinformatics 2026).

Exports curated measurements (honoring active RT windows, manual peak masks,
timepoint QC, and peptide-level QC) directly to standard HXMS v1.0 format with:
- Clean METADATA and minimal REMARK header (no per-row REMARK clutter),
- Fixed-width TP section matching PIGEON-FEATHER / PFNet loaders,
- Standard PTM section,
- Optional standard MATCH section preserving raw spectral evidence
  (TP_ID, CONF, RT(min), Z, MONO_M, and hierarchical M/Z using ',', ';', ':').
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

import numpy as np

from hxscope.core.chemistry import DEUTERIUM_SHIFT, PROTON_MASS
from hxscope.core.fitting import fit_deuterated_envelope, fit_natural_envelope
from hxscope.core.isotopes import C13_SHIFT
from hxscope.core.peak_picking import PROFILE_GRID_PPM
from hxscope.core.xic import PeptideSlice, sum_slice_in_rt_window
from hxscope.models import ConfidenceLevel, MSFileSpec, MeasurementResult, PeptideTarget
from hxscope.storage.project_db import ProjectDB, derive_peptide_qc
from hxscope.storage.slice_store import SliceStore

MatchExportMode = Literal["fine", "centroid", "none"]


@dataclass
class HxmsExportOptions:
    """Metadata, QC filtering, and MATCH serialization options for HXMS v1.0 export."""

    protein_name: Optional[str] = None
    protein_state: str = "APO"
    temperature_k: float = 293.15
    ph_read: float = 6.17
    d2o_saturation: Optional[float] = None
    include_confidences: tuple[ConfidenceLevel, ...] = ("high", "medium", "low")
    respect_peptide_qc: bool = True
    include_peptide_qcs: tuple[ConfidenceLevel, ...] = ("high", "medium", "low")
    envelope_source: Literal["observed", "fitted"] = "observed"
    match_mode: MatchExportMode = "fine"


def _rep_index_map(files: list[MSFileSpec]) -> dict[tuple[str, int], int]:
    """Assign deterministic integer REP indices (preferring NP=0, AP=1, FP=2 when present)."""
    keys = sorted(
        {(f.state, f.replicate) for f in files},
        key=lambda item: (
            {"NP": 0, "AP": 1, "FP": 2}.get(item[0].upper(), 100),
            item[0],
            item[1],
        ),
    )
    return {k: idx for idx, k in enumerate(keys)}


def _resolve_start_end(
    target: PeptideTarget, protein_sequence: str
) -> Optional[tuple[int, int]]:
    if (
        target.start is not None
        and target.end is not None
        and target.start >= 1
        and target.end >= target.start
    ):
        return int(target.start), int(target.end)
    if protein_sequence:
        pos = protein_sequence.upper().find(target.sequence.upper())
        if pos >= 0:
            return pos + 1, pos + len(target.sequence)
    return None


def _extract_envelope_and_slice(
    target: PeptideTarget,
    meas: MeasurementResult,
    is_reference: bool,
    slice_store: Optional[SliceStore],
    envelope_source: Literal["observed", "fitted"],
) -> tuple[list[float], np.ndarray, Optional[PeptideSlice], Optional[dict]]:
    """Extract active-window normalized envelope, raw channel intensities, slice, and diagnostics."""
    p0 = np.asarray(target.natural_envelope, dtype=np.float64)
    slc = (
        slice_store.read_slice(meas.file_id, target.peptide_id)
        if slice_store is not None
        else None
    )
    if slc is None or len(slc.isotope_mzs) == 0:
        if len(p0) > 0:
            s = float(np.sum(p0))
            norm = [float(v / s) for v in p0] if s > 0 else []
            return norm, np.asarray(norm, dtype=np.float64), None, None
        return [], np.empty(0, dtype=np.float64), None, None

    ch_sum, _, _ = sum_slice_in_rt_window(
        slc, meas.rt_start_min, meas.rt_end_min, target=target, is_reference=is_reference
    )
    diag = None
    obs = np.maximum(np.asarray(ch_sum, dtype=np.float64), 0.0)

    if envelope_source == "fitted":
        if is_reference:
            fit = fit_natural_envelope(
                obs, slc.isotope_mzs, p0, masked_channels=meas.masked_channels
            )
        else:
            fit = fit_deuterated_envelope(
                obs,
                slc.isotope_mzs,
                p0,
                target.max_exchangeable,
                fit_mode=meas.fit_mode,
                masked_channels=meas.masked_channels,
            )
        arr = np.maximum(np.asarray(fit.fitted_intensities, dtype=np.float64), 0.0)
    else:
        arr = obs.copy()
        has_core_ref_mask = is_reference and any(k < len(p0) for k in meas.masked_channels)
        if is_reference and (has_core_ref_mask or meas.r2 < 0.70):
            fit_ref = fit_natural_envelope(
                obs, slc.isotope_mzs, p0, masked_channels=meas.masked_channels
            )
            arr = np.maximum(np.asarray(fit_ref.fitted_intensities, dtype=np.float64), 0.0)
        else:
            for ch_idx in meas.masked_channels:
                if 0 <= ch_idx < len(arr):
                    arr[ch_idx] = 0.0
        # Zero sub-0.4% baseline fuzz strictly outside the main contiguous envelope island
        arr = np.where(np.isfinite(arr) & (arr > 0.0), arr, 0.0)
        tot_pre = float(np.sum(arr))
        if tot_pre > 0.0 and len(arr) >= 4:
            peak_k = int(np.argmax(arr))
            valley = float(arr[peak_k]) * 0.015
            lo_k = peak_k
            while lo_k > 0 and arr[lo_k - 1] >= valley:
                lo_k -= 1
            hi_k = peak_k
            while hi_k < len(arr) - 1 and arr[hi_k + 1] >= valley:
                hi_k -= 1
            for k in range(len(arr)):
                if k < lo_k - 1 or k > hi_k + 1:
                    if arr[k] < tot_pre * 0.004:
                        arr[k] = 0.0

    arr = np.where(np.isfinite(arr) & (arr > 0.0), arr, 0.0)
    total = float(np.sum(arr))
    if total <= 0.0:
        return [], np.empty(0, dtype=np.float64), slc, diag
    norm = arr / total
    return [float(v) for v in norm], arr, slc, diag


def _build_match_mz_field(
    slc: Optional[PeptideSlice],
    meas: MeasurementResult,
    env: list[float],
    raw_arr: np.ndarray,
    match_mode: MatchExportMode,
    diag: Optional[dict],
) -> str:
    """Serialize MATCH M/Z column using standard ',' (peaks), ';' (isotopologues), ':' (mz:int)."""
    if slc is None or len(slc.isotope_mzs) == 0 or len(env) == 0:
        return ""

    n_peaks = min(len(env), len(slc.isotope_mzs))
    masked_set = set(int(k) for k in meas.masked_channels)

    # Uncentroided fine structure from SliceStore v2 local profile grids when requested & available
    if match_mode == "fine" and slc.profile_grids is not None and len(slc.scan_rts) > 0:
        i0 = int(np.searchsorted(slc.scan_rts, meas.rt_start_min, side="left"))
        i1 = int(np.searchsorted(slc.scan_rts, meas.rt_end_min, side="right"))
        if i1 <= i0:
            nearest = int(np.argmin(np.abs(slc.scan_rts - 0.5 * (meas.rt_start_min + meas.rt_end_min))))
            i0, i1 = nearest, nearest + 1
        summed_grids = np.sum(slc.profile_grids[i0:i1], axis=0, dtype=np.float64)  # [K, G]
        shift_ppm = float(diag.get("shift_ppm", 0.0)) if isinstance(diag, dict) else None

        peak_tokens: list[str] = []
        for k in range(n_peaks):
            center_mz = float(slc.isotope_mzs[k])
            if k in masked_set or env[k] <= 0.0 or k >= summed_grids.shape[0]:
                peak_tokens.append(f"{center_mz:.4f}:0")
                continue
            prof = np.maximum(summed_grids[k], 0.0)
            p_max = float(np.max(prof)) if len(prof) > 0 else 0.0
            if p_max <= 0.0:
                val = float(raw_arr[k]) if k < len(raw_arr) else 0.0
                peak_tokens.append(f"{center_mz:.4f}:{val:.2f}")
                continue
            # Keep fine-structure profile points around the peak apex
            apex_ppm = shift_ppm if shift_ppm is not None else float(PROFILE_GRID_PPM[int(np.argmax(prof))])
            win_mask = (np.abs(PROFILE_GRID_PPM - apex_ppm) <= 22.0) & (prof >= p_max * 0.005)
            idxs = np.where(win_mask)[0]
            if len(idxs) == 0:
                val = float(raw_arr[k]) if k < len(raw_arr) else 0.0
                peak_tokens.append(f"{center_mz:.4f}:{val:.2f}")
            else:
                fine_pts = [
                    f"{center_mz * (1.0 + float(PROFILE_GRID_PPM[j]) * 1e-6):.4f}:{float(prof[j]):.2f}"
                    for j in idxs
                ]
                peak_tokens.append(";".join(fine_pts))
        return ",".join(peak_tokens)

    # Centroided fallback: one m/z:intensity pair per envelope peak
    peak_tokens = []
    for k in range(n_peaks):
        mz = float(slc.isotope_mzs[k])
        val = 0.0 if (k in masked_set or env[k] <= 0.0) else (float(raw_arr[k]) if k < len(raw_arr) else 0.0)
        peak_tokens.append(f"{mz:.4f}:{val:.2f}" if val > 0.0 else f"{mz:.4f}:0")
    return ",".join(peak_tokens)


def _format_env_val(val: float) -> str:
    if val <= 0.0:
        return "0.000"
    return f"{val:.6g}" if val < 0.001 else f"{val:.4f}"


def _format_time_sec(f: MSFileSpec) -> str:
    if f.role == "reference":
        return f"{0.0:.6e}"
    if f.role == "fully_deuterated":
        return "inf"
    return f"{float(f.timepoint_sec):.6e}"


def build_hxms_text(
    db: ProjectDB,
    slice_store: Optional[SliceStore],
    options: Optional[HxmsExportOptions] = None,
) -> tuple[str, dict]:
    """Build standard HXMS v1.0 file text and export statistics from an open ProjectDB."""
    opts = options or HxmsExportOptions()
    cfg = db.load_config()
    peptides = db.list_peptides()
    files = db.list_files()
    all_meas = db.get_all_measurements()

    files_by_id = {f.file_id: f for f in files}
    peptides_by_id = {p.peptide_id: p for p in peptides}
    meas_by_pid: dict[int, list[MeasurementResult]] = {}
    for m in all_meas:
        meas_by_pid.setdefault(m.peptide_id, []).append(m)

    pep_qc_map: dict[int, tuple[ConfidenceLevel, bool]] = {
        p.peptide_id: derive_peptide_qc(p, meas_by_pid.get(p.peptide_id, []), files_by_id)
        for p in peptides
    }

    protein_sequence = str(db.get_meta("protein_sequence") or "").strip().upper()
    protein_name = (
        (opts.protein_name or "").strip()
        or str(db.get_meta("protein_name") or "").strip()
        or str(db.get_meta("name") or "PROTEIN").strip()
    )
    protein_state = (opts.protein_state or "APO").strip() or "APO"
    d2o_sat = opts.d2o_saturation if opts.d2o_saturation is not None else float(cfg.d2o_fraction)

    role_rank = {"reference": 0, "deuterated": 1, "fully_deuterated": 2}
    rep_map = _rep_index_map(files)

    allowed_conf = set(opts.include_confidences)
    allowed_pep_qc = set(opts.include_peptide_qcs)

    candidates: list[
        tuple[tuple, PeptideTarget, MSFileSpec, MeasurementResult, ConfidenceLevel, bool]
    ] = []
    included_ref_keys: set[tuple[int, int]] = set()
    needed_ref_groups: dict[tuple[int, int], tuple[PeptideTarget, str, ConfidenceLevel, bool]] = {}
    ref_meas_by_pid_group: dict[tuple[int, str], tuple[MSFileSpec, MeasurementResult]] = {}
    for m in all_meas:
        f = files_by_id.get(m.file_id)
        if f is not None and f.role == "reference":
            ref_meas_by_pid_group.setdefault((m.peptide_id, f.reference_group), (f, m))

    skipped_no_coords = 0
    for m in all_meas:
        p = peptides_by_id.get(m.peptide_id)
        f = files_by_id.get(m.file_id)
        if p is None or f is None:
            continue
        pep_qc, pep_qc_manual = pep_qc_map[p.peptide_id]
        if opts.respect_peptide_qc:
            if pep_qc == "excluded" or pep_qc not in allowed_pep_qc:
                continue
        if m.confidence == "excluded" or m.confidence not in allowed_conf:
            continue
        coords = _resolve_start_end(p, protein_sequence)
        if coords is None:
            skipped_no_coords += 1
            continue
        start_pos, end_pos = coords
        rep_idx = rep_map[(f.state, f.replicate)]
        if f.role == "reference":
            included_ref_keys.add((p.peptide_id, rep_idx))
        else:
            needed_ref_groups.setdefault(
                (p.peptide_id, rep_idx), (p, f.reference_group, pep_qc, pep_qc_manual)
            )
        sort_key = (
            rep_idx,
            role_rank.get(f.role, 3),
            float(f.timepoint_sec) if f.role == "deuterated" else 0.0,
            f.file_id,
            start_pos,
            end_pos,
            p.charge,
            p.peptide_id,
        )
        candidates.append((sort_key, p, f, m, pep_qc, pep_qc_manual))

    # Ensure every peptide/rep with exported deuterated/FD rows has a t=0 reference row
    for (pid, rep_idx), (p, ref_grp, pep_qc, pep_qc_manual) in needed_ref_groups.items():
        if (pid, rep_idx) in included_ref_keys:
            continue
        ref_pair = ref_meas_by_pid_group.get((pid, ref_grp))
        if ref_pair is None:
            continue
        rf, rm = ref_pair
        coords = _resolve_start_end(p, protein_sequence)
        if coords is None:
            continue
        start_pos, end_pos = coords
        sort_key = (
            rep_idx,
            0,
            0.0,
            rf.file_id,
            start_pos,
            end_pos,
            p.charge,
            p.peptide_id,
        )
        candidates.append((sort_key, p, rf, rm, pep_qc, pep_qc_manual))
        included_ref_keys.add((pid, rep_idx))

    candidates.sort(key=lambda item: item[0])

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    header_lines = [
        f"METADATA    PROTEIN_SEQUENCE    {protein_sequence}",
        f"METADATA    PROTEIN_NAME        {protein_name}",
        f"METADATA    PROTEIN_STATE       {protein_state}",
        f"METADATA    TEMPERATURE(K)      {opts.temperature_k:g}",
        f"METADATA    pH(READ)            {opts.ph_read:g}",
        f"METADATA    D2O_SATURATION      {d2o_sat:g}",
        "REMARK      DATATYPE            ENVELOPE",
        f"REMARK      HXMS_DATA_FORMAT    v1.0_{today_str}",
        "REMARK      SOFTWARE            HXScope_0.1.0",
    ]
    if len(rep_map) > 1:
        rep_desc = ";".join(
            f"{idx}={state}" if rep == 1 else f"{idx}={state}_rep{rep}"
            for (state, rep), idx in sorted(rep_map.items(), key=lambda kv: kv[1])
        )
        header_lines.append(f"REMARK      REP                 {rep_desc}")

    tp_lines: list[str] = []
    match_lines: list[str] = []
    exported_peptides: set[int] = set()
    ref_mean_bin_by_key: dict[tuple[int, int], float] = {}
    n_ref = 0
    n_deut = 0
    n_fd = 0

    for _, p, f, m, _, _ in candidates:
        coords = _resolve_start_end(p, protein_sequence)
        if coords is None:
            continue
        start_pos, end_pos = coords
        is_ref = f.role == "reference"
        env, raw_arr, slc, diag = _extract_envelope_and_slice(
            p, m, is_reference=is_ref, slice_store=slice_store, envelope_source=opts.envelope_source
        )
        if not env:
            continue

        row_idx = len(tp_lines)
        rep_idx = rep_map[(f.state, f.replicate)]
        time_str = _format_time_sec(f)
        mean_bin = float(sum(k * v for k, v in enumerate(env)))
        if is_ref:
            ref_mean_bin_by_key[(p.peptide_id, rep_idx)] = mean_bin
            u_val = 0.0
            n_ref += 1
        else:
            ref_mb = ref_mean_bin_by_key.get((p.peptide_id, rep_idx))
            if ref_mb is not None:
                u_val = mean_bin * DEUTERIUM_SHIFT - ref_mb * C13_SHIFT
            else:
                u_val = float(m.uptake_da) if m.uptake_da is not None else 0.0
            if f.role == "fully_deuterated":
                n_fd += 1
            else:
                n_deut += 1

        uptake_str = f"{u_val:.4f}"
        env_str = ",".join(_format_env_val(v) for v in env)
        tp_line = (
            f"{'TP':<12}"
            f"{row_idx:<8d}"
            f"{'A':<6}"
            f"{start_pos:<7d}"
            f"{end_pos:<7d}"
            f"{rep_idx:<5d}"
            f"{'0000':<8}"
            f"{time_str:<16}"
            f"{uptake_str:<9}"
            f"{env_str}"
        )
        tp_lines.append(tp_line)
        exported_peptides.add(p.peptide_id)

        if opts.match_mode != "none":
            conf_score = float(np.clip(m.r2 if np.isfinite(m.r2) else 0.0, 0.0, 1.0))
            rt_min = float(m.apex_rt_min) if (m.apex_rt_min is not None and np.isfinite(m.apex_rt_min)) else 0.0
            mono_neutral = max(0.0, (float(p.monoisotopic_mz) - PROTON_MASS) * int(p.charge))
            mz_field = _build_match_mz_field(slc, m, env, raw_arr, opts.match_mode, diag)
            match_line = (
                f"{'MATCH':<12}"
                f"{row_idx:<8d}"
                f"{conf_score:<8.2f}"
                f"{rt_min:<8.3f}"
                f"{int(p.charge):<5d}"
                f"{mono_neutral:<16.6f}"
                f"{mz_field}"
            )
            match_lines.append(match_line)

    tp_title = (
        f"{'TITLE_TP':<12}"
        f"{'INDEX':<8}"
        f"{'MOD':<6}"
        f"{'START':<7}"
        f"{'END':<7}"
        f"{'REP':<5}"
        f"{'PTM_ID':<8}"
        f"{'TIME(Sec)':<16}"
        f"{'UPTAKE':<9}"
        f"ENVELOPE"
    )
    ptm_lines = [f"{'PTM':<12}{'0000':<8}NAN"]

    sections = header_lines + [tp_title] + tp_lines + ptm_lines
    if match_lines:
        match_title = (
            f"{'TITLE_MATCH':<12}"
            f"{'TP_ID':<8}"
            f"{'CONF':<8}"
            f"{'RT(min)':<8}"
            f"{'Z':<5}"
            f"{'MONO_M':<16}"
            f"M/Z"
        )
        sections.extend([match_title] + match_lines)

    full_text = "\n".join(sections) + "\n"
    stats = {
        "total_rows": len(tp_lines),
        "match_rows": len(match_lines),
        "unique_peptides": len(exported_peptides),
        "reference_rows": n_ref,
        "deuterated_rows": n_deut,
        "fd_rows": n_fd,
        "skipped_no_coords": skipped_no_coords,
    }
    return full_text, stats


def export_hxms_file(
    db: ProjectDB,
    slice_store: Optional[SliceStore],
    output_path: str | Path,
    options: Optional[HxmsExportOptions] = None,
) -> tuple[Path, dict]:
    """Write a project's curated measurements to a standard HXMS v1.0 file."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    text, stats = build_hxms_text(db, slice_store, options=options)
    out.write_text(text, encoding="utf-8")
    return out, stats
