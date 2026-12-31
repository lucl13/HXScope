"""Native vendor MS readers (.raw and .d) and unified format detection.

Supports:
- Thermo Fisher ``.raw`` (single file) via ``opentfraw`` (pure Rust/PyO3, cross-platform)
- Bruker timsTOF ``.d`` (``analysis.tdf``) via ``opentimstdf`` (pure Rust/PyO3, cross-platform)
- Agilent MassHunter ``.d`` (``AcqData/``) via ``openaraw`` (pure Rust/PyO3, cross-platform)
- Bruker Q-TOF ``.d`` (``analysis.baf``) via native Bruker ``baf2sql`` shared library
  (Linux x86_64 ``libbaf2sql_c.so`` / Windows ``baf2sql_c.dll``, e.g. from ``pyBaf2Sql`` or
  ``HXSCOPE_BAF2SQL_LIB``) with automatic fallback to an installed ``msconvert`` if present.
"""

from __future__ import annotations

from bisect import bisect_left
import ctypes
import ctypes.util
from dataclasses import dataclass
from functools import lru_cache
import hashlib
from http.client import HTTPException as HTTPDownloadError
import importlib.util
import os
from pathlib import Path
import platform
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from typing import TYPE_CHECKING, Iterator, Optional
from urllib.request import urlopen

import numpy as np

if TYPE_CHECKING:
    from hxscope.io.ms_reader import ScanRecord

SUPPORTED_MS_EXTENSIONS: frozenset[str] = frozenset({".mzxml", ".mzml", ".raw", ".d"})


@dataclass(frozen=True)
class MSFormatInfo:
    """Detected format metadata for an MS file or acquisition bundle directory."""

    format_id: str  # mzxml | mzml | thermo_raw | waters_raw | bruker_tdf | bruker_baf | agilent_d | unknown
    label: str
    is_bundle: bool
    supported: bool


def detect_ms_format(path: str | Path) -> MSFormatInfo:
    """Identify the MS acquisition format for a regular file or bundle directory."""
    p = Path(path)
    suffix = p.suffix.lower()

    if p.is_dir():
        if suffix == ".d":
            if (p / "analysis.tdf").is_file():
                return MSFormatInfo("bruker_tdf", "Bruker TDF (.d)", True, True)
            if (p / "analysis.baf").is_file():
                return MSFormatInfo("bruker_baf", "Bruker BAF (.d)", True, True)
            if (p / "AcqData").is_dir() or (p / "acqdata").is_dir():
                return MSFormatInfo("agilent_d", "Agilent (.d)", True, True)
            return MSFormatInfo("unknown_d", "Unknown (.d)", True, False)
        if suffix == ".raw":
            if any(p.glob("_FUNC*.DAT")) or (p / "_extern.inf").is_file() or (p / "_HEADER.TXT").is_file():
                return MSFormatInfo("waters_raw", "Waters RAW (.raw)", True, False)
            return MSFormatInfo("unknown_raw_dir", "Unknown (.raw dir)", True, False)
        return MSFormatInfo("directory", "Directory", True, False)

    if suffix == ".mzxml":
        return MSFormatInfo("mzxml", "mzXML", False, True)
    if suffix == ".mzml":
        return MSFormatInfo("mzml", "mzML", False, True)
    if suffix == ".raw":
        return MSFormatInfo("thermo_raw", "Thermo RAW", False, True)
    return MSFormatInfo("unknown", suffix.lstrip(".") or "unknown", False, False)


def is_ms_bundle_dir(path: str | Path) -> bool:
    """Return True if *path* is an acquisition directory (.d or Waters .raw)."""
    p = Path(path)
    if not p.is_dir():
        return False
    suffix = p.suffix.lower()
    if suffix == ".d":
        return True
    if suffix == ".raw":
        return detect_ms_format(p).format_id == "waters_raw"
    return False


def is_supported_ms_path(path: str | Path) -> bool:
    """Return True if *path* exists and is a supported MS file or acquisition bundle."""
    p = Path(path)
    if not p.exists():
        return False
    return detect_ms_format(p).supported


def ms_path_size_bytes(path: str | Path) -> int:
    """Return total acquisition size in bytes (summing key payload files for .d bundles)."""
    p = Path(path)
    try:
        if p.is_file():
            return p.stat().st_size
        if p.is_dir():
            total = 0
            for child in p.iterdir():
                try:
                    if child.is_file():
                        total += child.stat().st_size
                    elif child.is_dir() and child.name.lower() == "acqdata":
                        for sub in child.iterdir():
                            if sub.is_file():
                                total += sub.stat().st_size
                except OSError:
                    continue
            return total
    except OSError:
        return 0
    return 0


def _clean_spectrum_arrays(
    mz: np.ndarray,
    intensity: np.ndarray,
    mz_bounds: Optional[tuple[float, float]] = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Filter finite positive points (optionally within *mz_bounds*) and ensure ascending m/z."""
    mz_arr = np.asarray(mz, dtype=np.float64)
    int_arr = np.asarray(intensity, dtype=np.float32)
    if len(mz_arr) == 0 or len(int_arr) == 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float32)
    n = min(len(mz_arr), len(int_arr))
    if len(mz_arr) != n:
        mz_arr = mz_arr[:n]
    if len(int_arr) != n:
        int_arr = int_arr[:n]

    if mz_bounds is not None:
        lo_mz, hi_mz = mz_bounds
        # Fast binary-search slice when already sorted and finite (common for Thermo/BAF/Agilent)
        if len(mz_arr) > 32 and bool(np.all(mz_arr[:-1] <= mz_arr[1:])):
            i0 = int(np.searchsorted(mz_arr, lo_mz, side="left"))
            i1 = int(np.searchsorted(mz_arr, hi_mz, side="right"))
            mz_arr = mz_arr[i0:i1]
            int_arr = int_arr[i0:i1]
            if len(mz_arr) == 0:
                return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float32)
            valid = np.isfinite(mz_arr) & np.isfinite(int_arr) & (int_arr > 0.0)
        else:
            valid = (
                np.isfinite(mz_arr)
                & np.isfinite(int_arr)
                & (int_arr > 0.0)
                & (mz_arr >= lo_mz)
                & (mz_arr <= hi_mz)
            )
    else:
        valid = np.isfinite(mz_arr) & np.isfinite(int_arr) & (int_arr > 0.0)

    if not np.all(valid):
        mz_arr = mz_arr[valid]
        int_arr = int_arr[valid]
    if len(mz_arr) > 1 and not np.all(mz_arr[:-1] <= mz_arr[1:]):
        order = np.argsort(mz_arr, kind="mergesort")
        mz_arr = mz_arr[order]
        int_arr = int_arr[order]
    return mz_arr, int_arr


def _merge_duplicate_mz(
    mz: np.ndarray,
    intensity: np.ndarray,
    mz_bounds: Optional[tuple[float, float]] = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Sum intensities sharing identical m/z values (e.g. collapsed timsTOF mobility scans)."""
    mz_arr, int_arr = _clean_spectrum_arrays(mz, intensity, mz_bounds=mz_bounds)
    if len(mz_arr) <= 1 or np.all(mz_arr[:-1] < mz_arr[1:]):
        return mz_arr, int_arr
    uniq_mz, inv = np.unique(mz_arr, return_inverse=True)
    summed = np.zeros(len(uniq_mz), dtype=np.float64)
    np.add.at(summed, inv, int_arr.astype(np.float64))
    return uniq_mz, summed.astype(np.float32)


def _infer_centroided_local(mz: np.ndarray, meta_flag: Optional[bool]) -> bool:
    if meta_flag is not None:
        return meta_flag
    if len(mz) < 20:
        return True
    diffs = np.diff(mz)
    pos = diffs[diffs > 0]
    if len(pos) == 0:
        return True
    return float(np.median(pos)) > 0.015


# ---------------------------------------------------------------------------
# 1. Thermo Fisher .raw (via opentfraw)
# ---------------------------------------------------------------------------


@lru_cache(maxsize=8)
def _cached_thermo_scan_table(
    path_str: str, size: int, mtime_ns: int, inode: int, cls_id: int
) -> tuple[tuple[int, ...], tuple[int, ...], tuple[float, ...], tuple[str, ...], tuple[Optional[float], ...], tuple[Optional[int], ...]]:
    import opentfraw

    raw = opentfraw.RawFile(path_str)
    table = raw.scan_table()
    scan_nums = tuple(int(x) for x in (table.get("scan_number") or ()))
    levels = tuple(int(x) for x in (table.get("ms_level") or ()))
    rts = tuple(float(x) for x in (table.get("retention_time") or ()))
    scan_modes = tuple(str(x or "").lower() for x in (table.get("scan_mode") or ()))
    prec_mzs = tuple(
        float(x) if x is not None else None for x in (table.get("precursor_mz") or ())
    )
    charges = tuple(
        int(x) if (x is not None and int(x) > 0) else None
        for x in (table.get("charge") or ())
    )
    return scan_nums, levels, rts, scan_modes, prec_mzs, charges


def iter_thermo_raw_scans(
    path: Path,
    ms_levels: tuple[int, ...] = (1, 2),
    load_arrays_for_ms2: bool = False,
    rt_bounds: Optional[tuple[float, float]] = None,
    mz_bounds: Optional[tuple[float, float]] = None,
) -> Iterator[ScanRecord]:
    """Stream scans directly from a Thermo Fisher .raw file via opentfraw."""
    from hxscope.io.ms_reader import ScanRecord

    try:
        import opentfraw
    except ImportError as exc:
        raise RuntimeError(
            "Thermo .raw support requires 'opentfraw'. Install it with: pip install opentfraw"
        ) from exc

    resolved = path.resolve()
    try:
        st = resolved.stat()
        scan_nums, levels, rts, scan_modes, prec_mzs, charges = _cached_thermo_scan_table(
            str(resolved), st.st_size, st.st_mtime_ns, st.st_ino, id(opentfraw.RawFile)
        )
    except OSError:
        raw_tmp = opentfraw.RawFile(str(path))
        table = raw_tmp.scan_table()
        scan_nums = tuple(int(x) for x in (table.get("scan_number") or ()))
        levels = tuple(int(x) for x in (table.get("ms_level") or ()))
        rts = tuple(float(x) for x in (table.get("retention_time") or ()))
        scan_modes = tuple(str(x or "").lower() for x in (table.get("scan_mode") or ()))
        prec_mzs = tuple(float(x) if x is not None else None for x in (table.get("precursor_mz") or ()))
        charges = tuple(int(x) if (x is not None and int(x) > 0) else None for x in (table.get("charge") or ()))

    level_set = set(ms_levels)
    n_scans = len(scan_nums)
    if n_scans == 0:
        return

    # Binary search directly to rt_bounds[0] when scan RTs are monotonically ordered
    start_idx = 0
    if rt_bounds is not None and rt_bounds[0] > 0 and len(rts) == n_scans:
        if n_scans == 1 or rts[0] <= rts[-1]:
            start_idx = bisect_left(rts, rt_bounds[0])
            if start_idx >= n_scans:
                return

    raw = None

    for i in range(start_idx, n_scans):
        rt_min = rts[i]
        if rt_bounds is not None:
            if rt_min < rt_bounds[0]:
                continue
            if rt_min > rt_bounds[1]:
                break
        ms_level = levels[i]
        if ms_level not in level_set:
            continue

        scan_num = scan_nums[i]
        mode_str = scan_modes[i] if i < len(scan_modes) else ""
        meta_centroid: Optional[bool] = (
            False if mode_str == "profile" else (True if mode_str == "centroid" else None)
        )
        prec_mz = prec_mzs[i] if (ms_level >= 2 and i < len(prec_mzs)) else None
        prec_z = charges[i] if (ms_level >= 2 and i < len(charges)) else None

        if ms_level >= 2 and not load_arrays_for_ms2:
            yield ScanRecord(
                scan_num=scan_num,
                ms_level=ms_level,
                rt_min=rt_min,
                mz=np.empty(0, dtype=np.float64),
                intensity=np.empty(0, dtype=np.float32),
                is_centroided=True if meta_centroid is None else meta_centroid,
                precursor_mz=prec_mz,
                precursor_charge=prec_z,
            )
            continue

        if raw is None:
            raw = opentfraw.RawFile(str(path))

        # Prefer raw profile data for MS1 profile scans, safely falling back to peaks()
        # if the scan event carries no profile or an unrecognized calibration layout (NaN m/z).
        mz_arr = np.empty(0, dtype=np.float64)
        int_arr = np.empty(0, dtype=np.float32)
        used_profile = False
        if mode_str == "profile":
            try:
                p_mz, p_int = raw.profile(scan_num)
                if len(p_mz) > 0 and bool(np.all(np.isfinite(p_mz))):
                    mz_arr, int_arr = _clean_spectrum_arrays(p_mz, p_int, mz_bounds=mz_bounds)
                    used_profile = len(mz_arr) > 0 or mz_bounds is not None
            except Exception:
                used_profile = False

        if not used_profile:
            c_mz, c_int = raw.peaks(scan_num)
            mz_arr, int_arr = _clean_spectrum_arrays(c_mz, c_int, mz_bounds=mz_bounds)
            centroided = True if len(mz_arr) > 0 else _infer_centroided_local(mz_arr, meta_centroid)
        else:
            centroided = False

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


# ---------------------------------------------------------------------------
# 2. Bruker timsTOF .d (analysis.tdf via opentimstdf)
# ---------------------------------------------------------------------------


def iter_bruker_tdf_scans(
    path: Path,
    ms_levels: tuple[int, ...] = (1, 2),
    load_arrays_for_ms2: bool = False,
    rt_bounds: Optional[tuple[float, float]] = None,
    mz_bounds: Optional[tuple[float, float]] = None,
) -> Iterator[ScanRecord]:
    """Stream frames from a Bruker timsTOF .d bundle (analysis.tdf) via opentimstdf."""
    from hxscope.io.ms_reader import ScanRecord

    try:
        import opentimstdf
    except ImportError as exc:
        raise RuntimeError(
            "Bruker timsTOF .d support requires 'opentimstdf'. Install it with: pip install opentimstdf"
        ) from exc

    reader = opentimstdf.Reader(str(path))
    frames = list(reader.frames())
    level_set = set(ms_levels)
    precursor_cache: dict[int, object] = {}

    start_idx = 0
    if rt_bounds is not None and rt_bounds[0] > 0 and frames:
        lo_sec = rt_bounds[0] * 60.0
        if float(frames[0].time) <= float(frames[-1].time):
            start_idx = bisect_left(frames, lo_sec, key=lambda f: float(f.time))

    for frame in frames[start_idx:]:
        rt_min = float(frame.time) / 60.0
        if rt_bounds is not None:
            if rt_min < rt_bounds[0]:
                continue
            if rt_min > rt_bounds[1]:
                break

        msms_type = int(frame.msms_type)
        ms_level = 1 if msms_type == 0 else 2
        if ms_level not in level_set:
            continue

        frame_id = int(frame.id)
        if ms_level == 1:
            decoded = reader.decode_spectrum(frame_id)
            mz_arr, int_arr = _merge_duplicate_mz(
                decoded.mz, decoded.intensity, mz_bounds=mz_bounds
            )
            yield ScanRecord(
                scan_num=frame_id,
                ms_level=1,
                rt_min=rt_min,
                mz=mz_arr,
                intensity=int_arr,
                is_centroided=_infer_centroided_local(mz_arr, None),
                precursor_mz=None,
                precursor_charge=None,
            )
            continue

        # MS2 frame: emit PASEF precursor triggers if present (used to anchor references)
        pasef_infos = []
        try:
            pasef_infos = reader.pasef_msms_info_for_frame(frame_id) or []
        except Exception:
            pasef_infos = []

        if pasef_infos and not load_arrays_for_ms2:
            seen_precs: set[int] = set()
            for info in pasef_infos:
                pid = int(info.precursor_id)
                if pid in seen_precs:
                    continue
                seen_precs.add(pid)
                prec_obj = precursor_cache.get(pid)
                if prec_obj is None:
                    try:
                        prec_obj = reader.precursor(pid)
                    except Exception:
                        prec_obj = None
                    precursor_cache[pid] = prec_obj
                prec_mz = None
                prec_z = None
                if prec_obj is not None:
                    pmz = getattr(prec_obj, "monoisotopic_mz", None) or getattr(
                        prec_obj, "largest_peak_mz", None
                    )
                    if pmz is not None and float(pmz) > 0:
                        prec_mz = float(pmz)
                    chg = getattr(prec_obj, "charge", None)
                    if chg is not None and int(chg) > 0:
                        prec_z = int(chg)
                if prec_mz is None and getattr(info, "isolation_mz", None):
                    prec_mz = float(info.isolation_mz)
                yield ScanRecord(
                    scan_num=frame_id,
                    ms_level=2,
                    rt_min=rt_min,
                    mz=np.empty(0, dtype=np.float64),
                    intensity=np.empty(0, dtype=np.float32),
                    is_centroided=True,
                    precursor_mz=prec_mz,
                    precursor_charge=prec_z,
                )
        else:
            if load_arrays_for_ms2:
                decoded = reader.decode_spectrum(frame_id)
                mz_arr, int_arr = _merge_duplicate_mz(
                    decoded.mz, decoded.intensity, mz_bounds=mz_bounds
                )
            else:
                mz_arr = np.empty(0, dtype=np.float64)
                int_arr = np.empty(0, dtype=np.float32)
            yield ScanRecord(
                scan_num=frame_id,
                ms_level=2,
                rt_min=rt_min,
                mz=mz_arr,
                intensity=int_arr,
                is_centroided=True,
                precursor_mz=None,
                precursor_charge=None,
            )


# ---------------------------------------------------------------------------
# 3. Agilent MassHunter .d (AcqData/ via openaraw)
# ---------------------------------------------------------------------------


def _extract_openaraw_precursor(spec: object) -> tuple[Optional[float], Optional[int]]:
    prec = getattr(spec, "precursor", None)
    if prec is None:
        return None, None
    if isinstance(prec, dict):
        pmz = prec.get("mz") or prec.get("selected_ion_mz") or prec.get("isolation_mz")
        chg = prec.get("charge")
    else:
        pmz = (
            getattr(prec, "mz", None)
            or getattr(prec, "selected_ion_mz", None)
            or getattr(prec, "isolation_mz", None)
        )
        chg = getattr(prec, "charge", None)
    return (
        float(pmz) if pmz is not None and float(pmz) > 0 else None,
        int(chg) if chg is not None and int(chg) > 0 else None,
    )


@lru_cache(maxsize=8)
def _cached_agilent_scan_rts(
    path_str: str, size: int, mtime_ns: int, cls_id: int
) -> tuple[float, ...]:
    """Cache Agilent MSScan.bin RT index (minutes) by acquisition revision."""
    import openaraw

    reader = openaraw.RawReader(path_str)
    idx_obj = reader.scan_index()
    records = idx_obj.get("records") if isinstance(idx_obj, dict) else getattr(idx_obj, "records", None)
    if not records:
        return ()
    rts: list[float] = []
    for rec in records:
        if isinstance(rec, dict):
            rt_m = rec.get("retention_time_min")
            if rt_m is None and rec.get("retention_time_sec") is not None:
                rt_m = float(rec["retention_time_sec"]) / 60.0
        else:
            rt_m = getattr(rec, "retention_time_min", None)
            if rt_m is None and getattr(rec, "retention_time_sec", None) is not None:
                rt_m = float(getattr(rec, "retention_time_sec")) / 60.0
        if rt_m is None:
            return ()
        rts.append(float(rt_m))
    if len(rts) > 1 and any(a > b for a, b in zip(rts, rts[1:])):
        return ()
    return tuple(rts)


def iter_agilent_d_scans(
    path: Path,
    ms_levels: tuple[int, ...] = (1, 2),
    load_arrays_for_ms2: bool = False,
    rt_bounds: Optional[tuple[float, float]] = None,
    mz_bounds: Optional[tuple[float, float]] = None,
) -> Iterator[ScanRecord]:
    """Stream scans from an Agilent MassHunter .d bundle (AcqData/) via openaraw."""
    from hxscope.io.ms_reader import ScanRecord

    try:
        import openaraw
    except ImportError as exc:
        raise RuntimeError(
            "Agilent .d support requires 'openaraw'. Install it with: pip install openaraw"
        ) from exc

    level_set = set(ms_levels)

    # Indexed binary-search fast path via openaraw.RawReader when rt_bounds is provided
    raw_reader_cls = getattr(openaraw, "RawReader", None)
    if rt_bounds is not None and raw_reader_cls is not None:
        msscan_bin = path / "AcqData" / "MSScan.bin"
        if not msscan_bin.is_file():
            msscan_bin = path / "acqdata" / "MSScan.bin"
        try:
            st = msscan_bin.stat() if msscan_bin.is_file() else path.stat()
            rts = _cached_agilent_scan_rts(str(path.resolve()), st.st_size, st.st_mtime_ns, id(raw_reader_cls))
        except Exception:
            rts = ()
        if rts:
            lo_rt, hi_rt = rt_bounds
            first = bisect_left(rts, lo_rt)
            if first >= len(rts):
                return
            reader = raw_reader_cls(str(path))
            for i in range(first, len(rts)):
                if rts[i] > hi_rt + 1e-4:
                    break
                spec = reader.read_spectrum(i)
                ms_level = int(getattr(spec, "ms_level", 1) or 1)
                if ms_level not in level_set:
                    continue
                rt_sec = float(getattr(spec, "retention_time_sec", rts[i] * 60.0) or (rts[i] * 60.0))
                rt_min = rt_sec / 60.0
                if rt_min < lo_rt:
                    continue
                if rt_min > hi_rt:
                    break
                scan_num = int(getattr(spec, "scan_number", i + 1) or (i + 1))
                mode_str = str(getattr(spec, "scan_mode", "") or "").lower()
                meta_centroid: Optional[bool] = (
                    False if mode_str == "profile" else (True if mode_str == "centroid" else None)
                )
                prec_mz, prec_z = _extract_openaraw_precursor(spec) if ms_level >= 2 else (None, None)
                if ms_level == 1 or load_arrays_for_ms2:
                    mz_arr, int_arr = _clean_spectrum_arrays(
                        getattr(spec, "mz", ()), getattr(spec, "intensity", ()), mz_bounds=mz_bounds
                    )
                    centroided = _infer_centroided_local(mz_arr, meta_centroid)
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
            return

    scan_counter = 0

    for spec in openaraw.iter_spectra(str(path)):
        scan_counter += 1
        ms_level = int(getattr(spec, "ms_level", 1) or 1)
        if ms_level not in level_set:
            continue
        rt_sec = float(getattr(spec, "retention_time_sec", 0.0) or 0.0)
        rt_min = rt_sec / 60.0
        if rt_bounds is not None:
            if rt_min < rt_bounds[0]:
                continue
            if rt_min > rt_bounds[1]:
                break

        scan_num = int(getattr(spec, "scan_number", scan_counter) or scan_counter)
        mode_str = str(getattr(spec, "scan_mode", "") or "").lower()
        meta_centroid: Optional[bool] = (
            False if mode_str == "profile" else (True if mode_str == "centroid" else None)
        )
        prec_mz, prec_z = _extract_openaraw_precursor(spec) if ms_level >= 2 else (None, None)

        if ms_level == 1 or load_arrays_for_ms2:
            mz_arr, int_arr = _clean_spectrum_arrays(
                getattr(spec, "mz", ()), getattr(spec, "intensity", ()), mz_bounds=mz_bounds
            )
            centroided = _infer_centroided_local(mz_arr, meta_centroid)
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


# ---------------------------------------------------------------------------
# 4. Bruker Q-TOF .d (analysis.baf via native baf2sql C library or msconvert)
# ---------------------------------------------------------------------------

BAF2SQL_SOURCE = "https://github.com/gtluu/pyBaf2Sql/tree/b9fdcca8e78693245af304a8561f5abf8e18e95c"
_BAF2SQL_BASE_URL = "https://raw.githubusercontent.com/gtluu/pyBaf2Sql/b9fdcca8e78693245af304a8561f5abf8e18e95c/Baf2Sql/"
_BAF2SQL_DOWNLOADS = {
    "Linux": ("libbaf2sql_c.so", "0e239c8e657ba03a94e8744ae2ac36bf46aa4431fd587cdcb152b6167d474f4a", 20.4),
    "Windows": ("baf2sql_c.dll", "e916692e005e295ada0dc751064bc100216082e9fe6fa5c6c32e24986c161f73", 16.9),
}
_BAF2SQL_INSTALL_LOCK = threading.Lock()


def get_baf2sql_status() -> dict:
    """Describe BAF support on this backend host without downloading anything."""
    system, machine = platform.system(), platform.machine()
    installable = system in _BAF2SQL_DOWNLOADS and machine.lower() in {"x86_64", "amd64"}
    filename, _, size_mb = _BAF2SQL_DOWNLOADS.get(system, _BAF2SQL_DOWNLOADS["Linux"])
    library = resolve_baf2sql_library()
    converter = resolve_msconvert_binary() if library is None else None
    return {
        "available": library is not None or converter is not None,
        "via": "baf2sql" if library is not None else "msconvert" if converter is not None else None,
        "library_path": str(library) if library is not None else None,
        "installable": installable,
        "platform": f"{system}-{machine}",
        "target_path": str(Path.home() / ".hxscope" / "lib" / filename),
        "size_mb": size_mb,
        "reason": None if installable else (
            "Bruker distributes baf2sql for Linux x86_64 and Windows x86_64 only. "
            f"Direct installation is unavailable on {system}-{machine}. "
            "Use Remote SSH to a Linux x86_64 host, or convert to profile .mzML on a supported host."
        ),
    }


def _baf2sql_manual_instructions(target: Path, url: str, digest: str) -> str:
    permissions = f" Set permissions to 0755 (chmod 755 {shlex.quote(str(target))})." if platform.system() == "Linux" else ""
    return (
        "Offline installation: after accepting Bruker's license terms, download "
        f"{url} on an internet-connected computer. Verify SHA-256: {digest}. "
        f"Create {target.parent} on this backend host and copy the verified file to {target}."
        f"{permissions} In Remote SSH mode, this path is on the server, under the SSH user's home. "
        "Refresh BAF support status in MS Runs; no restart is needed."
    )


def install_baf2sql_library(*, accepted_terms: bool = False) -> dict:
    """Install the pinned library only after explicit license acknowledgement."""
    if accepted_terms is not True:
        raise ValueError("Accept Bruker's license terms for baf2sql from gtluu/pyBaf2Sql before installing.")
    with _BAF2SQL_INSTALL_LOCK:
        status = get_baf2sql_status()
        if not status["installable"]:
            raise ValueError(status["reason"])
        if status["available"]:
            return status
        filename, expected_hash, _ = _BAF2SQL_DOWNLOADS[platform.system()]
        url = _BAF2SQL_BASE_URL + filename
        target = Path(status["target_path"])
        temporary = None
        try:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            digest = hashlib.sha256()
            size = 0
            deadline = time.monotonic() + 120
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".baf2sql-", suffix=target.suffix, delete=False) as output:
                temporary = Path(output.name)
                with urlopen(url, timeout=30) as response:
                    if response.status != 200 or not response.url.startswith("https://"):
                        raise RuntimeError("The BAF library download did not return HTTP 200 over HTTPS.")
                    while chunk := response.read(1024 * 1024):
                        size += len(chunk)
                        if size > 32 * 1024 * 1024 or time.monotonic() > deadline:
                            raise RuntimeError("The BAF library download exceeded its size or time limit.")
                        digest.update(chunk)
                        output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            if digest.hexdigest() != expected_hash:
                raise RuntimeError("BAF library SHA-256 verification failed; nothing was installed.")
            temporary.chmod(0o755 if platform.system() == "Linux" else 0o600)
            # A child process releases Windows DLL locks and isolates loader crashes.
            probe = subprocess.run(
                [sys.executable, "-I", "-B", "-c", "import ctypes, sys; ctypes.CDLL(sys.argv[1])", str(temporary)],
                capture_output=True, text=True, timeout=30,
            )
            if probe.returncode:
                raise RuntimeError(f"BAF library could not load on this host: {probe.stderr.strip()[-1000:]}")
            os.replace(temporary, target)
        except (OSError, RuntimeError, HTTPDownloadError, subprocess.SubprocessError) as exc:
            raise RuntimeError(
                f"Could not install Bruker BAF support: {exc}\n"
                + _baf2sql_manual_instructions(target, url, expected_hash)
            ) from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return get_baf2sql_status()


def resolve_baf2sql_library() -> Optional[Path]:
    """Locate Bruker's baf2sql C shared library (Linux x86_64 .so or Windows .dll)."""
    env_lib = (os.environ.get("HXSCOPE_BAF2SQL_LIB") or "").strip()
    if env_lib:
        p = Path(env_lib).expanduser()
        if p.is_file():
            return p

    sys_name = platform.system()
    if sys_name == "Darwin":
        return None

    lib_names = ("baf2sql_c.dll",) if sys_name == "Windows" else ("libbaf2sql_c.so", "libbaf2sql_c.so.2")

    # 1. Check installed pyBaf2Sql package (bundles Bruker shared library in site-packages/Baf2Sql)
    spec = importlib.util.find_spec("pyBaf2Sql")
    if spec is not None and spec.origin:
        pkg_dir = Path(spec.origin).resolve().parent
        for search_root in (pkg_dir, pkg_dir.parent / "Baf2Sql"):
            if search_root.is_dir():
                for lname in lib_names:
                    for cand in search_root.rglob(lname):
                        if cand.is_file():
                            return cand

    # 2. Check user HXScope library cache (~/.hxscope/lib)
    user_lib_dir = Path.home() / ".hxscope" / "lib"
    for lname in lib_names:
        cand = user_lib_dir / lname
        if cand.is_file():
            return cand

    # 3. Check ProteoWizard Windows install directory or system library loader
    if sys_name == "Windows":
        for root in (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ProteoWizard",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Apps" / "ProteoWizard",
        ):
            if root.is_dir():
                for cand in root.rglob("baf2sql_c.dll"):
                    if cand.is_file():
                        return cand
    else:
        found = ctypes.util.find_library("baf2sql_c")
        if found:
            fp = Path(found)
            if fp.is_file():
                return fp

    return None


def resolve_msconvert_binary() -> Optional[Path]:
    """Locate an already-installed ProteoWizard msconvert executable (never bundled)."""
    env_bin = (os.environ.get("HXSCOPE_MSCONVERT") or "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file():
            return p

    which = shutil.which("msconvert")
    if which:
        return Path(which)

    if platform.system() == "Windows":
        for root in (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ProteoWizard",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Apps" / "ProteoWizard",
        ):
            if root.is_dir():
                for cand in sorted(root.rglob("msconvert.exe"), reverse=True):
                    if cand.is_file():
                        return cand
    return None


def _baf_unavailable_message(path: Path) -> str:
    sys_name = platform.system()
    if sys_name == "Darwin":
        return (
            f"Bruker Q-TOF BAF folder ({path.name}) cannot be decoded natively on macOS "
            "because Bruker only provides baf2sql libraries for Linux (x86_64) and Windows. "
            "Use HXScope Remote SSH on a Linux x86_64 server and choose Install Bruker BAF Support, or convert "
            "to profile .mzML on Windows/Linux with ProteoWizard msconvert."
        )
    return (
        f"Bruker Q-TOF BAF folder ({path.name}) requires either Bruker's baf2sql library "
        "(choose Install Bruker BAF Support in MS Runs, run hxscope install-baf2sql, or set "
        "HXSCOPE_BAF2SQL_LIB) or ProteoWizard msconvert on PATH / HXSCOPE_MSCONVERT."
    )


def check_ms_path_readable(path: str | Path) -> None:
    """Validate that *path* is a supported MS format and its reader backend is available."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"MS acquisition not found: {p}")
    info = detect_ms_format(p)
    if not info.supported:
        if info.format_id == "waters_raw":
            raise ValueError(
                f"Waters .raw directory ({p.name}) is not yet supported directly; "
                "convert it to profile .mzML with ProteoWizard msconvert."
            )
        raise ValueError(
            f"Unsupported MS format {p.suffix!r} for {p.name}; "
            "supported formats are .mzML, .mzXML, Thermo .raw, Bruker .d, and Agilent .d."
        )
    if info.format_id == "bruker_baf":
        if resolve_baf2sql_library() is None and resolve_msconvert_binary() is None:
            raise RuntimeError(_baf_unavailable_message(p))


def _load_baf2sql_cdll(lib_path: Path) -> ctypes.CDLL:
    dll = ctypes.CDLL(str(lib_path))

    dll.baf2sql_get_sqlite_cache_filename_v2.argtypes = [
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    dll.baf2sql_get_sqlite_cache_filename_v2.restype = ctypes.c_uint32

    dll.baf2sql_array_open_storage.argtypes = [ctypes.c_int, ctypes.c_char_p]
    dll.baf2sql_array_open_storage.restype = ctypes.c_uint64

    dll.baf2sql_array_close_storage.argtypes = [ctypes.c_uint64]
    dll.baf2sql_array_close_storage.restype = None

    dll.baf2sql_array_get_num_elements.argtypes = [
        ctypes.c_uint64,
        ctypes.c_uint64,
        ctypes.POINTER(ctypes.c_uint64),
    ]
    dll.baf2sql_array_get_num_elements.restype = ctypes.c_int

    dll.baf2sql_array_read_double.argtypes = [
        ctypes.c_uint64,
        ctypes.c_uint64,
        ctypes.POINTER(ctypes.c_double),
    ]
    dll.baf2sql_array_read_double.restype = ctypes.c_int

    dll.baf2sql_array_read_float.argtypes = [
        ctypes.c_uint64,
        ctypes.c_uint64,
        ctypes.POINTER(ctypes.c_float),
    ]
    dll.baf2sql_array_read_float.restype = ctypes.c_int

    dll.baf2sql_get_last_error_string.argtypes = [ctypes.c_char_p, ctypes.c_uint32]
    dll.baf2sql_get_last_error_string.restype = ctypes.c_uint32
    return dll


def _baf2sql_last_error(dll: ctypes.CDLL) -> str:
    n = dll.baf2sql_get_last_error_string(None, 0)
    if n <= 1:
        return "unknown baf2sql error"
    buf = ctypes.create_string_buffer(n)
    dll.baf2sql_get_last_error_string(buf, n)
    return buf.value.decode("utf-8", errors="replace")


def _baf2sql_read_double_array(dll: ctypes.CDLL, handle: int, arr_id: int) -> np.ndarray:
    n_elem = ctypes.c_uint64(0)
    rc = dll.baf2sql_array_get_num_elements(handle, int(arr_id), ctypes.byref(n_elem))
    if rc == 0:
        raise RuntimeError(f"baf2sql_array_get_num_elements failed: {_baf2sql_last_error(dll)}")
    count = int(n_elem.value)
    if count <= 0:
        return np.empty(0, dtype=np.float64)
    arr = np.empty(count, dtype=np.float64)
    ptr = arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double))
    rc = dll.baf2sql_array_read_double(handle, int(arr_id), ptr)
    if rc == 0:
        raise RuntimeError(f"baf2sql_array_read_double failed: {_baf2sql_last_error(dll)}")
    return arr


def _baf2sql_read_float_array(dll: ctypes.CDLL, handle: int, arr_id: int) -> np.ndarray:
    n_elem = ctypes.c_uint64(0)
    rc = dll.baf2sql_array_get_num_elements(handle, int(arr_id), ctypes.byref(n_elem))
    if rc == 0:
        raise RuntimeError(f"baf2sql_array_get_num_elements failed: {_baf2sql_last_error(dll)}")
    count = int(n_elem.value)
    if count <= 0:
        return np.empty(0, dtype=np.float32)
    arr = np.empty(count, dtype=np.float32)
    ptr = arr.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
    rc = dll.baf2sql_array_read_float(handle, int(arr_id), ptr)
    if rc == 0:
        raise RuntimeError(f"baf2sql_array_read_float failed: {_baf2sql_last_error(dll)}")
    return arr


def _ensure_baf_sqlite_cache(dll: ctypes.CDLL, baf_file: Path) -> Path:
    existing = baf_file.parent / "analysis.sqlite"
    if existing.is_file() and existing.stat().st_size > 0:
        return existing
    baf_bytes = str(baf_file).encode("utf-8")
    n = dll.baf2sql_get_sqlite_cache_filename_v2(None, 0, baf_bytes, 0)
    if n == 0:
        raise RuntimeError(
            f"baf2sql_get_sqlite_cache_filename_v2 failed: {_baf2sql_last_error(dll)}"
        )
    buf = ctypes.create_string_buffer(n)
    dll.baf2sql_get_sqlite_cache_filename_v2(buf, n, baf_bytes, 0)
    return Path(buf.value.decode("utf-8"))


def _iter_bruker_baf_via_library(
    path: Path,
    lib_path: Path,
    ms_levels: tuple[int, ...],
    load_arrays_for_ms2: bool,
    rt_bounds: Optional[tuple[float, float]],
    mz_bounds: Optional[tuple[float, float]] = None,
) -> Iterator[ScanRecord]:
    from hxscope.io.ms_reader import ScanRecord

    baf_file = path / "analysis.baf"
    dll = _load_baf2sql_cdll(lib_path)
    sqlite_path = _ensure_baf_sqlite_cache(dll, baf_file)

    handle = dll.baf2sql_array_open_storage(0, str(baf_file).encode("utf-8"))
    if handle == 0:
        raise RuntimeError(
            f"baf2sql_array_open_storage failed for {baf_file}: {_baf2sql_last_error(dll)}"
        )

    level_set = set(ms_levels)
    try:
        con = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
        try:
            # Map MS2 precursor m/z (Steps.Mass) and charge (PerSpectrumVariables)
            step_mass: dict[int, float] = {}
            if 2 in level_set:
                try:
                    for tgt, mass in con.execute(
                        "SELECT TargetSpectrum, Mass FROM Steps WHERE Number = 0 AND Mass IS NOT NULL"
                    ):
                        step_mass[int(tgt)] = float(mass)
                except sqlite3.Error:
                    pass

            prec_charge: dict[int, int] = {}
            iso_mass_var: dict[int, float] = {}
            if 2 in level_set:
                try:
                    var_map = {
                        str(pname): int(vid)
                        for vid, pname in con.execute(
                            "SELECT Variable, PermanentName FROM SupportedVariables"
                        )
                    }
                    chg_vid = var_map.get("MSMS_PreCursorChargeState")
                    if chg_vid is not None:
                        for spec_id, val in con.execute(
                            "SELECT Spectrum, Value FROM PerSpectrumVariables WHERE Variable = ?",
                            (chg_vid,),
                        ):
                            iv = int(round(float(val)))
                            if iv > 0:
                                prec_charge[int(spec_id)] = iv
                    iso_vid = var_map.get("MSMS_IsolationMass_Act")
                    if iso_vid is not None:
                        for spec_id, val in con.execute(
                            "SELECT Spectrum, Value FROM PerSpectrumVariables WHERE Variable = ?",
                            (iso_vid,),
                        ):
                            fv = float(val)
                            if fv > 0:
                                iso_mass_var[int(spec_id)] = fv
                except sqlite3.Error:
                    pass

            where_clauses: list[str] = []
            params: list[object] = []
            if rt_bounds is not None:
                where_clauses.append("s.Rt >= ? AND s.Rt <= ?")
                params.extend([float(rt_bounds[0]) * 60.0, float(rt_bounds[1]) * 60.0])
            if level_set == {1}:
                where_clauses.append("COALESCE(a.MsLevel, 0) = 0")

            sql = (
                "SELECT s.Id, s.Rt, COALESCE(a.MsLevel, 0), "
                "s.ProfileMzId, s.ProfileIntensityId, s.LineMzId, s.LineIntensityId "
                "FROM Spectra s "
                "LEFT JOIN AcquisitionKeys a ON s.AcquisitionKey = a.Id "
            )
            if where_clauses:
                sql += "WHERE " + " AND ".join(where_clauses) + " "
            sql += "ORDER BY s.Rt ASC, s.Id ASC"

            rows = con.execute(sql, params).fetchall()
        finally:
            con.close()

        for spec_id, rt_sec, raw_ms_level, prof_mz_id, prof_int_id, line_mz_id, line_int_id in rows:
            ms_level = int(raw_ms_level) + 1
            if ms_level not in level_set:
                continue
            rt_min = float(rt_sec) / 60.0
            sid = int(spec_id)

            prec_mz = None
            prec_z = None
            if ms_level >= 2:
                prec_mz = step_mass.get(sid) or iso_mass_var.get(sid)
                prec_z = prec_charge.get(sid)
                if not load_arrays_for_ms2:
                    yield ScanRecord(
                        scan_num=sid,
                        ms_level=ms_level,
                        rt_min=rt_min,
                        mz=np.empty(0, dtype=np.float64),
                        intensity=np.empty(0, dtype=np.float32),
                        is_centroided=(prof_mz_id is None),
                        precursor_mz=prec_mz,
                        precursor_charge=prec_z,
                    )
                    continue

            if prof_mz_id is not None and prof_int_id is not None:
                raw_mz = _baf2sql_read_double_array(dll, handle, int(prof_mz_id))
                raw_int = _baf2sql_read_float_array(dll, handle, int(prof_int_id))
                mz_arr, int_arr = _clean_spectrum_arrays(raw_mz, raw_int, mz_bounds=mz_bounds)
                is_cent = False
            elif line_mz_id is not None and line_int_id is not None:
                raw_mz = _baf2sql_read_double_array(dll, handle, int(line_mz_id))
                raw_int = _baf2sql_read_float_array(dll, handle, int(line_int_id))
                mz_arr, int_arr = _clean_spectrum_arrays(raw_mz, raw_int, mz_bounds=mz_bounds)
                is_cent = True
            else:
                mz_arr = np.empty(0, dtype=np.float64)
                int_arr = np.empty(0, dtype=np.float32)
                is_cent = True

            yield ScanRecord(
                scan_num=sid,
                ms_level=ms_level,
                rt_min=rt_min,
                mz=mz_arr,
                intensity=int_arr,
                is_centroided=is_cent,
                precursor_mz=prec_mz,
                precursor_charge=prec_z,
            )
    finally:
        dll.baf2sql_array_close_storage(handle)


def _iter_via_msconvert(
    path: Path,
    msconvert_bin: Path,
    ms_levels: tuple[int, ...],
    load_arrays_for_ms2: bool,
    rt_bounds: Optional[tuple[float, float]],
    mz_bounds: Optional[tuple[float, float]] = None,
) -> Iterator[ScanRecord]:
    """Fallback: invoke an already-installed msconvert preserving MS1 profile spectra."""
    from hxscope.io.ms_reader import iter_scans

    with tempfile.TemporaryDirectory(prefix="hxscope_msconvert_") as tmpdir:
        out_dir = Path(tmpdir)
        cmd = [
            str(msconvert_bin),
            str(path),
            "--mzML",
            "--64",
            "--zlib",
            "--simAsSpectra",
        ]
        if set(ms_levels) == {1}:
            cmd.extend(["--filter", "msLevel 1-1"])
        if rt_bounds is not None:
            lo_s = max(0.0, float(rt_bounds[0]) * 60.0)
            hi_s = max(lo_s + 0.1, float(rt_bounds[1]) * 60.0)
            cmd.extend(["--filter", f"scanTime [{lo_s:.3f},{hi_s:.3f}]"])
        cmd.extend(["-o", str(out_dir)])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "")[-800:]
            raise RuntimeError(f"msconvert failed for {path.name} (exit {proc.returncode}): {tail}")
        mzmls = sorted(out_dir.glob("*.mzML"))
        if not mzmls:
            raise RuntimeError(f"msconvert produced no .mzML output for {path.name}")
        yield from iter_scans(
            mzmls[0],
            ms_levels=ms_levels,
            load_arrays_for_ms2=load_arrays_for_ms2,
            rt_bounds=rt_bounds,
            mz_bounds=mz_bounds,
        )


def iter_bruker_baf_scans(
    path: Path,
    ms_levels: tuple[int, ...] = (1, 2),
    load_arrays_for_ms2: bool = False,
    rt_bounds: Optional[tuple[float, float]] = None,
    mz_bounds: Optional[tuple[float, float]] = None,
) -> Iterator[ScanRecord]:
    """Stream scans from a Bruker Q-TOF .d bundle (analysis.baf)."""
    lib_path = resolve_baf2sql_library()
    if lib_path is not None:
        yield from _iter_bruker_baf_via_library(
            path,
            lib_path=lib_path,
            ms_levels=ms_levels,
            load_arrays_for_ms2=load_arrays_for_ms2,
            rt_bounds=rt_bounds,
            mz_bounds=mz_bounds,
        )
        return

    msconvert_bin = resolve_msconvert_binary()
    if msconvert_bin is not None:
        yield from _iter_via_msconvert(
            path,
            msconvert_bin=msconvert_bin,
            ms_levels=ms_levels,
            load_arrays_for_ms2=load_arrays_for_ms2,
            rt_bounds=rt_bounds,
            mz_bounds=mz_bounds,
        )
        return

    raise RuntimeError(_baf_unavailable_message(path))
