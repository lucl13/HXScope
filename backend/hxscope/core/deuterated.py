"""Reference-guided deuterated peak finding, two-pass RT drift alignment, and live override evaluation."""

from __future__ import annotations

from typing import Optional

import numpy as np

from hxscope.core.fitting import (
    detect_isolated_interference_channels,
    fit_deuterated_envelope,
    fit_natural_envelope,
)
from hxscope.core.scoring import assign_confidence, compute_aliasing_ratio, rt_interval_iou
from hxscope.core.uptake import compute_raw_uptake
from hxscope.core.xic import (
    PeptideSlice,
    WindowIntegralCache,
    estimate_xic_baseline_and_noise,
    find_xic_peaks,
    slice_xic_trace,
    sum_slice_in_rt_window,
)
from hxscope.models import (
    AnalysisConfig,
    EnvelopeFitResult,
    FitMode,
    MeasurementResult,
    PeptideTarget,
)


def estimate_run_rt_drift(
    targets: list[PeptideTarget],
    slices: dict[int, PeptideSlice],
    ref_results: dict[int, MeasurementResult],
    config: AnalysisConfig,
) -> float:
    """Pass-1 robust run-wide RT drift estimation using high/medium-confidence reference anchors."""
    deltas: list[float] = []
    w_drift = config.drift_search_half_width_min

    for t in targets:
        pid = t.peptide_id
        ref = ref_results.get(pid)
        slc = slices.get(pid)
        if ref is None or slc is None or ref.confidence == "low" or len(slc.scan_rts) < 3:
            continue

        rts = slc.scan_rts.astype(np.float64)
        xic = slice_xic_trace(slc)
        sub_mask = (rts >= ref.apex_rt_min - w_drift) & (rts <= ref.apex_rt_min + w_drift)
        if int(sub_mask.sum()) < 3:
            continue
        cands = find_xic_peaks(
            rts[sub_mask],
            xic[sub_mask],
            min_width_min=config.min_rt_width_min,
            max_width_min=config.max_rt_width_min,
            max_candidates=3,
        )
        if not cands:
            continue
        top = cands[0]
        if top.snr >= config.high_snr:
            deltas.append(top.apex_rt_min - ref.apex_rt_min)

    if len(deltas) < 3:
        return 0.0
    return float(np.median(deltas))


def analyze_deuterated_peptide(
    target: PeptideTarget,
    slc: PeptideSlice,
    ref_result: Optional[MeasurementResult],
    run_drift_min: float,
    config: AnalysisConfig,
    fd_centroid_mz: Optional[float] = None,
) -> tuple[MeasurementResult, EnvelopeFitResult]:
    """Locate peak around drift-corrected reference RT and fit deuterated isotopic envelope."""
    p0 = np.asarray(target.natural_envelope, dtype=np.float64)
    rts = slc.scan_rts.astype(np.float64)
    xic = slice_xic_trace(slc)

    ref_centroid: Optional[float] = None
    expected_rt: Optional[float] = None
    ref_width = 0.25
    if ref_result is not None and ref_result.observed_centroid_mz > 0:
        ref_centroid = ref_result.observed_centroid_mz
        expected_rt = ref_result.apex_rt_min + run_drift_min
        ref_width = max(config.min_rt_width_min, ref_result.rt_end_min - ref_result.rt_start_min)
    elif target.input_rt_min is not None:
        expected_rt = target.input_rt_min + run_drift_min
        ref_centroid = target.natural_centroid_mz
    else:
        ref_centroid = target.natural_centroid_mz

    if len(rts) == 0 or float(xic.max()) <= 0.0:
        empty_fit = fit_deuterated_envelope(
            np.zeros(len(slc.isotope_mzs), dtype=np.float64),
            slc.isotope_mzs,
            p0,
            target.max_exchangeable,
            fit_mode=config.default_fit_mode,
        )
        return (
            MeasurementResult(
                peptide_id=target.peptide_id,
                file_id=slc.file_id,
                rt_start_min=expected_rt or 0.0,
                rt_end_min=expected_rt or 0.0,
                apex_rt_min=expected_rt or 0.0,
                expected_rt_min=expected_rt,
                fit_mode=config.default_fit_mode,
                masked_channels=[],
                observed_centroid_mz=0.0,
                fitted_centroid_mz=0.0,
                uptake_da=None,
                uptake_pct=None,
                r2=0.0,
                cosine=0.0,
                snr=0.0,
                rt_delta_min=None,
                rt_iou=0.0,
                aliasing_ratio=0.0,
                confidence="low",
                is_manual=False,
                status_note="No MS1 signal extracted",
            ),
            empty_fit,
        )

    if expected_rt is not None:
        w = config.deut_rt_search_half_width_min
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
        max_candidates=6,
    )

    def evaluate_candidate(rt_s: float, rt_e: float) -> tuple[MeasurementResult, EnvelopeFitResult]:
        return evaluate_window_override(
            target=target,
            slc=slc,
            rt_start_min=rt_s,
            rt_end_min=rt_e,
            fit_mode=config.default_fit_mode,
            masked_channels=None,
            ref_result=ref_result,
            expected_rt_min=expected_rt,
            config=config,
            fd_centroid_mz=fd_centroid_mz,
            is_reference=False,
            is_manual=False,
        )

    if not candidates:
        center = expected_rt if expected_rt is not None else float(sub_rts[int(np.argmax(sub_xic))])
        rt_s = max(float(rts[0]), center - 0.5 * ref_width)
        rt_e = min(float(rts[-1]), center + 0.5 * ref_width)
        return evaluate_candidate(rt_s, rt_e)

    # Pick best candidate using RT proximity + envelope fit quality + SNR
    best_score = -float("inf")
    best_out: Optional[tuple[MeasurementResult, EnvelopeFitResult]] = None
    max_area = max((c.area for c in candidates), default=1.0)

    for cand in candidates:
        res, fit = evaluate_candidate(cand.rt_start_min, cand.rt_end_min)
        rt_pen = 0.0
        if expected_rt is not None:
            rt_pen = 0.35 * min(
                abs(cand.apex_rt_min - expected_rt) / max(config.deut_rt_search_half_width_min, 0.1),
                2.0,
            )
        score = (
            0.55 * max(0.0, fit.r2)
            + 0.25 * fit.cosine
            + 0.15 * (cand.area / max(max_area, 1e-12))
            + 0.10 * (res.rt_iou or 0.0)
            - rt_pen
            - 0.20 * min(res.aliasing_ratio, 1.0)
        )
        if score > best_score:
            best_score = score
            best_out = (res, fit)

    assert best_out is not None
    return best_out


def fd_control_centroid(control: MeasurementResult) -> Optional[float]:
    if (control.confidence == "excluded" or control.uptake_da is None
            or not np.isfinite(control.uptake_da) or control.uptake_da <= 0):
        return None
    mz = control.observed_centroid_mz if control.fit_mode == "centroid" else control.fitted_centroid_mz
    return mz if mz > 0 and np.isfinite(mz) else None


def reference_centroid(target: PeptideTarget, ref: Optional[MeasurementResult]) -> float:
    if ref is None or not ref.observed_centroid_mz > 0:
        return target.natural_centroid_mz
    # Prefer the fit when interference affects the natural envelope.
    masked = any(k < len(target.natural_envelope) for k in ref.masked_channels)
    if (masked or ref.r2 < 0.70) and ref.fitted_centroid_mz > 0:
        return ref.fitted_centroid_mz
    return ref.observed_centroid_mz


class WindowSeries:
    """Shared inputs for a single row's candidate search."""

    def __init__(self, target: PeptideTarget, slc: PeptideSlice):
        self.target = target
        self.slc = slc
        self.rts = slc.scan_rts.astype(np.float64)
        self.xic = slice_xic_trace(slc)
        self.baseline_noise = estimate_xic_baseline_and_noise(self.xic)
        self.fits: dict[tuple, EnvelopeFitResult] = {}


def evaluate_window_override(
    target: PeptideTarget,
    slc: PeptideSlice,
    rt_start_min: float,
    rt_end_min: float,
    fit_mode: FitMode,
    masked_channels: Optional[list[int]],
    ref_result: Optional[MeasurementResult],
    expected_rt_min: Optional[float],
    config: AnalysisConfig,
    fd_centroid_mz: Optional[float] = None,
    is_reference: bool = False,
    is_manual: bool = True,
    *,
    integral_cache: Optional[WindowIntegralCache] = None,
    series: Optional[WindowSeries] = None,
) -> tuple[MeasurementResult, EnvelopeFitResult]:
    """Evaluate one RT window. None selects automatic masking, while [] keeps all channels."""
    lo = min(rt_start_min, rt_end_min)
    hi = max(rt_start_min, rt_end_min)
    p0 = np.asarray(target.natural_envelope, dtype=np.float64)

    integrate = integral_cache if integral_cache is not None else sum_slice_in_rt_window
    ch_sum, al_sum, _ = integrate(
        slc, lo, hi, target=target, is_reference=is_reference
    )
    if masked_channels is None:
        masked_channels = detect_isolated_interference_channels(
            ch_sum, p0, target.max_exchangeable, is_reference=is_reference
        )
    fit = None
    if series is not None:
        if series.slc is not slc or series.target is not target:
            raise ValueError("Window series belongs to a different row")
        # The spectrum determines the fit. RT metrics still use the original bounds.
        key = (is_reference, fit_mode, tuple(masked_channels), ch_sum.tobytes())
        fit = series.fits.get(key)
    if fit is None:
        if is_reference:
            fit = fit_natural_envelope(ch_sum, slc.isotope_mzs, p0, masked_channels=masked_channels)
        else:
            fit = fit_deuterated_envelope(
                ch_sum,
                slc.isotope_mzs,
                p0,
                target.max_exchangeable,
                fit_mode=fit_mode,
                masked_channels=masked_channels,
            )
        if series is not None:
            series.fits[key] = fit

    rts = series.rts if series is not None else slc.scan_rts.astype(np.float64)
    xic = series.xic if series is not None else slice_xic_trace(slc)
    if len(rts) > 0:
        in_win = (rts >= lo) & (rts <= hi)
        baseline, noise = series.baseline_noise if series is not None else estimate_xic_baseline_and_noise(xic)
        if np.any(in_win):
            sub_idx = np.where(in_win)[0]
            apex_local = int(sub_idx[int(np.argmax(xic[sub_idx]))])
            apex_rt = float(rts[apex_local])
            snr = max(0.0, (float(xic[apex_local]) - baseline) / noise)
        else:
            apex_rt = 0.5 * (lo + hi)
            snr = 0.0
    else:
        apex_rt = 0.5 * (lo + hi)
        snr = 0.0

    alias = compute_aliasing_ratio(ch_sum, al_sum)
    rt_delta = (apex_rt - expected_rt_min) if expected_rt_min is not None else None

    rt_iou: Optional[float] = None
    if is_reference:
        rt_iou = 1.0
    elif ref_result is not None and expected_rt_min is not None:
        ref_w = max(config.min_rt_width_min, ref_result.rt_end_min - ref_result.rt_start_min)
        exp_lo = expected_rt_min - 0.5 * ref_w
        exp_hi = expected_rt_min + 0.5 * ref_w
        rt_iou = rt_interval_iou(lo, hi, exp_lo, exp_hi)

    conf, note = assign_confidence(
        fit.r2, snr, fit.total_intensity, alias, rt_delta, config, is_reference=is_reference
    )

    if is_reference:
        uptake_da: Optional[float] = 0.0
        uptake_pct: Optional[float] = 0.0
    else:
        ref_cent = reference_centroid(target, ref_result)
        # Use fitted centroid for model fits, observed centroid for direct centroid mode
        sample_cent = fit.observed_centroid_mz if fit_mode == "centroid" else fit.fitted_centroid_mz
        uptake_da, uptake_pct = compute_raw_uptake(
            sample_centroid_mz=sample_cent,
            ref_centroid_mz=ref_cent,
            charge=target.charge,
            max_exchangeable=target.max_exchangeable,
            d2o_fraction=config.d2o_fraction,
            fd_centroid_mz=fd_centroid_mz,
        )

    res = MeasurementResult(
        peptide_id=target.peptide_id,
        file_id=slc.file_id,
        rt_start_min=lo,
        rt_end_min=hi,
        apex_rt_min=apex_rt,
        expected_rt_min=expected_rt_min,
        fit_mode=fit_mode,
        masked_channels=fit.masked_channels,
        observed_centroid_mz=fit.observed_centroid_mz,
        fitted_centroid_mz=fit.fitted_centroid_mz,
        uptake_da=uptake_da,
        uptake_pct=uptake_pct,
        r2=fit.r2,
        cosine=fit.cosine,
        snr=snr,
        rt_delta_min=rt_delta,
        rt_iou=rt_iou,
        aliasing_ratio=alias,
        confidence=conf,
        is_manual=is_manual,
        status_note=note,
    )
    return res, fit
