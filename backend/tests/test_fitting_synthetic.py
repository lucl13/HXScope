"""Accuracy tests for Unimodal, NNLS, Bimodal (EX1), Centroid fitting & interference masking."""

from __future__ import annotations

import numpy as np
import pytest

from open_hde.core.chemistry import (
    DEUTERIUM_SHIFT,
    isotope_channel_mzs,
    max_exchangeable_amides,
    monoisotopic_mz,
)
from open_hde.core.fitting import (
    _binomial_pmf,
    _convolve_template,
    fit_deuterated_envelope,
    fit_natural_envelope,
)
from open_hde.core.isotopes import C13_SHIFT, natural_isotope_distribution


def test_unimodal_nnls_centroid_recover_exact_uptake():
    seq = "TYTFSNPEEAKK"
    charge = 2
    n_exch = max_exchangeable_amides(seq)  # 9
    p0 = natural_isotope_distribution(seq, charge)
    mono = monoisotopic_mz(seq, charge)
    k_len = n_exch + len(p0) + 2
    mzs = np.asarray(isotope_channel_mzs(mono, charge, k_len, use_deuterium_spacing=True))

    # True uptake fraction p = 0.55 -> true uptake = 0.55 * n_exch Da
    true_p = 0.55
    true_deut = _binomial_pmf(n_exch, true_p)
    obs = 1e5 * _convolve_template(p0, true_deut, k_len)

    # Compute exact reference natural centroid on the same spacing
    ref_env = np.zeros(k_len)
    ref_env[: len(p0)] = p0
    ref_cent = float(np.dot(mzs, ref_env) / ref_env.sum())

    # Unimodal fit
    fit_u = fit_deuterated_envelope(obs, mzs, p0, n_exch, fit_mode="unimodal")
    assert fit_u.r2 > 0.9999
    assert fit_u.unimodal_p == pytest.approx(true_p, abs=1e-3)
    uptake_u = (fit_u.fitted_centroid_mz - ref_cent) * charge
    assert uptake_u == pytest.approx(true_p * n_exch * DEUTERIUM_SHIFT, abs=0.02)

    # NNLS fit
    fit_n = fit_deuterated_envelope(obs, mzs, p0, n_exch, fit_mode="nnls")
    assert fit_n.r2 > 0.995
    uptake_n = (fit_n.fitted_centroid_mz - ref_cent) * charge
    assert uptake_n == pytest.approx(true_p * n_exch * DEUTERIUM_SHIFT, abs=0.05)

    # Direct centroid
    fit_c = fit_deuterated_envelope(obs, mzs, p0, n_exch, fit_mode="centroid")
    assert fit_c.observed_centroid_mz == pytest.approx(fit_u.fitted_centroid_mz, abs=1e-4)


def test_interference_peak_masking_restores_accurate_fit():
    seq = "TYTFSNPEEAKK"
    charge = 2
    n_exch = max_exchangeable_amides(seq)
    p0 = natural_isotope_distribution(seq, charge)
    mono = monoisotopic_mz(seq, charge)
    k_len = n_exch + len(p0) + 2
    mzs = np.asarray(isotope_channel_mzs(mono, charge, k_len, use_deuterium_spacing=True))

    true_p = 0.40
    clean = 1e5 * _convolve_template(p0, _binomial_pmf(n_exch, true_p), k_len)
    corrupted = clean.copy()
    # Inject massive co-eluting interference spike at channel k=7
    corrupted[7] += 2.5e5

    unmasked = fit_deuterated_envelope(corrupted, mzs, p0, n_exch, fit_mode="unimodal")
    masked = fit_deuterated_envelope(
        corrupted, mzs, p0, n_exch, fit_mode="unimodal", masked_channels=[7]
    )

    assert unmasked.r2 < 0.70
    assert masked.r2 > 0.999
    assert masked.unimodal_p == pytest.approx(true_p, abs=1e-3)


def test_bimodal_ex1_recovery():
    seq = "GSHMTQVHVDGVTYTFSNPEEAKK"
    charge = 3
    n_exch = max_exchangeable_amides(seq)
    p0 = natural_isotope_distribution(seq, charge)
    mono = monoisotopic_mz(seq, charge)
    k_len = n_exch + len(p0) + 2
    mzs = np.asarray(isotope_channel_mzs(mono, charge, k_len, use_deuterium_spacing=True))

    p_low, p_high, frac_high = 0.12, 0.80, 0.65
    env_low = _convolve_template(p0, _binomial_pmf(n_exch, p_low), k_len)
    env_high = _convolve_template(p0, _binomial_pmf(n_exch, p_high), k_len)
    obs = 1e5 * ((1.0 - frac_high) * env_low + frac_high * env_high)

    fit_uni = fit_deuterated_envelope(obs, mzs, p0, n_exch, fit_mode="unimodal")
    fit_bi = fit_deuterated_envelope(obs, mzs, p0, n_exch, fit_mode="bimodal")

    assert fit_bi.r2 > 0.995
    assert fit_bi.r2 > fit_uni.r2 + 0.15
    assert fit_bi.bimodal_low_p == pytest.approx(p_low, abs=0.03)
    assert fit_bi.bimodal_high_p == pytest.approx(p_high, abs=0.03)
    assert fit_bi.bimodal_high_fraction == pytest.approx(frac_high, abs=0.05)


def test_natural_reference_fit():
    seq = "VHVDGVTYT"
    charge = 2
    p0 = natural_isotope_distribution(seq, charge)
    mono = monoisotopic_mz(seq, charge)
    mzs = mono + np.arange(len(p0) + 2) * (C13_SHIFT / charge)
    obs = np.zeros(len(mzs))
    obs[: len(p0)] = 5e4 * p0
    fit = fit_natural_envelope(obs, mzs, p0)
    assert fit.r2 == pytest.approx(1.0, abs=1e-6)
    assert fit.cosine == pytest.approx(1.0, abs=1e-6)


def test_reference_ratio_anomaly_auto_masks_corrupted_m2():
    from open_hde.core.fitting import detect_isolated_interference_channels

    seq = "KFADEMAK"
    charge = 2
    p0 = natural_isotope_distribution(seq, charge)
    mono = monoisotopic_mz(seq, charge)
    mzs = mono + np.arange(len(p0) + 2) * (C13_SHIFT / charge)
    obs = np.zeros(len(mzs))
    obs[: len(p0)] = 5e5 * p0
    # Inject strong co-eluting interferent directly on M2 (4.5x theoretical height)
    obs[2] += 2.3e5

    masked = detect_isolated_interference_channels(obs, p0, max_exchangeable_amides(seq), is_reference=True)
    assert 2 in masked
    fit = fit_natural_envelope(obs, mzs, p0, masked_channels=masked)
    assert fit.r2 > 0.999


def test_aliasing_ratio_handles_high_deuteration_fd_envelopes():
    from open_hde.core.scoring import compute_aliasing_ratio

    # Long FD peptide whose envelope shifted completely into M10..M16 (M0..M7 are zero)
    ch = np.zeros(20, dtype=np.float64)
    ch[10:17] = [2e5, 8e5, 1.8e6, 2.5e6, 1.9e6, 9e5, 3e5]
    alias = np.full(8, 1e4, dtype=np.float64)
    ratio = compute_aliasing_ratio(ch, alias)
    assert ratio < 0.05


def test_overdispersed_broadened_unimodal_and_baseline_snr():
    from open_hde.core.xic import estimate_xic_baseline_and_noise

    # Broadened long-peptide envelope (mixture of 2 close rates) should fit cleanly with Beta-Binomial unimodal
    seq = "GSHMTQVHVDGVTYTFSNPEEAKKFADE"
    charge = 4
    n_exch = max_exchangeable_amides(seq)
    p0 = natural_isotope_distribution(seq, charge)
    mono = monoisotopic_mz(seq, charge)
    k_len = n_exch + len(p0) + 2
    mzs = np.asarray(isotope_channel_mzs(mono, charge, k_len, use_deuterium_spacing=True))

    obs = 1e5 * (
        0.5 * _convolve_template(p0, _binomial_pmf(n_exch, 0.30), k_len)
        + 0.5 * _convolve_template(p0, _binomial_pmf(n_exch, 0.55), k_len)
    )
    # Compare against pure binomial at the mean p=0.425
    pure_pred = _convolve_template(p0, _binomial_pmf(n_exch, 0.425), k_len)
    pure_scale = float(np.dot(obs, pure_pred) / np.dot(pure_pred, pure_pred))
    ss_res_pure = float(np.sum((obs - pure_scale * pure_pred) ** 2))
    ss_tot = float(np.sum((obs - obs.mean()) ** 2))
    r2_pure = 1.0 - ss_res_pure / ss_tot

    fit = fit_deuterated_envelope(obs, mzs, p0, n_exch, fit_mode="unimodal")
    assert fit.r2 > 0.97
    assert fit.r2 > r2_pure + 0.05

    # Profile XIC with high DC baseline (40k) + small noise (500) + peak (80k) -> high net SNR
    rng = np.random.default_rng(42)
    rts = np.linspace(0, 6, 200)
    xic = 40000.0 + rng.normal(0.0, 500.0, size=200) + 40000.0 * np.exp(-0.5 * ((rts - 3.0) / 0.12) ** 2)
    base, sigma = estimate_xic_baseline_and_noise(xic)
    snr = (float(xic.max()) - base) / sigma
    assert 38000.0 < base < 42000.0
    assert snr > 20.0


def test_detect_isolated_interference_masks_spikes_but_preserves_bimodal_ex1():
    from open_hde.core.fitting import detect_isolated_interference_channels

    # Case 1: 1-7 GSHMTQV (max 5 D) with an unreachable M10 interference spike
    seq = "GSHMTQV"
    p0 = natural_isotope_distribution(seq, 2)
    n_exch = max_exchangeable_amides(seq)
    obs = np.zeros(14, dtype=np.float64)
    obs[: len(p0) + n_exch] = _convolve_template(p0, _binomial_pmf(n_exch, 0.55), len(p0) + n_exch)
    obs[10] = 0.25  # physically unreachable interference spike
    masked = detect_isolated_interference_channels(obs, p0, n_exch, is_reference=False)
    assert 10 in masked
    assert all(k not in masked for k in range(1, 6))

    # Case 2: True Bimodal EX1 (20-aa peptide with two multi-bin populations) must NOT be masked
    seq2 = "VHVDGVTYTFSNPEEAKKFA"
    p0_2 = natural_isotope_distribution(seq2, 3)
    n2 = max_exchangeable_amides(seq2)
    k_len = n2 + len(p0_2) + 2
    obs_ex1 = (
        0.5 * _convolve_template(p0_2, _binomial_pmf(n2, 0.10), k_len)
        + 0.5 * _convolve_template(p0_2, _binomial_pmf(n2, 0.80), k_len)
    )
    masked_ex1 = detect_isolated_interference_channels(obs_ex1, p0_2, n2, is_reference=False)
    assert masked_ex1 == []
