"""Require exact output from each enabled native kernel."""

import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from hxscope.core import fitting, native, peak_picking


@pytest.fixture
def compiled():
    if not all(native.status().values()):
        if os.environ.get("HXSCOPE_REQUIRE_NATIVE"):
            pytest.fail("Both prebuilt kernels must be available")
        pytest.skip("Native libraries are optional in source checkouts")


def test_missing_library_and_python_override(monkeypatch, tmp_path):
    try:
        native.library.cache_clear()
        monkeypatch.setenv("HXSCOPE_DISABLE_NATIVE", "1")
        assert not any(native.status().values())
        monkeypatch.delenv("HXSCOPE_DISABLE_NATIVE")
        monkeypatch.setattr(native, "_LIB_DIR", tmp_path)
        native.library.cache_clear()
        assert not any(native.status().values())
        for suffix in ("dll", "so", "dylib"):
            (
                tmp_path
                / f"{native.platform.system()}-{native.platform.machine()}.{suffix}"
            ).write_bytes(b"broken")
        native.library.cache_clear()
        assert not any(native.status().values())
    finally:
        native.library.cache_clear()


def _profiles(seed):
    rng = np.random.default_rng(seed)
    x = peak_picking.PROFILE_GRID_PPM
    y = rng.uniform(0, 8, (18, 41))
    drift = rng.uniform(-24, 24)
    for row in y:
        for center in [drift, rng.uniform(-40, 40)]:
            row += rng.uniform(100, 3000) * np.exp(
                -0.5 * ((x - center) / rng.uniform(3, 9)) ** 2
            )
    y[-1] = 0
    return (
        y,
        np.arange(18.0) + 410.0,
        3,
        12,
        np.array([0.65, 0.25, 0.10]),
        seed % 2 == 0,
        20.0,
    )


def _fit(seed):
    rng = np.random.default_rng(seed)
    n = (1, 5, 6, 15, 32, 65)[seed % 6]
    y = rng.uniform(0, 1000, n + 8)
    if seed % 4 == 0:
        y[1:] = 0
    return fitting.fit_deuterated_envelope(
        y,
        np.arange(y.size) + 410.0,
        np.array([0.67, 0.27, 0.06]),
        n,
        masked_channels=[0, 3] if seed % 3 == 1 else [],
    )


def test_concurrent_exact_results(compiled, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(native, "library", lambda: None)
        peaks = [
            peak_picking.deconvolve_profile_envelope(*_profiles(i)) for i in range(30)
        ]
        fits = [_fit(i) for i in range(30)]

    def check(i):
        result = native.deconvolve(*_profiles(i))
        assert result is not None
        y, meta = result
        assert meta == peaks[i][1]
        assert y.tobytes() == peaks[i][0].tobytes()
        assert _fit(i) == fits[i]

    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected Python optimizer fallback")

    monkeypatch.setattr(fitting, "minimize_scalar", unexpected)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(check, range(30)))


def test_fallback_for_ambiguous_and_unsupported_inputs(compiled, monkeypatch):
    y, *args = _profiles(1)
    y[0] = 0
    y[0, 18] = y[0, 20] = 5000
    assert native.deconvolve(y, *args) is None
    assert native.deconvolve(y.astype(np.float32), *args) is None
    assert native.deconvolve(y[:, :-1], *args) is None
    with monkeypatch.context() as patch:
        patch.setattr(native, "library", lambda: None)
        expected = peak_picking.deconvolve_profile_envelope(y, *args)
        fit = _fit(3)
    actual = peak_picking.deconvolve_profile_envelope(y, *args)
    assert actual[0].tobytes() == expected[0].tobytes() and actual[1] == expected[1]
    monkeypatch.setattr(native, "_gamma", lambda: None)
    assert _fit(3) == fit


def test_callback_errors_propagate(compiled, monkeypatch):
    def broken(*args):
        raise ValueError("solver failed")

    monkeypatch.setattr(native, "nnls", broken)
    with pytest.raises(ValueError, match="solver failed"):
        native.deconvolve(*_profiles(4))
    with pytest.raises(ValueError, match="solver failed"):
        native.fit(np.ones(5), np.ones(3), 2, np.ones(5, dtype=bool), broken)
