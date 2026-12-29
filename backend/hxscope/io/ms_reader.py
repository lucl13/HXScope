"""Unified streaming & indexed fast-path reader for .mzXML, .mzML, .raw, and .d files."""

from __future__ import annotations

import base64
import re
import zlib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Iterator, Optional

import numpy as np

_INDEX_OFFSET_RE = re.compile(rb"<indexOffset>(\d+)</indexOffset>")
_OFFSET_ENTRY_RE = re.compile(rb'<offset\s+id="(\d+)">(\d+)</offset>')
_SCAN_NUM_RE = re.compile(rb'num="(\d+)"')
_MS_LEVEL_RE = re.compile(rb'msLevel="(\d+)"')
_CENTROIDED_RE = re.compile(rb'centroided="(\d+)"')
_RT_PT_RE = re.compile(rb'retentionTime="PT([0-9.eE+-]+)([SMHsmh])"')
_PREC_TAG_RE = re.compile(rb"<precursorMz([^>]*)>([0-9.eE+-]+)</precursorMz>")
_PREC_CHG_RE = re.compile(rb'precursorCharge="(\d+)"')
_PEAKS_RE = re.compile(rb"<peaks([^>]*)>([^<]*)</peaks>")
_PRECISION_RE = re.compile(rb'precision="(\d+)"')
_COMP_RE = re.compile(rb'compressionType="([^"]+)"')
_BYTEORDER_RE = re.compile(rb'byteOrder="([^"]+)"')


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
    unit = getattr(rt, "unit_info", None)
    val = float(rt)
    if unit and "second" in str(unit).lower():
        return val / 60.0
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
    return float(np.median(pos)) > 0.015


def _parse_rt_pt_bytes(chunk: bytes) -> float:
    m = _RT_PT_RE.search(chunk)
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2).upper()
    if unit == b"S":
        return val / 60.0
    if unit == b"H":
        return val * 60.0
    return val


def _read_mzxml_scan_index(path: Path) -> Optional[list[tuple[int, int]]]:
    """Read ProteoWizard `<indexOffset>` scan byte-offset table if present."""
    size = path.stat().st_size
    if size < 256:
        return None
    with open(path, "rb") as fh:
        fh.seek(max(0, size - 4096))
        tail = fh.read()
        m = _INDEX_OFFSET_RE.search(tail)
        if not m:
            return None
        idx_offset = int(m.group(1))
        if idx_offset <= 0 or idx_offset >= size:
            return None
        fh.seek(idx_offset)
        idx_blob = fh.read()

    offsets = [(int(em.group(1)), int(em.group(2))) for em in _OFFSET_ENTRY_RE.finditer(idx_blob)]
    return offsets if offsets else None


def _decode_peaks_bytes(attrs: bytes, b64_payload: bytes) -> tuple[np.ndarray, np.ndarray]:
    if not b64_payload:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float32)

    raw = base64.b64decode(b64_payload)
    cm = _COMP_RE.search(attrs)
    comp = cm.group(1).lower() if cm else b"none"
    if comp == b"zlib":
        raw = zlib.decompress(raw)

    pm = _PRECISION_RE.search(attrs)
    prec = int(pm.group(1)) if pm else 32
    bm = _BYTEORDER_RE.search(attrs)
    endian = ">" if (not bm or bm.group(1).lower() == b"network") else "<"
    dtype = np.dtype(f"{endian}f8" if prec == 64 else f"{endian}f4")

    arr = np.frombuffer(raw, dtype=dtype)
    if len(arr) < 2:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float32)

    mz = np.asarray(arr[0::2], dtype=np.float64)
    inten = np.asarray(arr[1::2], dtype=np.float32)

    if len(inten) > 0:
        pos = inten > 0
        if not np.all(pos):
            mz = mz[pos]
            inten = inten[pos]
    if len(mz) > 1 and not np.all(mz[:-1] <= mz[1:]):
        order = np.argsort(mz)
        mz = mz[order]
        inten = inten[order]
    return mz, inten


def _iter_mzxml_indexed(
    path: Path,
    offsets: list[tuple[int, int]],
    ms_levels: tuple[int, ...],
    load_arrays_for_ms2: bool,
    rt_bounds: Optional[tuple[float, float]],
) -> Iterator[ScanRecord]:
    """Ultra-fast indexed mzXML scan iterator skipping out-of-window & MS2 peak payloads."""
    level_set = set(ms_levels)
    file_size = path.stat().st_size
    n_scans = len(offsets)

    with open(path, "rb") as fh:
        for i, (scan_id, start_off) in enumerate(offsets):
            next_off = offsets[i + 1][1] if (i + 1 < n_scans) else file_size
            fh.seek(start_off)
            header = fh.read(min(1024, max(0, next_off - start_off)))

            lm = _MS_LEVEL_RE.search(header)
            ms_level = int(lm.group(1)) if lm else 1
            if ms_level not in level_set:
                continue

            rt_min = _parse_rt_pt_bytes(header)
            # Fast early break / skip when RT bounds are provided!
            if rt_bounds is not None:
                lo_rt, hi_rt = rt_bounds
                if rt_min < lo_rt:
                    continue
                if rt_min > hi_rt:
                    # Acquisitions are monotonically ordered by RT; stop reading rest of file
                    break

            nm = _SCAN_NUM_RE.search(header)
            scan_num = int(nm.group(1)) if nm else scan_id
            cm = _CENTROIDED_RE.search(header)
            meta_centroid = bool(int(cm.group(1))) if cm else None

            prec_mz: Optional[float] = None
            prec_z: Optional[int] = None
            if ms_level >= 2:
                pm = _PREC_TAG_RE.search(header)
                if pm:
                    prec_mz = float(pm.group(2))
                    zm = _PREC_CHG_RE.search(pm.group(1))
                    if zm:
                        prec_z = int(zm.group(1))
                if not load_arrays_for_ms2:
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

            # Read full scan element bytes and decode peaks
            span_len = max(0, next_off - start_off)
            fh.seek(start_off)
            scan_bytes = fh.read(span_len)
            pk_m = _PEAKS_RE.search(scan_bytes)
            if pk_m:
                mz_arr, int_arr = _decode_peaks_bytes(pk_m.group(1), pk_m.group(2))
            else:
                mz_arr = np.empty(0, dtype=np.float64)
                int_arr = np.empty(0, dtype=np.float32)

            yield ScanRecord(
                scan_num=scan_num,
                ms_level=ms_level,
                rt_min=rt_min,
                mz=mz_arr,
                intensity=int_arr,
                is_centroided=_infer_centroided(mz_arr, meta_centroid),
                precursor_mz=prec_mz,
                precursor_charge=prec_z,
            )


@cache
def _ms_vocabulary():
    """Use the PSI-MS snapshot bundled with psims for offline analysis."""
    from psims.controlled_vocabulary import OBOCache

    return OBOCache(enabled=False, use_remote=False).load("http://purl.obolibrary.org/obo/ms/psi-ms.obo")


def iter_scans(
    path: str | Path,
    ms_levels: tuple[int, ...] = (1, 2),
    load_arrays_for_ms2: bool = False,
    rt_bounds: Optional[tuple[float, float]] = None,
) -> Iterator[ScanRecord]:
    """Stream scans from a .mzXML, .mzML, Thermo .raw, Bruker .d, or Agilent .d acquisition.

    Uses an O(1) indexed fast-path for ProteoWizard `.mzXML` files with `<indexOffset>`,
    skipping MS2 peak payloads and out-of-window scans with zero disk decompression.
    """
    from hxscope.io.vendor_readers import (
        detect_ms_format,
        iter_agilent_d_scans,
        iter_bruker_baf_scans,
        iter_bruker_tdf_scans,
        iter_thermo_raw_scans,
    )

    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"MS file not found: {p}")

    info = detect_ms_format(p)
    if info.format_id == "thermo_raw":
        yield from iter_thermo_raw_scans(
            p,
            ms_levels=ms_levels,
            load_arrays_for_ms2=load_arrays_for_ms2,
            rt_bounds=rt_bounds,
        )
        return
    if info.format_id == "bruker_tdf":
        yield from iter_bruker_tdf_scans(
            p,
            ms_levels=ms_levels,
            load_arrays_for_ms2=load_arrays_for_ms2,
            rt_bounds=rt_bounds,
        )
        return
    if info.format_id == "bruker_baf":
        yield from iter_bruker_baf_scans(
            p,
            ms_levels=ms_levels,
            load_arrays_for_ms2=load_arrays_for_ms2,
            rt_bounds=rt_bounds,
        )
        return
    if info.format_id == "agilent_d":
        yield from iter_agilent_d_scans(
            p,
            ms_levels=ms_levels,
            load_arrays_for_ms2=load_arrays_for_ms2,
            rt_bounds=rt_bounds,
        )
        return

    if info.format_id == "mzxml":
        offsets = _read_mzxml_scan_index(p)
        if offsets is not None:
            yield from _iter_mzxml_indexed(
                p,
                offsets=offsets,
                ms_levels=ms_levels,
                load_arrays_for_ms2=load_arrays_for_ms2,
                rt_bounds=rt_bounds,
            )
            return
        from pyteomics import mzxml

        reader_cm = mzxml.read(str(p), use_index=False)
        is_mzml = False
    elif info.format_id == "mzml":
        from pyteomics import mzml

        reader_cm = mzml.MzML(str(p), use_index=False, cv=_ms_vocabulary())
        is_mzml = True
    else:
        raise ValueError(
            f"Unsupported MS format {p.suffix!r} for {p.name}; "
            "supported formats are .mzML, .mzXML, Thermo .raw, Bruker .d, and Agilent .d."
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
                if rt_bounds is not None:
                    if rt_min < rt_bounds[0]:
                        continue
                    if rt_min > rt_bounds[1]:
                        break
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
                if rt_bounds is not None:
                    if rt_min < rt_bounds[0]:
                        continue
                    if rt_min > rt_bounds[1]:
                        break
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

    from hxscope.io.vendor_readers import detect_ms_format

    is_cent = sum(centroid_votes) >= (len(centroid_votes) / 2.0) if centroid_votes else True
    return MSFileSummary(
        path=str(p.resolve()),
        format=detect_ms_format(p).format_id,
        ms1_count=ms1_count,
        ms2_count=ms2_count,
        rt_min_start=rt_min,
        rt_min_end=rt_max,
        is_centroided=is_cent,
    )
