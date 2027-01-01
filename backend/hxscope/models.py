"""Shared data models and configuration schemas for HXScope."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional

FileRole = Literal["reference", "deuterated", "fully_deuterated"]
FitMode = Literal["unimodal", "nnls", "bimodal", "centroid"]
ConfidenceLevel = Literal["high", "medium", "low", "excluded"]


@dataclass
class AnalysisConfig:
    """Global processing and QC configuration."""

    ppm_tolerance: float = 10.0
    d2o_fraction: float = 0.90
    nterm_fast_exchange: int = 1
    ref_rt_search_half_width_min: float = 1.5
    deut_rt_search_half_width_min: float = 0.75
    drift_search_half_width_min: float = 1.5
    slice_rt_half_width_min: float = 3.0
    min_rt_width_min: float = 0.05  # 3 seconds
    max_rt_width_min: float = 2.0
    default_fit_mode: FitMode = "unimodal"
    # Transparent confidence thresholds
    high_r2: float = 0.85
    medium_r2: float = 0.65
    high_snr: float = 5.0
    medium_snr: float = 2.5
    high_rt_delta_min: float = 0.35
    medium_rt_delta_min: float = 0.75
    max_aliasing_ratio_high: float = 0.25
    max_aliasing_ratio_medium: float = 0.50


@dataclass
class PeptideTarget:
    """A single (peptide, charge) entry from the user's peptide list."""

    peptide_id: int
    sequence: str
    charge: int
    start: Optional[int] = None
    end: Optional[int] = None
    input_rt_min: Optional[float] = None
    protein: Optional[str] = None
    monoisotopic_mz: float = 0.0
    max_exchangeable: int = 0
    natural_envelope: list[float] = field(default_factory=list)
    natural_centroid_mz: float = 0.0
    qc_status: Optional[ConfidenceLevel] = None
    reviewed: bool = False


@dataclass
class MSFileSpec:
    """Metadata describing one .mzXML or .mzML acquisition."""

    file_id: int
    path: str
    name: str
    role: FileRole
    state: str = "default"
    timepoint_sec: float = 0.0  # 0.0 for reference, -1.0 or flag for FD
    replicate: int = 1
    reference_group: str = "default"
    rt_min_start: float = 0.0
    rt_min_end: float = 0.0
    ms1_count: int = 0
    ms2_count: int = 0
    is_centroided: bool = True


@dataclass
class EnvelopeFitResult:
    """Output of fitting an observed isotopic envelope."""

    fit_mode: FitMode
    observed_intensities: list[float]
    fitted_intensities: list[float]
    residuals: list[float]
    isotope_mzs: list[float]
    masked_channels: list[int]
    observed_centroid_mz: float
    fitted_centroid_mz: float
    r2: float
    cosine: float
    total_intensity: float
    # Mode-specific optional parameters
    unimodal_p: Optional[float] = None
    bimodal_low_p: Optional[float] = None
    bimodal_high_p: Optional[float] = None
    bimodal_high_fraction: Optional[float] = None
    bimodal_low_d: Optional[float] = None
    bimodal_high_d: Optional[float] = None


@dataclass
class MeasurementResult:
    """Complete analysis result for one (peptide, charge, file) measurement."""

    peptide_id: int
    file_id: int
    rt_start_min: float
    rt_end_min: float
    apex_rt_min: float
    expected_rt_min: Optional[float]
    fit_mode: FitMode
    masked_channels: list[int]
    observed_centroid_mz: float
    fitted_centroid_mz: float
    uptake_da: Optional[float]
    uptake_pct: Optional[float]
    r2: float
    cosine: float
    snr: float
    rt_delta_min: Optional[float]
    rt_iou: Optional[float]
    aliasing_ratio: float
    confidence: ConfidenceLevel
    is_manual: bool = False
    status_note: str = ""
    mobility_window: Optional[list[float]] = None
    mobility_slice: Optional[str] = None
