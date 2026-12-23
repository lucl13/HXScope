"""Raw deuterium uptake calculations and replicate summaries (no kinetic curve fitting)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Optional

import numpy as np

from hxscope.models import MSFileSpec, MeasurementResult


@dataclass
class RawUptakePoint:
    """Single replicate uptake observation."""

    file_id: int
    file_name: str
    state: str
    timepoint_sec: float
    replicate: int
    role: str
    uptake_da: Optional[float]
    uptake_pct: Optional[float]
    confidence: str
    is_manual: bool
    r2: Optional[float] = None


@dataclass
class RawUptakeTimeSummary:
    """Summary statistics across replicates at one (state, timepoint) — raw data only."""

    state: str
    timepoint_sec: float
    n_replicates: int
    mean_da: Optional[float]
    sd_da: Optional[float]
    mean_pct: Optional[float]
    sd_pct: Optional[float]


def compute_raw_uptake(
    sample_centroid_mz: float,
    ref_centroid_mz: Optional[float],
    charge: int,
    max_exchangeable: int,
    d2o_fraction: float,
    fd_centroid_mz: Optional[float] = None,
) -> tuple[Optional[float], Optional[float]]:
    """Compute raw absolute (#D / Da) and relative (%D) deuterium uptake.

    No kinetic curve fitting or extra back-exchange modeling is applied.
    """
    if ref_centroid_mz is None or sample_centroid_mz <= 0.0 or ref_centroid_mz <= 0.0:
        return None, None

    uptake_da = (sample_centroid_mz - ref_centroid_mz) * charge

    if fd_centroid_mz is not None and fd_centroid_mz > ref_centroid_mz + 1e-6:
        uptake_pct = (
            (sample_centroid_mz - ref_centroid_mz)
            / (fd_centroid_mz - ref_centroid_mz)
            * 100.0
        )
    elif max_exchangeable > 0 and d2o_fraction > 0.0:
        uptake_pct = (uptake_da / (max_exchangeable * d2o_fraction)) * 100.0
    else:
        uptake_pct = None

    return float(uptake_da), (float(uptake_pct) if uptake_pct is not None else None)


def build_raw_uptake_series(
    measurements: list[MeasurementResult],
    files_by_id: dict[int, MSFileSpec],
    include_low_confidence: bool = False,
) -> tuple[list[RawUptakePoint], list[RawUptakeTimeSummary]]:
    """Aggregate raw uptake points and replicate means/SDs without curve fitting."""
    points: list[RawUptakePoint] = []
    grouped: dict[tuple[str, float], list[RawUptakePoint]] = defaultdict(list)

    for m in measurements:
        f = files_by_id.get(m.file_id)
        if f is None:
            continue
        pt = RawUptakePoint(
            file_id=m.file_id,
            file_name=f.name,
            state=f.state,
            timepoint_sec=f.timepoint_sec,
            replicate=f.replicate,
            role=f.role,
            uptake_da=m.uptake_da,
            uptake_pct=m.uptake_pct,
            confidence=m.confidence,
            is_manual=m.is_manual,
            r2=m.r2,
        )
        points.append(pt)
        if f.role != "deuterated":
            continue
        if m.confidence == "excluded":
            continue
        if m.confidence == "low" and not include_low_confidence and not m.is_manual:
            continue
        if m.uptake_da is not None:
            grouped[(f.state, f.timepoint_sec)].append(pt)

    points.sort(key=lambda p: (p.state, p.role != "reference", p.timepoint_sec, p.replicate))

    summaries: list[RawUptakeTimeSummary] = []
    for (state, tp), pts in sorted(grouped.items()):
        das = [p.uptake_da for p in pts if p.uptake_da is not None]
        pcts = [p.uptake_pct for p in pts if p.uptake_pct is not None]
        mean_da = float(np.mean(das)) if das else None
        sd_da = float(np.std(das, ddof=1)) if len(das) >= 2 else (0.0 if len(das) == 1 else None)
        mean_pct = float(np.mean(pcts)) if pcts else None
        sd_pct = float(np.std(pcts, ddof=1)) if len(pcts) >= 2 else (0.0 if len(pcts) == 1 else None)
        summaries.append(
            RawUptakeTimeSummary(
                state=state,
                timepoint_sec=tp,
                n_replicates=len(das),
                mean_da=mean_da,
                sd_da=sd_da,
                mean_pct=mean_pct,
                sd_pct=sd_pct,
            )
        )

    return points, summaries
