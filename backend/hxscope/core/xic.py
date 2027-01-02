"""Single-pass multi-isotope XIC and local 2D MS1 slice extraction."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Iterable, Optional
from weakref import ReferenceType, ref

import numpy as np

from hxscope.core.chemistry import isotope_channel_mzs
from hxscope.core.peak_picking import (
    PROFILE_GRID_LEN,
    deconvolve_profile_envelope,
    extract_scan_local_profiles,
)
from hxscope.io.ms_reader import MS2Trigger, ScanRecord, iter_scans
from hxscope.models import PeptideTarget


@dataclass
class TimsSparseData:
    """Channel-cropped (+/-40 ppm) 4D TIMS peaks enabling offline mobility gating."""

    im_axis: np.ndarray  # float32[M] sorted inverse mobility (1/K0) axis
    scan_idx: np.ndarray  # uint16/uint32[N] index into PeptideSlice.scan_rts
    im_idx: np.ndarray  # uint16/uint32[N] index into im_axis
    mz: np.ndarray  # float32[N] peak m/z
    intensity: np.ndarray  # float32[N] positive peak intensity


@dataclass
class PeptideSlice:
    """Compact pre-extracted 2D (RT x m/z) slice for one (peptide, file)."""

    peptide_id: int
    file_id: int
    charge: int
    isotope_mzs: np.ndarray  # float64[K]
    scan_rts: np.ndarray  # float32[T]
    channel_intensities: np.ndarray  # float32[T, K]
    aliasing_intensities: np.ndarray  # float32[T, K_alias]
    # Compressed-sparse-row style raw MS1 window for exact spectrum plotting
    raw_offsets: np.ndarray  # int32[T + 1]
    raw_mz: np.ndarray  # float32[N]
    raw_intensity: np.ndarray  # float32[N]
    # Optional 2D local profile grids [T, K, P] for sum-first multi-Gaussian peak deconvolution
    profile_grids: Optional[np.ndarray] = None  # float32[T, K, P]
    is_centroided: bool = True
    # Optional 4D TIMS sparse peaks for SliceStore v3 offline mobility gating
    tims_sparse: Optional[TimsSparseData] = None
    # Only assigned to immutable slices owned by a SliceStore. Copies start unbound.
    _archive_revision: tuple[int, ...] | None = field(default=None, init=False, repr=False, compare=False)


@dataclass
class XicPeakCandidate:
    """One detected chromatographic peak in an XIC."""

    rt_start_min: float
    rt_end_min: float
    apex_rt_min: float
    apex_intensity: float
    area: float
    snr: float


def target_channel_mzs(
    target: PeptideTarget, is_reference: bool = False
) -> np.ndarray:
    """Compute m/z channels to extract for a peptide target."""
    k_nat = max(len(target.natural_envelope), 5)
    if is_reference:
        # Include a couple extra channels beyond natural tail to detect interference
        n_channels = k_nat + 2
        return np.asarray(
            isotope_channel_mzs(
                target.monoisotopic_mz,
                target.charge,
                n_channels,
                use_deuterium_spacing=False,
            ),
            dtype=np.float64,
        )
    # Deuterated / FD: full shift range + natural envelope tail
    n_channels = target.max_exchangeable + k_nat + 2
    return np.asarray(
        isotope_channel_mzs(
            target.monoisotopic_mz,
            target.charge,
            n_channels,
            use_deuterium_spacing=True,
        ),
        dtype=np.float64,
    )


RAW_CHANNEL_CROP_PPM = 40.0
# Extra margin for profile-mode spectra so [-40, +40] ppm resampling keeps exterior interpolation neighbors.
PROFILE_RAW_CROP_PPM = 45.0


def _channel_crop_bands(
    channels: np.ndarray, aliases: np.ndarray, half_ppm: float = RAW_CHANNEL_CROP_PPM
) -> tuple[np.ndarray, np.ndarray]:
    """Return sorted, non-overlapping [lo, hi] m/z bands around isotope and alias channels."""
    all_c = np.sort(np.concatenate([channels, aliases])) if len(aliases) else np.sort(channels)
    if len(all_c) == 0:
        empty = np.empty(0, dtype=np.float64)
        return empty, empty
    tol = all_c * (half_ppm * 1e-6)
    lo = all_c - tol
    hi = all_c + tol
    # Merge overlapping intervals so searchsorted slicing never duplicates peaks.
    m_lo = [float(lo[0])]
    m_hi = [float(hi[0])]
    for a, b in zip(lo[1:].tolist(), hi[1:].tolist()):
        if a <= m_hi[-1]:
            if b > m_hi[-1]:
                m_hi[-1] = b
        else:
            m_lo.append(a)
            m_hi.append(b)
    return np.asarray(m_lo, dtype=np.float64), np.asarray(m_hi, dtype=np.float64)


def _crop_peaks_to_bands(
    mz: np.ndarray,
    inten: np.ndarray,
    band_lo: np.ndarray,
    band_hi: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Keep only peaks falling inside sorted disjoint [band_lo, band_hi] m/z intervals."""
    if len(mz) == 0 or len(band_lo) == 0:
        return np.empty(0, dtype=mz.dtype), np.empty(0, dtype=inten.dtype)
    left = np.searchsorted(mz, band_lo, side="left")
    right = np.searchsorted(mz, band_hi, side="right")
    nonempty = np.flatnonzero(right > left)
    if not len(nonempty):
        return np.empty(0, dtype=mz.dtype), np.empty(0, dtype=inten.dtype)
    if len(nonempty) == 1:
        k = int(nonempty[0])
        return mz[left[k] : right[k]], inten[left[k] : right[k]]
    return (
        np.concatenate([mz[left[k] : right[k]] for k in nonempty]),
        np.concatenate([inten[left[k] : right[k]] for k in nonempty]),
    )


def _extract_channel_values(
    mz: np.ndarray,
    intensity: np.ndarray,
    centers: np.ndarray,
    ppm: float,
    is_centroided: bool,
) -> np.ndarray:
    """Vectorized extraction of channel intensities from one sorted MS1 scan."""
    if len(mz) == 0 or len(centers) == 0:
        return np.zeros(len(centers), dtype=np.float32)

    tol = centers * (ppm * 1e-6)
    lo = np.searchsorted(mz, centers - tol, side="left")
    hi = np.searchsorted(mz, centers + tol, side="right")

    out = np.zeros(len(centers), dtype=np.float32)
    for idx in range(len(centers)):
        i0 = int(lo[idx])
        i1 = int(hi[idx])
        if i1 <= i0:
            continue
        seg = intensity[i0:i1]
        if is_centroided:
            # Sum all centroid peaks inside +/- ppm (usually 1 peak)
            out[idx] = float(seg.sum())
        else:
            # Profile spectrum: raw integration inside +/- ppm (replaced when sum-first peak picking is enabled)
            out[idx] = float(seg.sum())
    return out


def extract_slices_single_pass(
    ms_path: str | Path,
    file_id: int,
    targets: list[PeptideTarget],
    ppm_tolerance: float,
    rt_windows: Optional[dict[int, tuple[float, float]]] = None,
    is_reference: bool = False,
    capture_raw_window: bool = True,
    ms_levels: tuple[int, ...] = (1, 2),
    *,
    cached_isotope_mzs: Optional[dict[int, np.ndarray]] = None,
    scans: Optional[Iterable[ScanRecord]] = None,
) -> tuple[dict[int, PeptideSlice], list[MS2Trigger], dict]:
    """Stream an .mzXML/.mzML file once and extract slices for all peptide targets.

    Parameters
    ----------
    rt_windows:
        Optional mapping ``peptide_id -> (rt_min_lo, rt_min_hi)``. Targets absent from
        ``rt_windows`` (or when ``rt_windows is None``) extract across the full gradient
        (with raw MS1 capture disabled on full-gradient scans unless bounded, to keep
        memory compact).
    """
    channel_map: dict[int, np.ndarray] = {}
    alias_map: dict[int, np.ndarray] = {}
    crop_bands: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    mz_bounds: dict[int, tuple[float, float]] = {}

    # Accumulators per peptide_id
    rts_acc: dict[int, list[float]] = {}
    ch_acc: dict[int, list[np.ndarray]] = {}
    al_acc: dict[int, list[np.ndarray]] = {}
    prof_acc: dict[int, list[np.ndarray]] = {}
    raw_mz_acc: dict[int, list[np.ndarray]] = {}
    raw_int_acc: dict[int, list[np.ndarray]] = {}
    raw_counts_acc: dict[int, list[int]] = {}
    target_by_id: dict[int, PeptideTarget] = {}

    for t in targets:
        pid = t.peptide_id
        target_by_id[pid] = t
        # Project settings can change the channel count after the first extraction.
        ch_mzs = cached_isotope_mzs.get(pid) if cached_isotope_mzs is not None else None
        if ch_mzs is None:
            ch_mzs = target_channel_mzs(t, is_reference=is_reference)
        channel_map[pid] = ch_mzs
        # Half-integer positions between isotope peaks for 2z aliasing detection
        step = (ch_mzs[1] - ch_mzs[0]) if len(ch_mzs) > 1 else (1.0 / t.charge)
        n_alias = min(len(ch_mzs) - 1, 8)
        alias_map[pid] = ch_mzs[:n_alias] + 0.5 * step
        crop_bands[pid] = _channel_crop_bands(ch_mzs, alias_map[pid], max(RAW_CHANNEL_CROP_PPM, ppm_tolerance * 1.5))
        mz_bounds[pid] = (float(ch_mzs[0] - 1.5 / t.charge), float(ch_mzs[-1] + 2.0 / t.charge))

        rts_acc[pid] = []
        ch_acc[pid] = []
        al_acc[pid] = []
        prof_acc[pid] = []
        raw_mz_acc[pid] = []
        raw_int_acc[pid] = []
        raw_counts_acc[pid] = []

    ms2_triggers: list[MS2Trigger] = []
    ms1_count = 0
    ms2_count = 0
    rt_start_file = float("inf")
    rt_end_file = float("-inf")
    centroid_votes: list[bool] = []

    # Compute global RT bounding box when all targets have RT windows (enables indexed fast-skip!)
    global_rt_bounds: Optional[tuple[float, float]] = None
    if rt_windows is not None and len(rt_windows) == len(targets) and len(targets) > 0:
        lo_all = min(w[0] for w in rt_windows.values())
        hi_all = max(w[1] for w in rt_windows.values())
        global_rt_bounds = (max(0.0, lo_all - 0.1), hi_all + 0.1)

    # Compute global m/z bounding box when extracting a narrow target set (e.g. single-peptide RT extension)
    global_mz_bounds: Optional[tuple[float, float]] = None
    if len(targets) > 0 and len(mz_bounds) == len(targets):
        mz_lo_all = min(b[0] for b in mz_bounds.values())
        mz_hi_all = max(b[1] for b in mz_bounds.values())
        if len(targets) == 1 or (mz_hi_all - mz_lo_all) <= 150.0:
            global_mz_bounds = (max(0.0, mz_lo_all - 1.0), mz_hi_all + 1.0)

    source = scans if scans is not None else iter_scans(
        ms_path,
        ms_levels=ms_levels,
        load_arrays_for_ms2=False,
        rt_bounds=global_rt_bounds,
        mz_bounds=global_mz_bounds,
    )
    for scan in source:
        if scan.rt_min < rt_start_file:
            rt_start_file = scan.rt_min
        if scan.rt_min > rt_end_file:
            rt_end_file = scan.rt_min

        if scan.ms_level == 2:
            ms2_count += 1
            if scan.precursor_mz is not None:
                ms2_triggers.append(
                    MS2Trigger(
                        scan_num=scan.scan_num,
                        rt_min=scan.rt_min,
                        precursor_mz=scan.precursor_mz,
                        precursor_charge=scan.precursor_charge,
                    )
                )
            continue

        ms1_count += 1
        if len(centroid_votes) < 15:
            centroid_votes.append(scan.is_centroided)

        rt = scan.rt_min
        mz = scan.mz
        inten = scan.intensity
        n_pts = len(mz)

        for t in targets:
            pid = t.peptide_id
            bounded = False
            if rt_windows is not None and pid in rt_windows:
                lo_rt, hi_rt = rt_windows[pid]
                if rt < lo_rt or rt > hi_rt:
                    continue
                bounded = True

            rts_acc[pid].append(rt)
            if n_pts == 0:
                ch_acc[pid].append(np.zeros(len(channel_map[pid]), dtype=np.float32))
                al_acc[pid].append(np.zeros(len(alias_map[pid]), dtype=np.float32))
                if not scan.is_centroided:
                    prof_acc[pid].append(
                        np.zeros((len(channel_map[pid]), PROFILE_GRID_LEN), dtype=np.float32)
                    )
                raw_counts_acc[pid].append(0)
                continue

            if scan.is_centroided:
                ch_acc[pid].append(
                    _extract_channel_values(
                        mz, inten, channel_map[pid], ppm_tolerance, True
                    )
                )
                al_acc[pid].append(
                    _extract_channel_values(
                        mz, inten, alias_map[pid], ppm_tolerance, True
                    )
                )
            else:
                prof_grid, xic_vals = extract_scan_local_profiles(
                    mz, inten, channel_map[pid]
                )
                _, alias_vals = extract_scan_local_profiles(mz, inten, alias_map[pid])
                prof_acc[pid].append(prof_grid)
                ch_acc[pid].append(xic_vals)
                al_acc[pid].append(alias_vals)

            if capture_raw_window and (bounded or ms1_count <= 4000):
                b_lo, b_hi = crop_bands[pid]
                sub_mz, sub_int = _crop_peaks_to_bands(mz, inten, b_lo, b_hi)
                if len(sub_mz) > 0:
                    # For dense profile spectra, store local peak maxima to keep .slices compact & crisp
                    if not scan.is_centroided and len(sub_int) >= 5:
                        local_max = (sub_int[1:-1] >= sub_int[:-2]) & (sub_int[1:-1] > sub_int[2:])
                        floor = float(sub_int.max()) * 0.015
                        keep = np.where(local_max & (sub_int[1:-1] >= floor))[0] + 1
                        if len(keep) > 0:
                            sub_mz = sub_mz[keep]
                            sub_int = sub_int[keep]
                    cnt = len(sub_mz)
                    raw_counts_acc[pid].append(cnt)
                    if cnt > 0:
                        raw_mz_acc[pid].append(sub_mz.astype(np.float32, copy=True))
                        raw_int_acc[pid].append(sub_int.astype(np.float32, copy=True))
                else:
                    raw_counts_acc[pid].append(0)
            else:
                raw_counts_acc[pid].append(0)

    file_is_centroided = (
        sum(centroid_votes) >= len(centroid_votes) / 2.0
        if centroid_votes
        else True
    )

    slices: dict[int, PeptideSlice] = {}
    for t in targets:
        pid = t.peptide_id
        n_scans = len(rts_acc[pid])
        k_ch = len(channel_map[pid])
        k_al = len(alias_map[pid])

        if n_scans > 0:
            scan_rts = np.asarray(rts_acc[pid], dtype=np.float32)
            ch_mat = np.vstack(ch_acc[pid]).astype(np.float32, copy=False)
            al_mat = np.vstack(al_acc[pid]).astype(np.float32, copy=False)
            counts = np.asarray(raw_counts_acc[pid], dtype=np.int32)
            offsets = np.zeros(n_scans + 1, dtype=np.int32)
            np.cumsum(counts, out=offsets[1:])
            if raw_mz_acc[pid]:
                raw_mz = np.concatenate(raw_mz_acc[pid])
                raw_int = np.concatenate(raw_int_acc[pid])
            else:
                raw_mz = np.empty(0, dtype=np.float32)
                raw_int = np.empty(0, dtype=np.float32)
            if not file_is_centroided and len(prof_acc[pid]) == n_scans:
                prof_tensor: Optional[np.ndarray] = np.stack(prof_acc[pid], axis=0).astype(
                    np.float32, copy=False
                )
            else:
                prof_tensor = None
        else:
            scan_rts = np.empty(0, dtype=np.float32)
            ch_mat = np.empty((0, k_ch), dtype=np.float32)
            al_mat = np.empty((0, k_al), dtype=np.float32)
            offsets = np.zeros(1, dtype=np.int32)
            raw_mz = np.empty(0, dtype=np.float32)
            raw_int = np.empty(0, dtype=np.float32)
            prof_tensor = (
                np.empty((0, k_ch, PROFILE_GRID_LEN), dtype=np.float32)
                if not file_is_centroided
                else None
            )

        slices[pid] = PeptideSlice(
            peptide_id=pid,
            file_id=file_id,
            charge=t.charge,
            isotope_mzs=channel_map[pid],
            scan_rts=scan_rts,
            channel_intensities=ch_mat,
            aliasing_intensities=al_mat,
            raw_offsets=offsets,
            raw_mz=raw_mz,
            raw_intensity=raw_int,
            profile_grids=prof_tensor,
            is_centroided=file_is_centroided,
        )

    file_stats = {
        "ms1_count": ms1_count,
        "ms2_count": ms2_count,
        "rt_min_start": 0.0 if rt_start_file == float("inf") else rt_start_file,
        "rt_min_end": 0.0 if rt_end_file == float("-inf") else rt_end_file,
        "is_centroided": file_is_centroided,
    }
    return slices, ms2_triggers, file_stats


def trim_slice_to_rt_window(
    slc: PeptideSlice, rt_lo: float, rt_hi: float
) -> PeptideSlice:
    """Trim a full-gradient slice to a compact RT neighborhood before persisting to cache."""
    if len(slc.scan_rts) == 0:
        return slc
    mask = (slc.scan_rts >= rt_lo) & (slc.scan_rts <= rt_hi)
    idx = np.where(mask)[0]
    if len(idx) == 0:
        empty_prof = (
            np.empty(
                (0, slc.profile_grids.shape[1], slc.profile_grids.shape[2]),
                dtype=np.float32,
            )
            if slc.profile_grids is not None
            else None
        )
        empty_tims = (
            TimsSparseData(
                im_axis=slc.tims_sparse.im_axis.copy(),
                scan_idx=np.empty(0, dtype=slc.tims_sparse.scan_idx.dtype),
                im_idx=np.empty(0, dtype=slc.tims_sparse.im_idx.dtype),
                mz=np.empty(0, dtype=np.float32),
                intensity=np.empty(0, dtype=np.float32),
            )
            if slc.tims_sparse is not None
            else None
        )
        return PeptideSlice(
            peptide_id=slc.peptide_id,
            file_id=slc.file_id,
            charge=slc.charge,
            isotope_mzs=slc.isotope_mzs,
            scan_rts=np.empty(0, dtype=np.float32),
            channel_intensities=np.empty((0, slc.channel_intensities.shape[1]), dtype=np.float32),
            aliasing_intensities=np.empty((0, slc.aliasing_intensities.shape[1]), dtype=np.float32),
            raw_offsets=np.zeros(1, dtype=np.int32),
            raw_mz=np.empty(0, dtype=np.float32),
            raw_intensity=np.empty(0, dtype=np.float32),
            profile_grids=empty_prof,
            is_centroided=slc.is_centroided,
            tims_sparse=empty_tims,
        )
    i0 = int(idx[0])
    i1 = int(idx[-1]) + 1
    r0 = int(slc.raw_offsets[i0])
    r1 = int(slc.raw_offsets[i1])
    new_offsets = slc.raw_offsets[i0 : i1 + 1] - r0
    trimmed_prof = (
        slc.profile_grids[i0:i1].copy()
        if (slc.profile_grids is not None and len(slc.profile_grids) >= i1)
        else None
    )
    trimmed_tims: Optional[TimsSparseData] = None
    if slc.tims_sparse is not None:
        ts = slc.tims_sparse
        mask = (ts.scan_idx >= i0) & (ts.scan_idx < i1)
        sc_dtype = np.uint16 if (i1 - i0) < 65535 else np.uint32
        trimmed_tims = TimsSparseData(
            im_axis=ts.im_axis.copy(),
            scan_idx=(ts.scan_idx[mask] - i0).astype(sc_dtype, copy=True),
            im_idx=ts.im_idx[mask].copy(),
            mz=ts.mz[mask].copy(),
            intensity=ts.intensity[mask].copy(),
        )
    return PeptideSlice(
        peptide_id=slc.peptide_id,
        file_id=slc.file_id,
        charge=slc.charge,
        isotope_mzs=slc.isotope_mzs,
        scan_rts=slc.scan_rts[i0:i1].copy(),
        channel_intensities=slc.channel_intensities[i0:i1].copy(),
        aliasing_intensities=slc.aliasing_intensities[i0:i1].copy(),
        raw_offsets=new_offsets.astype(np.int32, copy=True),
        raw_mz=slc.raw_mz[r0:r1].copy(),
        raw_intensity=slc.raw_intensity[r0:r1].copy(),
        profile_grids=trimmed_prof,
        is_centroided=slc.is_centroided,
        tims_sparse=trimmed_tims,
    )


def merge_peptide_slices(
    base: PeptideSlice,
    extra: PeptideSlice,
    *,
    rt_dedup_tol_min: float = 1e-5,
) -> PeptideSlice:
    """Merge two PeptideSlices for the same (peptide, file), deduplicating by RT and sorting."""
    if (base.peptide_id, base.file_id, base.charge) != (
        extra.peptide_id,
        extra.file_id,
        extra.charge,
    ):
        raise ValueError("Cannot merge slices belonging to different peptide/file/charge.")
    if len(extra.scan_rts) == 0:
        return base
    if len(base.scan_rts) == 0:
        return extra
    if (
        base.channel_intensities.shape[1] != extra.channel_intensities.shape[1]
        or base.aliasing_intensities.shape[1] != extra.aliasing_intensities.shape[1]
    ):
        raise ValueError("Cannot merge slices with mismatched isotope channel dimensions.")
    if not np.array_equal(base.isotope_mzs, extra.isotope_mzs):
        raise ValueError("Cannot merge slices with different isotope channel centers.")

    base_rts = np.asarray(base.scan_rts, dtype=np.float32)
    extra_rts = np.asarray(extra.scan_rts, dtype=np.float32)

    # Filter out any extra scans whose RT is already present in base within tolerance
    keep_extra = np.ones(len(extra_rts), dtype=bool)
    if len(base_rts) > 0:
        idx = np.searchsorted(base_rts, extra_rts)
        left_i = np.clip(idx - 1, 0, len(base_rts) - 1)
        right_i = np.clip(idx, 0, len(base_rts) - 1)
        min_dist = np.minimum(
            np.abs(extra_rts - base_rts[left_i]),
            np.abs(extra_rts - base_rts[right_i]),
        )
        keep_extra = min_dist > rt_dedup_tol_min

    kept_idx = np.where(keep_extra)[0]
    if len(kept_idx) == 0:
        return base

    # Build combined scan list sorted by RT
    n_base = len(base_rts)
    n_extra = len(kept_idx)
    combined_rts = np.concatenate([base_rts, extra_rts[kept_idx]])
    order = np.argsort(combined_rts, kind="mergesort")

    combined_ch = np.vstack([base.channel_intensities, extra.channel_intensities[kept_idx]])[
        order
    ].astype(np.float32, copy=False)
    combined_al = np.vstack([base.aliasing_intensities, extra.aliasing_intensities[kept_idx]])[
        order
    ].astype(np.float32, copy=False)

    # Rebuild CSR raw spectrum arrays in merged scan order
    raw_mz_parts: list[np.ndarray] = []
    raw_int_parts: list[np.ndarray] = []
    counts = np.empty(len(order), dtype=np.int32)
    for out_i, src_i in enumerate(order):
        src_idx = int(src_i)
        if src_idx < n_base:
            r0 = int(base.raw_offsets[src_idx])
            r1 = int(base.raw_offsets[src_idx + 1])
            seg_mz = base.raw_mz[r0:r1]
            seg_int = base.raw_intensity[r0:r1]
        else:
            ex_i = int(kept_idx[src_idx - n_base])
            r0 = int(extra.raw_offsets[ex_i])
            r1 = int(extra.raw_offsets[ex_i + 1])
            seg_mz = extra.raw_mz[r0:r1]
            seg_int = extra.raw_intensity[r0:r1]
        cnt = r1 - r0
        counts[out_i] = cnt
        if cnt > 0:
            raw_mz_parts.append(seg_mz)
            raw_int_parts.append(seg_int)

    offsets = np.zeros(len(order) + 1, dtype=np.int32)
    np.cumsum(counts, out=offsets[1:])
    if raw_mz_parts:
        raw_mz = np.concatenate(raw_mz_parts).astype(np.float32, copy=False)
        raw_int = np.concatenate(raw_int_parts).astype(np.float32, copy=False)
    else:
        raw_mz = np.empty(0, dtype=np.float32)
        raw_int = np.empty(0, dtype=np.float32)

    prof_grids: Optional[np.ndarray] = None
    if (
        base.profile_grids is not None
        and extra.profile_grids is not None
        and base.profile_grids.shape[1:] == extra.profile_grids.shape[1:]
        and len(base.profile_grids) == n_base
        and len(extra.profile_grids) == len(extra_rts)
    ):
        prof_grids = np.concatenate(
            [base.profile_grids, extra.profile_grids[kept_idx]], axis=0
        )[order].astype(np.float32, copy=False)

    merged_tims: Optional[TimsSparseData] = None
    if base.tims_sparse is not None and extra.tims_sparse is not None:
        bts, ets = base.tims_sparse, extra.tims_sparse
        if np.array_equal(bts.im_axis, ets.im_axis):
            inv_order = np.empty(len(order), dtype=np.int32)
            inv_order[order] = np.arange(len(order), dtype=np.int32)
            b_sc = inv_order[bts.scan_idx.astype(np.int32)]
            extra_map = np.full(len(extra_rts), -1, dtype=np.int32)
            extra_map[kept_idx] = inv_order[n_base:]
            e_mapped = extra_map[ets.scan_idx.astype(np.int32)]
            e_keep = e_mapped >= 0
            all_sc = np.concatenate([b_sc, e_mapped[e_keep]])
            all_im = np.concatenate([bts.im_idx.astype(np.int32), ets.im_idx[e_keep].astype(np.int32)])
            all_mz = np.concatenate([bts.mz, ets.mz[e_keep]])
            all_y = np.concatenate([bts.intensity, ets.intensity[e_keep]])
            if len(all_sc) > 1:
                t_ord = np.lexsort((all_mz, all_sc))
                all_sc, all_im, all_mz, all_y = (
                    all_sc[t_ord],
                    all_im[t_ord],
                    all_mz[t_ord],
                    all_y[t_ord],
                )
            sc_dtype = np.uint16 if len(order) < 65535 else np.uint32
            im_dtype = np.uint16 if len(bts.im_axis) < 65535 else np.uint32
            merged_tims = TimsSparseData(
                im_axis=bts.im_axis.copy(),
                scan_idx=all_sc.astype(sc_dtype, copy=False),
                im_idx=all_im.astype(im_dtype, copy=False),
                mz=all_mz.astype(np.float32, copy=False),
                intensity=all_y.astype(np.float32, copy=False),
            )

    return PeptideSlice(
        peptide_id=base.peptide_id,
        file_id=base.file_id,
        charge=base.charge,
        isotope_mzs=base.isotope_mzs,
        scan_rts=combined_rts[order].astype(np.float32, copy=False),
        channel_intensities=combined_ch,
        aliasing_intensities=combined_al,
        raw_offsets=offsets,
        raw_mz=raw_mz,
        raw_intensity=raw_int,
        profile_grids=prof_grids,
        is_centroided=base.is_centroided and extra.is_centroided,
        tims_sparse=merged_tims,
    )


def extend_peptide_slice_rt(
    ms_path: str | Path,
    *,
    target: PeptideTarget,
    existing_slice: PeptideSlice,
    direction: str,
    extend_min: float = 3.0,
    ppm_tolerance: float = 10.0,
    is_reference: bool = False,
    anchor_rt_range: Optional[tuple[float, float]] = None,
) -> tuple[PeptideSlice, dict]:
    """Extract an additional RT segment from the raw MS file and merge into *existing_slice*."""
    if direction not in {"left", "right"}:
        raise ValueError(f"Unsupported extension direction: {direction!r}")
    step = max(0.1, float(extend_min))
    n_before = len(existing_slice.scan_rts)

    if n_before > 0:
        cur_lo = float(existing_slice.scan_rts[0])
        cur_hi = float(existing_slice.scan_rts[-1])
    elif anchor_rt_range is not None:
        cur_lo, cur_hi = float(anchor_rt_range[0]), float(anchor_rt_range[1])
    else:
        center = float(target.input_rt_min or 0.0)
        cur_lo, cur_hi = max(0.0, center), max(0.0, center)

    if direction == "left":
        extract_lo = max(0.0, cur_lo - step)
        extract_hi = cur_lo
        if extract_hi <= extract_lo + 1e-4:
            cached = [cur_lo, cur_hi] if n_before > 0 else None
            return existing_slice, {
                "added_scans": 0,
                "cached_rt_range": cached,
                "reached_boundary": True,
                "extract_window": [extract_lo, extract_hi],
            }
    else:
        extract_lo = cur_hi
        extract_hi = cur_hi + step

    if existing_slice.tims_sparse is not None:
        from hxscope.io.mobility import (
            attach_tims_sparse_to_slices,
            extract_tims_slices_single_pass,
            source_revision,
        )

        if source_revision(str(ms_path)):
            if existing_slice.is_centroided:
                extracted, _ = extract_tims_slices_single_pass(
                    str(ms_path),
                    file_id=existing_slice.file_id,
                    targets=[target],
                    ppm_tolerance=ppm_tolerance,
                    rt_windows={target.peptide_id: (extract_lo, extract_hi)},
                    is_reference=is_reference,
                    cached_isotope_mzs={target.peptide_id: existing_slice.isotope_mzs} if n_before else None,
                )
            else:
                extracted, _, _ = extract_slices_single_pass(
                    ms_path,
                    file_id=existing_slice.file_id,
                    targets=[target],
                    ppm_tolerance=ppm_tolerance,
                    rt_windows={target.peptide_id: (extract_lo, extract_hi)},
                    is_reference=is_reference,
                    capture_raw_window=True,
                    ms_levels=(1,),
                    cached_isotope_mzs={target.peptide_id: existing_slice.isotope_mzs} if n_before else None,
                )
                attach_tims_sparse_to_slices(str(ms_path), [target], extracted, ppm_tolerance)
            extra = extracted.get(target.peptide_id)
        else:
            extra = None
    else:
        extracted, _, _ = extract_slices_single_pass(
            ms_path,
            file_id=existing_slice.file_id,
            targets=[target],
            ppm_tolerance=ppm_tolerance,
            rt_windows={target.peptide_id: (extract_lo, extract_hi)},
            is_reference=is_reference,
            capture_raw_window=True,
            ms_levels=(1,),
            cached_isotope_mzs={target.peptide_id: existing_slice.isotope_mzs} if n_before else None,
        )
        extra = extracted.get(target.peptide_id)
    merged = (
        merge_peptide_slices(existing_slice, extra)
        if extra is not None
        else existing_slice
    )
    added_scans = len(merged.scan_rts) - n_before
    if len(merged.scan_rts) > 0:
        new_lo = float(merged.scan_rts[0])
        new_hi = float(merged.scan_rts[-1])
        cached_range: Optional[list[float]] = [new_lo, new_hi]
    else:
        new_lo, new_hi = cur_lo, cur_hi
        cached_range = None

    if direction == "left":
        reached_boundary = (
            added_scans == 0
            or extract_lo <= 1e-6
            or (new_lo > extract_lo + min(0.5, step * 0.25))
        )
    else:
        reached_boundary = (
            added_scans == 0
            or (new_hi < extract_hi - min(0.5, step * 0.25))
        )

    return merged, {
        "added_scans": int(added_scans),
        "cached_rt_range": cached_range,
        "reached_boundary": bool(reached_boundary),
        "extract_window": [float(extract_lo), float(extract_hi)],
    }


def _window_scans(rts: np.ndarray, start: float, end: float) -> np.ndarray:
    return (rts >= min(start, end)) & (rts <= max(start, end))


class WindowIntegralCache:
    """Reuse pre-mask integrals for identical scans of an immutable slice."""

    def __init__(self, max_entries: int = 128) -> None:
        self._limit = max_entries
        self._lock = Lock()
        self._entries: OrderedDict[
            tuple, tuple[ReferenceType[PeptideSlice], tuple[np.ndarray, np.ndarray, int]]
        ] = OrderedDict()

    def clear(self) -> None:
        with self._lock:
            # In-flight computations must not refill a cleared cache.
            self._entries = OrderedDict()

    def __call__(
        self,
        slc: PeptideSlice,
        rt_start: float,
        rt_end: float,
        target: Optional[PeptideTarget] = None,
        is_reference: bool = False,
    ) -> tuple[np.ndarray, np.ndarray, int]:
        chemistry = (target.max_exchangeable, tuple(target.natural_envelope)) if target else None
        scans = np.packbits(_window_scans(slc.scan_rts, rt_start, rt_end)).tobytes()
        revision = slc._archive_revision
        identity = (slc.file_id, slc.peptide_id, revision) if revision is not None else id(slc)
        key = (identity, is_reference, chemistry, scans)
        with self._lock:
            entries = self._entries
            hit = entries.get(key)
            if hit is not None and (revision is not None or hit[0]() is slc):
                entries.move_to_end(key)
                return hit[1]

        result = sum_slice_in_rt_window(slc, rt_start, rt_end, target, is_reference)
        result[0].setflags(write=False)
        result[1].setflags(write=False)
        with self._lock:
            if entries is self._entries:
                entries[key] = (ref(slc), result)
                if len(entries) > self._limit:
                    entries.popitem(last=False)
        return result


def sum_slice_in_rt_window(
    slc: PeptideSlice,
    rt_start: float,
    rt_end: float,
    target: Optional[PeptideTarget] = None,
    is_reference: bool = False,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Integrate channel and aliasing intensities across all scans inside [rt_start, rt_end].

    When 2D local profile grids are available on a profile-mode MS1 slice, sums the raw
    local profiles across the RT window first and runs true multi-Gaussian peak deconvolution
    with outer-flank baseline removal and 13C/2H mass-defect calibration. Falls back cleanly
    to summed channel intensities on centroided or legacy v1 slices.
    """
    if len(slc.scan_rts) == 0:
        return (
            np.zeros(len(slc.isotope_mzs), dtype=np.float64),
            np.zeros(slc.aliasing_intensities.shape[1], dtype=np.float64),
            0,
        )
    mask = _window_scans(slc.scan_rts, rt_start, rt_end)
    n_scans = int(mask.sum())
    if n_scans == 0:
        return (
            np.zeros(len(slc.isotope_mzs), dtype=np.float64),
            np.zeros(slc.aliasing_intensities.shape[1], dtype=np.float64),
            0,
        )

    if (
        slc.profile_grids is not None
        and not slc.is_centroided
        and slc.profile_grids.ndim == 3
        and slc.profile_grids.shape[0] == len(slc.scan_rts)
        and slc.profile_grids.shape[2] == PROFILE_GRID_LEN
    ):
        summed_profs = slc.profile_grids[mask].sum(axis=0, dtype=np.float64)
        max_exch = target.max_exchangeable if target is not None else None
        p0 = (
            np.asarray(target.natural_envelope, dtype=np.float64)
            if (target is not None and target.natural_envelope)
            else None
        )
        ch_sum, _ = deconvolve_profile_envelope(
            summed_profs,
            slc.isotope_mzs,
            charge=slc.charge,
            max_exchangeable=max_exch,
            natural_p0=p0,
            is_reference=is_reference,
        )
    else:
        ch_sum = slc.channel_intensities[mask].sum(axis=0, dtype=np.float64)

    al_sum = slc.aliasing_intensities[mask].sum(axis=0, dtype=np.float64)
    return ch_sum, al_sum, n_scans


def sum_raw_spectrum_in_rt_window(
    slc: PeptideSlice,
    rt_start: float,
    rt_end: float,
    bin_da: float = 0.002,
) -> tuple[np.ndarray, np.ndarray]:
    """Aggregate raw MS1 peaks inside [rt_start, rt_end] into a displayable (mz, intensity) trace."""
    if len(slc.scan_rts) == 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

    lo = min(rt_start, rt_end)
    hi = max(rt_start, rt_end)
    idx = np.where((slc.scan_rts >= lo) & (slc.scan_rts <= hi))[0]
    if len(idx) == 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

    if len(slc.raw_mz) > 0:
        r0 = int(slc.raw_offsets[int(idx[0])])
        r1 = int(slc.raw_offsets[int(idx[-1]) + 1])
        if r1 <= r0:
            return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
        mzs = slc.raw_mz[r0:r1].astype(np.float64)
        ints = slc.raw_intensity[r0:r1].astype(np.float64)
    elif slc.tims_sparse is not None and len(slc.tims_sparse.mz) > 0:
        ts = slc.tims_sparse
        s0, s1 = int(idx[0]), int(idx[-1])
        p0 = int(np.searchsorted(ts.scan_idx, s0, side="left"))
        p1 = int(np.searchsorted(ts.scan_idx, s1, side="right"))
        if p1 <= p0:
            return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
        mzs = ts.mz[p0:p1].astype(np.float64)
        ints = ts.intensity[p0:p1].astype(np.float64)
    else:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

    if len(mzs) == 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

    # Bin into fine m/z grid to merge repeated peaks across scans cleanly
    bins = np.round(mzs / bin_da).astype(np.int64)
    uniq_bins, inv = np.unique(bins, return_inverse=True)
    summed_int = np.bincount(inv, weights=ints)
    weighted_mz = np.bincount(inv, weights=mzs * ints) / np.maximum(summed_int, 1e-12)
    return weighted_mz, summed_int


def slice_xic_trace(
    slc: PeptideSlice, channel_indices: Optional[list[int]] = None
) -> np.ndarray:
    """Compute total XIC intensity across selected (or all) isotope channels."""
    if len(slc.scan_rts) == 0:
        return np.empty(0, dtype=np.float64)
    if channel_indices is None:
        return slc.channel_intensities.sum(axis=1, dtype=np.float64)
    valid = [k for k in channel_indices if 0 <= k < slc.channel_intensities.shape[1]]
    if not valid:
        return np.zeros(len(slc.scan_rts), dtype=np.float64)
    return slc.channel_intensities[:, valid].sum(axis=1, dtype=np.float64)


def estimate_xic_baseline_and_noise(xic: np.ndarray) -> tuple[float, float]:
    """Estimate robust chromatographic baseline level and baseline fluctuation (sigma).

    Separates the DC baseline offset (which can be large on profile spectra summed across
    many isotope channels) from the baseline fluctuation MAD, preventing false Low-SNR flags.
    """
    if len(xic) == 0:
        return 0.0, 1.0
    arr = np.asarray(xic, dtype=np.float64)
    q50 = float(np.percentile(arr, 50))
    lower = arr[arr <= q50]
    if len(lower) < 3:
        lower = arr
    baseline = float(np.median(lower))
    mad = float(np.median(np.abs(lower - baseline)))
    # Guard against degenerate zero-MAD synthetic traces while remaining sensitive on real data
    sigma = max(1.4826 * mad, baseline * 0.025, float(arr.max()) * 1e-4, 1.0)
    return baseline, sigma


def estimate_xic_baseline_noise(xic: np.ndarray) -> float:
    """Backward-compatible helper returning baseline fluctuation sigma."""
    _, sigma = estimate_xic_baseline_and_noise(xic)
    return sigma


def find_xic_peaks(
    rts: np.ndarray,
    xic: np.ndarray,
    min_width_min: float = 0.05,
    max_width_min: float = 2.0,
    max_candidates: int = 8,
) -> list[XicPeakCandidate]:
    """Detect chromatographic peak candidates and integration boundaries in an XIC."""
    from scipy.signal import find_peaks, savgol_filter

    n = len(rts)
    if n < 3 or float(xic.max()) <= 0.0:
        return []

    y = xic.astype(np.float64)
    # Light smoothing only for peak detection & boundary search
    if n >= 7:
        win = min(7, n if n % 2 == 1 else n - 1)
        y_smooth = np.maximum(0.0, savgol_filter(y, window_length=win, polyorder=2))
    elif n >= 5:
        y_smooth = np.maximum(0.0, savgol_filter(y, window_length=5, polyorder=2))
    else:
        y_smooth = y.copy()

    baseline, noise_sigma = estimate_xic_baseline_and_noise(y)
    global_max = float(y_smooth.max())
    if global_max <= 0.0:
        return []

    # Median scan spacing in minutes
    dt = float(np.median(np.diff(rts))) if n > 1 else 0.02
    dt = max(dt, 1e-4)
    min_dist_scans = max(1, int(round(min_width_min / dt)))

    net_max = max(0.0, global_max - baseline)
    peak_idxs, _ = find_peaks(
        y_smooth,
        height=baseline + max(net_max * 0.05, noise_sigma * 2.0),
        prominence=max(net_max * 0.03, noise_sigma * 1.0),
        distance=min_dist_scans,
    )
    if len(peak_idxs) == 0:
        # Fallback to single global maximum if peak is at edge or very narrow
        peak_idxs = np.array([int(np.argmax(y_smooth))], dtype=int)

    candidates: list[XicPeakCandidate] = []
    for p_idx in peak_idxs:
        apex_h = float(y_smooth[p_idx])
        apex_rt = float(rts[p_idx])
        net_apex = max(0.0, apex_h - baseline)
        # Integrate the core peak region (~30% net height, near FWHM) to avoid flank co-elution
        thresh = baseline + max(net_apex * 0.30, noise_sigma)

        # Walk left to valley or threshold
        left = int(p_idx)
        while left > 0:
            if y_smooth[left] <= thresh:
                break
            if left < p_idx and y_smooth[left - 1] > y_smooth[left] * 1.05 and (y_smooth[left] - baseline) < net_apex * 0.65:
                break
            if apex_rt - float(rts[left]) >= max_width_min * 0.5:
                break
            left -= 1

        # Walk right to valley or threshold
        right = int(p_idx)
        while right < n - 1:
            if y_smooth[right] <= thresh:
                break
            if right > p_idx and y_smooth[right + 1] > y_smooth[right] * 1.05 and (y_smooth[right] - baseline) < net_apex * 0.65:
                break
            if float(rts[right]) - apex_rt >= max_width_min * 0.5:
                break
            right += 1

        rt_start = float(rts[left])
        rt_end = float(rts[right])

        # Guarantee at least min_width_min centered around apex if signal is sharp
        if rt_end - rt_start < min_width_min:
            half = 0.5 * min_width_min
            rt_start = max(float(rts[0]), apex_rt - half)
            rt_end = min(float(rts[-1]), apex_rt + half)

        raw_peak_max = float(y[left : right + 1].max())
        net_seg = np.maximum(0.0, y[left : right + 1] - baseline)
        area = float(np.trapezoid(net_seg, rts[left : right + 1])) if right > left else max(0.0, raw_peak_max - baseline) * dt
        snr = max(0.0, (raw_peak_max - baseline) / noise_sigma)

        candidates.append(
            XicPeakCandidate(
                rt_start_min=rt_start,
                rt_end_min=rt_end,
                apex_rt_min=apex_rt,
                apex_intensity=raw_peak_max,
                area=area,
                snr=snr,
            )
        )

    candidates.sort(key=lambda c: c.area, reverse=True)
    return candidates[:max_candidates]
