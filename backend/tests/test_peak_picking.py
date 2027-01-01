"""Unit tests for MS1 profile peak picking, multi-Gaussian deconvolution, and SliceStore v2."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

from hxscope.core import deuterated
from hxscope.core.chemistry import isotope_channel_mzs, max_exchangeable_amides, monoisotopic_mz
from hxscope.core.isotopes import natural_isotope_distribution
from hxscope.core.peak_picking import (
    PROFILE_GRID_LEN,
    PROFILE_GRID_PPM,
    deconvolve_profile_envelope,
    deconvolve_single_channel_profile,
    expected_c13_mass_defect_ppm,
    extract_scan_local_profiles,
    resample_local_profile_gap_aware,
)
from hxscope.core.xic import PeptideSlice, XicPeakCandidate, sum_slice_in_rt_window, trim_slice_to_rt_window
from hxscope.models import AnalysisConfig, PeptideTarget
from hxscope.storage.slice_store import SliceStore


def test_gap_aware_resampling_eliminates_tof_comb_and_preserves_gaps():
    # Simulate 5 ppm Bruker Q-TOF sampling across [-35, +15] ppm with a zero-suppressed gap
    d_left = np.arange(-35.0, 16.0, 5.0)
    sigma = 8.0
    y_left = 10000.0 * np.exp(-0.5 * (d_left / sigma) ** 2) + 200.0
    # Add an isolated signal after a 20 ppm zero-suppressed gap at +35..+40 ppm
    d_all = np.concatenate([d_left, np.array([35.0, 40.0])])
    y_all = np.concatenate([y_left, np.array([500.0, 400.0])])

    prof = resample_local_profile_gap_aware(d_all, y_all)
    assert len(prof) == PROFILE_GRID_LEN
    # No artificial zero comb inside the contiguous peak [-10, +10] ppm
    core = prof[np.abs(PROFILE_GRID_PPM) <= 10.0]
    assert float(core.min()) > 4000.0
    # Zero-suppressed gap at +24..+28 ppm must stay strictly 0.0
    gap_bins = prof[(PROFILE_GRID_PPM >= 22.0) & (PROFILE_GRID_PPM <= 30.0)]
    assert float(gap_bins.max()) == 0.0


@pytest.mark.parametrize("max_gap_ppm", [6.0, 12.0])
def test_batched_xic_matches_per_channel_extraction(max_gap_ppm):
    centers = np.arange(600.0, 605.0)
    ppm = np.arange(-44.0, 45.0, 4.0)
    offsets = [ppm, np.array([1.0]), np.array([]), ppm[abs(ppm) > 4], ppm]
    rng = np.random.default_rng(4354)
    mz = np.concatenate([c * (1 + d * 1e-6) for c, d in zip(centers, offsets)])
    intensity = np.concatenate([
        1e6 + rng.uniform(0, 10, len(ppm)),
        [42.0],
        np.full(len(offsets[3]), 50.0),
        np.where(abs(ppm) <= 8, 0.0, 100.0),
    ])
    profiles, xic = extract_scan_local_profiles(mz, intensity, centers, max_gap_ppm)

    core = np.abs(PROFILE_GRID_PPM) <= 8
    flank = (np.abs(PROFILE_GRID_PPM) >= 20) & (np.abs(PROFILE_GRID_PPM) <= 38)
    expected = np.zeros_like(profiles)
    expected_xic = np.zeros_like(xic)
    for k, center in enumerate(centers):
        local = np.abs(mz - center) <= center * 46e-6
        d_ppm = (mz[local] - center) / center * 1e6
        prof = resample_local_profile_gap_aware(d_ppm, intensity[local], max_gap_ppm=max_gap_ppm)
        expected[k] = prof
        bg = float(np.percentile(prof[flank], 25))
        area = float(np.sum(prof[core], dtype=np.float64))
        expected_xic[k] = max(0.0, area - int(core.sum()) * bg)

    assert profiles.dtype == xic.dtype == np.float32
    np.testing.assert_array_equal(profiles, expected)
    np.testing.assert_array_equal(xic, expected_xic)


def test_xic_without_matching_channels_is_zero():
    profiles, xic = extract_scan_local_profiles(
        np.array([500.0]), np.array([100.0]), np.array([600.0, 601.0])
    )
    np.testing.assert_array_equal(profiles, np.zeros((2, PROFILE_GRID_LEN), dtype=np.float32))
    np.testing.assert_array_equal(xic, np.zeros(2, dtype=np.float32))


@pytest.mark.parametrize("fallback", [False, True])
def test_automatic_mask_and_fit_integrate_each_window_once(monkeypatch, fallback):
    target = PeptideTarget(
        peptide_id=1, sequence="TQVHVDGVTYT", charge=2, input_rt_min=5.0,
        natural_envelope=[0.8, 0.2], natural_centroid_mz=600.1, max_exchangeable=9,
    )
    rts = np.linspace(4.8, 5.6, 9, dtype=np.float32)
    envelope = np.array([10, 60, 100, 65, 24, 5, 0, 0, 0, 75], dtype=np.float32)
    trace = np.array([0, 1, 2, 1, 0, 0, 1, 0, 0], dtype=np.float32)
    slc = PeptideSlice(
        peptide_id=1, file_id=1, charge=2, isotope_mzs=600.0 + np.arange(10) * 0.5,
        scan_rts=rts, channel_intensities=trace[:, None] * envelope,
        aliasing_intensities=trace[:, None], raw_offsets=np.zeros(10, dtype=np.int32),
        raw_mz=np.empty(0, dtype=np.float32), raw_intensity=np.empty(0, dtype=np.float32),
    )
    candidates = [] if fallback else [
        XicPeakCandidate(4.875, 5.125, 5.0, 2.0, 4.0, 10.0),
        XicPeakCandidate(5.3, 5.5, 5.4, 1.0, 1.0, 5.0),
    ]
    monkeypatch.setattr(deuterated, "find_xic_peaks", Mock(return_value=candidates))
    integrate = Mock(wraps=sum_slice_in_rt_window)
    monkeypatch.setattr(deuterated, "sum_slice_in_rt_window", integrate)
    config = AnalysisConfig()
    result = deuterated.analyze_deuterated_peptide(target, slc, None, 0.0, config)
    windows = [(4.875, 5.125)] if fallback else [(4.875, 5.125), (5.3, 5.5)]
    assert [call.args[1:3] for call in integrate.call_args_list] == windows
    assert result[0].masked_channels == [9]
    assert result[0].aliasing_ratio == pytest.approx(1 / envelope.sum())
    assert result == deuterated.evaluate_window_override(
        target, slc, 4.875, 5.125, "unimodal", [9], None, 5.0, config, is_manual=False,
    )
    for mask in ([], [3]):
        manual, fit = deuterated.evaluate_window_override(
            target, slc, 4.875, 5.125, "unimodal", mask, None, 5.0, config,
        )
        assert manual.masked_channels == fit.masked_channels == mask


def test_multi_gaussian_deconvolution_separates_overlapping_interferent():
    sigma = 8.0  # ~18.8 ppm FWHM (typical Bruker Q-TOF)
    bg = 1200.0
    true_target_amp = 40000.0
    interf_amp = 90000.0  # Huge co-eluting interferent only +14 ppm away!
    edge_amp = 60000.0  # Rising edge interferent at +38 ppm

    profile = (
        bg
        + true_target_amp * np.exp(-0.5 * ((PROFILE_GRID_PPM - (-1.0)) / sigma) ** 2)
        + interf_amp * np.exp(-0.5 * ((PROFILE_GRID_PPM - 14.0) / sigma) ** 2)
        + edge_amp * np.exp(-0.5 * ((PROFILE_GRID_PPM - 38.0) / sigma) ** 2)
    )
    area, center, snr = deconvolve_single_channel_profile(
        profile, expected_offset_ppm=-1.0, sigma_ppm=sigma, tol_ppm=6.5
    )
    expected_area = true_target_amp * sigma * np.sqrt(2.0 * np.pi) / 2.0
    assert abs(center - (-1.0)) < 1.5
    assert snr > 20.0
    assert area == pytest.approx(expected_area, rel=0.05)

    # Pure background + noise channel should cleanly return 0.0
    rng = np.random.default_rng(7)
    noise_prof = bg + rng.normal(0.0, 120.0, size=PROFILE_GRID_LEN)
    area_n, _, snr_n = deconvolve_single_channel_profile(
        noise_prof, expected_offset_ppm=-1.0, sigma_ppm=sigma, tol_ppm=6.5
    )
    assert area_n == 0.0
    assert snr_n == 0.0


def test_deconvolve_profile_envelope_with_c13_mass_defect_and_slice_store_v2(tmp_path: Path):
    seq = "TQVHVDGVTYT"
    charge = 2
    mono = monoisotopic_mz(seq, charge)
    p0 = natural_isotope_distribution(seq, charge)
    max_exch = max_exchangeable_amides(seq)
    k_len = max_exch + len(p0) + 2
    iso_mzs = np.asarray(
        isotope_channel_mzs(mono, charge, k_len, use_deuterium_spacing=True), dtype=np.float64
    )
    target = PeptideTarget(
        peptide_id=1,
        sequence=seq,
        charge=charge,
        start=5,
        end=15,
        monoisotopic_mz=mono,
        max_exchangeable=max_exch,
        natural_envelope=[float(v) for v in p0],
    )

    # Construct a 10-scan synthetic Bruker-like profile slice with 2 ppm global mass offset,
    # realistic 13C/2H mass-defect drift, DC background, and a +16 ppm interferent on M4.
    sigma = 8.5
    true_amps = np.zeros(k_len, dtype=np.float64)
    true_amps[2:8] = [10000.0, 28000.0, 45000.0, 36000.0, 18000.0, 6000.0]

    n_scans = 10
    prof_grids = np.zeros((n_scans, k_len, PROFILE_GRID_LEN), dtype=np.float32)
    for s_idx in range(n_scans):
        for k in range(k_len):
            defect_k = expected_c13_mass_defect_ppm(
                k, max_exch, p0, mono, charge, is_reference=False
            )
            center_k = 2.0 + defect_k
            g = 200.0 + (true_amps[k] / n_scans) * np.exp(
                -0.5 * ((PROFILE_GRID_PPM - center_k) / sigma) ** 2
            )
            if k == 4:
                # Inject a massive overlapping interferent at +18 ppm on M4
                g += 12000.0 * np.exp(-0.5 * ((PROFILE_GRID_PPM - (center_k + 18.0)) / sigma) ** 2)
            prof_grids[s_idx, k] = g.astype(np.float32)

    slc = PeptideSlice(
        peptide_id=1,
        file_id=1,
        charge=charge,
        isotope_mzs=iso_mzs,
        scan_rts=np.linspace(5.0, 5.5, n_scans, dtype=np.float32),
        channel_intensities=np.ones((n_scans, k_len), dtype=np.float32),
        aliasing_intensities=np.zeros((n_scans, 4), dtype=np.float32),
        raw_offsets=np.zeros(n_scans + 1, dtype=np.int32),
        raw_mz=np.empty(0, dtype=np.float32),
        raw_intensity=np.empty(0, dtype=np.float32),
        profile_grids=prof_grids,
        is_centroided=False,
    )

    # Round-trip through SliceStore v2 and trim_slice_to_rt_window
    store = SliceStore(tmp_path)
    store.write_file_slices(1, {1: slc})
    loaded = store.read_slice(1, 1)
    assert loaded is not None
    assert loaded.is_centroided is False
    assert loaded.profile_grids is not None
    assert loaded.profile_grids.shape == (n_scans, k_len, PROFILE_GRID_LEN)

    trimmed = trim_slice_to_rt_window(loaded, 5.05, 5.45)
    assert trimmed.profile_grids is not None
    assert trimmed.profile_grids.shape[0] == len(trimmed.scan_rts)

    # Sum and deconvolve via sum_slice_in_rt_window
    ch_sum, _, n_used = sum_slice_in_rt_window(loaded, 5.0, 5.5, target=target, is_reference=False)
    assert n_used == n_scans
    obs_norm = ch_sum / ch_sum.sum()
    true_norm = true_amps / true_amps.sum()
    l1 = float(np.sum(np.abs(obs_norm - true_norm)))
    assert l1 < 0.03
    # Empty channels (M0, M1, M9+) must be cleanly zeroed despite 2000-count DC baseline
    assert ch_sum[0] == 0.0
    assert ch_sum[1] == 0.0
    assert ch_sum[9] == 0.0


def test_self_calibration_tracks_large_systematic_mass_drift():
    """Verify coherent +-16 ppm instrument mass-axis drift across channels is tracked cleanly."""
    seq = "TQVHVDGVTYT"
    charge = 2
    mono = monoisotopic_mz(seq, charge)
    p0 = natural_isotope_distribution(seq, charge)
    max_exch = max_exchangeable_amides(seq)
    k_len = max_exch + len(p0) + 2
    iso_mzs = np.asarray(
        isotope_channel_mzs(mono, charge, k_len, use_deuterium_spacing=True), dtype=np.float64
    )

    sigma = 8.0
    true_amps = np.zeros(k_len, dtype=np.float64)
    true_amps[2:7] = [12000.0, 35000.0, 48000.0, 30000.0, 11000.0]

    summed = np.zeros((k_len, PROFILE_GRID_LEN), dtype=np.float64)
    for k in range(k_len):
        defect_k = expected_c13_mass_defect_ppm(k, max_exch, p0, mono, charge, is_reference=False)
        center_k = -16.0 + defect_k
        summed[k] = 800.0 + true_amps[k] * np.exp(-0.5 * ((PROFILE_GRID_PPM - center_k) / sigma) ** 2)

    obs, info = deconvolve_profile_envelope(
        summed, iso_mzs, charge=charge, max_exchangeable=max_exch, natural_p0=p0, is_reference=False
    )
    assert info["zero_ppm"] == pytest.approx(-16.0, abs=1.5)
    l1 = float(np.sum(np.abs(obs / obs.sum() - true_amps / true_amps.sum())))
    assert l1 < 0.02


def test_distant_giant_interferent_cannot_hijack_calibration_from_real_ladder():
    """A 50x brighter +1 interferent at -26 ppm beyond max_exchangeable must not hijack calibration."""
    seq = "GSHMTQVHVDGVTYTFSN"
    charge = 3
    mono = monoisotopic_mz(seq, charge)
    p0 = natural_isotope_distribution(seq, charge)
    max_exch = max_exchangeable_amides(seq)
    k_len = max_exch + len(p0) + 2
    iso_mzs = np.asarray(
        isotope_channel_mzs(mono, charge, k_len, use_deuterium_spacing=True), dtype=np.float64
    )

    sigma = 8.0
    true_amps = np.zeros(k_len, dtype=np.float64)
    true_amps[2:9] = [5e4, 1.2e5, 2.1e5, 3.0e5, 2.8e5, 1.9e5, 8e4]

    summed = np.zeros((k_len, PROFILE_GRID_LEN), dtype=np.float64)
    for k in range(k_len):
        defect_k = expected_c13_mass_defect_ppm(k, max_exch, p0, mono, charge, is_reference=False)
        center_k = 0.5 + defect_k
        summed[k] = 400.0 + true_amps[k] * np.exp(-0.5 * ((PROFILE_GRID_PPM - center_k) / sigma) ** 2)

    # Inject huge 50x brighter +1 interferent spikes at -26 ppm on M17, M20, M23
    for k_int in (17, 20, 23):
        if k_int < k_len:
            summed[k_int] += 5e6 * np.exp(-0.5 * ((PROFILE_GRID_PPM - (-26.0)) / sigma) ** 2)

    obs, info = deconvolve_profile_envelope(
        summed, iso_mzs, charge=charge, max_exchangeable=max_exch, natural_p0=p0, is_reference=False
    )
    assert abs(info["zero_ppm"] - 0.5) < 2.0
    # Real peptide ladder recovered cleanly; giant -26 ppm interferent rejected to 0
    assert obs[5] > 1e5
    for k_int in (17, 20, 23):
        if k_int < k_len:
            assert obs[k_int] == 0.0


def test_drifted_fp_ladder_beats_weak_inner_noise():
    """A strong contiguous -26 ppm drifted peptide must beat weak noise near 0 ppm."""
    seq = "GSHMTQVHVDGVTYT"
    charge = 2
    mono = monoisotopic_mz(seq, charge)
    p0 = natural_isotope_distribution(seq, charge)
    max_exch = max_exchangeable_amides(seq)
    k_len = max_exch + len(p0) + 2
    iso_mzs = np.asarray(
        isotope_channel_mzs(mono, charge, k_len, use_deuterium_spacing=True), dtype=np.float64
    )

    sigma = 8.0
    true_amps = np.zeros(k_len, dtype=np.float64)
    true_amps[4:11] = [2e5, 6e5, 1.5e6, 2.5e6, 2.8e6, 1.9e6, 8e5]

    summed = np.zeros((k_len, PROFILE_GRID_LEN), dtype=np.float64)
    for k in range(k_len):
        defect_k = expected_c13_mass_defect_ppm(k, max_exch, p0, mono, charge, is_reference=False)
        center_k = -26.0 + defect_k
        summed[k] = 300.0 + true_amps[k] * np.exp(-0.5 * ((PROFILE_GRID_PPM - center_k) / sigma) ** 2)
    # Weak background noise inside +-10 ppm on M12..M14 (as observed on FP 25ks)
    for k_n in (12, 13, 14):
        summed[k_n] += 6e4 * np.exp(-0.5 * ((PROFILE_GRID_PPM - 0.0) / sigma) ** 2)

    obs, info = deconvolve_profile_envelope(
        summed, iso_mzs, charge=charge, max_exchangeable=max_exch, natural_p0=p0, is_reference=False
    )
    assert info["zero_ppm"] == pytest.approx(-26.0, abs=2.0)
    l1 = float(np.sum(np.abs(obs / obs.sum() - true_amps / true_amps.sum())))
    assert l1 < 0.03
