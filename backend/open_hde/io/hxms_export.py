"""HXMS v1.0 exporter compatible with PIGEON-FEATHER and PFNet.

Exports curated measurements (honoring active RT windows, manual peak masks,
timepoint QC, and peptide-level QC) directly to the standard HXMS text format
without lossy record deduplication or envelope rounding.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Literal, Optional

import numpy as np

from open_hde.core.chemistry import DEUTERIUM_SHIFT
from open_hde.core.fitting import fit_deuterated_envelope, fit_natural_envelope
from open_hde.core.isotopes import C13_SHIFT
from open_hde.core.xic import sum_slice_in_rt_window
from open_hde.models import ConfidenceLevel, MSFileSpec, MeasurementResult, PeptideTarget
from open_hde.storage.project_db import ProjectDB, derive_peptide_qc
from open_hde.storage.slice_store import SliceStore


@dataclass
class HxmsExportOptions:
    """Metadata and QC filtering options for HXMS v1.0 export."""

    protein_name: Optional[str] = None
    protein_state: str = "APO"
    temperature_k: float = 293.15
    ph_read: float = 6.17
    d2o_saturation: Optional[float] = None
    include_confidences: tuple[ConfidenceLevel, ...] = ("high", "medium", "low")
    respect_peptide_qc: bool = True
    include_peptide_qcs: tuple[ConfidenceLevel, ...] = ("high", "medium", "low")
    envelope_source: Literal["observed", "fitted"] = "observed"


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
    if target.start is not None and target.end is not None and target.start >= 1 and target.end >= target.start:
        return int(target.start), int(target.end)
    if protein_sequence:
        pos = protein_sequence.upper().find(target.sequence.upper())
        if pos >= 0:
            return pos + 1, pos + len(target.sequence)
    return None


def _compute_normalized_envelope(
    target: PeptideTarget,
    meas: MeasurementResult,
    is_reference: bool,
    slice_store: Optional[SliceStore],
    envelope_source: Literal["observed", "fitted"],
) -> list[float]:
    """Extract active-window envelope, apply manual channel masks, and normalize to sum 1."""
    p0 = np.asarray(target.natural_envelope, dtype=np.float64)
    slc = slice_store.read_slice(meas.file_id, target.peptide_id) if slice_store is not None else None
    if slc is None or len(slc.isotope_mzs) == 0:
        if len(p0) > 0:
            s = float(np.sum(p0))
            return [float(v / s) for v in p0] if s > 0 else []
        return []

    ch_sum, _, _ = sum_slice_in_rt_window(
        slc, meas.rt_start_min, meas.rt_end_min, target=target, is_reference=is_reference
    )
    obs = np.maximum(np.asarray(ch_sum, dtype=np.float64), 0.0)

    if envelope_source == "fitted":
        if is_reference:
            fit = fit_natural_envelope(obs, slc.isotope_mzs, p0, masked_channels=meas.masked_channels)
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
            # Reconstruct masked/corrupted core natural reference peaks from theoretical P0
            fit_ref = fit_natural_envelope(obs, slc.isotope_mzs, p0, masked_channels=meas.masked_channels)
            arr = np.maximum(np.asarray(fit_ref.fitted_intensities, dtype=np.float64), 0.0)
        else:
            for ch_idx in meas.masked_channels:
                if 0 <= ch_idx < len(arr):
                    arr[ch_idx] = 0.0
        # Zero sub-0.2% baseline fuzz strictly outside the main contiguous envelope island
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
                hi_k += 1
            for k in range(len(arr)):
                if k < lo_k - 1 or k > hi_k + 1:
                    if arr[k] < tot_pre * 0.004:
                        arr[k] = 0.0

    # Trim trailing NaN/Inf safely
    arr = np.where(np.isfinite(arr) & (arr > 0.0), arr, 0.0)
    total = float(np.sum(arr))
    if total <= 0.0:
        return []
    norm = arr / total
    return [float(v) for v in norm]


def _format_num(val: float) -> str:
    if val == 0.0:
        return "0"
    return f"{val:.12g}"


def _format_time_sec(f: MSFileSpec) -> str:
    if f.role == "reference":
        return "0"
    if f.role == "fully_deuterated":
        return "inf"
    t = float(f.timepoint_sec)
    if t == int(t):
        return str(int(t))
    return f"{t:g}"


def build_hxms_text(
    db: ProjectDB,
    slice_store: Optional[SliceStore],
    options: Optional[HxmsExportOptions] = None,
) -> tuple[str, dict]:
    """Build full HXMS v1.0 file text and export statistics from an open ProjectDB."""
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

    # Sort files stably by rep/state -> role (0s -> finite -> FD) -> timepoint -> file_id
    role_rank = {"reference": 0, "deuterated": 1, "fully_deuterated": 2}
    rep_map = _rep_index_map(files)

    # Identify reference file name per reference_group for provenance
    ref_name_by_group: dict[str, str] = {}
    for f in files:
        if f.role == "reference":
            ref_name_by_group.setdefault(f.reference_group, Path(f.name).stem)

    allowed_conf = set(opts.include_confidences)
    allowed_pep_qc = set(opts.include_peptide_qcs)

    # Collect eligible rows ordered by rep -> role -> timepoint -> start -> end -> charge
    candidates: list[tuple[tuple, PeptideTarget, MSFileSpec, MeasurementResult, ConfidenceLevel, bool]] = []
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
    # (required by PFNet and PIGEON-FEATHER even when the 0s Ref measurement scored Low)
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

    rep_desc = ";".join(
        f"{idx}={state}" if rep == 1 else f"{idx}={state}_rep{rep}"
        for (state, rep), idx in sorted(rep_map.items(), key=lambda kv: kv[1])
    )
    sel_desc = (
        f"MeasurementQC={','.join(opts.include_confidences)};"
        f"PeptideQC={'respect(' + ','.join(opts.include_peptide_qcs) + ')' if opts.respect_peptide_qc else 'all'}"
    )

    header_lines = [
        f"METADATA    PROTEIN_SEQUENCE    {protein_sequence}",
        f"METADATA    PROTEIN_NAME        {protein_name}",
        f"METADATA    PROTEIN_STATE       {protein_state}",
        f"METADATA    TEMPERATURE(K)      {opts.temperature_k:g}",
        f"METADATA    pH(READ)            {opts.ph_read:g}",
        f"METADATA    D2O_SATURATION      {d2o_sat:g}",
        "METADATA    DATATYPE            ENVELOPE",
        "REMARK      HXMS_DATA_FORMAT    v1.0",
        "REMARK      SOFTWARE            OpenHDE_0.1.0",
        f"REMARK      SELECTION           {sel_desc}",
        f"REMARK      REP                 {rep_desc or '0=default'}",
        "REMARK      BASELINE            Each_rep_uses_its_own_0s_reference_per_peptide_and_charge",
        "REMARK      UPTAKE              Active_centroid_minus_own_reference_centroid;no_backexchange_correction",
        "REMARK      TIME                Labeling_seconds_as_configured_in_project;0=reference;inf=FD",
        f"REMARK      ENVELOPE            {opts.envelope_source}_isotope_envelope_masked_and_normalized_to_sum_1",
        "REMARK      MERGE               TP_rows_concatenated_without_averaging;duplicate_charges_and_FDs_retained",
    ]

    row_remarks: list[str] = []
    tp_lines: list[str] = []
    exported_peptides: set[int] = set()
    ref_mean_bin_by_key: dict[tuple[int, int], float] = {}
    n_ref = 0
    n_deut = 0
    n_fd = 0

    for _, p, f, m, pep_qc, pep_qc_manual in candidates:
        coords = _resolve_start_end(p, protein_sequence)
        if coords is None:
            continue
        start_pos, end_pos = coords
        is_ref = f.role == "reference"
        env = _compute_normalized_envelope(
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
            uptake_str = "0"
            n_ref += 1
        else:
            ref_mb = ref_mean_bin_by_key.get((p.peptide_id, rep_idx))
            if ref_mb is not None:
                # Guarantee UPTAKE is 100% consistent with the exported ENV and own t=0 ENV
                u_val = mean_bin * DEUTERIUM_SHIFT - ref_mb * C13_SHIFT
            else:
                u_val = float(m.uptake_da) if m.uptake_da is not None else 0.0
            uptake_str = _format_num(u_val)
            if f.role == "fully_deuterated":
                n_fd += 1
            else:
                n_deut += 1

        env_str = ",".join(_format_num(v) for v in env)
        tp_line = (
            f"TP          {row_idx:<7d} A     {start_pos:<6d} {end_pos:<6d} "
            f"{rep_idx:<4d} 0000    {time_str:<15s} {uptake_str:<19s} {env_str}"
        )
        tp_lines.append(tp_line)
        exported_peptides.add(p.peptide_id)

        prov = {
            "peptide_id": p.peptide_id,
            "sequence": p.sequence,
            "charge": p.charge,
            "state": f.state,
            "sample": Path(f.name).stem,
            "role": "allh" if is_ref else ("fd" if f.role == "fully_deuterated" else "timepoint"),
            "reference_sample": ref_name_by_group.get(f.reference_group, ""),
            "confidence": m.confidence,
            "peptide_qc": pep_qc,
            "peptide_qc_manual": bool(pep_qc_manual),
            "is_manual": bool(m.is_manual),
            "fit_mode": m.fit_mode,
            "r2": round(float(m.r2), 4),
            "rt_window_min": [round(float(m.rt_start_min), 4), round(float(m.rt_end_min), 4)],
            "masked_channels": list(m.masked_channels),
        }
        row_remarks.append(
            f"REMARK      {f'ROW_{row_idx}':<19s} {json.dumps(prov, separators=(',', ':'))}"
        )

    title_line = (
        "TITLE_TP    INDEX   MOD   START  END    REP  PTM_ID  TIME(Sec)       "
        "UPTAKE              ENVELOPE"
    )
    full_text = "\n".join(header_lines + row_remarks + [title_line] + tp_lines) + "\n"
    stats = {
        "total_rows": len(tp_lines),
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
    """Write a project's curated measurements to an HXMS v1.0 file."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    text, stats = build_hxms_text(db, slice_store, options=options)
    out.write_text(text, encoding="utf-8")
    return out, stats
