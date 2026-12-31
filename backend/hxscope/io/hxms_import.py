"""Lossless HXMS v1.0 importer that converts any .hxms file into an HXScope .hdxproj.

Enables direct visualization, QC curation, peak masking, PFNet prediction, and
re-export of existing .hxms datasets inside the standard HXScope UI even when
raw LC-MS chromatograms (XICs) are not available.
"""

from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
from typing import Optional

import numpy as np

from hxscope import __version__
from hxscope.core.chemistry import (
    DEUTERIUM_SHIFT,
    isotope_channel_mzs,
    max_exchangeable_amides,
    monoisotopic_mz,
)
from hxscope.core.isotopes import natural_isotope_distribution, theoretical_natural_centroid_mz
from hxscope.core.xic import PeptideSlice
from hxscope.models import AnalysisConfig, FileRole, MSFileSpec, MeasurementResult, PeptideTarget
from hxscope.storage.project_db import ProjectDB
from hxscope.storage.slice_store import SliceStore


def _parse_rep_labels(remark_val: str) -> dict[int, str]:
    """Parse optional 'REMARK REP 0=NP;1=AP;2=FP' into {rep_int: label}."""
    out: dict[int, str] = {}
    for token in remark_val.replace(",", ";").split(";"):
        token = token.strip()
        if "=" not in token:
            continue
        k_str, v_str = token.split("=", 1)
        try:
            out[int(k_str.strip())] = v_str.strip()
        except ValueError:
            continue
    return out


def _trim_envelope_bins(values: list[float], min_bins: int = 8) -> np.ndarray:
    """Trim redundant trailing zero padding while keeping a clean display tail."""
    arr = np.asarray(values, dtype=np.float64)
    arr = np.where(np.isfinite(arr) & (arr > 0.0), arr, 0.0)
    nz = np.where(arr > 0.0)[0]
    if len(nz) == 0:
        return np.zeros(0, dtype=np.float64)
    last_nz = int(nz[-1])
    keep = min(len(arr), max(min_bins, last_nz + 3))
    out = arr[:keep]
    s = float(out.sum())
    return out / s if s > 0.0 else out


def parse_hxms_file(hxms_path: str | Path) -> dict:
    """Parse an HXMS v1.0 file into metadata, remarks, and structured TP records."""
    path = Path(hxms_path)
    if not path.is_file():
        raise FileNotFoundError(f"HXMS file not found: {path}")

    metadata: dict[str, str] = {}
    row_remarks: dict[int, dict] = {}
    match_rows: dict[int, dict] = {}
    rep_labels: dict[int, str] = {}
    rows: list[dict] = []

    for raw_line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("METADATA"):
            parts = line.split(None, 2)
            if len(parts) >= 3:
                metadata[parts[1].strip().upper()] = parts[2].strip()
        elif line.startswith("REMARK"):
            parts = line.split(None, 2)
            if len(parts) >= 3:
                key = parts[1].strip()
                val = parts[2].strip()
                if key.upper() == "REP":
                    rep_labels.update(_parse_rep_labels(val))
                elif key.upper().startswith("ROW_"):
                    try:
                        r_idx = int(key[4:])
                        row_remarks[r_idx] = json.loads(val)
                    except Exception:
                        pass
        elif line.startswith("TP"):
            parts = line.split()
            if len(parts) < 9:
                continue
            try:
                idx = int(parts[1])
                start = int(parts[3])
                end = int(parts[4])
                rep = int(parts[5])
                t_raw = parts[7].strip().lower()
                if t_raw in {"inf", "+inf", "infinity"}:
                    role: FileRole = "fully_deuterated"
                    time_sec = -1.0
                else:
                    t_val = float(t_raw)
                    if t_val <= 0.0:
                        role = "reference"
                        time_sec = 0.0
                    else:
                        role = "deuterated"
                        time_sec = t_val
                uptake_val = float(parts[8]) if parts[8].lower() not in {"nan", "none", ""} else None
                env_vals: list[float] = []
                if len(parts) >= 10:
                    env_str = parts[9].strip()
                    if env_str:
                        for tok in env_str.split(","):
                            tok = tok.strip()
                            if not tok:
                                continue
                            v = float(tok)
                            env_vals.append(v if math.isfinite(v) else 0.0)
            except Exception:
                continue

            rows.append(
                {
                    "index": idx,
                    "start": start,
                    "end": end,
                    "rep": rep,
                    "role": role,
                    "timepoint_sec": time_sec,
                    "uptake_da": uptake_val,
                    "envelope": env_vals,
                }
            )
        elif line.startswith("MATCH"):
            # Standard HXMS v1.0 MATCH section: MATCH TP_ID CONF RT(min) Z MONO_M M/Z
            parts = line.split(None, 6)
            if len(parts) < 6:
                continue
            try:
                tp_id = int(parts[1])
                conf = float(parts[2])
                rt_min = float(parts[3])
                z = max(1, int(parts[4]))
                mono_m = float(parts[5])
                mz_raw = parts[6].strip() if len(parts) >= 7 else ""
                raw_mzs: list[float] = []
                raw_ints: list[float] = []
                if mz_raw:
                    for peak_tok in mz_raw.split(","):
                        for sub_tok in peak_tok.split(";"):
                            sub_tok = sub_tok.strip()
                            if ":" not in sub_tok:
                                continue
                            m_s, i_s = sub_tok.split(":", 1)
                            mv = float(m_s)
                            iv = float(i_s)
                            if math.isfinite(mv) and math.isfinite(iv) and iv > 0.0:
                                raw_mzs.append(mv)
                                raw_ints.append(iv)
                match_rows[tp_id] = {
                    "conf": conf,
                    "rt_min": rt_min,
                    "charge": z,
                    "mono_m": mono_m,
                    "raw_mz": raw_mzs,
                    "raw_intensity": raw_ints,
                }
            except Exception:
                continue

    protein_seq = metadata.get("PROTEIN_SEQUENCE", "").strip().upper()
    if not protein_seq:
        raise ValueError("HXMS file is missing METADATA PROTEIN_SEQUENCE.")
    if not rows:
        raise ValueError("HXMS file contains zero valid TP rows.")

    return {
        "metadata": metadata,
        "row_remarks": row_remarks,
        "match_rows": match_rows,
        "rep_labels": rep_labels,
        "protein_sequence": protein_seq,
        "rows": rows,
    }


def load_hxms_to_project(
    hxms_path: str | Path,
    output_project_dir: str | Path,
    project_name: Optional[str] = None,
) -> dict:
    """Import an HXMS v1.0 file into a ready-to-open `.hdxproj` bundle.

    Preserves all TP records (including duplicate observations/charges and FDs)
    losslessly, stores each envelope as a 1-scan slice (no XIC trace), and uses
    ``fit_mode='centroid'`` so raw HXMS envelopes and uptakes display directly
    in HXScope without synthetic curve overrides.
    """
    hxms_p = Path(hxms_path).expanduser().resolve()
    parsed = parse_hxms_file(hxms_p)
    meta = parsed["metadata"]
    row_remarks: dict[int, dict] = parsed["row_remarks"]
    match_rows: dict[int, dict] = parsed.get("match_rows") or {}
    rep_labels: dict[int, str] = parsed["rep_labels"]
    protein_seq: str = parsed["protein_sequence"]
    tp_rows: list[dict] = parsed["rows"]

    protein_name = meta.get("PROTEIN_NAME", "").strip() or hxms_p.stem
    protein_state = meta.get("PROTEIN_STATE", "").strip() or "APO"
    try:
        temp_k = float(meta.get("TEMPERATURE(K)", "293.15"))
    except ValueError:
        temp_k = 293.15
    try:
        ph_read = float(meta.get("PH(READ)", "6.17"))
    except ValueError:
        ph_read = 6.17
    try:
        d2o_sat = float(meta.get("D2O_SATURATION", "0.863"))
    except ValueError:
        d2o_sat = 0.863

    cfg = AnalysisConfig(
        ppm_tolerance=10.0,
        d2o_fraction=d2o_sat,
        nterm_fast_exchange=1,
        default_fit_mode="centroid",
    )

    # Resolve state label and charge per TP row
    distinct_reps = sorted({r["rep"] for r in tp_rows})
    multi_rep = len(distinct_reps) > 1

    enriched: list[dict] = []
    for r in tp_rows:
        s_pos = r["start"]
        e_pos = r["end"]
        if s_pos < 1 or e_pos > len(protein_seq) or e_pos < s_pos:
            continue
        seq = protein_seq[s_pos - 1 : e_pos]
        prov = row_remarks.get(r["index"]) or {}
        m_info = match_rows.get(r["index"]) or {}
        if "charge" in m_info:
            charge = int(m_info["charge"])
        elif str(prov.get("charge", "")).isdigit():
            charge = int(prov["charge"])
        else:
            charge = 1
        charge = max(1, charge)

        rep_num = int(r["rep"])
        if rep_num in rep_labels:
            state_lbl = rep_labels[rep_num]
        elif prov.get("state"):
            state_lbl = str(prov["state"])
        elif prov.get("dataset"):
            state_lbl = str(prov["dataset"])
        elif multi_rep:
            state_lbl = f"Rep{rep_num}"
        else:
            state_lbl = protein_state

        enriched.append(
            {
                **r,
                "sequence": seq,
                "charge": charge,
                "state": state_lbl,
                "sample_name": str(prov.get("sample") or hxms_p.name),
                "ref_group": state_lbl,
                "match_rt_min": float(m_info["rt_min"]) if "rt_min" in m_info else 0.0,
                "match_conf": float(m_info["conf"]) if "conf" in m_info else None,
                "match_raw_mz": m_info.get("raw_mz") or [],
                "match_raw_intensity": m_info.get("raw_intensity") or [],
            }
        )

    if not enriched:
        raise ValueError("No valid peptide coordinates matched PROTEIN_SEQUENCE in HXMS file.")

    # Assign unified peptide_ids sorted by (start, end, charge)
    pep_keys = sorted({(r["start"], r["end"], r["sequence"], r["charge"]) for r in enriched})
    key_to_pid: dict[tuple[int, int, str, int], int] = {}
    targets: list[PeptideTarget] = []
    for pid, (s_pos, e_pos, seq, z) in enumerate(pep_keys, start=1):
        key_to_pid[(s_pos, e_pos, seq, z)] = pid
        mono = monoisotopic_mz(seq, z)
        p0 = natural_isotope_distribution(seq, z)
        nat_cent = theoretical_natural_centroid_mz(seq, z)
        targets.append(
            PeptideTarget(
                peptide_id=pid,
                sequence=seq,
                charge=z,
                start=s_pos,
                end=e_pos,
                input_rt_min=None,
                protein=protein_name,
                monoisotopic_mz=mono,
                max_exchangeable=max_exchangeable_amides(seq, nterm_fast_exchange=cfg.nterm_fast_exchange),
                natural_envelope=[float(v) for v in p0],
                natural_centroid_mz=nat_cent,
            )
        )
    target_by_pid = {t.peptide_id: t for t in targets}

    # Assign each observation to a minimal synthetic file_id without dropping duplicate rows
    occ_counter: dict[tuple[int, str, str, float], int] = defaultdict(int)
    file_key_to_spec: dict[tuple[str, str, float, int], MSFileSpec] = {}
    file_rows: list[tuple[int, int, dict]] = []

    for r in enriched:
        pid = key_to_pid[(r["start"], r["end"], r["sequence"], r["charge"])]
        occ_key = (pid, r["state"], r["role"], float(r["timepoint_sec"]))
        occ_counter[occ_key] += 1
        occ_idx = occ_counter[occ_key]

        fkey = (r["state"], r["role"], float(r["timepoint_sec"]), occ_idx)
        if fkey not in file_key_to_spec:
            fid = len(file_key_to_spec) + 1
            file_key_to_spec[fkey] = MSFileSpec(
                file_id=fid,
                path=str(hxms_p),
                name=r["sample_name"],
                role=r["role"],
                state=r["state"],
                timepoint_sec=float(r["timepoint_sec"]),
                replicate=occ_idx,
                reference_group=r["ref_group"],
                rt_min_start=0.0,
                rt_min_end=0.0,
                ms1_count=0,
                ms2_count=0,
                is_centroided=True,
            )
        file_rows.append((pid, file_key_to_spec[fkey].file_id, r))

    # Build 1-scan slices (envelope only, no XIC) and exact MeasurementResults
    proj_dir = Path(output_project_dir).expanduser().resolve()
    if proj_dir.suffix != ".hdxproj":
        proj_dir = proj_dir.with_name(f"{proj_dir.name}.hdxproj")
    proj_dir.mkdir(parents=True, exist_ok=False)

    # First compute per-(pid, ref_group) reference centroid and FD uptake for %D
    ref_centroid_by_pid_grp: dict[tuple[int, str], float] = {}
    fd_values = defaultdict(list)
    for pid, fid, r in file_rows:
        t = target_by_pid[pid]
        if r["role"] == "reference":
            env = _trim_envelope_bins(r["envelope"])
            if len(env) > 0:
                mzs = np.asarray(
                    isotope_channel_mzs(t.monoisotopic_mz, t.charge, len(env), use_deuterium_spacing=True),
                    dtype=np.float64,
                )
                cent = float(np.sum(env * mzs))
                ref_centroid_by_pid_grp.setdefault((pid, r["ref_group"]), cent)
        elif r["role"] == "fully_deuterated" and r["uptake_da"] is not None and r["uptake_da"] > 0:
            fd_values[pid, r["ref_group"]].append(float(r["uptake_da"]))
    fd_uptake_by_pid_grp = {key: float(np.mean(values)) for key, values in fd_values.items()}

    slices_by_file: dict[int, dict[int, PeptideSlice]] = defaultdict(dict)
    measurements: list[MeasurementResult] = []

    for pid, fid, r in file_rows:
        t = target_by_pid[pid]
        env = _trim_envelope_bins(r["envelope"])
        n_bins = len(env)
        if n_bins > 0:
            mzs = np.asarray(
                isotope_channel_mzs(t.monoisotopic_mz, t.charge, n_bins, use_deuterium_spacing=True),
                dtype=np.float64,
            )
            env_cent = float(np.sum(env * mzs))
            raw_mzs = np.asarray(r.get("match_raw_mz") or [], dtype=np.float32)
            raw_ints = np.asarray(r.get("match_raw_intensity") or [], dtype=np.float32)
            if len(raw_ints) > 0 and float(np.sum(raw_ints)) > 0.0:
                env_max = float(np.max(env)) if len(env) > 0 else 1.0
                raw_max = float(np.max(raw_ints))
                if raw_max > 0.0:
                    raw_ints = (raw_ints / raw_max * env_max).astype(np.float32)
            slc = PeptideSlice(
                peptide_id=pid,
                file_id=fid,
                charge=t.charge,
                isotope_mzs=mzs,
                scan_rts=np.array([float(r.get("match_rt_min") or 0.0)], dtype=np.float32),
                channel_intensities=env.reshape(1, n_bins).astype(np.float32),
                aliasing_intensities=np.zeros((1, 0), dtype=np.float32),
                raw_offsets=np.array([0, len(raw_mzs)], dtype=np.int32),
                raw_mz=raw_mzs,
                raw_intensity=raw_ints,
            )
        else:
            mzs = np.asarray([], dtype=np.float64)
            env_cent = 0.0
            slc = PeptideSlice(
                peptide_id=pid,
                file_id=fid,
                charge=t.charge,
                isotope_mzs=mzs,
                scan_rts=np.empty(0, dtype=np.float32),
                channel_intensities=np.zeros((0, 0), dtype=np.float32),
                aliasing_intensities=np.zeros((0, 0), dtype=np.float32),
                raw_offsets=np.array([0], dtype=np.int32),
                raw_mz=np.empty(0, dtype=np.float32),
                raw_intensity=np.empty(0, dtype=np.float32),
            )
        slices_by_file[fid][pid] = slc

        ref_cent = ref_centroid_by_pid_grp.get((pid, r["ref_group"]), t.natural_centroid_mz)
        is_ref = r["role"] == "reference"
        if is_ref:
            uptake_da: Optional[float] = 0.0
            uptake_pct: Optional[float] = 0.0
            obs_cent = env_cent if env_cent > 0 else ref_cent
        else:
            raw_u = r["uptake_da"]
            if raw_u is not None and math.isfinite(raw_u):
                uptake_da = float(raw_u)
            elif env_cent > 0:
                uptake_da = float((env_cent - ref_cent) * t.charge)
            else:
                uptake_da = None

            obs_cent = (
                env_cent
                if env_cent > 0
                else (ref_cent + (uptake_da / t.charge) if uptake_da is not None else ref_cent)
            )
            fd_u = fd_uptake_by_pid_grp.get((pid, r["ref_group"]))
            if uptake_da is not None:
                if r["role"] == "fully_deuterated":
                    theo = t.max_exchangeable * d2o_sat
                    uptake_pct = (uptake_da / theo * 100.0) if theo > 0 else None
                elif fd_u is not None and fd_u > 0:
                    uptake_pct = uptake_da / fd_u * 100.0
                else:
                    theo = t.max_exchangeable * d2o_sat
                    uptake_pct = (uptake_da / theo * 100.0) if theo > 0 else None
            else:
                uptake_pct = None

        match_rt = float(r.get("match_rt_min") or 0.0)
        match_conf = r.get("match_conf")
        r2_val = float(match_conf) if match_conf is not None else (1.0 if n_bins > 0 else 0.0)
        measurements.append(
            MeasurementResult(
                peptide_id=pid,
                file_id=fid,
                rt_start_min=match_rt,
                rt_end_min=match_rt,
                apex_rt_min=match_rt,
                expected_rt_min=None,
                fit_mode="centroid",
                masked_channels=[],
                observed_centroid_mz=float(obs_cent),
                fitted_centroid_mz=float(obs_cent),
                uptake_da=uptake_da,
                uptake_pct=uptake_pct,
                r2=r2_val,
                cosine=r2_val,
                snr=0.0,
                rt_delta_min=None,
                rt_iou=None,
                aliasing_ratio=0.0,
                confidence="high",
                is_manual=False,
                status_note="Imported from HXMS (MATCH)" if match_conf is not None else "Imported from HXMS (no XIC)",
            )
        )

    slice_store = SliceStore(proj_dir)
    for fid, f_slices in slices_by_file.items():
        slice_store.write_file_slices(fid, f_slices)

    with ProjectDB(proj_dir) as db:
        db.set_meta("name", project_name or hxms_p.stem)
        db.set_meta("protein_name", protein_name)
        db.set_meta("protein_state", protein_state)
        db.set_meta("protein_sequence", protein_seq)
        db.set_meta("temperature_k", temp_k)
        db.set_meta("ph_read", ph_read)
        db.set_meta("source_type", "hxms")
        db.set_meta("source_hxms", str(hxms_p))
        db.set_meta("version", __version__)
        db.save_config(cfg)
        db.save_peptides(targets)
        for spec in sorted(file_key_to_spec.values(), key=lambda s: s.file_id):
            db.save_file(spec, run_drift_min=0.0)
        db.save_auto_measurements(measurements)
        conf_counts = db.confidence_summary()

    return {
        "project_dir": str(proj_dir),
        "peptides_count": len(targets),
        "files_count": len(file_key_to_spec),
        "measurements_count": len(measurements),
        "confidence_counts": conf_counts,
        "protein_name": protein_name,
        "protein_state": protein_state,
        "temperature_k": temp_k,
        "ph_read": ph_read,
        "d2o_saturation": d2o_sat,
    }
