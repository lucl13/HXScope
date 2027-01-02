"""PFNet integration: native inference bridge and exact Poisson-Binomial forward model.

Invokes an installed PFNet environment (e.g. Pixi or Conda) to predict residue-level
log10(k_ex) and per-peptide deuterium retention (1 - back-exchange), persists results
in ``project.sqlite``, and reconstructs per-timepoint isotopic envelopes and uptake
curves in pure NumPy for real-time interactive QC overlays.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Callable, Literal, Optional

import numpy as np

from hxscope.core.reference import best_references, file_reference_sources
from hxscope.io.hxms_export import HxmsExportOptions, export_hxms_file
from hxscope.models import ConfidenceLevel, MSFileSpec, MeasurementResult, PeptideTarget
from hxscope.storage.project_db import ProjectDB
from hxscope.storage.slice_store import SliceStore

PFNET_REPO_URL = "https://github.com/glasgowlab/PFNet"


@dataclass
class PfnetRunOptions:
    """Configuration for launching PFNet prediction from an HXScope project."""

    protein_name: Optional[str] = None
    protein_state: str = "APO"
    temperature_k: float = 293.15
    ph_read: float = 6.17
    d2o_saturation: Optional[float] = None
    include_confidences: tuple[ConfidenceLevel, ...] = ("high", "medium", "low")
    respect_peptide_qc: bool = True
    model_type: Literal["envelope", "centroid"] = "envelope"
    pfnet_root: Optional[str] = None


def _find_python_in_pfnet_root(root: Path) -> Optional[Path]:
    """Return the first existing Python executable inside a PFNet clone."""
    if not root.exists():
        return None
    candidates = [
        root / ".pixi" / "envs" / "default" / "bin" / "python",
        root / ".pixi" / "envs" / "cuda" / "bin" / "python",
        root / ".pixi" / "envs" / "default" / "python.exe",
        root / ".pixi" / "envs" / "cuda" / "python.exe",
        root / ".venv" / "bin" / "python",
        root / ".venv" / "Scripts" / "python.exe",
        root / "venv" / "bin" / "python",
        root / "venv" / "Scripts" / "python.exe",
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return None


def resolve_pfnet_environment(pfnet_root: Optional[str] = None) -> tuple[Optional[Path], Optional[Path]]:
    """Locate a PFNet clone (https://github.com/glasgowlab/PFNet) and its Python interpreter."""
    explicit_root = (pfnet_root or "").strip()
    if explicit_root:
        root = Path(explicit_root).expanduser()
        return root, _find_python_in_pfnet_root(root)

    env_root_str = (os.environ.get("HXSCOPE_PFNET_ROOT") or "").strip()
    env_root = Path(env_root_str).expanduser() if env_root_str else None
    env_python_str = (os.environ.get("HXSCOPE_PFNET_PYTHON") or "").strip()
    if env_python_str:
        py_path = Path(env_python_str).expanduser()
        if py_path.exists():
            return env_root, py_path

    if env_root is not None:
        return env_root, _find_python_in_pfnet_root(env_root)

    # Probe common user clone locations for https://github.com/glasgowlab/PFNet
    for candidate_root in (
        Path.cwd() / "PFNet",
        Path.home() / "PFNet",
        Path.home() / "pfnet",
        Path.home() / "src" / "PFNet",
        Path.home() / "projects" / "PFNet",
    ):
        found_py = _find_python_in_pfnet_root(candidate_root)
        if found_py is not None:
            return candidate_root, found_py

    # Fallback: PFNet installed directly in the current Python environment
    if importlib.util.find_spec("pfnet") is not None:
        return None, Path(sys.executable)

    return None, None


def _poisson_binomial_pmf(p: np.ndarray) -> np.ndarray:
    """Exact Poisson-Binomial probability mass function for independent Bernoulli probs."""
    p_arr = np.clip(np.asarray(p, dtype=np.float64), 0.0, 1.0)
    n = len(p_arr)
    dp = np.zeros(n + 1, dtype=np.float64)
    dp[0] = 1.0
    for pk in p_arr:
        if pk <= 0.0:
            continue
        qk = 1.0 - pk
        dp[1:] = dp[1:] * qk + dp[:-1] * pk
        dp[0] *= qk
    dp = np.maximum(dp, 0.0)
    s = float(np.sum(dp))
    if s > 0.0:
        dp /= s
    return dp


def _resolve_peptide_deut_rent(
    start_pos: int,
    end_pos: int,
    protein_sequence: str,
    pfnet_result: dict,
    fallback_retention: Optional[float] = None,
    nterm_fast_exchange: int = 2,
) -> np.ndarray:
    """Return per-residue deuterium retention vector (length = end - start + 1)."""
    length = max(1, end_pos - start_pos + 1)
    rent_map = pfnet_result.get("peptide_deut_rent") or {}
    key = f"{start_pos}-{end_pos}"
    if key in rent_map:
        vec = np.asarray(rent_map[key], dtype=np.float64)
        if len(vec) >= length:
            return np.clip(vec[:length], 0.0, 1.0)
        padded = np.zeros(length, dtype=np.float64)
        padded[: len(vec)] = np.clip(vec, 0.0, 1.0)
        return padded

    # Fallback: use provided retention (e.g. from FD) or PFNet's global mean retention
    mean_ret = float(
        fallback_retention
        if fallback_retention is not None
        else pfnet_result.get("mean_deut_rent", 0.65)
    )
    mean_ret = float(np.clip(mean_ret, 0.05, 1.0))
    vec = np.full(length, mean_ret, dtype=np.float64)
    for j in range(min(nterm_fast_exchange, length)):
        vec[j] = 0.0
    if protein_sequence:
        for j in range(length):
            r_idx = start_pos - 1 + j
            if 0 <= r_idx < len(protein_sequence) and protein_sequence[r_idx].upper() == "P":
                vec[j] = 0.0
    return vec


def _residue_uptake_probs(
    start_pos: int,
    end_pos: int,
    time_sec: float,
    pfnet_result: dict,
    fallback_retention: Optional[float] = None,
) -> np.ndarray:
    """Compute per-residue deuterium incorporation probabilities p_i(t)."""
    log_kex = pfnet_result.get("log_kex") or []
    seq_mask = pfnet_result.get("seq_mask") or []
    protein_seq = str(pfnet_result.get("protein_sequence") or "")
    saturation = float(pfnet_result.get("d2o_saturation", 0.863))
    length = max(1, end_pos - start_pos + 1)

    if time_sec <= 0.0 or not log_kex:
        return np.zeros(length, dtype=np.float64)

    deut_rent = _resolve_peptide_deut_rent(
        start_pos, end_pos, protein_seq, pfnet_result, fallback_retention=fallback_retention
    )
    probs = np.zeros(length, dtype=np.float64)
    for j in range(length):
        r_idx = start_pos - 1 + j
        if r_idx < 0 or r_idx >= len(log_kex):
            continue
        if r_idx < len(seq_mask) and bool(seq_mask[r_idx]):
            continue
        lk = log_kex[r_idx]
        if lk is None or not np.isfinite(lk) or lk <= -50.0:
            continue
        if deut_rent[j] <= 0.0:
            continue
        rate = 10.0 ** float(lk)
        p_ex = 1.0 - float(np.exp(-rate * float(time_sec)))
        probs[j] = float(np.clip(p_ex * deut_rent[j] * saturation, 0.0, 1.0))
    return probs


def reconstruct_pfnet_envelope(
    start_pos: int,
    end_pos: int,
    time_sec: float,
    t0_env: np.ndarray,
    isotope_mzs: np.ndarray,
    obs_intensities: np.ndarray,
    masked_channels: list[int],
    pfnet_result: dict,
    obs_uptake_da: Optional[float] = None,
    fallback_retention: Optional[float] = None,
) -> Optional[dict]:
    """Reconstruct PFNet isotopic envelope & live QC fit error for one measurement.

    Returns normalized probabilities, raw-intensity-scaled envelope matching
    ``obs_intensities``, predicted centroid m/z, predicted uptake (#D), L1 envelope
    error (``ae``), and uptake discrepancy (``delta_d = obs_uptake - pfnet_uptake``).
    """
    n_bins = len(isotope_mzs)
    if n_bins == 0 or time_sec <= 0.0 or not pfnet_result.get("log_kex"):
        return None

    t0 = np.maximum(np.asarray(t0_env, dtype=np.float64), 0.0)
    t0_sum = float(np.sum(t0))
    if t0_sum <= 0.0:
        return None
    t0 = t0 / t0_sum

    probs = _residue_uptake_probs(
        start_pos, end_pos, time_sec, pfnet_result, fallback_retention=fallback_retention
    )
    p_d = _poisson_binomial_pmf(probs)
    raw_conv = np.convolve(t0, p_d)
    conv = np.zeros(n_bins, dtype=np.float64)
    copy_len = min(len(raw_conv), n_bins)
    conv[:copy_len] = np.maximum(raw_conv[:copy_len], 0.0)
    conv_sum = float(np.sum(conv))
    if conv_sum <= 0.0:
        return None
    pred_norm = conv / conv_sum

    # Scale to observed (unmasked) total intensity so it shares the raw Y-axis cleanly
    obs = np.maximum(np.asarray(obs_intensities, dtype=np.float64), 0.0)
    obs_clean = obs.copy()
    for ch in masked_channels:
        if 0 <= ch < len(obs_clean):
            obs_clean[ch] = 0.0
    obs_total = float(np.sum(obs_clean))
    if obs_total <= 0.0:
        obs_total = float(np.sum(obs))

    pred_scaled = pred_norm * obs_total if obs_total > 0.0 else pred_norm
    pred_centroid_mz = float(np.sum(pred_norm * np.asarray(isotope_mzs, dtype=np.float64)))
    pred_uptake_da = float(np.sum(probs))

    # L1 envelope error (same AE metric used by PFNet)
    ae: Optional[float] = None
    if obs_total > 0.0:
        obs_norm = obs_clean / obs_total
        ae = float(np.sum(np.abs(pred_norm - obs_norm)))

    delta_d: Optional[float] = None
    if obs_uptake_da is not None and np.isfinite(obs_uptake_da):
        delta_d = float(obs_uptake_da - pred_uptake_da)

    return {
        "normalized": [float(v) for v in pred_norm],
        "intensities": [float(v) for v in pred_scaled],
        "centroid_mz": pred_centroid_mz,
        "uptake_da": pred_uptake_da,
        "ae": ae,
        "delta_d": delta_d,
    }


def predict_pfnet_uptake_curve(
    start_pos: int,
    end_pos: int,
    pfnet_result: dict,
    t_min: float = 10.0,
    t_max: float = 100000.0,
    n_points: int = 36,
    fallback_retention: Optional[float] = None,
) -> list[dict]:
    """Generate a smooth PFNet predicted uptake curve across timepoints for plotting."""
    if not pfnet_result.get("log_kex"):
        return []
    lo = max(1.0, float(t_min))
    hi = max(lo * 2.0, float(t_max))
    ts = np.geomspace(lo, hi, n_points)
    curve: list[dict] = []
    for t in ts:
        probs = _residue_uptake_probs(
            start_pos, end_pos, float(t), pfnet_result, fallback_retention=fallback_retention
        )
        curve.append({"timepoint_sec": float(t), "uptake_da": float(np.sum(probs))})
    return curve


_PFNET_BRIDGE_SCRIPT = r"""
import json
import sys
import numpy as np
from pfnet.run_inference import predict

hxms_path = sys.argv[1]
out_json = sys.argv[2]
centroid_model = sys.argv[3].lower() == "true"

res_dict = predict(hxms_path, centroid_model=centroid_model, refinement=False, uptake_plots=False)
r = res_dict["results"]
expt = res_dict["hdxms_data_objs"]["hdxms_data_expt"]

log_kex_raw = r["pfnet_pred_log_kex"]
conf_raw = r["pfnet_pred_log_kex_confidence"]
mask_raw = r["seq_mask"]

def _to_list(x):
    if hasattr(x, "detach"):
        x = x.detach().cpu().numpy()
    return np.asarray(x).tolist()

log_kex = _to_list(log_kex_raw)
conf = _to_list(conf_raw)
seq_mask = [bool(v) for v in _to_list(mask_raw)]

# Extract PFNet's exact per-peptide deuterium retention vectors (1 - back_ex)
peptide_deut_rent = {}
positive_rents = []
for st in expt.states:
    for pep in st.peptides:
        key = f"{int(pep.raw_start)}-{int(pep.raw_end)}"
        rent = [float(v) for v in np.asarray(pep.deut_rent, dtype=np.float64).tolist()]
        peptide_deut_rent[key] = rent
        pos = [v for v in rent if np.isfinite(v) and v > 0.0]
        if pos:
            positive_rents.append(float(np.mean(pos)))

mean_deut_rent = float(np.mean(positive_rents)) if positive_rents else 0.65

# Clean NaN / sentinel values for JSON
clean_log_kex = [
    None if (m or v is None or not np.isfinite(v) or float(v) <= -50.0) else round(float(v), 4)
    for v, m in zip(log_kex, seq_mask)
]
clean_conf = [
    None if (m or v is None or not np.isfinite(v) or float(v) <= -50.0) else round(float(v), 4)
    for v, m in zip(conf, seq_mask)
]

n_high_conf = sum(1 for c in clean_conf if c is not None and c >= 0.8)
n_covered = sum(1 for v in clean_log_kex if v is not None)

payload = {
    "protein_sequence": str(r["protein_sequence"]),
    "temperature_k": float(r["temperature"]),
    "ph_read": float(r["pH"]),
    "d2o_saturation": float(r["saturation"]),
    "model_type": "centroid" if centroid_model else "envelope",
    "ae_mean": float(r["AE_mean_pfnet"]),
    "ae_median": float(r["AE_median_pfnet"]),
    "log_kex": clean_log_kex,
    "confidence": clean_conf,
    "seq_mask": seq_mask,
    "peptide_deut_rent": peptide_deut_rent,
    "mean_deut_rent": round(mean_deut_rent, 4),
    "n_covered_residues": int(n_covered),
    "n_high_conf_residues": int(n_high_conf),
}

with open(out_json, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, separators=(",", ":"))
"""


def run_pfnet_for_project(
    project_dir: str | Path,
    options: Optional[PfnetRunOptions] = None,
    progress_callback: Optional[Callable[[str, int, int, str], None]] = None,
) -> dict:
    """Export curated HXMS, run native PFNet prediction, and store result in SQLite."""
    opts = options or PfnetRunOptions()

    def emit(stage: str, cur: int, tot: int, msg: str) -> None:
        if progress_callback:
            progress_callback(stage, cur, tot, msg)

    pfnet_root, pfnet_python = resolve_pfnet_environment(opts.pfnet_root)
    if pfnet_python is None or not pfnet_python.exists():
        checked = f" (checked {pfnet_root})" if pfnet_root is not None else ""
        raise RuntimeError(
            f"PFNet Python environment not found{checked}. "
            f"Install PFNet from {PFNET_REPO_URL} (pixi install) and set "
            "HXSCOPE_PFNET_ROOT, HXSCOPE_PFNET_PYTHON, or specify the PFNet directory."
        )

    emit("export", 1, 3, "Exporting curated HXMS input for PFNet")
    slice_store = SliceStore(project_dir)

    with tempfile.TemporaryDirectory(prefix="hxscope_pfnet_") as tmpdir:
        tmp_path = Path(tmpdir)
        hxms_path = tmp_path / "input.hxms"
        out_json = tmp_path / "pfnet_out.json"
        bridge_py = tmp_path / "run_bridge.py"
        bridge_py.write_text(_PFNET_BRIDGE_SCRIPT, encoding="utf-8")

        hxms_opts = HxmsExportOptions(
            protein_name=opts.protein_name,
            protein_state=opts.protein_state,
            temperature_k=opts.temperature_k,
            ph_read=opts.ph_read,
            d2o_saturation=opts.d2o_saturation,
            include_confidences=opts.include_confidences,
            respect_peptide_qc=opts.respect_peptide_qc,
            envelope_source="observed",
            match_mode="none",
        )
        with ProjectDB(project_dir) as db:
            _, export_stats = export_hxms_file(db, slice_store, hxms_path, options=hxms_opts)

        if export_stats["deuterated_rows"] == 0:
            raise RuntimeError(
                "No eligible deuterated measurements available for PFNet prediction. "
                "Check QC filters or protein sequence coordinates."
            )

        emit(
            "pfnet",
            2,
            3,
            f"Running PFNet ({opts.model_type} model) on {export_stats['total_rows']} HXMS rows",
        )

        env = os.environ.copy()
        if pfnet_root is not None:
            env["PYTHONPATH"] = str(pfnet_root)
            env["PATH"] = f"{pfnet_python.parent}:{env.get('PATH', '')}"
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["OMP_NUM_THREADS"] = "1"
        env["OPENBLAS_NUM_THREADS"] = "1"
        env["MKL_NUM_THREADS"] = "1"
        env["MPLBACKEND"] = "Agg"

        proc = subprocess.run(
            [
                str(pfnet_python),
                str(bridge_py),
                str(hxms_path),
                str(out_json),
                "true" if opts.model_type == "centroid" else "false",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if proc.returncode != 0 or not out_json.exists():
            tail = (proc.stderr or proc.stdout or "")[-1200:]
            raise RuntimeError(f"PFNet execution failed (exit {proc.returncode}): {tail}")

        payload = json.loads(out_json.read_text(encoding="utf-8"))
        payload["created_at"] = datetime.now(timezone.utc).isoformat()
        payload["input_stats"] = export_stats
        payload["options"] = {
            "protein_name": opts.protein_name,
            "protein_state": opts.protein_state,
            "temperature_k": opts.temperature_k,
            "ph_read": opts.ph_read,
            "d2o_saturation": payload["d2o_saturation"],
            "include_confidences": list(opts.include_confidences),
            "respect_peptide_qc": opts.respect_peptide_qc,
            "model_type": opts.model_type,
        }

        emit("save", 3, 3, "Computing per-peptide QC errors and saving PFNet predictions")
        with ProjectDB(project_dir) as db:
            payload["peptide_ae"] = compute_project_pfnet_peptide_ae(db, slice_store, payload)
            db.set_meta("pfnet_result", payload)

    return payload


def summarize_pfnet_result(pfnet_result: Optional[dict]) -> Optional[dict]:
    """Return a compact metadata summary safe for project/detail API payloads."""
    if not isinstance(pfnet_result, dict) or not pfnet_result.get("log_kex"):
        return None
    return {
        "model_type": pfnet_result.get("model_type", "envelope"),
        "ae_mean": pfnet_result.get("ae_mean"),
        "ae_median": pfnet_result.get("ae_median"),
        "temperature_k": pfnet_result.get("temperature_k"),
        "ph_read": pfnet_result.get("ph_read"),
        "d2o_saturation": pfnet_result.get("d2o_saturation"),
        "n_covered_residues": pfnet_result.get("n_covered_residues"),
        "n_high_conf_residues": pfnet_result.get("n_high_conf_residues"),
        "created_at": pfnet_result.get("created_at"),
        "input_stats": pfnet_result.get("input_stats"),
        "options": pfnet_result.get("options"),
    }


def compute_peptide_pfnet_ae_summary(
    target: PeptideTarget,
    files: list[MSFileSpec],
    measurements: list[MeasurementResult],
    slice_store: SliceStore,
    pfnet_result: dict,
    protein_sequence: str = "",
    reference_sources: Optional[dict[str, str]] = None,
    *,
    row_ae: Optional[dict[int, float]] = None,
    ppm: float = 10.0,
) -> Optional[dict]:
    """Compute mean/max PFNet L1 envelope error across finite deuterated rows of one peptide."""
    from hxscope.core.xic import sum_slice_in_rt_window

    start_pos = target.start
    end_pos = target.end
    if (start_pos is None or end_pos is None) and protein_sequence:
        idx = protein_sequence.upper().find(target.sequence.upper())
        if idx >= 0:
            start_pos = idx + 1
            end_pos = idx + len(target.sequence)
    if start_pos is None or end_pos is None:
        return None

    meas_by_fid = {m.file_id: m for m in measurements}
    files_by_id = {f.file_id: f for f in files}

    if reference_sources is None:
        reference_sources = file_reference_sources(files, fallback=True)
    t0_by_group: dict[str, np.ndarray] = {}
    for group, m_ref in best_references(files, meas_by_fid).items():
        slc = slice_store.read_slice(m_ref.file_id, target.peptide_id)
        if m_ref.mobility_window is not None:
            slc = slice_store.selected_slice(m_ref, slc, ppm=ppm)
        if slc is not None and len(slc.isotope_mzs) > 0:
            ch_sum, _, _ = sum_slice_in_rt_window(
                slc, m_ref.rt_start_min, m_ref.rt_end_min, target=target, is_reference=True
            )
            obs = np.maximum(np.asarray(ch_sum, dtype=np.float64), 0.0)
            for ch in m_ref.masked_channels:
                if 0 <= ch < len(obs):
                    obs[ch] = 0.0
            if float(obs.sum()) > 0:
                t0_by_group[group] = obs / float(obs.sum())

    default_t0 = np.asarray(target.natural_envelope, dtype=np.float64)
    allowed_confs = set(
        (pfnet_result.get("options") or {}).get("include_confidences")
        or ["high", "medium", "low"]
    )
    aes: list[float] = []
    for m in measurements:
        f = files_by_id.get(m.file_id)
        if (
            f is None
            or f.role != "deuterated"
            or f.timepoint_sec <= 0
            or m.confidence == "excluded"
            or m.confidence not in allowed_confs
        ):
            continue
        slc = slice_store.read_slice(f.file_id, target.peptide_id)
        if m.mobility_window is not None:
            slc = slice_store.selected_slice(m, slc, ppm=ppm)
        if slc is None or len(slc.isotope_mzs) == 0:
            continue
        ch_sum, _, _ = sum_slice_in_rt_window(
            slc, m.rt_start_min, m.rt_end_min, target=target, is_reference=False
        )
        t0 = t0_by_group.get(reference_sources[f.reference_group], default_t0)
        rec = reconstruct_pfnet_envelope(
            start_pos=int(start_pos),
            end_pos=int(end_pos),
            time_sec=float(f.timepoint_sec),
            t0_env=t0,
            isotope_mzs=slc.isotope_mzs,
            obs_intensities=ch_sum,
            masked_channels=m.masked_channels,
            pfnet_result=pfnet_result,
            obs_uptake_da=m.uptake_da,
        )
        if rec is not None and rec["ae"] is not None:
            aes.append(float(rec["ae"]))
            if row_ae is not None:
                row_ae[m.file_id] = aes[-1]

    if not aes:
        return None
    return {
        "mean_ae": round(float(np.mean(aes)), 4),
        "max_ae": round(float(np.max(aes)), 4),
        "n_rows": len(aes),
    }


def compute_project_pfnet_peptide_ae(
    db: ProjectDB,
    slice_store: SliceStore,
    pfnet_result: dict,
) -> dict[str, dict]:
    """Pre-compute per-peptide PFNet AE summary for instant Peptide Explorer sorting."""
    files = db.list_files()
    peptides = db.list_peptides()
    all_meas = db.get_all_measurements()
    cfg = db.load_config()
    protein_seq = str(db.get_meta("protein_sequence") or "")
    meas_by_pid: dict[int, list[MeasurementResult]] = {}
    for m in all_meas:
        meas_by_pid.setdefault(m.peptide_id, []).append(m)

    from hxscope.storage.project_db import derive_peptide_qc

    files_by_id = {f.file_id: f for f in files}
    sources = file_reference_sources(files, fallback=db.get_meta("source_type") != "hxms")
    respect_pep = bool((pfnet_result.get("options") or {}).get("respect_peptide_qc", True))
    out: dict[str, dict] = {}
    for p in peptides:
        p_meas = meas_by_pid.get(p.peptide_id, [])
        if respect_pep:
            p_qc, _ = derive_peptide_qc(p, p_meas, files_by_id)
            if p_qc == "excluded":
                continue
        summary = compute_peptide_pfnet_ae_summary(
            p, files, p_meas, slice_store, pfnet_result, protein_seq, sources, ppm=cfg.ppm_tolerance
        )
        if summary is not None:
            out[str(p.peptide_id)] = summary
    return out
