"""Transparent Green/Yellow/Red confidence scoring and interference diagnostics."""

from __future__ import annotations

from typing import Optional

import numpy as np

from open_hde.models import AnalysisConfig, ConfidenceLevel


def rt_interval_iou(
    a_start: float, a_end: float, b_start: float, b_end: float
) -> float:
    """Compute Intersection-over-Union (IoU) between two RT intervals."""
    a0, a1 = min(a_start, a_end), max(a_start, a_end)
    b0, b1 = min(b_start, b_end), max(b_start, b_end)
    inter = max(0.0, min(a1, b1) - max(a0, b0))
    union = max(a1, b1) - min(a0, b0)
    if union <= 1e-9:
        return 0.0
    return float(inter / union)


def compute_aliasing_ratio(
    channel_sums: np.ndarray, aliasing_sums: np.ndarray
) -> float:
    """Ratio of half-integer inter-peak intensity to main isotope envelope intensity."""
    main_max = float(np.max(channel_sums)) if len(channel_sums) > 0 else 0.0
    if main_max <= 1e-12 or len(aliasing_sums) == 0:
        return 0.0
    # Compare strong inter-peak signals against top main isotope channels
    main_sum = float(np.sum(channel_sums[: len(aliasing_sums)]))
    if main_sum <= 1e-12:
        return 0.0
    return float(np.sum(aliasing_sums) / main_sum)


def assign_confidence(
    r2: float,
    snr: float,
    total_intensity: float,
    aliasing_ratio: float,
    rt_delta_min: Optional[float],
    config: AnalysisConfig,
    is_reference: bool = False,
) -> tuple[ConfidenceLevel, str]:
    """Assign transparent HDExaminer-style Green/Yellow/Red confidence level and reason."""
    reasons: list[str] = []

    if total_intensity <= 0.0:
        return "low", "No signal in RT window"

    abs_rt = abs(rt_delta_min) if rt_delta_min is not None else 0.0

    # Check Red (Low) triggers
    is_low = False
    if r2 < config.medium_r2:
        is_low = True
        reasons.append(f"Low fit R² ({r2:.2f} < {config.medium_r2:.2f})")
    if snr < config.medium_snr:
        is_low = True
        reasons.append(f"Low SNR ({snr:.1f} < {config.medium_snr:.1f})")
    if not is_reference and rt_delta_min is not None and abs_rt > config.medium_rt_delta_min:
        is_low = True
        reasons.append(f"Large RT shift ({rt_delta_min:+.2f} min)")
    if aliasing_ratio > config.max_aliasing_ratio_medium:
        is_low = True
        reasons.append(f"Strong charge aliasing ({aliasing_ratio:.2f})")

    if is_low:
        return "low", "; ".join(reasons)

    # Check Yellow (Medium) triggers
    is_medium = False
    if r2 < config.high_r2:
        is_medium = True
        reasons.append(f"Borderline fit R² ({r2:.2f})")
    if snr < config.high_snr:
        is_medium = True
        reasons.append(f"Moderate SNR ({snr:.1f})")
    if not is_reference and rt_delta_min is not None and abs_rt > config.high_rt_delta_min:
        is_medium = True
        reasons.append(f"Moderate RT shift ({rt_delta_min:+.2f} min)")
    if aliasing_ratio > config.max_aliasing_ratio_high:
        is_medium = True
        reasons.append(f"Possible charge aliasing ({aliasing_ratio:.2f})")

    if is_medium:
        return "medium", "; ".join(reasons)

    return "high", "OK"
