"""Optional native kernels. All numerical callbacks run synchronously on the caller."""

from __future__ import annotations

import ctypes as C
import os
import platform
from functools import lru_cache
from pathlib import Path

import numpy as np
from scipy.optimize import nnls

_P, _N, _D = C.c_void_p, C.c_size_t, C.c_double
_Objective = C.CFUNCTYPE(_D, C.c_int, _D)
_Solve = C.CFUNCTYPE(_D, _N, _N, _D)
_LIB_DIR = Path(__file__).resolve().parents[1] / "_native"


@lru_cache(maxsize=1)
def library():
    if os.environ.get("HXSCOPE_DISABLE_NATIVE") == "1":
        return None
    system = platform.system()
    suffix = {"Windows": "dll", "Darwin": "dylib", "Linux": "so"}.get(system)
    if not suffix or C.sizeof(_P) != 8:
        return None
    path = _LIB_DIR / f"{system}-{platform.machine()}.{suffix}"
    try:
        lib = C.CDLL(str(path))
        lib.hxscope_abi.argtypes = []
        lib.hxscope_abi.restype = C.c_uint32
        if lib.hxscope_abi() != 2:
            return None
        lib.fit.argtypes = [_N, _D, _Objective, C.POINTER(_D), _P, _P]
        lib.fit.restype = _D
        lib.deconv.argtypes = [_N, _N, _P, _P, _P, _D, _P, _P, _P, _Solve]
        lib.deconv.restype = None
        return lib
    except (OSError, AttributeError):
        return None


@lru_cache(maxsize=1)
def _gamma():
    # Refuse unknown Cython signatures before handing the function pointer to Rust.
    try:
        from scipy.special import cython_special

        get = C.pythonapi.PyCapsule_GetPointer
        get.argtypes = [C.py_object, C.c_char_p]
        get.restype = _P
        return get(
            cython_special.__pyx_capi__["gammaln"],
            b"double (double, int __pyx_skip_dispatch)",
        )
    except (ImportError, AttributeError, KeyError, ValueError):
        return None


def status() -> dict[str, bool]:
    loaded = library() is not None
    return {"deconvolution": loaded, "unimodal": loaded and bool(_gamma())}


@lru_cache(maxsize=128)
def _grid(n, k, template):
    from .fitting import _binomial_pmf, _convolve_template

    natural = np.frombuffer(template, dtype=np.float64)
    return tuple(
        _convolve_template(natural, _binomial_pmf(n, float(p)), k)
        for p in np.linspace(0.0, 1.0, 21)
    )


def fit(obs, p0, n, active, evaluate):
    lib = library()
    if (
        lib is None
        or not _gamma()
        or not 0 < n <= 256
        or not 0 < len(obs) <= 512
        or p0.ndim != 1
        or p0.dtype != np.float64
    ):
        return None
    y = obs[active]
    if not np.isfinite(y).all() or not np.isfinite(p0).all():
        return None
    grid = _grid(n, len(obs), p0.tobytes())
    ss = float(np.sum((y - float(np.mean(y))) ** 2))
    errors = []

    scratch = np.empty(n + 1)
    k = len(obs)
    from .fitting import _convolve_template

    @_Objective
    def objective(index, p):
        if errors:
            return float("inf")
        try:
            if index == -1:
                scratch[0], scratch[1] = np.log(p), np.log(1.0 - p)
                return 0.0
            if index >= 0:
                basis = grid[index]
            else:
                np.exp(scratch, out=scratch)
                scratch[:] /= float(scratch.sum())
                basis = _convolve_template(p0, scratch, k)
            return evaluate(p, 0.0, basis)[0]
        except BaseException as exc:
            errors.append(exc)
            return float("inf")

    rho = _D()
    p = lib.fit(n, ss, objective, C.byref(rho), _gamma(), scratch.ctypes.data)
    if errors:
        raise errors[0]
    if not 0 <= p <= 1 or not 0 <= rho.value <= 0.3:
        return None
    return evaluate(p, rho.value)[1], p


def deconvolve(
    profiles,
    isotope_mzs,
    charge,
    max_exchangeable,
    natural_p0,
    is_reference,
    default_fwhm_ppm,
):
    from . import peak_picking as pk

    lib = library()
    if (
        lib is None
        or profiles.dtype != np.float64
        or profiles.ndim != 2
        or profiles.shape[1] != 41
        or not 0 < len(profiles) <= 512
        or not np.isfinite(profiles).all()
        or profiles.min() < 0
        or profiles.max() > 1e100
        or not np.isfinite(default_fwhm_ppm)
    ):
        return None
    profiles = np.require(profiles, requirements=["C", "A"])
    k = len(profiles)
    logs = np.log1p(profiles.max(axis=1))
    mono = float(isotope_mzs[0]) if len(isotope_mzs) else 0.0
    size = 0 if natural_p0 is None else len(natural_p0)
    count = k
    if is_reference and size:
        count = min(k, max(3, size) + 1)
    elif max_exchangeable is not None and max_exchangeable >= 0:
        count = min(k, max_exchangeable + 4)
    defects = np.zeros(k)
    if not is_reference and charge > 0 and mono > 0:
        mean = 0.7
        if size:
            p0 = np.maximum(np.asarray(natural_p0, dtype=np.float64), 0.0)
            s = float(p0.sum())
            if s > 1e-12:
                mean = float(np.dot(np.arange(size), p0) / s)
        idx = np.arange(k, dtype=np.float64)
        atoms = np.minimum(idx, mean * np.minimum(1.0, idx / max(mean, 1.0)))
        if max_exchangeable is not None and max_exchangeable >= 0:
            t = slice(max_exchangeable + 1, None)
            atoms[t] = np.maximum(atoms[t], idx[t] - max_exchangeable + 0.35 * mean)
        defects = (
            atoms
            * (pk.C13_SHIFT - pk.DEUTERIUM_SHIFT)
            / float(charge)
            / (mono + idx * (pk.DEUTERIUM_SHIFT / float(charge)))
            * 1e6
        )
    if not np.isfinite(defects).all():
        return None
    matrix = np.empty(41 * 41)
    bases = [matrix[: 41 * n].reshape(41, n) for n in range(42)]
    output = np.zeros(84)
    result = np.empty(k + 2)
    errors = []

    @_Solve
    def solve(i, n, best):
        try:
            a = bases[n]
            np.exp(a, out=a)
            if n == 1:
                return 0.0
            w, r = nnls(a, profiles[i])
            if r < best:
                output[:2] = w[:2]
                output[2:43] = a @ w
                if n > 2:
                    output[43:] = a[:, 2:] @ w[2:]
            return r
        except BaseException as exc:
            errors.append(exc)
            return float("inf")

    lib.deconv(
        k,
        count,
        profiles.ctypes.data,
        defects.ctypes.data,
        logs.ctypes.data,
        default_fwhm_ppm,
        result.ctypes.data,
        matrix.ctypes.data,
        output.ctypes.data,
        solve,
    )
    if errors:
        raise errors[0]
    if not np.isfinite(result).all():
        return None
    return result[:k], dict(zero_ppm=float(result[k]), fwhm_ppm=float(result[k + 1]))
