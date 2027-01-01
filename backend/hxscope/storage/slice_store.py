"""O(1)-indexed zlib-compressed binary storage for pre-extracted PeptideSlice objects."""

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
from threading import Lock
from typing import BinaryIO, Callable, Optional, TypeVar

import numpy as np

from hxscope.core.xic import PeptideSlice, WindowIntegralCache
from hxscope.models import MeasurementResult

_MAGIC_START = b"OHDESLC1"
_MAGIC_END = b"OHDEEND1"
# v1 header: peptide_id, file_id, charge, n_scans, k_ch, k_al, n_raw
_SLICE_HDR = struct.Struct("<7i")
# v2 blob prefix (never collides with zlib header byte 0x78) + header with profile_grids metadata
_SLICE_V2_PREFIX = b"S2"
_SLICE_HDR_V2 = struct.Struct("<9i")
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


def _pack_slice(slc: PeptideSlice) -> bytes:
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
    raw = b"".join(parts)
    return zlib.compress(raw, level=3)


class SliceArchiveError(ValueError):
    pass


def _unpack_slice(blob: bytes) -> PeptideSlice:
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
    def _slice_nbytes(slc: PeptideSlice) -> int:
        return sum(a.nbytes for a in vars(slc).values() if isinstance(a, np.ndarray))

    @staticmethod
    def _freeze_slice(slc: PeptideSlice) -> int:
        arrays = [a for a in vars(slc).values() if isinstance(a, np.ndarray)]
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

    def save_mobility_slice(self, slc: PeptideSlice) -> str:
        """Immutable selections keep undo independent of the current raw files."""
        blob = _pack_slice(slc)
        digest = hashlib.sha256(blob).hexdigest()
        directory = self.slices_dir.parent / "mobility"
        directory.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
            tmp.write(blob)
        Path(temp_name := tmp.name).replace(directory / digest)
        return digest

    def selected_slice(self, m: MeasurementResult, base: PeptideSlice | None) -> PeptideSlice | None:
        if m.mobility_window is None:
            return base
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
                for fid in list(self._file_generations):
                    self._file_generations[fid] += 1
            else:
                self._clear_file_entries(file_id)
                self.integral_cache.clear()
                self._index_cache.pop(file_id, None)
                self._revisions.pop(file_id, None)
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

    def validate(self, file_id: int, required: set[int]) -> None:
        self.validate_files({file_id: required})

    def validate_files(self, expected: dict[int, set[int]]) -> None:
        """Publish indexes only after all requested archives pass validation."""
        with self._batch_lock:
            results = _map_files(lambda fid: self._validate(fid, expected[fid]), list(expected))
            with self._cache_lock:
                self._clear_active()
                for fid, (revision, index) in zip(expected, results):
                    self._revisions[fid] = revision
                    self._index_cache[fid] = index

    def _validate(self, file_id: int, required: set[int]) -> tuple[_Revision, _Index]:
        path = self._file_path(file_id)
        if not path.is_file():
            raise SliceArchiveError(f"Missing HX-MS slice archive: {path}")
        try:
            with path.open("rb") as fh:
                revision = _open_revision(path, fh)
                index = self._read_index(fh)
                missing = required.difference(index)
                if missing:
                    raise ValueError(f"Missing data for peptide {min(missing)}.")
                fh.seek(len(_MAGIC_START))
                for pid, (_, size) in index.items():
                    self._decode(fh, size, file_id, pid)
            if _revision(path.stat()) != revision:
                raise ValueError("Archive changed during validation.")
            return revision, index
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
        self, peptide_id: int, measurements: list[MeasurementResult]
    ) -> dict[int, PeptideSlice]:
        """Load active slices in parallel, bypassing base archives when a mobility slice is active."""
        by_fid = {m.file_id: m for m in measurements}
        file_ids = list(by_fid)

        def _load_one(fid: int) -> Optional[PeptideSlice]:
            m = by_fid[fid]
            if m.mobility_window is not None:
                return self.selected_slice(m, None)
            return self.read_slice(fid, peptide_id)

        with self._batch_lock:
            slices = _map_files(_load_one, file_ids)
            return {fid: slc for fid, slc in zip(file_ids, slices) if slc is not None}
