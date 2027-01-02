"""O(1)-indexed compressed binary storage (v3 default; v1/v2 read-compatible) for PeptideSlice objects."""

from __future__ import annotations

import hashlib
import json
import re
import os
import struct
import tempfile
import zlib
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from threading import Lock, local as _thread_local
from typing import BinaryIO, Callable, Optional, TypeVar

import numpy as np

from hxscope.core.xic import PeptideSlice, TimsSparseData, WindowIntegralCache
from hxscope.models import MeasurementResult

try:
    import zstandard as _zstd
except ImportError:  # pragma: no cover - fallback when optional zstandard is absent
    _zstd = None

_MAGIC_START = b"OHDESLC1"
_MAGIC_END = b"OHDEEND1"
# v1 header: peptide_id, file_id, charge, n_scans, k_ch, k_al, n_raw
_SLICE_HDR = struct.Struct("<7i")
# v2 blob prefix (never collides with zlib header byte 0x78) + header with profile_grids metadata
_SLICE_V2_PREFIX = b"S2"
_SLICE_HDR_V2 = struct.Struct("<9i")
# v3 blob prefix + two-tier hot/cold/TIMS layout with Zstd (or zlib) + per-subblock CRC32
_SLICE_V3_PREFIX = b"S3"
_SLICE_V3_META = struct.Struct("<BBH9I6I")
_S3_CODEC_ZLIB = 0
_S3_CODEC_ZSTD = 1
_S3_FLAG_CENTROIDED = 1 << 0
_S3_FLAG_HAS_PROFILE = 1 << 1
_S3_FLAG_HAS_RAW = 1 << 2
_S3_FLAG_HAS_TIMS = 1 << 3
_S3_FLAG_TIMS_U32 = 1 << 4
_FOOTER_STRUCT = struct.Struct("<QQ")
DEFAULT_SLICE_CACHE_MB = 2048
MIN_SLICE_CACHE_MB = 64
MAX_SLICE_CACHE_MB = 32768
_ACTIVE_BYTES = DEFAULT_SLICE_CACHE_MB * 1024 * 1024
_WINDOWS = os.name == "nt"
_Index = dict[int, tuple[int, int]]
_Revision = tuple[int, int, int, int, int]
_T = TypeVar("_T")


def _revision(st: os.stat_result) -> _Revision:
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _open_revision(path: Path, fh: BinaryIO) -> _Revision:
    opened = os.fstat(fh.fileno())
    if not _WINDOWS:
        return _revision(opened)
    # Windows stat and fstat can report different timestamps for the same file.
    current = path.stat()
    if not os.path.samestat(opened, current):
        raise ValueError("Archive changed during open.")
    return _revision(current)


def _map_files(fn: Callable[[int], _T], file_ids: list[int]) -> list[_T]:
    cpu_count = getattr(os, "process_cpu_count", os.cpu_count)
    workers = min(4, cpu_count() or 1, len(file_ids))
    if workers <= 1:
        return list(map(fn, file_ids))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(fn, file_ids))


_zstd_tls = _thread_local()


def _get_zstd_compressor():
    ctx = getattr(_zstd_tls, "compressor", None)
    if ctx is None:
        ctx = _zstd.ZstdCompressor(level=3)
        _zstd_tls.compressor = ctx
    return ctx


def _get_zstd_decompressor():
    ctx = getattr(_zstd_tls, "decompressor", None)
    if ctx is None:
        ctx = _zstd.ZstdDecompressor()
        _zstd_tls.decompressor = ctx
    return ctx


def _compress_block(data: bytes, *, prefer_zstd: bool = True) -> tuple[int, bytes]:
    if not data:
        return (_S3_CODEC_ZSTD if (prefer_zstd and _zstd is not None) else _S3_CODEC_ZLIB), b""
    if prefer_zstd and _zstd is not None:
        return _S3_CODEC_ZSTD, _get_zstd_compressor().compress(data)
    return _S3_CODEC_ZLIB, zlib.compress(data, level=3)


def _decompress_block(codec: int, data: bytes) -> bytes:
    if not data:
        return b""
    if codec == _S3_CODEC_ZSTD:
        if _zstd is None:
            raise ValueError("SliceStore v3 Zstd block requires the 'zstandard' package.")
        try:
            return _get_zstd_decompressor().decompress(data)
        except Exception as exc:
            raise ValueError(f"Invalid Zstd compressed data. {exc}") from exc
    if codec == _S3_CODEC_ZLIB:
        decoder = zlib.decompressobj()
        out = decoder.decompress(data)
        if not decoder.eof or decoder.unused_data:
            raise ValueError("Invalid compressed data.")
        return out
    raise ValueError(f"Unsupported SliceStore v3 codec: {codec}")


def _pack_slice(slc: PeptideSlice, *, codec: int | None = None) -> bytes:
    """Pack a PeptideSlice into SliceStore v3 (two-tier hot/cold/TIMS + Zstd + CRC32)."""
    n_scans = len(slc.scan_rts)
    k_ch = len(slc.isotope_mzs)
    k_al = slc.aliasing_intensities.shape[1] if slc.aliasing_intensities.ndim == 2 else 0
    n_raw = len(slc.raw_mz)
    has_prof = (
        slc.profile_grids is not None
        and slc.profile_grids.ndim == 3
        and slc.profile_grids.shape[0] == n_scans
        and slc.profile_grids.shape[1] == k_ch
        and slc.profile_grids.shape[2] > 0
    )
    n_prof_bins = int(slc.profile_grids.shape[2]) if has_prof and slc.profile_grids is not None else 0
    ts = slc.tims_sparse
    has_tims = ts is not None and len(ts.im_axis) > 0
    n_tims = int(len(ts.mz)) if has_tims and ts is not None else 0
    use_u32 = bool(
        has_tims
        and ts is not None
        and (
            n_scans >= 65535
            or len(ts.im_axis) >= 65535
            or ts.scan_idx.dtype == np.uint32
            or ts.im_idx.dtype == np.uint32
        )
    )

    flags = 0
    if slc.is_centroided:
        flags |= _S3_FLAG_CENTROIDED
    if has_prof:
        flags |= _S3_FLAG_HAS_PROFILE
    if n_raw > 0:
        flags |= _S3_FLAG_HAS_RAW
    if has_tims:
        flags |= _S3_FLAG_HAS_TIMS
    if use_u32:
        flags |= _S3_FLAG_TIMS_U32

    hot_parts = [
        np.ascontiguousarray(slc.isotope_mzs, dtype="<f8").tobytes(),
        np.ascontiguousarray(slc.scan_rts, dtype="<f4").tobytes(),
        np.ascontiguousarray(slc.channel_intensities, dtype="<f4").tobytes(),
        np.ascontiguousarray(slc.aliasing_intensities, dtype="<f4").tobytes(),
    ]
    if has_prof and slc.profile_grids is not None:
        hot_parts.append(np.ascontiguousarray(slc.profile_grids, dtype="<f4").tobytes())
    hot_raw = b"".join(hot_parts)

    cold_raw = b""
    if n_raw > 0:
        cold_raw = b"".join(
            [
                np.ascontiguousarray(slc.raw_offsets, dtype="<i4").tobytes(),
                np.ascontiguousarray(slc.raw_mz, dtype="<f4").tobytes(),
                np.ascontiguousarray(slc.raw_intensity, dtype="<f4").tobytes(),
            ]
        )

    tims_raw = b""
    if has_tims and ts is not None:
        idx_dtype = "<u4" if use_u32 else "<u2"
        tims_raw = b"".join(
            [
                struct.pack("<I", len(ts.im_axis)),
                np.ascontiguousarray(ts.im_axis, dtype="<f4").tobytes(),
                np.ascontiguousarray(ts.scan_idx, dtype=idx_dtype).tobytes(),
                np.ascontiguousarray(ts.im_idx, dtype=idx_dtype).tobytes(),
                np.ascontiguousarray(ts.mz, dtype="<f4").tobytes(),
                np.ascontiguousarray(ts.intensity, dtype="<f4").tobytes(),
            ]
        )

    prefer_zstd = (_zstd is not None) if codec is None else (codec == _S3_CODEC_ZSTD)
    used_codec, hot_comp = _compress_block(hot_raw, prefer_zstd=prefer_zstd)
    _, cold_comp = _compress_block(cold_raw, prefer_zstd=(used_codec == _S3_CODEC_ZSTD))
    _, tims_comp = _compress_block(tims_raw, prefer_zstd=(used_codec == _S3_CODEC_ZSTD))

    hot_crc = zlib.crc32(hot_comp) & 0xFFFFFFFF
    cold_crc = zlib.crc32(cold_comp) & 0xFFFFFFFF
    tims_crc = zlib.crc32(tims_comp) & 0xFFFFFFFF

    meta = _SLICE_V3_META.pack(
        used_codec,
        flags,
        0,
        slc.peptide_id,
        slc.file_id,
        slc.charge,
        n_scans,
        k_ch,
        k_al,
        n_prof_bins,
        n_raw,
        n_tims,
        len(hot_comp),
        hot_crc,
        len(cold_comp),
        cold_crc,
        len(tims_comp),
        tims_crc,
    )
    return _SLICE_V3_PREFIX + meta + hot_comp + cold_comp + tims_comp


def _pack_slice_v2(slc: PeptideSlice) -> bytes:
    """Legacy v1/v2 encoder retained for compatibility tests."""
    n_scans = len(slc.scan_rts)
    k_ch = len(slc.isotope_mzs)
    k_al = slc.aliasing_intensities.shape[1] if slc.aliasing_intensities.ndim == 2 else 0
    n_raw = len(slc.raw_mz)
    has_prof = (
        slc.profile_grids is not None
        and slc.profile_grids.ndim == 3
        and slc.profile_grids.shape[0] == n_scans
        and slc.profile_grids.shape[1] == k_ch
        and slc.profile_grids.shape[2] > 0
    )

    if has_prof:
        assert slc.profile_grids is not None
        n_prof_bins = int(slc.profile_grids.shape[2])
        hdr = _SLICE_HDR_V2.pack(
            slc.peptide_id,
            slc.file_id,
            slc.charge,
            n_scans,
            k_ch,
            k_al,
            n_raw,
            n_prof_bins,
            1 if slc.is_centroided else 0,
        )
        parts = [
            hdr,
            np.ascontiguousarray(slc.isotope_mzs, dtype="<f8").tobytes(),
            np.ascontiguousarray(slc.scan_rts, dtype="<f4").tobytes(),
            np.ascontiguousarray(slc.channel_intensities, dtype="<f4").tobytes(),
            np.ascontiguousarray(slc.aliasing_intensities, dtype="<f4").tobytes(),
            np.ascontiguousarray(slc.raw_offsets, dtype="<i4").tobytes(),
            np.ascontiguousarray(slc.raw_mz, dtype="<f4").tobytes(),
            np.ascontiguousarray(slc.raw_intensity, dtype="<f4").tobytes(),
            np.ascontiguousarray(slc.profile_grids, dtype="<f4").tobytes(),
        ]
        return _SLICE_V2_PREFIX + zlib.compress(b"".join(parts), level=3)

    hdr = _SLICE_HDR.pack(
        slc.peptide_id,
        slc.file_id,
        slc.charge,
        n_scans,
        k_ch,
        k_al,
        n_raw,
    )
    parts = [
        hdr,
        np.ascontiguousarray(slc.isotope_mzs, dtype="<f8").tobytes(),
        np.ascontiguousarray(slc.scan_rts, dtype="<f4").tobytes(),
        np.ascontiguousarray(slc.channel_intensities, dtype="<f4").tobytes(),
        np.ascontiguousarray(slc.aliasing_intensities, dtype="<f4").tobytes(),
        np.ascontiguousarray(slc.raw_offsets, dtype="<i4").tobytes(),
        np.ascontiguousarray(slc.raw_mz, dtype="<f4").tobytes(),
        np.ascontiguousarray(slc.raw_intensity, dtype="<f4").tobytes(),
    ]
    return zlib.compress(b"".join(parts), level=3)


class SliceArchiveError(ValueError):
    pass


def _unpack_slice_v3(blob: bytes, *, include_cold: bool = True) -> PeptideSlice:
    hdr_end = 2 + _SLICE_V3_META.size
    if len(blob) < hdr_end:
        raise ValueError("Truncated SliceStore v3 header.")
    (
        codec,
        flags,
        _reserved,
        pid,
        fid,
        charge,
        n_scans,
        k_ch,
        k_al,
        n_prof_bins,
        n_raw,
        n_tims,
        hot_len,
        hot_crc,
        cold_len,
        cold_crc,
        tims_len,
        tims_crc,
    ) = _SLICE_V3_META.unpack_from(blob, 2)
    if hdr_end + hot_len + cold_len + tims_len != len(blob):
        raise ValueError("Invalid SliceStore v3 sub-block lengths.")

    hot_end = hdr_end + hot_len
    cold_end = hot_end + cold_len
    hot_comp = blob[hdr_end:hot_end]
    cold_comp = blob[hot_end:cold_end]
    tims_comp = blob[cold_end:]

    if (zlib.crc32(hot_comp) & 0xFFFFFFFF) != hot_crc:
        raise ValueError("Corrupted SliceStore v3 hot block (CRC32 mismatch).")
    if include_cold:
        if (zlib.crc32(cold_comp) & 0xFFFFFFFF) != cold_crc:
            raise ValueError("Corrupted SliceStore v3 cold block (CRC32 mismatch).")
        if (zlib.crc32(tims_comp) & 0xFFFFFFFF) != tims_crc:
            raise ValueError("Corrupted SliceStore v3 TIMS block (CRC32 mismatch).")

    hot_raw = _decompress_block(codec, hot_comp)
    pos = 0

    def take(buf: bytes, dtype: str, count: int) -> np.ndarray:
        nonlocal pos
        dt = np.dtype(dtype)
        nbytes = count * dt.itemsize
        if pos + nbytes > len(buf):
            raise ValueError("Truncated SliceStore v3 array data.")
        arr = np.frombuffer(buf, dtype=dt, count=count, offset=pos).copy()
        pos += nbytes
        return arr

    iso_mzs = take(hot_raw, "<f8", k_ch)
    scan_rts = take(hot_raw, "<f4", n_scans)
    ch_mat = take(hot_raw, "<f4", n_scans * k_ch).reshape((n_scans, k_ch))
    al_mat = take(hot_raw, "<f4", n_scans * k_al).reshape((n_scans, k_al))
    prof_grids: Optional[np.ndarray] = None
    if (flags & _S3_FLAG_HAS_PROFILE) and n_prof_bins > 0:
        prof_grids = take(hot_raw, "<f4", n_scans * k_ch * n_prof_bins).reshape(
            (n_scans, k_ch, n_prof_bins)
        )
    if pos != len(hot_raw):
        raise ValueError("Unexpected trailing bytes in SliceStore v3 hot block.")

    raw_offsets = np.zeros(n_scans + 1, dtype=np.int32)
    raw_mz = np.empty(0, dtype=np.float32)
    raw_int = np.empty(0, dtype=np.float32)
    if include_cold and (flags & _S3_FLAG_HAS_RAW) and n_raw > 0:
        cold_raw = _decompress_block(codec, cold_comp)
        pos = 0
        raw_offsets = take(cold_raw, "<i4", n_scans + 1)
        raw_mz = take(cold_raw, "<f4", n_raw)
        raw_int = take(cold_raw, "<f4", n_raw)
        if pos != len(cold_raw) or raw_offsets[0] != 0 or raw_offsets[-1] != n_raw:
            raise ValueError("Invalid spectrum offsets or data length.")
        if (raw_offsets[1:] < raw_offsets[:-1]).any():
            raise ValueError("Unordered spectrum offsets.")

    tims_sparse: Optional[TimsSparseData] = None
    if include_cold and (flags & _S3_FLAG_HAS_TIMS) and tims_len > 0:
        tims_raw = _decompress_block(codec, tims_comp)
        if len(tims_raw) < 4:
            raise ValueError("Truncated SliceStore v3 TIMS block.")
        (n_im_axis,) = struct.unpack_from("<I", tims_raw, 0)
        pos = 4
        idx_dtype = "<u4" if (flags & _S3_FLAG_TIMS_U32) else "<u2"
        im_axis = take(tims_raw, "<f4", n_im_axis)
        scan_idx = take(tims_raw, idx_dtype, n_tims)
        im_idx = take(tims_raw, idx_dtype, n_tims)
        t_mz = take(tims_raw, "<f4", n_tims)
        t_int = take(tims_raw, "<f4", n_tims)
        if pos != len(tims_raw):
            raise ValueError("Unexpected trailing bytes in SliceStore v3 TIMS block.")
        tims_sparse = TimsSparseData(
            im_axis=im_axis,
            scan_idx=scan_idx,
            im_idx=im_idx,
            mz=t_mz,
            intensity=t_int,
        )

    return PeptideSlice(
        peptide_id=pid,
        file_id=fid,
        charge=charge,
        isotope_mzs=iso_mzs,
        scan_rts=scan_rts,
        channel_intensities=ch_mat,
        aliasing_intensities=al_mat,
        raw_offsets=raw_offsets,
        raw_mz=raw_mz,
        raw_intensity=raw_int,
        profile_grids=prof_grids,
        is_centroided=bool(flags & _S3_FLAG_CENTROIDED),
        tims_sparse=tims_sparse,
    )


def _unpack_slice(blob: bytes, *, include_cold: bool = True) -> PeptideSlice:
    if blob[:2] == _SLICE_V3_PREFIX:
        return _unpack_slice_v3(blob, include_cold=include_cold)
    is_v2 = blob[:2] == _SLICE_V2_PREFIX
    decoder = zlib.decompressobj()
    raw = decoder.decompress(blob[2:] if is_v2 else blob)
    if not decoder.eof or decoder.unused_data:
        raise ValueError("Invalid compressed data.")
    pos = 0
    if is_v2:
        (
            pid,
            fid,
            charge,
            n_scans,
            k_ch,
            k_al,
            n_raw,
            n_prof_bins,
            is_cent_flag,
        ) = _SLICE_HDR_V2.unpack_from(raw, pos)
        pos += _SLICE_HDR_V2.size
        is_centroided = bool(is_cent_flag)
    else:
        pid, fid, charge, n_scans, k_ch, k_al, n_raw = _SLICE_HDR.unpack_from(raw, pos)
        pos += _SLICE_HDR.size
        n_prof_bins = 0
        is_centroided = True

    if min(n_scans, k_ch, k_al, n_raw, n_prof_bins) < 0:
        raise ValueError("Invalid slice dimensions.")

    def take(dtype: str, count: int) -> np.ndarray:
        nonlocal pos
        dt = np.dtype(dtype)
        nbytes = count * dt.itemsize
        arr = np.frombuffer(raw, dtype=dt, count=count, offset=pos).copy()
        pos += nbytes
        return arr

    iso_mzs = take("<f8", k_ch)
    scan_rts = take("<f4", n_scans)
    ch_mat = take("<f4", n_scans * k_ch).reshape((n_scans, k_ch))
    al_mat = take("<f4", n_scans * k_al).reshape((n_scans, k_al))
    raw_offsets = take("<i4", n_scans + 1)
    raw_mz = take("<f4", n_raw)
    raw_int = take("<f4", n_raw)
    prof_grids: Optional[np.ndarray] = None
    if is_v2 and n_prof_bins > 0:
        prof_grids = take("<f4", n_scans * k_ch * n_prof_bins).reshape(
            (n_scans, k_ch, n_prof_bins)
        )

    if pos != len(raw) or raw_offsets[0] != 0 or raw_offsets[-1] != n_raw:
        raise ValueError("Invalid spectrum offsets or data length.")
    if (raw_offsets[1:] < raw_offsets[:-1]).any():
        raise ValueError("Unordered spectrum offsets.")

    return PeptideSlice(
        peptide_id=pid,
        file_id=fid,
        charge=charge,
        isotope_mzs=iso_mzs,
        scan_rts=scan_rts,
        channel_intensities=ch_mat,
        aliasing_intensities=al_mat,
        raw_offsets=raw_offsets,
        raw_mz=raw_mz,
        raw_intensity=raw_int,
        profile_grids=prof_grids,
        is_centroided=is_centroided,
    )


class SliceStore:
    """Manages per-file compressed slice archives inside `<project>.hdxproj/slices/`."""

    def __init__(self, project_dir: str | Path, *, max_active_bytes: int | None = None) -> None:
        self.slices_dir = Path(project_dir) / "slices"
        self._index_cache: dict[int, _Index] = {}
        self._revisions: dict[int, _Revision] = {}
        self._has_tims: dict[int, bool] = {}
        self._max_active_bytes: int | None = max_active_bytes
        self._active: OrderedDict[tuple[int, int], tuple[PeptideSlice, _Revision, int]] = OrderedDict()
        self._mobility_cache: OrderedDict[str, tuple[PeptideSlice, int]] = OrderedDict()
        self._active_bytes = 0
        self._file_generations: dict[int, int] = {}
        self.integral_cache = WindowIntegralCache()
        self._cache_lock = Lock()
        self._batch_lock = Lock()

    @property
    def active_cache_bytes(self) -> int:
        return _ACTIVE_BYTES if self._max_active_bytes is None else self._max_active_bytes

    @staticmethod
    def _iter_slice_arrays(slc: PeptideSlice) -> list[np.ndarray]:
        arrays = [a for a in vars(slc).values() if isinstance(a, np.ndarray)]
        if slc.tims_sparse is not None:
            arrays.extend(a for a in vars(slc.tims_sparse).values() if isinstance(a, np.ndarray))
        return arrays

    @classmethod
    def _slice_nbytes(cls, slc: PeptideSlice) -> int:
        return sum(a.nbytes for a in cls._iter_slice_arrays(slc))

    @classmethod
    def _freeze_slice(cls, slc: PeptideSlice) -> int:
        arrays = cls._iter_slice_arrays(slc)
        size = sum(a.nbytes for a in arrays)
        for array in arrays:
            array.setflags(write=False)
        return size

    def _evict_to_budget(self, limit: int) -> None:
        while self._active_bytes > limit:
            if self._active:
                _, (_, _, size) = self._active.popitem(last=False)
                self._active_bytes -= size
            elif self._mobility_cache:
                _, (_, size) = self._mobility_cache.popitem(last=False)
                self._active_bytes -= size
            else:
                self._active_bytes = 0
                break

    def set_active_cache_bytes(self, limit_bytes: int | None) -> int:
        with self._cache_lock:
            self._max_active_bytes = limit_bytes
            limit = self.active_cache_bytes
            self._evict_to_budget(limit)
            return limit

    def cache_stats(self) -> dict[str, int]:
        with self._cache_lock:
            limit = self.active_cache_bytes
            return {
                "limit_bytes": limit,
                "limit_mb": max(1, round(limit / (1024 * 1024))),
                "used_bytes": self._active_bytes,
                "base_entries": len(self._active),
                "mobility_entries": len(self._mobility_cache),
                "cached_slices": len(self._active) + len(self._mobility_cache),
            }

    def file_has_tims(self, file_id: int) -> bool:
        """O(1) check whether file_id's slice archive embeds SliceStore v3 TIMS 4D sparse blocks."""
        with self._cache_lock:
            cached = self._has_tims.get(file_id)
        if cached is not None:
            return cached
        path = self._file_path(file_id)
        has_tims = False
        try:
            with path.open("rb") as fh:
                index = self._read_index(fh)
                if index:
                    first_offset, first_size = next(iter(index.values()))
                    if first_size >= 6:
                        fh.seek(first_offset)
                        hdr = fh.read(6)
                        if hdr[:2] == _SLICE_V3_PREFIX:
                            has_tims = bool(hdr[3] & _S3_FLAG_HAS_TIMS)
        except (OSError, ValueError, struct.error):
            has_tims = False
        with self._cache_lock:
            self._has_tims[file_id] = has_tims
        return has_tims

    def save_mobility_slice(self, slc: PeptideSlice) -> str:
        """Immutable selections keep undo independent of the current raw files."""
        blob = _pack_slice(slc)
        digest = hashlib.sha256(blob).hexdigest()
        directory = self.slices_dir.parent / "mobility"
        directory.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
            tmp.write(blob)
        Path(tmp.name).replace(directory / digest)
        return digest

    def selected_slice(
        self,
        m: MeasurementResult,
        base: PeptideSlice | None,
        *,
        ppm: float = 10.0,
    ) -> PeptideSlice | None:
        if m.mobility_window is None:
            return base
        # Fast SliceStore v3 offline path: gate directly from embedded tims_sparse (~1.4 ms).
        if base is None and self.file_has_tims(m.file_id):
            base = self.read_slice(m.file_id, m.peptide_id)
        if base is not None and base.tims_sparse is not None:
            from hxscope.io import mobility as _mobility

            lo, hi = float(m.mobility_window[0]), float(m.mobility_window[1])
            cache_key = f"v3:{m.file_id}:{m.peptide_id}:{lo:.6f}:{hi:.6f}:{ppm:.4f}:{base._archive_revision}"
            with self._cache_lock:
                cached = self._mobility_cache.get(cache_key)
                if cached is not None:
                    self._mobility_cache.move_to_end(cache_key)
                    return cached[0]
            gated = _mobility.gate_from_tims_sparse(base, [lo, hi], ppm)
            with self._cache_lock:
                self._retain_mobility(cache_key, gated)
            return gated

        digest = m.mobility_slice or ""
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise SliceArchiveError("Missing mobility selection.")
        with self._cache_lock:
            cached = self._mobility_cache.get(digest)
            if cached is not None:
                self._mobility_cache.move_to_end(digest)
                selected = cached[0]
                if (selected.file_id, selected.peptide_id) != (m.file_id, m.peptide_id):
                    raise SliceArchiveError("Mobility selection belongs to another measurement.")
                return selected
        blob = (self.slices_dir.parent / "mobility" / digest).read_bytes()
        if hashlib.sha256(blob).hexdigest() != digest:
            raise SliceArchiveError("Damaged mobility selection.")
        selected = _unpack_slice(blob)
        if (selected.file_id, selected.peptide_id) != (m.file_id, m.peptide_id):
            raise SliceArchiveError("Mobility selection belongs to another measurement.")
        with self._cache_lock:
            self._retain_mobility(digest, selected)
        return selected

    def _file_path(self, file_id: int) -> Path:
        return self.slices_dir / f"file_{file_id:04d}.slices"

    def archive_revision(self, file_id: int) -> _Revision:
        """Return the live archive identity, independent of cached indexes."""
        path = self._file_path(file_id)
        try:
            return _revision(path.stat())
        except OSError as exc:
            raise SliceArchiveError(f"Cannot read HX-MS slice archive {path}. {exc}") from exc

    def write_file_slices(self, file_id: int, slices: dict[int, PeptideSlice]) -> Path:
        """Atomically write all peptide slices for one MS file into an indexed binary archive."""
        return self._write_archive(file_id, slices, preserve_existing=False)

    def append_peptides_to_file_slices(
        self, file_id: int, new_slices: dict[int, PeptideSlice]
    ) -> Path:
        """Copy untouched compressed blocks and pack only new or replaced slices."""
        return self._write_archive(file_id, new_slices, preserve_existing=True)

    def _write_archive(
        self, file_id: int, slices: dict[int, PeptideSlice], *, preserve_existing: bool
    ) -> Path:
        self.slices_dir.mkdir(parents=True, exist_ok=True)
        out_path = self._file_path(file_id)
        index: dict[str, list[int]] = {}

        fd, tmp_name = tempfile.mkstemp(prefix=f".file_{file_id:04d}_", suffix=".tmp", dir=self.slices_dir)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh, ExitStack() as sources:
                previous = {}
                if preserve_existing and out_path.is_file():
                    source = sources.enter_context(out_path.open("rb"))
                    previous = self._read_index(source)
                fh.write(_MAGIC_START)
                for pid in sorted(previous.keys() | slices.keys()):
                    offset = fh.tell()
                    if pid in slices:
                        fh.write(_pack_slice(slices[pid]))
                    else:
                        start, remaining = previous[pid]
                        source.seek(start)
                        while remaining:
                            chunk = source.read(min(remaining, 1024 * 1024))
                            if not chunk:
                                raise SliceArchiveError(f"Truncated slice for peptide {pid}.")
                            fh.write(chunk)
                            remaining -= len(chunk)
                    index[str(pid)] = [offset, fh.tell() - offset]

                idx_offset = fh.tell()
                idx_bytes = json.dumps(index, separators=(",", ":")).encode("utf-8")
                fh.write(idx_bytes)
                fh.write(_FOOTER_STRUCT.pack(idx_offset, len(idx_bytes)))
                fh.write(_MAGIC_END)
            os.replace(tmp_path, out_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

        self.invalidate_file(file_id)
        return out_path

    def _clear_active(self, *, keep_integrals: bool = False) -> None:
        self._active.clear()
        self._mobility_cache.clear()
        self._active_bytes = 0
        if not keep_integrals:
            self.integral_cache.clear()

    def _clear_file_entries(self, file_id: int) -> None:
        for key in [k for k in self._active if k[0] == file_id]:
            _, _, size = self._active.pop(key)
            self._active_bytes -= size
        for digest in [d for d, (slc, _) in self._mobility_cache.items() if slc.file_id == file_id]:
            _, size = self._mobility_cache.pop(digest)
            self._active_bytes -= size
        if not self._active and not self._mobility_cache:
            self._active_bytes = 0

    def _retain(self, slc: PeptideSlice, revision: _Revision) -> None:
        key = (slc.file_id, slc.peptide_id)
        limit = self.active_cache_bytes
        existing = self._active.pop(key, None)
        if existing is not None:
            self._active_bytes -= existing[2]
        size = self._freeze_slice(slc)
        if size > limit:
            return
        self._evict_to_budget(limit - size)
        slc._archive_revision = revision
        self._active[key] = (slc, revision, size)
        self._active_bytes += size

    def _retain_mobility(self, digest: str, slc: PeptideSlice) -> None:
        limit = self.active_cache_bytes
        existing = self._mobility_cache.pop(digest, None)
        if existing is not None:
            self._active_bytes -= existing[1]
        size = self._freeze_slice(slc)
        if size > limit:
            return
        self._evict_to_budget(limit - size)
        self._mobility_cache[digest] = (slc, size)
        self._active_bytes += size

    def invalidate_file(self, file_id: int | None = None) -> None:
        """Discard decoded data and force a fresh index read for changed archives."""
        with self._cache_lock:
            if file_id is None:
                self._clear_active()
                self._index_cache.clear()
                self._revisions.clear()
                self._has_tims.clear()
                for fid in list(self._file_generations):
                    self._file_generations[fid] += 1
            else:
                self._clear_file_entries(file_id)
                self.integral_cache.clear()
                self._index_cache.pop(file_id, None)
                self._revisions.pop(file_id, None)
                self._has_tims.pop(file_id, None)
                self._file_generations[file_id] = self._file_generations.get(file_id, 0) + 1

    def delete_file_slices(self, file_id: int) -> None:
        """Remove the binary slice archive for *file_id* and drop its index cache."""
        self._file_path(file_id).unlink(missing_ok=True)
        self.invalidate_file(file_id)

    def read_all_file_slices(self, file_id: int) -> dict[int, PeptideSlice]:
        """Read every PeptideSlice stored in *file_id*'s binary archive."""
        path = self._file_path(file_id)
        if not path.is_file():
            return {}
        out: dict[int, PeptideSlice] = {}
        with path.open("rb") as fh:
            index = self._read_index(fh)
            for pid, (offset, length) in index.items():
                fh.seek(offset)
                out[pid] = self._decode(fh, length, file_id, pid)
        return out

    @staticmethod
    def _read_index(fh: BinaryIO) -> dict[int, tuple[int, int]]:
        if fh.read(len(_MAGIC_START)) != _MAGIC_START:
            raise ValueError("Invalid header.")
        end = fh.seek(-(_FOOTER_STRUCT.size + len(_MAGIC_END)), 2)
        offset, length = _FOOTER_STRUCT.unpack(fh.read(_FOOTER_STRUCT.size))
        if fh.read(len(_MAGIC_END)) != _MAGIC_END or offset < len(_MAGIC_START) or offset + length != end:
            raise ValueError("Invalid footer or index bounds.")
        fh.seek(offset)
        entries = json.loads(fh.read(length))
        if not isinstance(entries, dict):
            raise ValueError("Invalid index.")
        parsed = {}
        cursor = len(_MAGIC_START)
        for key, pair in entries.items():
            pid = int(key)
            if not isinstance(pair, list) or len(pair) != 2 or not all(type(n) is int for n in pair):
                raise ValueError("Invalid index entry.")
            start, size = pair
            if pid in parsed or start != cursor or size <= 0 or start + size > offset:
                raise ValueError(f"Invalid index range for peptide {pid}.")
            parsed[pid] = (start, size)
            cursor += size
        if cursor != offset:
            raise ValueError("Incomplete slice index.")
        return parsed

    @staticmethod
    def _decode(fh: BinaryIO, size: int, fid: int, pid: int) -> PeptideSlice:
        item = _unpack_slice(fh.read(size))
        if (item.file_id, item.peptide_id) != (fid, pid):
            raise ValueError(f"Unexpected file or peptide ID for peptide {pid}.")
        return item

    @staticmethod
    def _validate_v3_block(blob: bytes, fid: int, pid: int) -> bool:
        """Fast CRC32 + header integrity verification for SliceStore v3 without decompression."""
        hdr_end = 2 + _SLICE_V3_META.size
        if len(blob) < hdr_end:
            raise ValueError("Truncated SliceStore v3 header.")
        (
            codec,
            flags,
            _reserved,
            b_pid,
            b_fid,
            _charge,
            _n_scans,
            _k_ch,
            _k_al,
            _n_prof_bins,
            _n_raw,
            _n_tims,
            hot_len,
            hot_crc,
            cold_len,
            cold_crc,
            tims_len,
            tims_crc,
        ) = _SLICE_V3_META.unpack_from(blob, 2)
        if codec not in (_S3_CODEC_ZLIB, _S3_CODEC_ZSTD):
            raise ValueError(f"Unsupported SliceStore v3 codec: {codec}")
        if (b_fid, b_pid) != (fid, pid):
            raise ValueError(f"Unexpected file or peptide ID for peptide {pid}.")
        if hdr_end + hot_len + cold_len + tims_len != len(blob):
            raise ValueError(f"Invalid SliceStore v3 block bounds for peptide {pid}.")
        hot_end = hdr_end + hot_len
        cold_end = hot_end + cold_len
        if (zlib.crc32(blob[hdr_end:hot_end]) & 0xFFFFFFFF) != hot_crc:
            raise ValueError(f"Corrupted v3 hot block for peptide {pid}.")
        if (zlib.crc32(blob[hot_end:cold_end]) & 0xFFFFFFFF) != cold_crc:
            raise ValueError(f"Corrupted v3 cold block for peptide {pid}.")
        if (zlib.crc32(blob[cold_end:]) & 0xFFFFFFFF) != tims_crc:
            raise ValueError(f"Corrupted v3 TIMS block for peptide {pid}.")
        return bool(flags & _S3_FLAG_HAS_TIMS)

    def validate(self, file_id: int, required: set[int]) -> None:
        self.validate_files({file_id: required})

    def validate_files(self, expected: dict[int, set[int]]) -> None:
        """Publish indexes only after all requested archives pass validation."""
        with self._batch_lock:
            results = _map_files(lambda fid: self._validate(fid, expected[fid]), list(expected))
            with self._cache_lock:
                self._clear_active()
                for fid, (revision, index, has_tims) in zip(expected, results):
                    self._revisions[fid] = revision
                    self._index_cache[fid] = index
                    self._has_tims[fid] = has_tims

    def _validate(self, file_id: int, required: set[int]) -> tuple[_Revision, _Index, bool]:
        path = self._file_path(file_id)
        if not path.is_file():
            raise SliceArchiveError(f"Missing HX-MS slice archive: {path}")
        try:
            default_decode = getattr(self._decode, "__func__", None) is SliceStore._decode
            has_tims = False
            with path.open("rb") as fh:
                revision = _open_revision(path, fh)
                index = self._read_index(fh)
                missing = required.difference(index)
                if missing:
                    raise ValueError(f"Missing data for peptide {min(missing)}.")
                fh.seek(len(_MAGIC_START))
                for pid, (_, size) in index.items():
                    if default_decode:
                        blob = fh.read(size)
                        if len(blob) != size:
                            raise ValueError(f"Truncated slice for peptide {pid}.")
                        if blob[:2] == _SLICE_V3_PREFIX:
                            if self._validate_v3_block(blob, file_id, pid):
                                has_tims = True
                        else:
                            item = _unpack_slice(blob)
                            if (item.file_id, item.peptide_id) != (file_id, pid):
                                raise ValueError(f"Unexpected file or peptide ID for peptide {pid}.")
                    else:
                        item = self._decode(fh, size, file_id, pid)
                        if item.tims_sparse is not None:
                            has_tims = True
            if _revision(path.stat()) != revision:
                raise ValueError("Archive changed during validation.")
            return revision, index, has_tims
        except (OSError, ValueError, OverflowError, struct.error, zlib.error) as exc:
            raise SliceArchiveError(f"Cannot read HX-MS slice archive {path}. {exc}") from exc

    def read_slice(self, file_id: int, peptide_id: int) -> Optional[PeptideSlice]:
        """O(1) seek-and-read of a single (file_id, peptide_id) slice."""
        path = self._file_path(file_id)
        key = (file_id, peptide_id)
        try:
            with self._cache_lock:
                entry = self._active.get(key)
                version = self._revisions.get(file_id)
                previous = self._index_cache.get(file_id)
                generation = self._file_generations.get(file_id, 0)
            if entry is not None:
                cached_slc, cached_rev, _ = entry
                if _revision(path.stat()) == cached_rev:
                    with self._cache_lock:
                        if key in self._active and self._active[key][1] == cached_rev:
                            self._active.move_to_end(key)
                    return cached_slc
            with path.open("rb") as fh:
                revision = _open_revision(path, fh)
                index = previous if previous is not None and version == revision else self._read_index(fh)
                loc = index.get(peptide_id)
                slc = None
                if loc is not None:
                    offset, length = loc
                    fh.seek(offset)
                    slc = self._decode(fh, length, file_id, peptide_id)
            if _revision(path.stat()) != revision:
                raise ValueError("Archive changed during read.")
            with self._cache_lock:
                # Late reads must not repopulate a replaced archive after invalidation.
                if (
                    self._file_generations.get(file_id, 0) != generation
                    or self._index_cache.get(file_id) is not previous
                ):
                    return slc
                if version is not None and version != revision:
                    self._clear_file_entries(file_id)
                    self.integral_cache.clear()
                self._index_cache[file_id] = index
                self._revisions[file_id] = revision
                if slc is not None:
                    self._retain(slc, revision)
            return slc
        except (OSError, ValueError, OverflowError, struct.error, zlib.error) as exc:
            raise SliceArchiveError(f"Cannot read HX-MS slice archive {path}. {exc}") from exc

    def read_peptide_across_files(
        self, peptide_id: int, file_ids: list[int]
    ) -> dict[int, PeptideSlice]:
        """Load one peptide's pre-extracted slices across all requested MS files."""
        with self._batch_lock:
            slices = _map_files(lambda fid: self.read_slice(fid, peptide_id), file_ids)
            return {fid: slc for fid, slc in zip(file_ids, slices) if slc is not None}

    def read_peptide_selected_slices(
        self,
        peptide_id: int,
        measurements: list[MeasurementResult],
        *,
        ppm: float = 10.0,
    ) -> dict[int, PeptideSlice]:
        """Load active slices in parallel, using offline v3 TIMS gating or legacy mobility files."""
        by_fid = {m.file_id: m for m in measurements}
        file_ids = list(by_fid)

        def _load_one(fid: int) -> Optional[PeptideSlice]:
            m = by_fid[fid]
            if m.mobility_window is not None:
                return self.selected_slice(m, None, ppm=ppm)
            return self.read_slice(fid, peptide_id)

        with self._batch_lock:
            slices = _map_files(_load_one, file_ids)
            return {fid: slc for fid, slc in zip(file_ids, slices) if slc is not None}
