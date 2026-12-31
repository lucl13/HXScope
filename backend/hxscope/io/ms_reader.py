"""Unified streaming & indexed fast-path reader for .mzXML, .mzML, .raw, and .d files."""

from __future__ import annotations

import atexit
import binascii
import io
import multiprocessing as mp
import os
import re
import threading
import zlib
from bisect import bisect_left
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from functools import cache, lru_cache
from pathlib import Path
from typing import BinaryIO, Iterator, Optional

import numpy as np

_INDEX_OFFSET_RE = re.compile(rb"<index(?:List)?Offset>\s*(\d{1,20})\s*</index(?:List)?Offset>")
_INDEX_RE = re.compile(rb"""<index\s+name=["'](scan|spectrum)["'][^>]*>(.*?)</index>""", re.S)
_OFFSET_ENTRY_RE = re.compile(rb"<offset\s+[^>]+>\s*(\d{1,20})\s*</offset>")
_MZML_MS_LEVEL_RE = re.compile(rb"""<cvParam\s+[^>]*\baccession=["']MS:1000511["'][^>]*>""")
_MZML_TIME_RE = re.compile(rb"""<cvParam\s+[^>]*\baccession=["']MS:1000016["'][^>]*>""")
_MZML_PREC_MZ_RE = re.compile(rb"""<cvParam\s+[^>]*\baccession=["']MS:1000744["'][^>]*>""")
_MZML_PREC_CHG_RE = re.compile(rb"""<cvParam\s+[^>]*\baccession=["']MS:1000041["'][^>]*>""")
_MZML_VALUE_RE = re.compile(rb"""\bvalue=["']([^"']+)["']""")
_MZML_UNIT_SEC_RE = re.compile(
    rb"""(?:unitName=["']seconds?["']|unitAccession=["']UO:0000010["'])""", re.I
)
_MZML_UNIT_MIN_RE = re.compile(
    rb"""(?:unitName=["']minutes?["']|unitAccession=["']UO:0000031["'])""", re.I
)
_MZML_PG_RE = re.compile(
    rb"""<referenceableParamGroup\s+[^>]*\bid=["']([^"']+)["'][^>]*>(.*?)</referenceableParamGroup>""",
    re.S,
)
_MZML_PG_REF_RE = re.compile(
    rb"""<referenceableParamGroupRef\s+[^>]*\bref=["']([^"']+)["'][^>]*/?>"""
)
_MZML_BDA_RE = re.compile(rb"<binaryDataArray\b[^>]*>(.*?)</binaryDataArray>", re.S)
_MZML_BIN_RE = re.compile(rb"<binary\b[^>]*>(.*?)</binary>", re.S)
_MZML_DEFAULT_LEN_RE = re.compile(rb"""\bdefaultArrayLength=["'](\d+)["']""")
_MZML_NUMPRESS_RE = re.compile(rb"""\baccession=["']MS:100(?:2312|2313|2314|2746|2747|2748)["']""")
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


def _scan_offsets(path: Path, mzml: bool) -> tuple[int, ...]:
    stat = path.stat()
    return _cached_offsets(path.resolve(), mzml, stat.st_size, stat.st_mtime_ns, stat.st_ino)


@lru_cache(maxsize=8)
def _cached_offsets(
    path: Path, mzml: bool, size: int, mtime_ns: int, inode: int
) -> tuple[int, ...]:
    """Cache embedded scan offsets by file revision, without creating sidecar files."""
    with path.open("rb") as fh:
        fh.seek(max(0, size - 4096))
        pointer = _INDEX_OFFSET_RE.search(fh.read())
        if not pointer:
            return ()
        start = int(pointer[1])
        if not 0 < start < size or size - start > 128 * 1024 * 1024:
            return ()
        fh.seek(start)
        kind = b"spectrum" if mzml else b"scan"
        block = next((m[2] for m in _INDEX_RE.finditer(fh.read()) if m[1] == kind), None)
        if not block:
            return ()
        offsets = tuple(int(m[1]) for m in _OFFSET_ENTRY_RE.finditer(block))
        if not offsets or len(offsets) != block.count(b"<offset"):
            return ()
        if offsets[0] <= 0 or offsets[-1] >= start:
            return ()
        if any(a >= b for a, b in zip(offsets, offsets[1:])):
            return ()
        fh.seek(0)
        prefix = fh.read(min(offsets[0], 1024 * 1024))
        count = re.search(
            rb"""<spectrumList\b[^>]*\bcount=["'](\d+)["']""" if mzml
            else rb"""<msRun\b[^>]*\bscanCount=["'](\d+)["']""", prefix
        )
        if count and int(count[1]) != len(offsets):
            return ()
        fh.seek(offsets[0])
        if not re.match(rb"<" + kind + rb"\s", fh.read(128).lstrip()):
            return ()
        return offsets


def _parse_mzml_rt_bytes(chunk: bytes) -> float:
    tag = _MZML_TIME_RE.search(chunk)
    value = _MZML_VALUE_RE.search(tag[0]) if tag else None
    if value is None:
        raise ValueError("Missing MS:1000016 retention time")
    rt = float(value[1])
    if _MZML_UNIT_SEC_RE.search(tag[0]):
        rt /= 60.0
    elif not _MZML_UNIT_MIN_RE.search(tag[0]):
        raise ValueError("Unsupported mzML RT unit")
    if not np.isfinite(rt):
        raise ValueError("Non-finite mzML RT")
    return rt


def _first_scan(fh: BinaryIO, offsets: tuple[int, ...], lo: float, mzml: bool) -> int:
    """Find the first inclusive RT in acquisition order using header-only probes."""
    if lo <= 0:
        return 0

    def probe(i: int) -> float:
        start = offsets[i]
        limit = offsets[i + 1] - start if i + 1 < len(offsets) else 8192
        fh.seek(start)
        header = fh.read(min(8192 if mzml else 1024, limit)).lstrip()
        if mzml:
            if not re.match(rb"<spectrum\s", header):
                raise ValueError
            rt = _parse_mzml_rt_bytes(header)
        else:
            if not re.match(rb"<scan\s", header) or not _RT_PT_RE.search(header):
                raise ValueError
            rt = _parse_rt_pt_bytes(header)
        if not np.isfinite(rt):
            raise ValueError
        return rt

    try:
        return bisect_left(range(len(offsets)), lo, key=probe)
    except ValueError:
        # Unusual headers still work through the sequential reader.
        return 0


class _MzMLFastPathFallback(Exception):
    """Raised when an mzML spectrum requires Pyteomics (e.g. MS-Numpress compression)."""


def _read_mzml_param_groups(fh: BinaryIO, first_offset: int) -> dict[bytes, bytes]:
    fh.seek(0)
    prefix = fh.read(min(first_offset, 1024 * 1024))
    if b"<referenceableParamGroup" not in prefix:
        return {}
    return {m[1]: m[2] for m in _MZML_PG_RE.finditer(prefix)}


def _expand_mzml_params(chunk: bytes, param_groups: dict[bytes, bytes]) -> bytes:
    if not param_groups or b"referenceableParamGroupRef" not in chunk:
        return chunk
    extras = [
        param_groups[m[1]]
        for m in _MZML_PG_REF_RE.finditer(chunk)
        if m[1] in param_groups
    ]
    return chunk + b"".join(extras) if extras else chunk


def _decode_mzml_binary_array_early(
    block: bytes,
    param_groups: dict[bytes, bytes],
    *,
    mz_bounds: Optional[tuple[float, float]] = None,
    max_items: Optional[int] = None,
) -> tuple[Optional[str], np.ndarray, Optional[tuple[int, int]]]:
    """Decode one <binaryDataArray> with optional streaming early-stop for mz_bounds / max_items."""
    bin_m = _MZML_BIN_RE.search(block)
    meta = block[: bin_m.start()] if bin_m else block
    meta = _expand_mzml_params(meta, param_groups)

    if b"MS:1000514" in meta:
        kind: Optional[str] = "mz"
    elif b"MS:1000515" in meta:
        kind = "intensity"
    else:
        return None, np.empty(0, dtype=np.float64), None

    if _MZML_NUMPRESS_RE.search(meta):
        raise _MzMLFastPathFallback("MS-Numpress compression")

    if b"MS:1000523" in meta:
        dtype = np.dtype("<f8")
    elif b"MS:1000521" in meta:
        dtype = np.dtype("<f4")
    else:
        raise _MzMLFastPathFallback("Unsupported mzML binary precision")

    if b"MS:1000574" in meta:
        compressed = True
    elif b"MS:1000576" in meta:
        compressed = False
    else:
        raise _MzMLFastPathFallback("Unsupported mzML compression")

    if bin_m is None:
        return kind, np.empty(0, dtype=dtype), None
    payload = memoryview(block)[bin_m.start(1) : bin_m.end(1)]
    if not payload:
        return kind, np.empty(0, dtype=dtype), None

    # Streaming early-stop path for large mzML arrays when bounded by m/z or item count
    itemsize = dtype.itemsize
    if len(payload) >= 131072 and ((kind == "mz" and mz_bounds is not None) or (kind == "intensity" and max_items is not None)):
        d = zlib.decompressobj() if compressed else None
        step = 262144
        pos = 0
        n_pay = len(payload)
        rem_b64 = b""
        leftover = b""
        chunks: list[np.ndarray] = []
        total_items = 0
        first_idx: Optional[int] = None
        last_idx = 0
        mz_lo = mz_bounds[0] if mz_bounds else 0.0
        mz_hi = mz_bounds[1] if mz_bounds else 0.0
        monotonic = True
        prev_last_mz = float("-inf")

        while pos < n_pay:
            raw_slice = bytes(payload[pos : pos + step])
            pos += step
            if b"\n" in raw_slice or b"\r" in raw_slice or b" " in raw_slice:
                raw_slice = b"".join(raw_slice.split())
            if rem_b64:
                raw_slice = rem_b64 + raw_slice
                rem_b64 = b""
            r4 = len(raw_slice) % 4
            if r4 and pos < n_pay:
                rem_b64 = raw_slice[-r4:]
                raw_slice = raw_slice[:-r4]
            if not raw_slice:
                continue
            dec_b64 = binascii.a2b_base64(raw_slice)
            out = d.decompress(dec_b64) if d is not None else dec_b64
            if not out:
                continue
            if leftover:
                out = leftover + out
                leftover = b""
            rem = len(out) % itemsize
            if rem:
                leftover = out[-rem:]
                out = out[:-rem]
            if not out:
                continue
            arr = np.frombuffer(out, dtype=dtype)
            c_len = len(arr)
            if kind == "mz" and mz_bounds is not None:
                if float(arr[0]) < prev_last_mz or float(arr[0]) > float(arr[-1]):
                    monotonic = False
                    break
                prev_last_mz = float(arr[-1])
                if float(arr[-1]) >= mz_lo:
                    lo_i = int(np.searchsorted(arr, mz_lo, side="left"))
                    hi_i = int(np.searchsorted(arr, mz_hi, side="right"))
                    if hi_i > lo_i:
                        if first_idx is None:
                            first_idx = total_items + lo_i
                        last_idx = total_items + hi_i
                        chunks.append(np.asarray(arr[lo_i:hi_i], dtype=np.float64))
                total_items += c_len
                if float(arr[-1]) > mz_hi:
                    break
            elif kind == "intensity" and max_items is not None:
                chunks.append(np.asarray(arr, dtype=np.float32))
                total_items += c_len
                if total_items >= max_items:
                    break

        if monotonic:
            if kind == "mz" and mz_bounds is not None:
                out_arr = np.concatenate(chunks) if chunks else np.empty(0, dtype=np.float64)
                idx_span = (first_idx, last_idx) if first_idx is not None else (0, 0)
                return kind, out_arr, idx_span
            if kind == "intensity" and max_items is not None:
                out_arr = np.concatenate(chunks) if chunks else np.empty(0, dtype=np.float32)
                return kind, out_arr, None

    raw = binascii.a2b_base64(payload)
    if compressed and raw:
        raw = zlib.decompress(raw)
    if not raw:
        return kind, np.empty(0, dtype=dtype), None
    return kind, np.frombuffer(raw, dtype=dtype), None


def _decode_mzml_binary_array(block: bytes, param_groups: dict[bytes, bytes]) -> tuple[Optional[str], np.ndarray]:
    """Decode one <binaryDataArray> inner body; returns ('mz'|'intensity'|None, array)."""
    kind, arr, _ = _decode_mzml_binary_array_early(block, param_groups)
    return kind, arr


def _decode_mzml_scan(
    data: bytes,
    param_groups: dict[bytes, bytes],
    scan_num: int,
    ms_level: int,
    rt: float,
    centroid: Optional[bool],
    precursor: Optional[float],
    charge: Optional[int],
    mz_bounds: Optional[tuple[float, float]] = None,
) -> ScanRecord:
    mz_arr: Optional[np.ndarray] = None
    int_arr: Optional[np.ndarray] = None
    idx_span: Optional[tuple[int, int]] = None
    bda_start = data.find(b"<binaryDataArrayList")
    body = data[bda_start:] if bda_start >= 0 else data
    blocks = [m[1] for m in _MZML_BDA_RE.finditer(body)]

    # Decode m/z first when mz_bounds is set so intensity decoding can early-stop at last_idx
    if mz_bounds is not None and len(blocks) >= 2:
        mz_blocks = []
        other_blocks = []
        for blk in blocks:
            if b"MS:1000514" in blk or (param_groups and b"referenceableParamGroupRef" in blk):
                mz_blocks.append(blk)
            else:
                other_blocks.append(blk)
        ordered_blocks = mz_blocks + other_blocks
    else:
        ordered_blocks = blocks

    for blk in ordered_blocks:
        max_items = idx_span[1] if (idx_span is not None and mz_arr is not None) else None
        kind, arr, span = _decode_mzml_binary_array_early(
            blk, param_groups, mz_bounds=mz_bounds, max_items=max_items
        )
        if kind == "mz":
            mz_arr = np.asarray(arr, dtype=np.float64)
            idx_span = span
        elif kind == "intensity":
            if idx_span is not None:
                lo_i, hi_i = idx_span
                int_arr = np.asarray(arr[lo_i:hi_i], dtype=np.float32) if hi_i > lo_i else np.empty(0, dtype=np.float32)
            else:
                int_arr = np.asarray(arr, dtype=np.float32)

    if mz_arr is None or int_arr is None:
        mz_arr = np.empty(0, dtype=np.float64)
        int_arr = np.empty(0, dtype=np.float32)
    else:
        if len(mz_arr) != len(int_arr):
            raise _MzMLFastPathFallback("Mismatched m/z and intensity lengths")
        if len(mz_arr) > 1 and not np.all(mz_arr[:-1] <= mz_arr[1:]):
            order = np.argsort(mz_arr)
            mz_arr = mz_arr[order]
            int_arr = int_arr[order]
        if mz_bounds is not None and idx_span is None and len(mz_arr) > 0:
            lo_i = int(np.searchsorted(mz_arr, mz_bounds[0], side="left"))
            hi_i = int(np.searchsorted(mz_arr, mz_bounds[1], side="right"))
            mz_arr = mz_arr[lo_i:hi_i]
            int_arr = int_arr[lo_i:hi_i]
        if len(int_arr) > 0:
            pos = int_arr > 0
            if not np.all(pos):
                mz_arr = mz_arr[pos]
                int_arr = int_arr[pos]

    return ScanRecord(
        scan_num=scan_num,
        ms_level=ms_level,
        rt_min=rt,
        mz=mz_arr,
        intensity=int_arr,
        is_centroided=_infer_centroided(mz_arr, centroid),
        precursor_mz=precursor,
        precursor_charge=charge,
    )


def _iter_mzml_indexed(
    path: Path,
    offsets: tuple[int, ...],
    ms_levels: tuple[int, ...],
    load_arrays_for_ms2: bool,
    rt_bounds: Optional[tuple[float, float]],
    mz_bounds: Optional[tuple[float, float]] = None,
) -> Iterator[ScanRecord]:
    """Byte-level indexed mzML scan iterator bypassing Pyteomics/lxml and skipping MS2 binaries."""
    level_set = set(ms_levels)
    file_size = path.stat().st_size
    n_scans = len(offsets)

    fallback_from: Optional[int] = None
    with path.open("rb") as fh, ExitStack() as workers:
        param_groups = _read_mzml_param_groups(fh, offsets[0])
        pool = pending = None
        pending_index: Optional[int] = None
        first = _first_scan(fh, offsets, rt_bounds[0], True) if rt_bounds else 0

        for i in range(first, n_scans):
            start_off = offsets[i]
            next_off = offsets[i + 1] if i + 1 < n_scans else file_size
            span_len = max(0, next_off - start_off)
            fh.seek(start_off)
            header = fh.read(min(4096, span_len))

            bda_pos = header.find(b"<binaryDataArrayList")
            if bda_pos >= 0:
                hdr = header[:bda_pos]
            elif len(header) < span_len and b"</spectrum>" not in header:
                fh.seek(start_off)
                header = fh.read(min(32768, span_len))
                bda_pos = header.find(b"<binaryDataArrayList")
                if bda_pos >= 0:
                    hdr = header[:bda_pos]
                else:
                    end_pos = header.find(b"</spectrum>")
                    hdr = header[:end_pos] if end_pos >= 0 else header
            else:
                end_pos = header.find(b"</spectrum>")
                hdr = header[:end_pos] if end_pos >= 0 else header

            hdr_exp = _expand_mzml_params(hdr, param_groups)

            lm = _MZML_MS_LEVEL_RE.search(hdr_exp)
            lv = _MZML_VALUE_RE.search(lm[0]) if lm else None
            ms_level = int(lv[1]) if lv else 1
            if ms_level not in level_set:
                continue

            try:
                rt_min = _parse_mzml_rt_bytes(hdr_exp)
            except ValueError:
                fallback_from = i
                break

            if rt_bounds is not None:
                lo_rt, hi_rt = rt_bounds
                if rt_min < lo_rt:
                    continue
                if rt_min > hi_rt:
                    break

            scan_num = i + 1
            if b"MS:1000127" in hdr_exp:
                meta_centroid: Optional[bool] = True
            elif b"MS:1000128" in hdr_exp:
                meta_centroid = False
            else:
                meta_centroid = None

            prec_mz: Optional[float] = None
            prec_z: Optional[int] = None
            if ms_level >= 2:
                pm = _MZML_PREC_MZ_RE.search(hdr_exp)
                pv = _MZML_VALUE_RE.search(pm[0]) if pm else None
                if pv is not None:
                    prec_mz = float(pv[1])
                zm = _MZML_PREC_CHG_RE.search(hdr_exp)
                zv = _MZML_VALUE_RE.search(zm[0]) if zm else None
                if zv is not None:
                    prec_z = int(zv[1])
                if not load_arrays_for_ms2:
                    if pending is not None:
                        try:
                            yield pending.result()
                        except _MzMLFastPathFallback:
                            fallback_from = pending_index
                            pending = None
                            break
                        pending = None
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

            dl_m = _MZML_DEFAULT_LEN_RE.search(hdr)
            if dl_m and int(dl_m[1]) == 0:
                if pending is not None:
                    try:
                        yield pending.result()
                    except _MzMLFastPathFallback:
                        fallback_from = pending_index
                        pending = None
                        break
                    pending = None
                empty_mz = np.empty(0, dtype=np.float64)
                yield ScanRecord(
                    scan_num=scan_num,
                    ms_level=ms_level,
                    rt_min=rt_min,
                    mz=empty_mz,
                    intensity=np.empty(0, dtype=np.float32),
                    is_centroided=_infer_centroided(empty_mz, meta_centroid),
                    precursor_mz=prec_mz,
                    precursor_charge=prec_z,
                )
                continue

            if len(header) == span_len:
                scan_bytes = header
            else:
                fh.seek(start_off)
                scan_bytes = fh.read(span_len)
            if i == n_scans - 1:
                end_tag = scan_bytes.find(b"</spectrum>")
                if end_tag >= 0:
                    scan_bytes = scan_bytes[: end_tag + len(b"</spectrum>")]

            args = (
                scan_bytes,
                param_groups,
                scan_num,
                ms_level,
                rt_min,
                meta_centroid,
                prec_mz,
                prec_z,
                mz_bounds,
            )
            if pool is None and rt_bounds and ms_levels == (1,) and span_len >= 256 * 1024:
                pool = workers.enter_context(ThreadPoolExecutor(max_workers=2))
            if pool is None:
                try:
                    yield _decode_mzml_scan(*args)
                except _MzMLFastPathFallback:
                    fallback_from = i
                    break
            else:
                current = pool.submit(_decode_mzml_scan, *args)
                if pending is not None:
                    try:
                        yield pending.result()
                    except _MzMLFastPathFallback:
                        fallback_from = pending_index
                        pending = None
                        break
                pending = current
                pending_index = i

        if pending is not None and fallback_from is None:
            try:
                yield pending.result()
            except _MzMLFastPathFallback:
                fallback_from = pending_index

    if fallback_from is not None:
        from pyteomics import mzml

        with _MzMLStream(path, offsets[0], offsets[fallback_from]) as stream:
            with mzml.MzML(stream, use_index=False, cv=_ms_vocabulary()) as reader:
                scan_counter = fallback_from
                for spec in reader:
                    scan_counter += 1
                    ms_level = int(spec.get("ms level", 1))
                    if ms_level not in level_set:
                        continue
                    rt_min = _extract_rt_minutes_mzml(spec)
                    if rt_bounds is not None:
                        if rt_min < rt_bounds[0]:
                            continue
                        if rt_min > rt_bounds[1]:
                            break
                    meta_centroid = None
                    if "centroid spectrum" in spec:
                        meta_centroid = True
                    elif "profile spectrum" in spec:
                        meta_centroid = False
                    prec_mz, prec_z = (
                        _extract_precursor_mzml(spec) if ms_level >= 2 else (None, None)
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
                        scan_num=scan_counter,
                        ms_level=ms_level,
                        rt_min=rt_min,
                        mz=mz_arr,
                        intensity=int_arr,
                        is_centroided=centroided,
                        precursor_mz=prec_mz,
                        precursor_charge=prec_z,
                    )


class _MzMLStream(io.BufferedReader):
    """Keep the mzML header and parameter groups visible to Pyteomics."""

    def __init__(self, path: Path, skip_from: int, resume_at: int):
        super().__init__(io.FileIO(path, "rb"))
        self.skip_from = skip_from
        self.resume_at = resume_at

    def read(self, size: int = -1) -> bytes:
        pos = self.tell()
        if pos <= self.skip_from and (size < 0 or pos + size > self.skip_from):
            prefix = super().read(self.skip_from - pos)
            self.seek(self.resume_at)
            return prefix + super().read(-1 if size < 0 else size - len(prefix))
        return super().read(size)


@contextmanager
def _xml_reader(path: Path, is_mzml: bool, rt_bounds: Optional[tuple[float, float]]):
    if not is_mzml:
        from pyteomics import mzxml

        with mzxml.read(str(path), use_index=False) as reader:
            yield reader, 0
        return

    from pyteomics import mzml

    offsets = _scan_offsets(path, True) if rt_bounds and rt_bounds[0] > 0 else ()
    if offsets and rt_bounds:
        with path.open("rb") as fh:
            first = _first_scan(fh, offsets, rt_bounds[0], True)
        if first == len(offsets):
            yield (), 0
            return
        if first:
            with _MzMLStream(path, offsets[0], offsets[first]) as stream:
                with mzml.MzML(stream, use_index=False, cv=_ms_vocabulary()) as reader:
                    yield reader, first
            return
    with mzml.MzML(str(path), use_index=False, cv=_ms_vocabulary()) as reader:
        yield reader, 0


def _decode_peaks_bytes(attrs: bytes, b64_payload: memoryview) -> tuple[np.ndarray, np.ndarray]:
    if not b64_payload:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float32)

    raw = binascii.a2b_base64(b64_payload)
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


_DECODE_POOL_LOCK = threading.Lock()
_DECODE_POOL: Optional[ProcessPoolExecutor] = None
_DECODE_POOL_WORKERS = 0


def _get_decode_pool() -> Optional[tuple[ProcessPoolExecutor, int]]:
    """Lazily create a reusable spawn ProcessPoolExecutor for large multi-scan decodes."""
    global _DECODE_POOL, _DECODE_POOL_WORKERS
    if mp.current_process().name != "MainProcess":
        return None
    with _DECODE_POOL_LOCK:
        if _DECODE_POOL is not None:
            return _DECODE_POOL, _DECODE_POOL_WORKERS
        nw = min(8, max(2, (os.cpu_count() or 4) // 2))
        try:
            ctx = mp.get_context("spawn")
            pool = ProcessPoolExecutor(max_workers=nw, mp_context=ctx)
        except Exception:
            return None
        _DECODE_POOL = pool
        _DECODE_POOL_WORKERS = nw
        atexit.register(pool.shutdown, wait=False, cancel_futures=True)
        return pool, nw


def _parse_mzxml_peaks_attrs(attrs: bytes) -> tuple[bool, np.dtype]:
    cm = _COMP_RE.search(attrs)
    compressed = (cm.group(1).lower() if cm else b"none") == b"zlib"
    pm = _PRECISION_RE.search(attrs)
    prec = int(pm.group(1)) if pm else 32
    bm = _BYTEORDER_RE.search(attrs)
    endian = ">" if (not bm or bm.group(1).lower() == b"network") else "<"
    return compressed, np.dtype(f"{endian}f8" if prec == 64 else f"{endian}f4")


def _extract_mzxml_peaks_slice(data: bytes) -> Optional[tuple[bytes, memoryview]]:
    """O(1)-boundary locate <peaks attrs>b64</peaks> without scanning megabytes via regex."""
    pk = data.find(b"<peaks")
    if pk < 0:
        return None
    gt = data.find(b">", pk)
    if gt < 0:
        return None
    end = data.find(b"</peaks>", gt + 1)
    if end < 0:
        end = data.find(b"<", gt + 1)
        if end < 0:
            return None
    return data[pk + 6 : gt], memoryview(data)[gt + 1 : end]


def _read_mzxml_scan_window(
    fh_or_fd: object,
    use_pread: bool,
    start_off: int,
    next_off: int,
    scan_num: int,
    ms_level: int,
    rt: float,
    centroid: Optional[bool],
    precursor: Optional[float],
    charge: Optional[int],
    mz_bounds: tuple[float, float],
) -> ScanRecord:
    """Stream-decode one mzXML <peaks> in 256KB chunks, stopping as soon as m/z > mz_hi."""
    mz_lo, mz_hi = mz_bounds
    read_pos = start_off
    first_chunk = True
    compressed = False
    dtype = np.dtype(">f4")
    pair_bytes = 8
    d: Optional[zlib._Decompress] = None
    rem_b64 = b""
    leftover = b""
    mz_chunks: list[np.ndarray] = []
    int_chunks: list[np.ndarray] = []
    monotonic = True
    prev_last_mz = float("-inf")
    has_peaks = False

    def read_next(n: int) -> bytes:
        nonlocal read_pos
        if use_pread:
            data = os.pread(fh_or_fd, n, read_pos)  # type: ignore[arg-type]
        else:
            fh = fh_or_fd  # type: ignore[assignment]
            fh.seek(read_pos)  # type: ignore[attr-defined]
            data = fh.read(n)  # type: ignore[attr-defined]
        read_pos += len(data)
        return data

    while read_pos < next_off:
        chunk = read_next(min(262144, next_off - read_pos))
        if not chunk:
            break
        if first_chunk:
            first_chunk = False
            pk = chunk.find(b"<peaks")
            if pk < 0:
                break
            gt = chunk.find(b">", pk)
            if gt < 0:
                monotonic = False
                break
            has_peaks = True
            compressed, dtype = _parse_mzxml_peaks_attrs(chunk[pk + 6 : gt])
            pair_bytes = dtype.itemsize * 2
            d = zlib.decompressobj() if compressed else None
            chunk = chunk[gt + 1 :]

        end_tag = chunk.find(b"<")
        if end_tag >= 0:
            chunk = chunk[:end_tag]
            read_pos = next_off
        if b"\n" in chunk or b"\r" in chunk or b" " in chunk:
            chunk = b"".join(chunk.split())
        if rem_b64:
            chunk = rem_b64 + chunk
            rem_b64 = b""
        r4 = len(chunk) % 4
        if r4 and read_pos < next_off:
            rem_b64 = chunk[-r4:]
            chunk = chunk[:-r4]
        if not chunk:
            continue
        dec = binascii.a2b_base64(chunk)
        out = d.decompress(dec) if d is not None else dec
        if not out:
            continue
        if leftover:
            out = leftover + out
            leftover = b""
        rem = len(out) % pair_bytes
        if rem:
            leftover = out[-rem:]
            out = out[:-rem]
        if not out:
            continue
        arr = np.frombuffer(out, dtype=dtype)
        mzs = arr[0::2]
        if float(mzs[0]) < prev_last_mz or float(mzs[0]) > float(mzs[-1]):
            monotonic = False
            break
        prev_last_mz = float(mzs[-1])
        if float(mzs[-1]) < mz_lo:
            continue
        lo_i = int(np.searchsorted(mzs, mz_lo, side="left"))
        hi_i = int(np.searchsorted(mzs, mz_hi, side="right"))
        if hi_i > lo_i:
            sub_mz = np.asarray(mzs[lo_i:hi_i], dtype=np.float64)
            sub_in = np.asarray(arr[1::2][lo_i:hi_i], dtype=np.float32)
            keep = sub_in > 0
            if np.any(keep):
                mz_chunks.append(sub_mz[keep])
                int_chunks.append(sub_in[keep])
        if float(mzs[-1]) > mz_hi:
            break

    if not monotonic:
        # Rare unsorted scan: fall back cleanly to full-scan decode + slice
        if use_pread:
            full = os.pread(fh_or_fd, next_off - start_off, start_off)  # type: ignore[arg-type]
        else:
            fh = fh_or_fd  # type: ignore[assignment]
            fh.seek(start_off)  # type: ignore[attr-defined]
            full = fh.read(next_off - start_off)  # type: ignore[attr-defined]
        return _decode_mzxml_scan(
            full, scan_num, ms_level, rt, centroid, precursor, charge, mz_bounds=mz_bounds
        )

    if has_peaks and mz_chunks:
        mz_arr = np.concatenate(mz_chunks)
        int_arr = np.concatenate(int_chunks)
    else:
        mz_arr = np.empty(0, dtype=np.float64)
        int_arr = np.empty(0, dtype=np.float32)
    return ScanRecord(
        scan_num, ms_level, rt, mz_arr, int_arr, _infer_centroided(mz_arr, centroid), precursor, charge
    )


def _mzxml_worker_batch(
    args: tuple[str, list[tuple[int, int, int, int, float, Optional[bool], Optional[float], Optional[int]]], Optional[tuple[float, float]]]
) -> list[ScanRecord]:
    """ProcessPool worker: decode a batch of indexed mzXML scans with streaming early-stop."""
    path_str, items, mz_bounds = args
    use_pread = hasattr(os, "pread")
    out: list[ScanRecord] = []
    if use_pread:
        fd = os.open(path_str, os.O_RDONLY)
        try:
            for start_off, next_off, scan_num, ms_level, rt, centroid, prec_mz, prec_z in items:
                if mz_bounds is not None:
                    out.append(
                        _read_mzxml_scan_window(
                            fd, True, start_off, next_off, scan_num, ms_level, rt, centroid, prec_mz, prec_z, mz_bounds
                        )
                    )
                else:
                    raw = os.pread(fd, next_off - start_off, start_off)
                    out.append(_decode_mzxml_scan(raw, scan_num, ms_level, rt, centroid, prec_mz, prec_z))
        finally:
            os.close(fd)
    else:
        with open(path_str, "rb") as fh:
            for start_off, next_off, scan_num, ms_level, rt, centroid, prec_mz, prec_z in items:
                if mz_bounds is not None:
                    out.append(
                        _read_mzxml_scan_window(
                            fh, False, start_off, next_off, scan_num, ms_level, rt, centroid, prec_mz, prec_z, mz_bounds
                        )
                    )
                else:
                    fh.seek(start_off)
                    raw = fh.read(next_off - start_off)
                    out.append(_decode_mzxml_scan(raw, scan_num, ms_level, rt, centroid, prec_mz, prec_z))
    return out


def _decode_mzxml_scan(
    data: bytes, scan_num: int, ms_level: int, rt: float, centroid: Optional[bool],
    precursor: Optional[float], charge: Optional[int],
    mz_bounds: Optional[tuple[float, float]] = None,
) -> ScanRecord:
    found = _extract_mzxml_peaks_slice(data)
    if found:
        mz, intensity = _decode_peaks_bytes(found[0], found[1])
        if mz_bounds is not None and len(mz) > 0:
            lo_i = int(np.searchsorted(mz, mz_bounds[0], side="left"))
            hi_i = int(np.searchsorted(mz, mz_bounds[1], side="right"))
            mz = mz[lo_i:hi_i]
            intensity = intensity[lo_i:hi_i]
    else:
        mz = np.empty(0, dtype=np.float64)
        intensity = np.empty(0, dtype=np.float32)
    return ScanRecord(
        scan_num, ms_level, rt, mz, intensity, _infer_centroided(mz, centroid), precursor, charge
    )


def _iter_mzxml_indexed(
    path: Path,
    offsets: tuple[int, ...],
    ms_levels: tuple[int, ...],
    load_arrays_for_ms2: bool,
    rt_bounds: Optional[tuple[float, float]],
    mz_bounds: Optional[tuple[float, float]] = None,
) -> Iterator[ScanRecord]:
    """Ultra-fast indexed mzXML scan iterator with m/z early-stop and multi-core decode."""
    level_set = set(ms_levels)
    file_size = path.stat().st_size
    n_scans = len(offsets)

    with path.open("rb") as fh, ExitStack() as workers:
        first = _first_scan(fh, offsets, rt_bounds[0], False) if rt_bounds else 0

        # Fast multi-process path for large bounded MS1 windows (e.g., 3-min profile RT extension)
        if rt_bounds is not None and ms_levels == (1,):
            selected: list[tuple[int, int, int, int, float, Optional[bool], Optional[float], Optional[int]]] = []
            total_bytes = 0
            lo_rt, hi_rt = rt_bounds
            for i in range(first, n_scans):
                start_off = offsets[i]
                next_off = offsets[i + 1] if i + 1 < n_scans else file_size
                fh.seek(start_off)
                header = fh.read(min(1024, max(0, next_off - start_off)))
                lm = _MS_LEVEL_RE.search(header)
                ms_level = int(lm.group(1)) if lm else 1
                if ms_level not in level_set:
                    continue
                rt_min = _parse_rt_pt_bytes(header)
                if rt_min < lo_rt:
                    continue
                if rt_min > hi_rt:
                    break
                nm = _SCAN_NUM_RE.search(header)
                scan_num = int(nm.group(1)) if nm else i + 1
                cm = _CENTROIDED_RE.search(header)
                meta_centroid = bool(int(cm.group(1))) if cm else None
                selected.append((start_off, next_off, scan_num, ms_level, rt_min, meta_centroid, None, None))
                total_bytes += next_off - start_off

            if not selected:
                return

            avg_span = total_bytes / len(selected)
            pool_info = _get_decode_pool() if (len(selected) >= 8 and avg_span >= 256 * 1024) else None
            if pool_info is not None:
                pool, nw = pool_info
                nw_eff = min(nw, len(selected))
                batches = [selected[k::nw_eff] for k in range(nw_eff)]
                results_per_worker = list(
                    pool.map(_mzxml_worker_batch, [(str(path), b, mz_bounds) for b in batches])
                )
                # Reassemble in exact acquisition order
                ordered: list[Optional[ScanRecord]] = [None] * len(selected)
                for k, worker_res in enumerate(results_per_worker):
                    for j, rec in enumerate(worker_res):
                        ordered[k + j * nw_eff] = rec
                for rec in ordered:
                    if rec is not None:
                        yield rec
                return

            # Small or in-worker fallback: single-process streaming early-stop
            use_pread = hasattr(os, "pread")
            fd = fh.fileno() if use_pread else fh
            for start_off, next_off, scan_num, ms_level, rt_min, meta_centroid, _, _ in selected:
                if mz_bounds is not None and (next_off - start_off) >= 131072:
                    yield _read_mzxml_scan_window(
                        fd, use_pread, start_off, next_off, scan_num, ms_level, rt_min, meta_centroid, None, None, mz_bounds
                    )
                else:
                    fh.seek(start_off)
                    scan_bytes = fh.read(next_off - start_off)
                    yield _decode_mzxml_scan(
                        scan_bytes, scan_num, ms_level, rt_min, meta_centroid, None, None, mz_bounds=mz_bounds
                    )
            return

        pool = pending = None
        for i in range(first, n_scans):
            start_off = offsets[i]
            next_off = offsets[i + 1] if i + 1 < n_scans else file_size
            fh.seek(start_off)
            header = fh.read(min(1024, max(0, next_off - start_off)))

            lm = _MS_LEVEL_RE.search(header)
            ms_level = int(lm.group(1)) if lm else 1
            if ms_level not in level_set:
                continue

            rt_min = _parse_rt_pt_bytes(header)
            if rt_bounds is not None:
                lo_rt, hi_rt = rt_bounds
                if rt_min < lo_rt:
                    continue
                if rt_min > hi_rt:
                    break

            nm = _SCAN_NUM_RE.search(header)
            scan_num = int(nm.group(1)) if nm else i + 1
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

            span_len = next_off - start_off
            if mz_bounds is not None and span_len >= 131072:
                use_pread = hasattr(os, "pread")
                yield _read_mzxml_scan_window(
                    fh.fileno() if use_pread else fh,
                    use_pread,
                    start_off,
                    next_off,
                    scan_num,
                    ms_level,
                    rt_min,
                    meta_centroid,
                    prec_mz,
                    prec_z,
                    mz_bounds,
                )
                continue

            if len(header) == span_len:
                scan_bytes = header
            else:
                fh.seek(start_off)
                scan_bytes = fh.read(span_len)
            args = (scan_bytes, scan_num, ms_level, rt_min, meta_centroid, prec_mz, prec_z, mz_bounds)
            if pool is None and rt_bounds and ms_levels == (1,) and span_len >= 256 * 1024:
                pool = workers.enter_context(ThreadPoolExecutor(max_workers=2))
            if pool is None:
                yield _decode_mzxml_scan(*args)
            else:
                current = pool.submit(_decode_mzxml_scan, *args)
                if pending is not None:
                    yield pending.result()
                pending = current
        if pending is not None:
            yield pending.result()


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
    mz_bounds: Optional[tuple[float, float]] = None,
) -> Iterator[ScanRecord]:
    """Stream scans from a .mzXML, .mzML, Thermo .raw, Bruker .d, or Agilent .d acquisition.

    Bounded reads seek by RT when an embedded scan index is available.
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
            mz_bounds=mz_bounds,
        )
        return
    if info.format_id == "bruker_tdf":
        yield from iter_bruker_tdf_scans(
            p,
            ms_levels=ms_levels,
            load_arrays_for_ms2=load_arrays_for_ms2,
            rt_bounds=rt_bounds,
            mz_bounds=mz_bounds,
        )
        return
    if info.format_id == "bruker_baf":
        yield from iter_bruker_baf_scans(
            p,
            ms_levels=ms_levels,
            load_arrays_for_ms2=load_arrays_for_ms2,
            rt_bounds=rt_bounds,
            mz_bounds=mz_bounds,
        )
        return
    if info.format_id == "agilent_d":
        yield from iter_agilent_d_scans(
            p,
            ms_levels=ms_levels,
            load_arrays_for_ms2=load_arrays_for_ms2,
            rt_bounds=rt_bounds,
            mz_bounds=mz_bounds,
        )
        return

    if info.format_id == "mzxml":
        offsets = _scan_offsets(p, False)
        if offsets:
            yield from _iter_mzxml_indexed(
                p,
                offsets=offsets,
                ms_levels=ms_levels,
                load_arrays_for_ms2=load_arrays_for_ms2,
                rt_bounds=rt_bounds,
                mz_bounds=mz_bounds,
            )
            return
    elif info.format_id == "mzml":
        offsets = _scan_offsets(p, True)
        if offsets:
            yield from _iter_mzml_indexed(
                p,
                offsets=offsets,
                ms_levels=ms_levels,
                load_arrays_for_ms2=load_arrays_for_ms2,
                rt_bounds=rt_bounds,
                mz_bounds=mz_bounds,
            )
            return
    else:
        raise ValueError(
            f"Unsupported MS format {p.suffix!r} for {p.name}; "
            "supported formats are .mzML, .mzXML, Thermo .raw, Bruker .d, and Agilent .d."
        )

    level_set = set(ms_levels)
    is_mzml = info.format_id == "mzml"
    with _xml_reader(p, is_mzml, rt_bounds) as (reader, scan_counter):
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
