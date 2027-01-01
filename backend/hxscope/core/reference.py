"""Non-deuterated (MS/MS or 0s MS1) reference anchor peak finding."""

from __future__ import annotations

from typing import Iterable, Optional

import numpy as np

from hxscope.core.fitting import detect_isolated_interference_channels, fit_natural_envelope
from hxscope.core.scoring import assign_confidence, compute_aliasing_ratio
from hxscope.core.xic import (
    PeptideSlice,
    XicPeakCandidate,
    estimate_xic_baseline_and_noise,
    find_xic_peaks,
    slice_xic_trace,
    sum_slice_in_rt_window,
)
from hxscope.io.ms_reader import MS2Trigger
from hxscope.models import AnalysisConfig, EnvelopeFitResult, MSFileSpec, MeasurementResult, PeptideTarget


def reference_sources(groups: Iterable[str], references: Iterable[str], *, fallback: bool = True) -> dict[str, str]:
    """Resolve shared controls in import order. Imported HXMS states are independent."""
    available = dict.fromkeys(references)
    if not available or not fallback:
        return {g: g for g in groups}
    default = "default" if "default" in available else next(iter(available))
    return {g: g if g in available else default for g in groups}


def file_reference_sources(files: list[MSFileSpec], *, fallback: bool) -> dict[str, str]:
    refs = sorted((f for f in files if f.role == "reference"), key=lambda f: f.file_id)
    return reference_sources((f.reference_group for f in files), (r.reference_group for r in refs), fallback=fallback)


def reference_rank(m: MeasurementResult) -> tuple[float, int]:
    return m.r2, -m.file_id


def best_references(files: list[MSFileSpec], measurements: dict[int, MeasurementResult]) -> dict[str, MeasurementResult]:
    """Select before QC filtering so rejection cannot substitute a different baseline."""
    best: dict[str, MeasurementResult] = {}
    for f in files:
        if f.role != "reference" or f.file_id not in measurements:
            continue
        m = measurements[f.file_id]
        current = best.get(f.reference_group)
        if current is None or reference_rank(m) > reference_rank(current):
            best[f.reference_group] = m
    return best


def find_matching_ms2_rts(
    target: PeptideTarget,
    ms2_triggers: list[MS2Trigger],
    ppm_tolerance: float,
) -> list[float]:
    """Locate MS2 precursor triggers matching M0/M1/M2 of this peptide target."""
    if not ms2_triggers:
        return []
    # Allow matching M0, M1, or M2 because DDA often triggers on M1/M2 for larger peptides
    step = 1.00335483507 / target.charge
    candidate_mzs = [target.monoisotopic_mz + k * step for k in (0, 1, 2)]
    matched_rts: list[float] = []

    for trig in ms2_triggers:
        if trig.precursor_charge is not None and trig.precursor_charge != target.charge:
            continue
        for ref_mz in candidate_mzs:
            if abs(trig.precursor_mz - ref_mz) <= ref_mz * (ppm_tolerance * 1e-6):
                matched_rts.append(trig.rt_min)
                break
    return sorted(matched_rts)


def _select_best_reference_candidate(
    target: PeptideTarget,
    slc: PeptideSlice,
    candidates: list[XicPeakCandidate],
    expected_rt: Optional[float],
    config: AnalysisConfig,
) -> tuple[XicPeakCandidate, EnvelopeFitResult, float]:
    """Score peak candidates by natural isotope match, SNR, and RT proximity."""
    p0 = np.asarray(target.natural_envelope, dtype=np.float64)
    best_score = -float("inf")
    best_tuple: Optional[tuple[XicPeakCandidate, EnvelopeFitResult, float]] = None

    max_area = max((c.area for c in candidates), default=1.0)
    for cand in candidates:
        ch_sum, al_sum, _ = sum_slice_in_rt_window(
            slc, cand.rt_start_min, cand.rt_end_min, target=target, is_reference=True
        )
        auto_masked = detect_isolated_interference_channels(
            ch_sum, p0, target.max_exchangeable, is_reference=True
        )
        fit = fit_natural_envelope(ch_sum, slc.isotope_mzs, p0, masked_channels=auto_masked)
        alias = compute_aliasing_ratio(ch_sum, al_sum)

        # Composite score favoring clean natural envelope & tight proximity to MS/MS input RT
        env_score = 0.55 * max(0.0, fit.r2) + 0.30 * fit.cosine
        area_bonus = 0.10 * (cand.area / max(max_area, 1e-12))
        rt_bonus = 0.0
        if expected_rt is not None:
            dt = abs(cand.apex_rt_min - expected_rt)
            # Strong Gaussian preference (sigma=0.45 min) + linear penalty prevents distant peaks from stealing match
            rt_bonus = 0.45 * float(np.exp(-0.5 * (dt / 0.45) ** 2)) - 0.35 * min(
                dt / max(config.ref_rt_search_half_width_min, 0.1), 2.0
            )
        alias_penalty = 0.25 * min(alias, 1.0)
        score = env_score + area_bonus + rt_bonus - alias_penalty

        if score > best_score:
            best_score = score
            best_tuple = (cand, fit, alias)

    assert best_tuple is not None
    return best_tuple


def analyze_reference_peptide(
    target: PeptideTarget,
    slc: PeptideSlice,
    ms2_triggers: list[MS2Trigger],
    config: AnalysisConfig,
    *,
    cached_anchor: Optional[tuple[float, str]] = None,
) -> tuple[MeasurementResult, EnvelopeFitResult]:
    """Find and score the non-deuterated reference peak for one peptide target."""
    p0 = np.asarray(target.natural_envelope, dtype=np.float64)
    k_nat = len(p0)
    # Build reference XIC using the dominant natural isotope peaks
    top_channels = [i for i in range(k_nat) if p0[i] >= 0.05] or list(range(min(3, k_nat)))
    rts = slc.scan_rts.astype(np.float64)
    xic = slice_xic_trace(slc, channel_indices=top_channels)

    expected_rt: Optional[float] = target.input_rt_min
    search_source = "input_rt"
    if expected_rt is None:
        ms2_rts = find_matching_ms2_rts(target, ms2_triggers, config.ppm_tolerance)
        if ms2_rts:
            expected_rt = float(np.median(ms2_rts))
            search_source = "ms2_trigger"
        elif cached_anchor is not None:
            expected_rt, search_source = cached_anchor
        else:
            search_source = "full_gradient"

    def status(note: str) -> str:
        if note == "OK" or search_source == "cached_rt":
            return f"{note} ({search_source})"
        return note

    if len(rts) == 0 or float(xic.max()) <= 0.0:
        empty_fit = fit_natural_envelope(
            np.zeros(len(slc.isotope_mzs), dtype=np.float64), slc.isotope_mzs, p0
        )
        return (
            MeasurementResult(
                peptide_id=target.peptide_id,
                file_id=slc.file_id,
                rt_start_min=expected_rt or 0.0,
                rt_end_min=expected_rt or 0.0,
                apex_rt_min=expected_rt or 0.0,
                expected_rt_min=expected_rt,
                fit_mode="unimodal",
                masked_channels=[],
                observed_centroid_mz=0.0,
                fitted_centroid_mz=0.0,
                uptake_da=0.0,
                uptake_pct=0.0,
                r2=0.0,
                cosine=0.0,
                snr=0.0,
                rt_delta_min=None,
                rt_iou=None,
                aliasing_ratio=0.0,
                confidence="low",
                is_manual=False,
                status_note=status("No MS1 signal extracted"),
            ),
            empty_fit,
        )

    # Restrict search sub-window if expected_rt is known
    if expected_rt is not None:
        w = config.ref_rt_search_half_width_min
        sub_mask = (rts >= expected_rt - w) & (rts <= expected_rt + w)
        if int(sub_mask.sum()) >= 3:
            sub_rts = rts[sub_mask]
            sub_xic = xic[sub_mask]
        else:
            sub_rts, sub_xic = rts, xic
    else:
        sub_rts, sub_xic = rts, xic

    candidates = find_xic_peaks(
        sub_rts,
        sub_xic,
        min_width_min=config.min_rt_width_min,
        max_width_min=config.max_rt_width_min,
        max_candidates=10,
    )

    if not candidates:
        # Fallback to a minimal window around expected_rt or max RT
        center = expected_rt if expected_rt is not None else float(sub_rts[int(np.argmax(sub_xic))])
        half = max(config.min_rt_width_min, 0.1)
        rt_s = max(float(rts[0]), center - half)
        rt_e = min(float(rts[-1]), center + half)
        ch_sum, al_sum, _ = sum_slice_in_rt_window(
            slc, rt_s, rt_e, target=target, is_reference=True
        )
        fit = fit_natural_envelope(ch_sum, slc.isotope_mzs, p0)
        alias = compute_aliasing_ratio(ch_sum, al_sum)
        baseline, noise = estimate_xic_baseline_and_noise(xic)
        in_win = (rts >= rt_s) & (rts <= rt_e)
        snr = max(0.0, (float(xic[in_win].max()) - baseline) / noise) if np.any(in_win) else 0.0
        rt_delta = (center - expected_rt) if expected_rt is not None else None
        conf, note = assign_confidence(
            fit.r2, snr, fit.total_intensity, alias, rt_delta, config, is_reference=True
        )
        return (
            MeasurementResult(
                peptide_id=target.peptide_id,
                file_id=slc.file_id,
                rt_start_min=rt_s,
                rt_end_min=rt_e,
                apex_rt_min=center,
                expected_rt_min=expected_rt,
                fit_mode="unimodal",
                masked_channels=[],
                observed_centroid_mz=fit.observed_centroid_mz,
                fitted_centroid_mz=fit.fitted_centroid_mz,
                uptake_da=0.0,
                uptake_pct=0.0,
                r2=fit.r2,
                cosine=fit.cosine,
                snr=snr,
                rt_delta_min=rt_delta,
                rt_iou=1.0,
                aliasing_ratio=alias,
                confidence=conf,
                is_manual=False,
                status_note=f"{note} ({search_source})",
            ),
            fit,
        )

    best_cand, best_fit, best_alias = _select_best_reference_candidate(
        target, slc, candidates, expected_rt, config
    )
    rt_delta = (best_cand.apex_rt_min - expected_rt) if expected_rt is not None else None
    conf, note = assign_confidence(
        best_fit.r2,
        best_cand.snr,
        best_fit.total_intensity,
        best_alias,
        rt_delta,
        config,
        is_reference=True,
    )

    result = MeasurementResult(
        peptide_id=target.peptide_id,
        file_id=slc.file_id,
        rt_start_min=best_cand.rt_start_min,
        rt_end_min=best_cand.rt_end_min,
        apex_rt_min=best_cand.apex_rt_min,
        expected_rt_min=expected_rt,
        fit_mode="unimodal",
        masked_channels=list(best_fit.masked_channels),
        observed_centroid_mz=best_fit.observed_centroid_mz,
        fitted_centroid_mz=best_fit.fitted_centroid_mz,
        uptake_da=0.0,
        uptake_pct=0.0,
        r2=best_fit.r2,
        cosine=best_fit.cosine,
        snr=best_cand.snr,
        rt_delta_min=rt_delta,
        rt_iou=1.0,
        aliasing_ratio=best_alias,
        confidence=conf,
        is_manual=False,
        status_note=status(note),
    )
    return result, best_fit
