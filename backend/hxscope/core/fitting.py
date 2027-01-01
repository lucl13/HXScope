"""Isotopic envelope fitting engines: Unimodal, NNLS, Bimodal (EX1), and Direct Centroid."""

from __future__ import annotations

from typing import Optional

import numpy as np
from scipy.optimize import minimize, minimize_scalar, nnls
from scipy.special import gammaln

from hxscope.core import native
from hxscope.models import EnvelopeFitResult, FitMode


def _binomial_pmf(n: int, p: float) -> np.ndarray:
    """Fast exact binomial distribution over d = 0 .. n."""
    if n <= 0:
        return np.array([1.0], dtype=np.float64)
    p = float(np.clip(p, 0.0, 1.0))
    if p <= 1e-9:
        out = np.zeros(n + 1, dtype=np.float64)
        out[0] = 1.0
        return out
    if p >= 1.0 - 1e-9:
        out = np.zeros(n + 1, dtype=np.float64)
        out[n] = 1.0
        return out
    d = np.arange(n + 1, dtype=np.float64)
    log_c = gammaln(n + 1.0) - gammaln(d + 1.0) - gammaln(n - d + 1.0)
    log_pmf = log_c + d * np.log(p) + (n - d) * np.log(1.0 - p)
    pmf = np.exp(log_pmf)
    s = float(pmf.sum())
    return pmf / s if s > 0 else pmf


def _convolve_template(natural_p0: np.ndarray, deut_dist: np.ndarray, k_len: int) -> np.ndarray:
    """Convolve natural isotope template P0 with deuterium uptake distribution, padded/truncated to k_len."""
    conv = np.convolve(deut_dist, natural_p0)
    if len(conv) >= k_len:
        return conv[:k_len]
    out = np.zeros(k_len, dtype=np.float64)
    out[: len(conv)] = conv
    return out


def _weighted_centroid(mzs: np.ndarray, intensities: np.ndarray) -> float:
    pos = np.maximum(intensities, 0.0)
    total = float(pos.sum())
    if total <= 0.0:
        return float(mzs[0]) if len(mzs) > 0 else 0.0
    return float(np.dot(mzs, pos) / total)


def _goodness_of_fit(obs: np.ndarray, pred: np.ndarray, active_mask: np.ndarray) -> tuple[float, float]:
    """Compute R² and cosine similarity over unmasked channels."""
    y = obs[active_mask]
    yhat = pred[active_mask]
    if len(y) == 0:
        return 0.0, 0.0
    norm_y = float(np.linalg.norm(y))
    norm_yhat = float(np.linalg.norm(yhat))
    if norm_y <= 1e-12 or norm_yhat <= 1e-12:
        return 0.0, 0.0

    cosine = float(np.dot(y, yhat) / (norm_y * norm_yhat))
    ss_res = float(np.sum((y - yhat) ** 2))
    ss_tot = float(np.sum((y - float(np.mean(y))) ** 2))
    if ss_tot <= 1e-12:
        r2 = 1.0 if ss_res <= 1e-12 else 0.0
    else:
        r2 = max(-1.0, 1.0 - ss_res / ss_tot)
    return r2, float(np.clip(cosine, 0.0, 1.0))


def _active_mask(k_len: int, masked_channels: Optional[list[int]]) -> tuple[np.ndarray, list[int]]:
    clean_masked = sorted({int(k) for k in (masked_channels or []) if 0 <= int(k) < k_len})
    mask = np.ones(k_len, dtype=bool)
    if clean_masked:
        mask[clean_masked] = False
    if not np.any(mask):
        mask[:] = True
        clean_masked = []
    return mask, clean_masked


def fit_natural_envelope(
    observed: np.ndarray,
    isotope_mzs: np.ndarray,
    natural_p0: np.ndarray,
    masked_channels: Optional[list[int]] = None,
) -> EnvelopeFitResult:
    """Fit an undeuterated reference spectrum directly against the exact natural template P0."""
    obs = np.maximum(np.asarray(observed, dtype=np.float64), 0.0)
    mzs = np.asarray(isotope_mzs, dtype=np.float64)
    k_len = len(obs)
    active, clean_masked = _active_mask(k_len, masked_channels)

    template = np.zeros(k_len, dtype=np.float64)
    n_copy = min(len(natural_p0), k_len)
    template[:n_copy] = natural_p0[:n_copy]

    t_act = template[active]
    y_act = obs[active]
    denom = float(np.dot(t_act, t_act))
    scale = float(np.dot(y_act, t_act) / denom) if denom > 1e-12 else 0.0
    scale = max(0.0, scale)
    fitted = scale * template

    r2, cosine = _goodness_of_fit(obs, fitted, active)
    obs_cent = _weighted_centroid(mzs[active], obs[active])
    fit_cent = _weighted_centroid(mzs, fitted)

    return EnvelopeFitResult(
        fit_mode="unimodal",
        observed_intensities=[float(x) for x in obs],
        fitted_intensities=[float(x) for x in fitted],
        residuals=[float(x) for x in (obs - fitted)],
        isotope_mzs=[float(x) for x in mzs],
        masked_channels=clean_masked,
        observed_centroid_mz=obs_cent,
        fitted_centroid_mz=fit_cent,
        r2=r2,
        cosine=cosine,
        total_intensity=float(obs[active].sum()),
        unimodal_p=0.0,
    )


def _beta_binomial_pmf(n: int, p: float, rho: float) -> np.ndarray:
    """Overdispersed Beta-Binomial distribution over d = 0 .. n.

    Reduces identically to exact Binomial when ``rho <= 1e-6``. Allows smooth fitting
    of broadened unimodal envelopes on long multi-segment peptides.
    """
    if n <= 0 or rho <= 1e-6:
        return _binomial_pmf(n, p)
    p = float(np.clip(p, 1e-5, 1.0 - 1e-5))
    rho = float(np.clip(rho, 1e-5, 0.45))
    conc = (1.0 - rho) / rho
    alpha = p * conc
    beta = (1.0 - p) * conc
    d = np.arange(n + 1, dtype=np.float64)
    log_c = gammaln(n + 1.0) - gammaln(d + 1.0) - gammaln(n - d + 1.0)
    log_b_num = gammaln(d + alpha) + gammaln(n - d + beta) - gammaln(n + alpha + beta)
    log_b_den = gammaln(alpha) + gammaln(beta) - gammaln(alpha + beta)
    log_pmf = log_c + log_b_num - log_b_den
    log_pmf -= float(np.max(log_pmf))
    pmf = np.exp(log_pmf)
    s = float(pmf.sum())
    return pmf / s if s > 0 else pmf


def _fit_unimodal_binomial(
    obs: np.ndarray,
    natural_p0: np.ndarray,
    max_exchangeable: int,
    active: np.ndarray,
) -> tuple[np.ndarray, float]:
    """Globally optimal unimodal fit (exact Binomial, with optional Beta-Binomial broadening)."""
    k_len = len(obs)
    y_act = obs[active]
    if float(y_act.sum()) <= 1e-12:
        return np.zeros(k_len, dtype=np.float64), 0.0

    def eval_pr(p: float, rho: float = 0.0, basis=None) -> tuple[float, np.ndarray]:
        if basis is None:
            deut = _beta_binomial_pmf(max_exchangeable, p, rho)
            basis = _convolve_template(natural_p0, deut, k_len)
        b_act = basis[active]
        denom = float(np.dot(b_act, b_act))
        if denom <= 1e-12:
            return float(np.dot(y_act, y_act)), np.zeros(k_len, dtype=np.float64)
        amp = max(0.0, float(np.dot(y_act, b_act) / denom))
        pred = amp * basis
        resid = y_act - pred[active]
        return float(np.dot(resid, resid)), pred

    if max_exchangeable <= 0:
        _, pred = eval_pr(0.0, 0.0)
        return pred, 0.0

    result = native.fit(obs, natural_p0, max_exchangeable, active, eval_pr)
    if result is not None:
        return result

    # Stage 1: Exact Binomial (rho = 0) coarse grid + Brent polish
    grid = np.linspace(0.0, 1.0, 21)
    losses = [eval_pr(float(p), 0.0)[0] for p in grid]
    best_idx = int(np.argmin(losses))
    lo = float(grid[max(0, best_idx - 1)])
    hi = float(grid[min(len(grid) - 1, best_idx + 1)])

    res = minimize_scalar(lambda p: eval_pr(float(p), 0.0)[0], bounds=(lo, hi), method="bounded")
    best_p = float(res.x) if res.success else float(grid[best_idx])
    best_loss, best_pred = eval_pr(best_p, 0.0)

    # Stage 2: If broadened unimodal envelope (long peptide with R² < 0.97), test Beta-Binomial rho
    ss_tot = float(np.sum((y_act - float(np.mean(y_act))) ** 2))
    r2_binom = (1.0 - best_loss / ss_tot) if ss_tot > 1e-12 else 1.0
    if max_exchangeable >= 6 and r2_binom < 0.97:
        for rho in (0.02, 0.05, 0.10, 0.18, 0.30):
            p_lo = max(0.01, best_p - 0.15)
            p_hi = min(0.99, best_p + 0.15)
            r_opt = minimize_scalar(
                lambda p, r=rho: eval_pr(float(p), r)[0],
                bounds=(p_lo, p_hi),
                method="bounded",
            )
            cand_p = float(r_opt.x) if r_opt.success else best_p
            cand_loss, cand_pred = eval_pr(cand_p, rho)
            if cand_loss < best_loss * 0.98:
                best_loss = cand_loss
                best_pred = cand_pred
                best_p = cand_p

    return best_pred, best_p


def _fit_nnls_deconvolution(
    obs: np.ndarray,
    natural_p0: np.ndarray,
    max_exchangeable: int,
    active: np.ndarray,
    smooth_lambda: float = 0.02,
) -> np.ndarray:
    """Non-negative shifted-template deconvolution with light smoothness regularization."""
    k_len = len(obs)
    n_shifts = max(1, max_exchangeable + 1)
    basis_mat = np.zeros((k_len, n_shifts), dtype=np.float64)
    p0_len = len(natural_p0)
    for d in range(n_shifts):
        end = min(k_len, d + p0_len)
        if end > d:
            basis_mat[d:end, d] = natural_p0[: end - d]

    a_act = basis_mat[active]
    y_act = obs[active]
    y_norm = float(np.linalg.norm(y_act))
    if y_norm <= 1e-12:
        return np.zeros(k_len, dtype=np.float64)

    if smooth_lambda > 0.0 and n_shifts >= 3:
        # Second-difference Tikhonov smoothness penalty on weights w
        d2 = np.zeros((n_shifts - 2, n_shifts), dtype=np.float64)
        idx = np.arange(n_shifts - 2)
        d2[idx, idx] = 1.0
        d2[idx, idx + 1] = -2.0
        d2[idx, idx + 2] = 1.0
        a_aug = np.vstack([a_act, np.sqrt(smooth_lambda) * d2])
        y_aug = np.concatenate([y_act, np.zeros(n_shifts - 2, dtype=np.float64)])
        weights, _ = nnls(a_aug, y_aug)
    else:
        weights, _ = nnls(a_act, y_act)

    return basis_mat @ weights


def _fit_bimodal_binomial(
    obs: np.ndarray,
    natural_p0: np.ndarray,
    max_exchangeable: int,
    active: np.ndarray,
) -> tuple[np.ndarray, float, float, float]:
    """Two-population EX1 binomial mixture fit with analytical non-negative amplitudes."""
    k_len = len(obs)
    y_act = obs[active]
    if float(y_act.sum()) <= 1e-12 or max_exchangeable < 2:
        pred, p = _fit_unimodal_binomial(obs, natural_p0, max_exchangeable, active)
        return pred, p, p, 0.5

    def eval_pair(p1: float, p2: float) -> tuple[float, np.ndarray, float, float]:
        if p1 > p2:
            p1, p2 = p2, p1
        b1 = _convolve_template(natural_p0, _binomial_pmf(max_exchangeable, p1), k_len)
        b2 = _convolve_template(natural_p0, _binomial_pmf(max_exchangeable, p2), k_len)
        mat = np.column_stack([b1[active], b2[active]])
        amps, _ = nnls(mat, y_act)
        a1, a2 = float(amps[0]), float(amps[1])
        pred = a1 * b1 + a2 * b2
        resid = y_act - pred[active]
        return float(np.dot(resid, resid)), pred, a1, a2

    # Coarse 2D triangular grid (p1 < p2)
    grid = np.linspace(0.02, 0.98, 11)
    best_loss = float("inf")
    best_pair = (0.15, 0.75)
    for i in range(len(grid)):
        for j in range(i + 1, len(grid)):
            loss, _, _, _ = eval_pair(float(grid[i]), float(grid[j]))
            if loss < best_loss:
                best_loss = loss
                best_pair = (float(grid[i]), float(grid[j]))

    def objective(x: np.ndarray) -> float:
        p1 = float(np.clip(x[0], 0.0, 0.98))
        p2 = float(np.clip(x[1], min(p1 + 0.02, 1.0), 1.0))
        return eval_pair(p1, p2)[0]

    res = minimize(
        objective,
        x0=np.array(best_pair, dtype=np.float64),
        method="Nelder-Mead",
        options={"maxiter": 120, "xatol": 1e-3, "fatol": 1e-4},
    )
    p1 = float(np.clip(res.x[0], 0.0, 0.98)) if res.success else best_pair[0]
    p2 = float(np.clip(res.x[1], min(p1 + 0.02, 1.0), 1.0)) if res.success else best_pair[1]
    if p1 > p2:
        p1, p2 = p2, p1
    _, pred, a1, a2 = eval_pair(p1, p2)
    denom = a1 + a2
    frac_high = (a2 / denom) if denom > 1e-12 else 0.5
    return pred, p1, p2, frac_high


def fit_deuterated_envelope(
    observed: np.ndarray,
    isotope_mzs: np.ndarray,
    natural_p0: np.ndarray,
    max_exchangeable: int,
    fit_mode: FitMode = "unimodal",
    masked_channels: Optional[list[int]] = None,
) -> EnvelopeFitResult:
    """Fit a deuterated isotopic envelope using the requested model."""
    obs = np.maximum(np.asarray(observed, dtype=np.float64), 0.0)
    mzs = np.asarray(isotope_mzs, dtype=np.float64)
    p0 = np.asarray(natural_p0, dtype=np.float64)
    k_len = len(obs)
    active, clean_masked = _active_mask(k_len, masked_channels)

    unimodal_p: Optional[float] = None
    b_low_p: Optional[float] = None
    b_high_p: Optional[float] = None
    b_high_frac: Optional[float] = None
    b_low_d: Optional[float] = None
    b_high_d: Optional[float] = None

    if fit_mode == "centroid":
        fitted = np.where(active, obs, 0.0)
    elif fit_mode == "nnls":
        fitted = _fit_nnls_deconvolution(obs, p0, max_exchangeable, active)
    elif fit_mode == "bimodal":
        fitted, b_low_p, b_high_p, b_high_frac = _fit_bimodal_binomial(
            obs, p0, max_exchangeable, active
        )
        b_low_d = b_low_p * max_exchangeable
        b_high_d = b_high_p * max_exchangeable
    else:  # "unimodal"
        fitted, unimodal_p = _fit_unimodal_binomial(obs, p0, max_exchangeable, active)

    r2, cosine = _goodness_of_fit(obs, fitted, active)
    obs_cent = _weighted_centroid(mzs[active], obs[active])
    fit_cent = _weighted_centroid(mzs, fitted)

    return EnvelopeFitResult(
        fit_mode=fit_mode,
        observed_intensities=[float(x) for x in obs],
        fitted_intensities=[float(x) for x in fitted],
        residuals=[float(x) for x in (obs - fitted)],
        isotope_mzs=[float(x) for x in mzs],
        masked_channels=clean_masked,
        observed_centroid_mz=obs_cent,
        fitted_centroid_mz=fit_cent,
        r2=r2,
        cosine=cosine,
        total_intensity=float(obs[active].sum()),
        unimodal_p=unimodal_p,
        bimodal_low_p=b_low_p,
        bimodal_high_p=b_high_p,
        bimodal_high_fraction=b_high_frac,
        bimodal_low_d=b_low_d,
        bimodal_high_d=b_high_d,
    )


def detect_isolated_interference_channels(
    observed_intensities: np.ndarray,
    natural_p0: np.ndarray,
    max_exchangeable: int,
    is_reference: bool = False,
) -> list[int]:
    """Identify physically unreachable or isolated 1-bin interference channels for auto-masking.

    Preserves multi-bin bimodal (EX1) populations by requiring spikes to either:
    1) lie beyond the peptide's physically reachable deuterium + natural isotope ceiling, or
    2) be an isolated 1-bin narrow spike outside the main envelope island whose immediate
       neighbors are both < 15% of its height (violating natural 13C doublet structure).
    """
    obs = np.maximum(np.asarray(observed_intensities, dtype=np.float64), 0.0)
    p0 = np.maximum(np.asarray(natural_p0, dtype=np.float64), 0.0)
    k_len = len(obs)
    total = float(obs.sum())
    if k_len < 4 or total <= 0.0:
        return []

    p0_sum = float(p0.sum())
    if p0_sum > 0.0:
        cdf = np.cumsum(p0 / p0_sum)
        tail_idx = int(np.searchsorted(cdf, 0.995)) + 1
    else:
        tail_idx = 4
    tail_idx = min(max(tail_idx, 3), max(len(p0), 4))

    phys_max_k = tail_idx if is_reference else (max(0, int(max_exchangeable)) + tail_idx)

    # Locate dominant peak inside physically valid range
    valid_hi = min(k_len, phys_max_k + 1)
    if valid_hi <= 0:
        return []
    peak_k = int(np.argmax(obs[:valid_hi]))
    peak_max = float(obs[peak_k])
    if peak_max <= 0.0:
        return []

    # Main contiguous envelope island around peak_k
    valley_thresh = peak_max * 0.015
    lo_k = peak_k
    while lo_k > 0 and obs[lo_k - 1] >= valley_thresh:
        lo_k -= 1
    hi_k = peak_k
    while hi_k < valid_hi - 1 and obs[hi_k + 1] >= valley_thresh:
        hi_k += 1

    masked: set[int] = set()
    # Rule 1: physically unreachable high-m/z channels carrying non-trivial interference
    for k in range(phys_max_k + 1, k_len):
        if obs[k] > total * 0.004:
            masked.add(k)

    # Rule 2: isolated 1-bin narrow spikes separated from the main envelope island
    for k in range(k_len):
        if k in masked or (lo_k - 1 <= k <= hi_k + 1):
            continue
        if obs[k] <= peak_max * 0.02:
            continue
        left_v = float(obs[k - 1]) if k > 0 else 0.0
        right_v = float(obs[k + 1]) if k < k_len - 1 else 0.0
        if max(left_v, right_v) < obs[k] * 0.15:
            masked.add(k)

    masked.discard(peak_k)

    # Rule 3 (Reference 0s spectra only): additive co-eluting interferent sitting directly on an
    # expected natural isotope channel (e.g. M2 inflated 3x-5x above theoretical P0 ratio).
    # Because interference is strictly additive, estimate true scale from the lower-ratio natural
    # peaks and mask any channel whose excess exceeds 2.2x theoretical P0 AND materially lifts R2.
    if is_reference and p0_sum > 0.0 and len(p0) >= 3:
        template = np.zeros(k_len, dtype=np.float64)
        n_copy = min(len(p0), k_len)
        template[:n_copy] = p0[:n_copy] / p0_sum

        core_nat = [k for k in range(min(4, n_copy)) if template[k] >= 0.05 and obs[k] > 0.0 and k not in masked]
        if len(core_nat) >= 3:
            ratios = sorted(float(obs[k] / template[k]) for k in core_nat)
            # Second-lowest ratio resists both missing-peak zeros and single-channel additive spikes
            scale_est = ratios[1] if len(ratios) >= 3 else ratios[0]
            if scale_est > 0.0:
                def _ref_r2(mask_set: set[int]) -> float:
                    act = np.ones(k_len, dtype=bool)
                    for m_k in mask_set:
                        act[m_k] = False
                    t_a = template[act]
                    y_a = obs[act]
                    den = float(np.dot(t_a, t_a))
                    sc = max(0.0, float(np.dot(y_a, t_a) / den)) if den > 1e-12 else 0.0
                    r2_v, _ = _goodness_of_fit(obs, sc * template, act)
                    return r2_v

                base_r2 = _ref_r2(masked)
                if base_r2 < 0.92:
                    # Check at most 1-2 severe additive outliers inside [0 .. phys_max_k]
                    cand_outliers = []
                    for k in range(min(k_len, phys_max_k + 1)):
                        if k in masked:
                            continue
                        exp_v = scale_est * template[k]
                        if obs[k] > max(2.2 * exp_v, 0.06 * scale_est):
                            cand_outliers.append((obs[k] - exp_v, k))
                    cand_outliers.sort(reverse=True)
                    for _, k_bad in cand_outliers[:2]:
                        # Always leave at least 2 active dominant natural channels
                        rem_core = [c for c in core_nat if c != k_bad and c not in masked]
                        if len(rem_core) < 2:
                            continue
                        trial = masked | {k_bad}
                        new_r2 = _ref_r2(trial)
                        if new_r2 >= base_r2 + 0.08:
                            masked = trial
                            base_r2 = new_r2

    return sorted(masked)
