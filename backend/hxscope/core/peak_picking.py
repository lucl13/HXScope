"""True MS1 profile peak picking, gap-aware resampling, and multi-Gaussian deconvolution.

Replaces naive per-scan boxcar summation on profile spectra with a first-principles
mass spectrometry workflow:
1. Gap-aware local profile resampling onto a uniform relative-ppm grid around each
   theoretical isotope channel (handling zero-suppressed TOF/Orbitrap spectra cleanly
   without picket-fence sampling artifacts).
2. Sum-first profile aggregation across the selected chromatographic RT window,
   boosting signal-to-noise by sqrt(N_scans) before peak detection.
3. Physics-based 13C/2H mass-defect shift prediction and per-peptide mass-axis &
   resolution (FWHM) self-calibration.
4. Outer-flank robust baseline/noise estimation, local peak & edge-interferent
   discovery, and multi-Gaussian NNLS peak deconvolution to separate closely
   overlapping co-eluting interferents from the target isotope peak.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Optional

import numpy as np
from scipy.optimize import nnls

from hxscope.core import native
from hxscope.core.chemistry import DEUTERIUM_SHIFT
from hxscope.core.isotopes import C13_SHIFT

# Uniform relative-ppm grid centered on each theoretical isotope channel m/z
PROFILE_GRID_HALF_PPM: float = 40.0
PROFILE_GRID_STEP_PPM: float = 2.0
PROFILE_GRID_PPM: np.ndarray = np.arange(
    -PROFILE_GRID_HALF_PPM,
    PROFILE_GRID_HALF_PPM + 1e-9,
    PROFILE_GRID_STEP_PPM,
    dtype=np.float64,
)
PROFILE_GRID_LEN: int = len(PROFILE_GRID_PPM)  # 41 bins

# Precomputed masks on PROFILE_GRID_PPM for fast per-scan XIC extraction
_CORE_XIC_MASK: np.ndarray = np.abs(PROFILE_GRID_PPM) <= 8.0
_FLANK_XIC_MASK: np.ndarray = (np.abs(PROFILE_GRID_PPM) >= 20.0) & (
    np.abs(PROFILE_GRID_PPM) <= 38.0
)


def resample_local_profile_gap_aware(
    d_ppm: np.ndarray,
    intensities: np.ndarray,
    grid_ppm: np.ndarray = PROFILE_GRID_PPM,
    max_gap_ppm: float = 12.0,
) -> np.ndarray:
    """Resample one channel's local profile points onto a uniform relative-ppm grid.

    Linearly interpolates across contiguous profile samples (``delta_ppm <= max_gap_ppm``)
    so TOF spectra with ~4-6 ppm ADC spacing do not suffer comb/picket-fence zero artifacts,
    while forcing zero-suppressed gaps (``delta_ppm > max_gap_ppm``) strictly to 0.0.
    """
    n_pts = len(d_ppm)
    n_grid = len(grid_ppm)
    if n_pts == 0:
        return np.zeros(n_grid, dtype=np.float32)

    if n_pts == 1:
        out = np.zeros(n_grid, dtype=np.float32)
        idx = int(np.argmin(np.abs(grid_ppm - d_ppm[0])))
        if abs(float(grid_ppm[idx] - d_ppm[0])) <= max_gap_ppm * 0.5:
            out[idx] = float(intensities[0])
        return out

    out = np.interp(grid_ppm, d_ppm, intensities, left=0.0, right=0.0)
    idx_hi = np.searchsorted(d_ppm, grid_ppm, side="right")
    valid = (idx_hi > 0) & (idx_hi < n_pts)
    gaps = np.full(n_grid, np.inf, dtype=np.float64)
    gaps[valid] = d_ppm[idx_hi[valid]] - d_ppm[idx_hi[valid] - 1]
    out[gaps > max_gap_ppm] = 0.0
    return np.maximum(out, 0.0).astype(np.float32, copy=False)


def extract_scan_local_profiles(
    mz: np.ndarray,
    intensity: np.ndarray,
    centers: np.ndarray,
    max_gap_ppm: float = 12.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Extract local profile grids ``(K, P)`` and clean per-scan XIC values ``(K,)`` from one MS1 scan.

    Returns
    -------
    profiles:
        ``float32[K, P]`` gap-aware local profile traces on ``PROFILE_GRID_PPM``.
    xic_vals:
        ``float32[K]`` outer-flank baseline-subtracted core intensities for smooth XIC traces.
    """
    k_len = len(centers)
    profiles = np.zeros((k_len, PROFILE_GRID_LEN), dtype=np.float32)
    xic_vals = np.zeros(k_len, dtype=np.float32)
    if len(mz) == 0 or k_len == 0:
        return profiles, xic_vals

    # Extract slightly wider than PROFILE_GRID_HALF_PPM so boundary interpolation is exact
    half_tol = centers * ((PROFILE_GRID_HALF_PPM + 6.0) * 1e-6)
    lo = np.searchsorted(mz, centers - half_tol, side="left")
    hi = np.searchsorted(mz, centers + half_tol, side="right")

    occupied = np.flatnonzero(hi > lo)
    if not occupied.size:
        return profiles, xic_vals

    for k in occupied:
        i0 = int(lo[k])
        i1 = int(hi[k])
        ck = float(centers[k])
        d_ppm = (mz[i0:i1] - ck) / ck * 1e6
        seg_y = intensity[i0:i1].astype(np.float64, copy=False)
        profiles[k] = resample_local_profile_gap_aware(
            d_ppm, seg_y, grid_ppm=PROFILE_GRID_PPM, max_gap_ppm=max_gap_ppm
        )

    # Match the per-channel summation order and float64 baseline subtraction.
    core = np.ascontiguousarray(profiles[:, _CORE_XIC_MASK])
    core_sum = core.sum(axis=1, dtype=np.float64)
    bg = np.percentile(profiles[:, _FLANK_XIC_MASK], 25, axis=1).astype(np.float64)
    np.fmax(core_sum - core.shape[1] * bg, 0.0, out=xic_vals)
    return profiles, xic_vals


def expected_c13_mass_defect_ppm(
    channel_idx: int,
    max_exchangeable: Optional[int],
    natural_p0: Optional[np.ndarray],
    mono_mz: float,
    charge: int,
    is_reference: bool = False,
) -> float:
    """Physics-based m/z shift (ppm) of channel ``k`` relative to pure-2H spacing due to 13C atoms.

    Because 13C (+1.003355 Da) is 2.92 mDa lighter than 2H (+1.006277 Da), channels in a
    deuterated envelope shift slightly negative relative to pure deuterium spacing—especially
    at low m/z / high charge and for tail channels ``k > max_exchangeable`` that must contain
    at least ``k - max_exchangeable`` carbon-13 atoms.
    """
    if is_reference or channel_idx <= 0 or mono_mz <= 0.0 or charge <= 0:
        return 0.0
    if natural_p0 is not None and len(natural_p0) > 0:
        p0 = np.maximum(np.asarray(natural_p0, dtype=np.float64), 0.0)
        s0 = float(p0.sum())
        mean_c13 = float(np.dot(np.arange(len(p0)), p0) / s0) if s0 > 1e-12 else 0.7
    else:
        mean_c13 = 0.7

    c13_count = min(float(channel_idx), mean_c13 * min(1.0, channel_idx / max(mean_c13, 1.0)))
    if max_exchangeable is not None and max_exchangeable >= 0 and channel_idx > max_exchangeable:
        c13_count = max(c13_count, float(channel_idx - max_exchangeable) + 0.35 * mean_c13)

    delta_da = c13_count * (C13_SHIFT - DEUTERIUM_SHIFT) / float(charge)
    ch_mz = mono_mz + channel_idx * (DEUTERIUM_SHIFT / float(charge))
    return float(delta_da / ch_mz * 1e6)


def _masked_rows(
    profiles: np.ndarray, mask: np.ndarray
) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    # Equal lengths preserve NumPy's interpolation and tie handling without padding.
    widths = mask.sum(axis=1)
    for width in np.unique(widths):
        rows = np.flatnonzero(widths == width)
        yield rows, profiles[rows][mask[rows]].reshape(len(rows), width)


def _flank_percentiles(profiles: np.ndarray, flank: np.ndarray, q: int) -> np.ndarray:
    values = np.zeros(len(profiles), dtype=np.float64)
    for rows, data in _masked_rows(profiles, flank):
        if data.shape[1] >= 4:
            values[rows] = np.percentile(data, q, axis=1)
    return values


def _flank_background(profiles: np.ndarray, flank: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    q50 = _flank_percentiles(profiles, flank, 50)
    low = flank & (profiles <= q50[:, None])
    bg = np.empty(len(profiles), dtype=np.float64)
    mad = np.empty_like(bg)
    for rows, data in _masked_rows(profiles, low):
        bg[rows] = np.median(data, axis=1)
        mad[rows] = np.median(np.abs(data - bg[rows, None]), axis=1)
    return bg, mad


def _estimate_channel_fwhm_and_center(
    profile: np.ndarray,
    grid_ppm: np.ndarray = PROFILE_GRID_PPM,
    step_ppm: float = PROFILE_GRID_STEP_PPM,
    *,
    peak_and_bg: Optional[tuple[int, float]] = None,
) -> tuple[Optional[float], Optional[float]]:
    """Measure empirical peak center (ppm) and FWHM (ppm) on a clean high-SNR channel."""
    if len(profile) == 0 or float(profile.max()) <= 0.0:
        return None, None

    if peak_and_bg is None:
        core_idx = np.where(np.abs(grid_ppm) <= 32.0)[0]
        if len(core_idx) == 0:
            return None, None
        p_idx = int(core_idx[int(np.argmax(profile[core_idx]))])
        fl_v = profile[np.abs(grid_ppm - grid_ppm[p_idx]) >= 20.0]
        bg = float(np.percentile(fl_v, 25)) if len(fl_v) >= 4 else 0.0
    else:
        p_idx, bg = peak_and_bg
    net = np.maximum(0.0, profile - bg)
    h = float(net[p_idx])
    if h < max(bg * 5.0, float(profile.max()) * 0.15, 100.0):
        return None, None

    if 0 < p_idx < len(net) - 1:
        if not (net[p_idx] >= net[p_idx - 1] and net[p_idx] >= net[p_idx + 1]):
            return None, None
        y0, y1, y2 = float(net[p_idx - 1]), float(net[p_idx]), float(net[p_idx + 1])
        denom = y0 - 2.0 * y1 + y2
        delta = 0.5 * (y0 - y2) / denom if abs(denom) > 1e-12 else 0.0
        center = float(grid_ppm[p_idx] + np.clip(delta, -0.5, 0.5) * step_ppm)
    else:
        center = float(grid_ppm[p_idx])

    half = 0.5 * h
    left = p_idx
    while left > 0 and net[left] > half:
        left -= 1
    right = p_idx
    while right < len(net) - 1 and net[right] > half:
        right += 1

    x_l = (
        float(grid_ppm[left])
        + (half - float(net[left])) / max(float(net[left + 1] - net[left]), 1e-9) * step_ppm
        if left < p_idx
        else float(grid_ppm[left])
    )
    x_r = (
        float(grid_ppm[right])
        - (half - float(net[right])) / max(float(net[right - 1] - net[right]), 1e-9) * step_ppm
        if right > p_idx
        else float(grid_ppm[right])
    )
    fwhm = x_r - x_l
    if not (4.0 <= fwhm <= 36.0):
        return None, None
    return center, float(fwhm)


def deconvolve_single_channel_profile(
    profile: np.ndarray,
    expected_offset_ppm: float,
    sigma_ppm: float,
    tol_ppm: float = 6.5,
    snr_thresh: float = 2.5,
    grid_ppm: np.ndarray = PROFILE_GRID_PPM,
    step_ppm: float = PROFILE_GRID_STEP_PPM,
    *,
    flank_stats: Optional[tuple[np.ndarray, float, float]] = None,
) -> tuple[float, float, float]:
    """Perform baseline estimation and multi-Gaussian NNLS peak deconvolution on one channel.

    Returns
    -------
    area:
        Integrated intensity of the target Gaussian component (0.0 if below noise threshold).
    center_ppm:
        Refined peak center offset in ppm.
    peak_snr:
        Estimated peak height SNR above flank residual noise.
    """
    prof = np.asarray(profile, dtype=np.float64)
    p_max = float(prof.max()) if len(prof) > 0 else 0.0
    if p_max <= 0.0:
        return 0.0, expected_offset_ppm, 0.0

    # Robust outer-flank baseline & noise (lower half of outer flanks resists flank interferents)
    if flank_stats is None:
        flank = np.abs(grid_ppm - expected_offset_ppm) >= 20.0
        fl_v = prof[flank]
        if len(fl_v) >= 4:
            q50 = float(np.percentile(fl_v, 50))
            low_fl = fl_v[fl_v <= q50]
            bg_est = float(np.median(low_fl))
            mad = float(np.median(np.abs(low_fl - bg_est)))
            flank_stats = flank, bg_est, mad
    if flank_stats is not None:
        flank, bg_est, mad = flank_stats
        noise_sigma = max(1.4826 * mad, bg_est * 0.08, p_max * 1e-4, 1e-6)
    else:
        bg_est = float(np.percentile(prof, 10))
        noise_sigma = max(bg_est * 0.1, p_max * 1e-4, 1e-6)

    from scipy.signal import find_peaks

    # Discover all genuine local maxima across [-38, +38] ppm
    pks, _ = find_peaks(
        prof,
        height=bg_est + 1.5 * noise_sigma,
        prominence=max(1.2 * noise_sigma, 0.008 * max(p_max - bg_est, 0.0)),
        distance=max(2, int(round(sigma_ppm * 0.9 / step_ppm))),
    )
    centers: list[float] = []
    for p_idx in pks:
        if 0 < p_idx < len(prof) - 1:
            y0, y1, y2 = float(prof[p_idx - 1]), float(prof[p_idx]), float(prof[p_idx + 1])
            denom = y0 - 2.0 * y1 + y2
            delta = 0.5 * (y0 - y2) / denom if abs(denom) > 1e-12 else 0.0
            c = float(grid_ppm[p_idx] + np.clip(delta, -0.5, 0.5) * step_ppm)
        else:
            c = float(grid_ppm[p_idx])
        centers.append(c)

    # Detect strong edge-rising interferents (e.g., co-eluting peak centered just outside +-40 ppm)
    if len(prof) >= 3:
        if prof[0] > bg_est + 3.0 * noise_sigma and prof[0] > prof[2]:
            centers.append(float(grid_ppm[0]))
        if prof[-1] > bg_est + 3.0 * noise_sigma and prof[-1] > prof[-3]:
            centers.append(float(grid_ppm[-1]))

    # Identify target peak center inside [expected - tol_ppm, expected + tol_ppm]
    near = [c for c in centers if abs(c - expected_offset_ppm) <= tol_ppm]
    if near:
        target_c = min(near, key=lambda c: abs(c - expected_offset_ppm))
        has_local_peak = True
    else:
        target_c = expected_offset_ppm
        has_local_peak = False

    # Collect interferent components separated by at least 0.85 * sigma_ppm
    min_sep = max(4.5, 0.85 * sigma_ppm)
    interf_centers: list[float] = []
    for c in centers:
        if abs(c - target_c) < min_sep:
            continue
        if all(abs(c - ic) >= min_sep for ic in interf_centers):
            interf_centers.append(c)

    all_centers = [target_c] + interf_centers
    n_comp = len(all_centers)

    def _solve_nnls(centers_list: list[float], sig_candidates: tuple[float, ...]) -> tuple[np.ndarray, np.ndarray, float]:
        best_l = float("inf")
        best_res: Optional[tuple[np.ndarray, np.ndarray, float]] = None
        for sig in sig_candidates:
            b_mat = np.empty((len(grid_ppm), len(centers_list) + 1), dtype=np.float64)
            b_mat[:, 0] = 1.0
            for j, mu in enumerate(centers_list):
                b_mat[:, j + 1] = np.exp(-0.5 * ((grid_ppm - mu) / sig) ** 2)
            w_vec, r_norm = nnls(b_mat, prof)
            if r_norm < best_l:
                best_l = float(r_norm)
                best_res = (b_mat, w_vec, sig)
        assert best_res is not None
        return best_res

    sigma_grid = (
        (sigma_ppm * 0.90, sigma_ppm, sigma_ppm * 1.12)
        if (has_local_peak and not interf_centers)
        else (sigma_ppm,)
    )
    basis, weights, best_sig = _solve_nnls(all_centers, sigma_grid)

    # Coordinate-descent refinement when an overlapping interferent is present:
    # subtract fitted interferents to eliminate peak-pulling bias on target_c (and vice versa).
    if interf_centers:
        interf_model = basis[:, 2:] @ weights[2:]
        clean_target_prof = np.maximum(0.0, prof - interf_model - float(weights[0]))
        win_mask = np.abs(grid_ppm - expected_offset_ppm) <= min(tol_ppm, 5.0)
        if np.any(win_mask) and float(clean_target_prof[win_mask].max()) > 0.0:
            w_idx = np.where(win_mask)[0]
            p_idx = int(w_idx[int(np.argmax(clean_target_prof[w_idx]))])
            if 0 < p_idx < len(clean_target_prof) - 1:
                y0, y1, y2 = (
                    float(clean_target_prof[p_idx - 1]),
                    float(clean_target_prof[p_idx]),
                    float(clean_target_prof[p_idx + 1]),
                )
                denom = y0 - 2.0 * y1 + y2
                delta = 0.5 * (y0 - y2) / denom if abs(denom) > 1e-12 else 0.0
                refined_c = float(grid_ppm[p_idx] + np.clip(delta, -0.5, 0.5) * step_ppm)
            else:
                refined_c = float(grid_ppm[p_idx])
            if abs(refined_c - expected_offset_ppm) <= tol_ppm:
                target_c = refined_c
                # Also refine interferent centers after subtracting target
                target_model = float(weights[1]) * np.exp(
                    -0.5 * ((grid_ppm - target_c) / best_sig) ** 2
                )
                clean_interf_prof = np.maximum(0.0, prof - target_model - float(weights[0]))
                refined_interfs: list[float] = []
                for ic in interf_centers:
                    imask = np.abs(grid_ppm - ic) <= 4.0
                    if np.any(imask) and float(clean_interf_prof[imask].max()) > 0.0:
                        i_idx_arr = np.where(imask)[0]
                        pi = int(i_idx_arr[int(np.argmax(clean_interf_prof[i_idx_arr]))])
                        if 0 < pi < len(clean_interf_prof) - 1:
                            y0, y1, y2 = (
                                float(clean_interf_prof[pi - 1]),
                                float(clean_interf_prof[pi]),
                                float(clean_interf_prof[pi + 1]),
                            )
                            denom = y0 - 2.0 * y1 + y2
                            delta = 0.5 * (y0 - y2) / denom if abs(denom) > 1e-12 else 0.0
                            ric = float(grid_ppm[pi] + np.clip(delta, -0.5, 0.5) * step_ppm)
                        else:
                            ric = float(grid_ppm[pi])
                        refined_interfs.append(ric)
                    else:
                        refined_interfs.append(ic)
                basis, weights, best_sig = _solve_nnls(
                    [target_c] + refined_interfs, (best_sig,)
                )

    target_amp = float(weights[1])
    pred = basis @ weights

    flank_resid = (
        np.abs(prof[flank] - pred[flank]) if np.any(flank) else np.abs(prof - pred)
    )
    # Use clean flank noise (when an interferent sits in the flank, model residual already removes it)
    eff_noise = max(
        float(np.median(flank_resid)) * 1.4826,
        min(noise_sigma, float(weights[0]) * 0.08 + p_max * 1e-4)
        if float(weights[0]) > 0.0
        else noise_sigma,
        p_max * 1e-4,
        1e-6,
    )
    peak_snr = target_amp / eff_noise if eff_noise > 0.0 else 0.0

    req_snr = snr_thresh if has_local_peak else (snr_thresh * 1.6)
    if peak_snr < req_snr:
        return 0.0, target_c, 0.0

    # Integrated area in native grid-bin intensity units (matches profile summed counts scale)
    area = float(target_amp * best_sig * np.sqrt(2.0 * np.pi) / step_ppm)
    return area, target_c, peak_snr


def deconvolve_profile_envelope(
    summed_profiles: np.ndarray,
    isotope_mzs: np.ndarray,
    charge: int,
    max_exchangeable: Optional[int] = None,
    natural_p0: Optional[np.ndarray] = None,
    is_reference: bool = False,
    default_fwhm_ppm: float = 20.0,
) -> tuple[np.ndarray, dict[str, float]]:
    """Extract a clean isotopic envelope from summed 2D local MS1 profiles ``(K, P)``.

    Performs per-peptide mass-axis & resolution (FWHM) self-calibration followed by
    per-channel multi-Gaussian NNLS peak deconvolution.
    """
    k_len = summed_profiles.shape[0]
    if not summed_profiles.size or float(summed_profiles.max()) <= 0.0:
        return np.zeros(k_len, dtype=np.float64), {"zero_ppm": 0.0, "fwhm_ppm": default_fwhm_ppm}

    result = native.deconvolve(
        summed_profiles, isotope_mzs, charge, max_exchangeable, natural_p0,
        is_reference, default_fwhm_ppm,
    )
    if result is not None:
        return result

    mono_mz = float(isotope_mzs[0]) if len(isotope_mzs) > 0 else 0.0
    defects = [
        expected_c13_mass_defect_ppm(
            k, max_exchangeable, natural_p0, mono_mz, charge, is_reference=is_reference
        )
        for k in range(k_len)
    ]

    # Stage 1: Self-calibrate peptide mass-axis zero offset (after 13C defect) and empirical FWHM.
    # Restrict calibration voting to physically plausible peptide channels so unreachable high-m/z
    # interferents (e.g. a huge +1 ion at M17/M20/M23/M26) can never hijack calibration.
    if is_reference and natural_p0 is not None and len(natural_p0) > 0:
        max_cal_k = min(k_len - 1, max(3, len(natural_p0)))
    elif max_exchangeable is not None and max_exchangeable >= 0:
        max_cal_k = min(k_len - 1, max_exchangeable + 3)
    else:
        max_cal_k = k_len - 1

    cal_ks: list[int] = []
    cal_offsets: list[float] = []
    cal_fwhms: list[float] = []
    cal_weights: list[float] = []

    cal_profiles = summed_profiles[: max_cal_k + 1]
    core = np.flatnonzero(np.abs(PROFILE_GRID_PPM) <= 32.0)
    peaks = core[np.argmax(cal_profiles[:, core], axis=1)]
    cal_flank = np.abs(PROFILE_GRID_PPM - PROFILE_GRID_PPM[peaks, None]) >= 20.0
    cal_bg = _flank_percentiles(cal_profiles, cal_flank, 25)
    for k in range(max_cal_k + 1):
        c, fw = _estimate_channel_fwhm_and_center(
            summed_profiles[k], peak_and_bg=(int(peaks[k]), float(cal_bg[k]))
        )
        if c is not None and fw is not None:
            c_corr = c - defects[k]
            if abs(c_corr) <= 32.0:
                cal_ks.append(k)
                cal_offsets.append(c_corr)
                cal_fwhms.append(fw)
                cal_weights.append(float(summed_profiles[k].max()))

    def _pick_best_cluster(
        mask_pool: np.ndarray,
    ) -> tuple[Optional[float], list[float], int, int, float]:
        idxs = np.where(mask_pool)[0]
        if len(idxs) == 0:
            return None, [], 0, 0, 0.0
        sub_c = arr_c[idxs]
        sub_k = arr_k[idxs]
        sub_w = arr_w[idxs]
        best_score = -1.0
        best_cmask: Optional[np.ndarray] = None
        best_adj = 0
        for center_cand in sub_c:
            cmask = np.abs(sub_c - center_cand) <= 5.0
            ks_in = np.sort(sub_k[cmask])
            n_ch = len(ks_in)
            # Reward contiguous isotope ladders (real peptides have consecutive k, k+1, ...)
            n_adj = int(np.sum(np.diff(ks_in) == 1)) if n_ch >= 2 else 0
            # Use log-intensity tiebreaker so a single 50x-brighter interferent cannot outvote
            # a real multi-channel peptide ladder
            score = n_ch + 1.2 * n_adj + 0.08 * float(np.sum(np.log1p(sub_w[cmask])))
            if score > best_score:
                best_score = score
                best_cmask = cmask
                best_adj = n_adj
        assert best_cmask is not None
        chosen_idxs = idxs[best_cmask]
        # Weight center average by sqrt(intensity) for high accuracy without single-spike domination
        w_sqrt = np.sqrt(np.maximum(arr_w[chosen_idxs], 1.0))
        zero_est = float(np.average(arr_c[chosen_idxs], weights=w_sqrt))
        fwhms_est = [cal_fwhms[i] for i in chosen_idxs]
        max_int = float(np.max(arr_w[chosen_idxs]))
        return zero_est, fwhms_est, len(chosen_idxs), best_adj, max_int

    pep_zero_ppm = 0.0
    selected_fwhms: list[float] = []
    if cal_offsets:
        arr_k = np.asarray(cal_ks, dtype=np.int64)
        arr_c = np.asarray(cal_offsets, dtype=np.float64)
        arr_w = np.asarray(cal_weights, dtype=np.float64)

        inner_pool = np.abs(arr_c) <= 10.0
        in_zero, in_fwhms, in_count, in_adj, in_max = _pick_best_cluster(inner_pool)
        wide_zero, wide_fwhms, wide_count, wide_adj, wide_max = _pick_best_cluster(
            np.ones(len(arr_c), dtype=bool)
        )

        # Prefer a coherent inner (+-10 ppm) cluster UNLESS a wide drifted cluster (+-32 ppm)
        # has strong multi-channel contiguous ladder consensus AND dominates weak/non-contiguous
        # inner noise (e.g., FP runs with -26 ppm mass drift where weak 8e4 noise sits near 0 ppm).
        req_agree = 3 if (wide_zero is not None and abs(wide_zero) > 18.0) else (
            2 if (wide_zero is not None and abs(wide_zero) > 10.0) else 1
        )
        wide_dominates = (
            wide_zero is not None
            and abs(wide_zero) > 10.0
            and wide_count >= req_agree
            and wide_adj >= 2
            and (
                in_count < 2
                or (in_adj == 0 and wide_max >= in_max * 2.0)
                or (wide_max >= in_max * 4.0 and wide_count >= in_count)
            )
        )

        if wide_dominates:
            assert wide_zero is not None
            pep_zero_ppm = wide_zero
            selected_fwhms = wide_fwhms
        elif in_zero is not None and in_count >= 2:
            pep_zero_ppm = in_zero
            selected_fwhms = in_fwhms
        elif wide_zero is not None and wide_count >= req_agree:
            pep_zero_ppm = wide_zero
            selected_fwhms = wide_fwhms
        elif in_zero is not None:
            pep_zero_ppm = in_zero
            selected_fwhms = in_fwhms

    cal_fwhms = selected_fwhms

    if len(cal_fwhms) >= 2:
        pep_fwhm_ppm = float(np.median(cal_fwhms))
    elif len(cal_fwhms) == 1:
        pep_fwhm_ppm = 0.5 * (cal_fwhms[0] + default_fwhm_ppm)
    else:
        pep_fwhm_ppm = default_fwhm_ppm

    sigma_ppm = float(np.clip(pep_fwhm_ppm / 2.35482, 3.0, 13.5))
    tol_ppm = max(6.5, 0.85 * sigma_ppm)

    # Stage 2: Multi-Gaussian NNLS peak deconvolution per isotope channel
    out = np.zeros(k_len, dtype=np.float64)
    offsets = [pep_zero_ppm + defect for defect in defects]
    flanks = np.abs(PROFILE_GRID_PPM - np.asarray(offsets)[:, None]) >= 20.0
    bg, mad = _flank_background(np.asarray(summed_profiles, dtype=np.float64), flanks)
    for k, exp_k in enumerate(offsets):
        area, _, _ = deconvolve_single_channel_profile(
            summed_profiles[k],
            expected_offset_ppm=exp_k,
            sigma_ppm=sigma_ppm,
            tol_ppm=tol_ppm,
            flank_stats=(flanks[k], float(bg[k]), float(mad[k])),
        )
        out[k] = area

    return out, {"zero_ppm": pep_zero_ppm, "fwhm_ppm": pep_fwhm_ppm}
