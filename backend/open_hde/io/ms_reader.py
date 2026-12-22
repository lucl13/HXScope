"""Unified streaming reader for .mzXML and .mzML mass spectrometry files."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

import numpy as np
from pyteomics import mzml, mzxml


@dataclass
class ScanRecord:
    """Normalized representation of one MS1 or MS2 spectrum."""

    scan_num: int
    ms_level: int
    rt_min: float
    mz: np.ndarray  # sorted float64
    intensity: np.ndarray  # float32
    is_centroided: bool = True
    precursor_mz: Optional[float] = None
    precursor_charge: Optional[int] = None


@dataclass
class MS2Trigger:
    """Lightweight MS2 precursor trigger used to anchor peptides in MS/MS reference files."""

    scan_num: int
    rt_min: float
    precursor_mz: float
    precursor_charge: Optional[int]


@dataclass
class MSFileSummary:
    """Quick structural summary of an .mzXML or .mzML file."""

    path: str
    format: str
    ms1_count: int
    ms2_count: int
    rt_min_start: float
    rt_min_end: float
    is_centroided: bool


def _extract_rt_minutes_mzxml(spec: dict) -> float:
    rt = spec.get("retentionTime")
    if rt is None:
        return 0.0
    # pyteomics mzxml returns unitfloat in minutes (or seconds depending on attribute)
    unit = getattr(rt, "unit_info", None)
    val = float(rt)
    if unit and "second" in str(unit).lower():
        return val / 60.0
    # pyteomics mzxml converts PT...S to minutes by default
    return val


def _extract_rt_minutes_mzml(spec: dict) -> float:
    scan_list = spec.get("scanList", {}).get("scan", [])
    if scan_list:
        rt = scan_list[0].get("scan start time")
        if rt is not None:
            unit = getattr(rt, "unit_info", None)
            val = float(rt)
            if unit and "second" in str(unit).lower():
                return val / 60.0
            return val
    return 0.0


def _extract_precursor_mzxml(spec: dict) -> tuple[Optional[float], Optional[int]]:
    precs = spec.get("precursorMz") or []
    if not precs:
        return None, None
    p = precs[0]
    pmz = p.get("precursorMz")
    pchg = p.get("precursorCharge")
    return (
        float(pmz) if pmz is not None else None,
        int(pchg) if pchg is not None else None,
    )


def _extract_precursor_mzml(spec: dict) -> tuple[Optional[float], Optional[int]]:
    precs = spec.get("precursorList", {}).get("precursor", [])
    if not precs:
        return None, None
    ions = precs[0].get("selectedIonList", {}).get("selectedIon", [])
    if not ions:
        return None, None
    ion = ions[0]
    pmz = ion.get("selected ion m/z")
    pchg = ion.get("charge state")
    return (
        float(pmz) if pmz is not None else None,
        int(pchg) if pchg is not None else None,
    )


def _infer_centroided(mz: np.ndarray, meta_flag: Optional[bool]) -> bool:
    if meta_flag is not None:
        return meta_flag
    if len(mz) < 20:
        return True
    diffs = np.diff(mz)
    pos = diffs[diffs > 0]
    if len(pos) == 0:
        return True
    # Profile spectra typically have dense uniform m/z spacing (< 0.015 Da median)
    return float(np.median(pos)) > 0.015


def iter_scans(
    path: str | Path,
    ms_levels: tuple[int, ...] = (1, 2),
    load_arrays_for_ms2: bool = False,
) -> Iterator[ScanRecord]:
    """Stream scans from a .mzXML or .mzML file in acquisition order.

    All retention times are normalized to minutes and m/z arrays are guaranteed sorted.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"MS file not found: {p}")

    suffix = p.suffix.lower()
    if suffix == ".mzxml":
        reader_cm = mzxml.read(str(p), use_index=False)
        is_mzml = False
    elif suffix == ".mzml":
        reader_cm = mzml.read(str(p), use_index=False)
        is_mzml = True
    else:
        raise ValueError(
            f"Unsupported MS file format {p.suffix!r}; only .mzXML and .mzML are supported."
        )

    level_set = set(ms_levels)
    scan_counter = 0

    with reader_cm as reader:
        for spec in reader:
            scan_counter += 1
            if is_mzml:
                ms_level = int(spec.get("ms level", 1))
                if ms_level not in level_set:
                    continue
                rt_min = _extract_rt_minutes_mzml(spec)
                meta_centroid: Optional[bool] = None
                if "centroid spectrum" in spec:
                    meta_centroid = True
                elif "profile spectrum" in spec:
                    meta_centroid = False
                scan_num = scan_counter
                prec_mz, prec_z = (
                    _extract_precursor_mzml(spec) if ms_level >= 2 else (None, None)
                )
            else:
                ms_level = int(spec.get("msLevel", 1))
                if ms_level not in level_set:
                    continue
                rt_min = _extract_rt_minutes_mzxml(spec)
                raw_cent = spec.get("centroided")
                meta_centroid = bool(int(raw_cent)) if raw_cent is not None else None
                raw_num = spec.get("num")
                scan_num = int(raw_num) if raw_num is not None else scan_counter
                prec_mz, prec_z = (
                    _extract_precursor_mzxml(spec) if ms_level >= 2 else (None, None)
                )

            if ms_level == 1 or load_arrays_for_ms2:
                mz_arr = np.asarray(spec.get("m/z array", ()), dtype=np.float64)
                int_arr = np.asarray(spec.get("intensity array", ()), dtype=np.float32)
                if len(mz_arr) > 1 and not np.all(mz_arr[:-1] <= mz_arr[1:]):
                    order = np.argsort(mz_arr)
                    mz_arr = mz_arr[order]
                    int_arr = int_arr[order]
                # Drop non-positive intensities to save memory and speed up search
                if len(int_arr) > 0:
                    pos = int_arr > 0
                    if not np.all(pos):
                        mz_arr = mz_arr[pos]
                        int_arr = int_arr[pos]
                centroided = _infer_centroided(mz_arr, meta_centroid)
            else:
                mz_arr = np.empty(0, dtype=np.float64)
                int_arr = np.empty(0, dtype=np.float32)
                centroided = True if meta_centroid is None else meta_centroid

            yield ScanRecord(
                scan_num=scan_num,
                ms_level=ms_level,
                rt_min=rt_min,
                mz=mz_arr,
                intensity=int_arr,
                is_centroided=centroided,
                precursor_mz=prec_mz,
                precursor_charge=prec_z,
            )


def inspect_ms_file(path: str | Path) -> MSFileSummary:
    """Quickly summarize an .mzXML or .mzML file."""
    p = Path(path)
    ms1_count = 0
    ms2_count = 0
    rt_min = float("inf")
    rt_max = float("-inf")
    centroid_votes: list[bool] = []

    for scan in iter_scans(p, ms_levels=(1, 2), load_arrays_for_ms2=False):
        if scan.rt_min < rt_min:
            rt_min = scan.rt_min
        if scan.rt_min > rt_max:
            rt_max = scan.rt_min
        if scan.ms_level == 1:
            ms1_count += 1
            if len(centroid_votes) < 15:
                centroid_votes.append(scan.is_centroided)
        elif scan.ms_level == 2:
            ms2_count += 1

    if ms1_count + ms2_count == 0:
        rt_min, rt_max = 0.0, 0.0

    is_cent = sum(centroid_votes) >= (len(centroid_votes) / 2.0) if centroid_votes else True
    return MSFileSummary(
        path=str(p.resolve()),
        format=p.suffix.lower().lstrip("."),
        ms1_count=ms1_count,
        ms2_count=ms2_count,
        rt_min_start=rt_min,
        rt_min_end=rt_max,
        is_centroided=is_cent,
    )
