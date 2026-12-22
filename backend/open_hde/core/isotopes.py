"""Exact natural isotopic distribution calculation via polynomial convolution."""

from __future__ import annotations

import numpy as np

from open_hde.core.chemistry import monoisotopic_mz, peptide_formula

# IUPAC representative natural isotopic abundances indexed by nominal mass offset (0, +1, +2, ...)
ELEMENT_ISOTOPES: dict[str, np.ndarray] = {
    "C": np.array([0.9893, 0.0107], dtype=np.float64),
    "H": np.array([0.999885, 0.000115], dtype=np.float64),
    "N": np.array([0.99636, 0.00364], dtype=np.float64),
    "O": np.array([0.99757, 0.00038, 0.00205], dtype=np.float64),
    "S": np.array([0.9499, 0.0075, 0.0425, 0.0, 0.0001], dtype=np.float64),
}

C13_SHIFT: float = 1.00335483507


def _poly_power(base: np.ndarray, exp: int, max_len: int) -> np.ndarray:
    """Compute discrete convolution power ``base ** exp`` truncated to ``max_len``."""
    if exp == 0:
        return np.array([1.0], dtype=np.float64)
    result = np.array([1.0], dtype=np.float64)
    power = base[:max_len].copy()
    e = exp
    while e > 0:
        if e & 1:
            result = np.convolve(result, power)[:max_len]
        e >>= 1
        if e > 0:
            power = np.convolve(power, power)[:max_len]
    return result


def natural_isotope_distribution(
    sequence: str,
    charge: int = 1,
    min_rel_prob: float = 1e-4,
    max_peaks: int = 24,
) -> np.ndarray:
    """Compute exact normalized natural isotopic distribution P0[0..K-1].

    Parameters
    ----------
    sequence:
        Amino acid sequence.
    charge:
        Positive charge state (adds z protons to the elemental formula).
    min_rel_prob:
        Trailing peaks below ``min_rel_prob * max(P0)`` are trimmed.
    max_peaks:
        Maximum number of nominal isotope offsets to compute.
    """
    formula = peptide_formula(sequence, charge=charge)
    dist = np.array([1.0], dtype=np.float64)
    for elem, count in formula.items():
        if count <= 0:
            continue
        elem_poly = _poly_power(ELEMENT_ISOTOPES[elem], count, max_peaks)
        dist = np.convolve(dist, elem_poly)[:max_peaks]

    total = float(dist.sum())
    if total > 0:
        dist /= total

    # Trim negligible trailing tail while keeping at least 4 channels
    peak_max = float(dist.max())
    keep_idx = np.where(dist >= min_rel_prob * peak_max)[0]
    last_idx = max(int(keep_idx[-1]) + 1, 4) if len(keep_idx) > 0 else 4
    trimmed = dist[:last_idx]
    trimmed /= trimmed.sum()
    return trimmed


def theoretical_natural_centroid_mz(sequence: str, charge: int) -> float:
    """Compute theoretical intensity-weighted centroid m/z of the undeuterated peptide."""
    mono = monoisotopic_mz(sequence, charge)
    p0 = natural_isotope_distribution(sequence, charge=charge)
    offsets = np.arange(len(p0), dtype=np.float64) * (C13_SHIFT / charge)
    return float(mono + np.dot(p0, offsets))
