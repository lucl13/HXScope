"""Exact parity between single-channel and batched flank statistics."""

import numpy as np
import pytest

from hxscope.core import peak_picking as pk


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
@pytest.mark.parametrize("drift", [-30.0, 0.0, 24.5])
@pytest.mark.parametrize("reference", [False, True])
def test_batched_profile_statistics_match_scalar_channels(monkeypatch, dtype, drift, reference):
    rng = np.random.default_rng(4354)
    x = pk.PROFILE_GRID_PPM
    profiles = rng.uniform(0, 120, (18, len(x)))
    profiles += 5e4 * np.exp(-0.5 * ((x - drift) / 7.2) ** 2)
    profiles[2, :17] = 0
    profiles[3] = 0
    profiles[4, 10:13] = 1e5
    profiles[5, ::2] = 33.0
    profiles[6:9, 1:3] = 20000
    profiles[9] = np.round(profiles[9], -2)
    profiles[12:] = profiles[12:, ::-1]
    profiles = np.asfortranarray(profiles, dtype=dtype)
    profiles.flags.writeable = False

    estimate = pk._estimate_channel_fwhm_and_center
    deconvolve = pk.deconvolve_single_channel_profile
    checked = []

    def check_calibration(profile, *, peak_and_bg):
        result = estimate(profile, peak_and_bg=peak_and_bg)
        assert result == estimate(profile)
        checked.append("calibration")
        return result

    def check_deconvolution(profile, *, flank_stats, **kwargs):
        result = deconvolve(profile, flank_stats=flank_stats, **kwargs)
        assert result == deconvolve(profile, **kwargs)
        checked.append("deconvolution")
        return result

    monkeypatch.setattr(pk, "_estimate_channel_fwhm_and_center", check_calibration)
    monkeypatch.setattr(pk, "deconvolve_single_channel_profile", check_deconvolution)

    def run():
        return pk.deconvolve_profile_envelope(
            profiles, 310 + np.arange(len(profiles)) * 0.5, charge=2, max_exchangeable=8,
            natural_p0=np.array([0.6, 0.3, 0.1]), is_reference=reference,
        )

    actual = run()
    checked.clear()
    monkeypatch.setattr(pk.native, "library", lambda: None)
    expected = run()
    np.testing.assert_array_equal(actual[0], expected[0])
    assert actual[1] == expected[1]
    assert checked.count("calibration") == (4 if reference else 12)
    assert checked.count("deconvolution") == len(profiles)


def test_masked_percentiles_preserve_inclusive_ties_and_interpolation():
    x = pk.PROFILE_GRID_PPM
    offsets = np.array([-33, -21.5, -20, 0, 0.1, 1, 22, 29.5, 32])
    flank = np.abs(x - offsets[:, None]) >= 20
    profiles = np.random.default_rng(123).uniform(0, 1e6, flank.shape)
    profiles[2, :23] = 1.0
    profiles[3] = 0.0
    profiles[5, ::2] = 5.0
    q25 = pk._flank_percentiles(profiles, flank, 25)
    bg, mad = pk._flank_background(profiles, flank)
    for k, row in enumerate(profiles):
        values = row[flank[k]]
        lower = values[values <= np.percentile(values, 50)]
        assert q25[k] == np.percentile(values, 25)
        assert bg[k] == np.median(lower)
        assert mad[k] == np.median(np.abs(lower - np.median(lower)))


@pytest.mark.parametrize("shape", [(0, 41), (3, 0), (4, 41)])
def test_no_signal_preserves_default_calibration(shape):
    signal, info = pk.deconvolve_profile_envelope(
        np.zeros(shape), np.zeros(shape[0]), charge=2, default_fwhm_ppm=14.5
    )
    np.testing.assert_array_equal(signal, np.zeros(shape[0]))
    assert info == {"zero_ppm": 0.0, "fwhm_ppm": 14.5}
