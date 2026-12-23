"""O(1)-indexed zlib-compressed binary storage for pre-extracted PeptideSlice objects."""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path
from typing import Optional

import numpy as np

from open_hde.core.xic import PeptideSlice

_MAGIC_START = b"OHDESLC1"
_MAGIC_END = b"OHDEEND1"
# v1 header: peptide_id, file_id, charge, n_scans, k_ch, k_al, n_raw
_SLICE_HDR = struct.Struct("<7i")
# v2 blob prefix (never collides with zlib header byte 0x78) + header with profile_grids metadata
_SLICE_V2_PREFIX = b"S2"
_SLICE_HDR_V2 = struct.Struct("<9i")
_FOOTER_STRUCT = struct.Struct("<QQ")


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


def _unpack_slice(blob: bytes) -> PeptideSlice:
    is_v2 = blob[:2] == _SLICE_V2_PREFIX
    raw = zlib.decompress(blob[2:] if is_v2 else blob)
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

    def __init__(self, project_dir: str | Path) -> None:
        self.slices_dir = Path(project_dir) / "slices"
        self.slices_dir.mkdir(parents=True, exist_ok=True)
        self._index_cache: dict[int, dict[int, tuple[int, int]]] = {}

    def _file_path(self, file_id: int) -> Path:
        return self.slices_dir / f"file_{file_id:04d}.slices"

    def write_file_slices(self, file_id: int, slices: dict[int, PeptideSlice]) -> Path:
        """Write all peptide slices for one MS file into an indexed binary archive."""
        out_path = self._file_path(file_id)
        index: dict[str, list[int]] = {}

        with open(out_path, "wb") as fh:
            fh.write(_MAGIC_START)
            for pid in sorted(slices.keys()):
                offset = fh.tell()
                blob = _pack_slice(slices[pid])
                fh.write(blob)
                index[str(pid)] = [offset, len(blob)]

            idx_offset = fh.tell()
            idx_bytes = json.dumps(index, separators=(",", ":")).encode("utf-8")
            fh.write(idx_bytes)
            fh.write(_FOOTER_STRUCT.pack(idx_offset, len(idx_bytes)))
            fh.write(_MAGIC_END)

        self._index_cache[file_id] = {int(k): (v[0], v[1]) for k, v in index.items()}
        return out_path

    def _load_index(self, file_id: int) -> dict[int, tuple[int, int]]:
        if file_id in self._index_cache:
            return self._index_cache[file_id]

        path = self._file_path(file_id)
        if not path.exists():
            return {}

        with open(path, "rb") as fh:
            fh.seek(-(_FOOTER_STRUCT.size + len(_MAGIC_END)), 2)
            footer = fh.read(_FOOTER_STRUCT.size)
            end_magic = fh.read(len(_MAGIC_END))
            if end_magic != _MAGIC_END:
                raise ValueError(f"Corrupt slice archive footer in {path}")
            idx_offset, idx_len = _FOOTER_STRUCT.unpack(footer)
            fh.seek(idx_offset)
            raw_idx = json.loads(fh.read(idx_len).decode("utf-8"))

        parsed = {int(k): (int(v[0]), int(v[1])) for k, v in raw_idx.items()}
        self._index_cache[file_id] = parsed
        return parsed

    def read_slice(self, file_id: int, peptide_id: int) -> Optional[PeptideSlice]:
        """O(1) seek-and-read of a single (file_id, peptide_id) slice."""
        index = self._load_index(file_id)
        loc = index.get(peptide_id)
        if loc is None:
            return None
        offset, length = loc
        path = self._file_path(file_id)
        with open(path, "rb") as fh:
            fh.seek(offset)
            blob = fh.read(length)
        return _unpack_slice(blob)

    def read_peptide_across_files(
        self, peptide_id: int, file_ids: list[int]
    ) -> dict[int, PeptideSlice]:
        """Load one peptide's pre-extracted slices across all requested MS files."""
        out: dict[int, PeptideSlice] = {}
        for fid in file_ids:
            slc = self.read_slice(fid, peptide_id)
            if slc is not None:
                out[fid] = slc
        return out
