"""TIMS profiles and per-row mobility selection."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock

import numpy as np

from hxscope.core.xic import (
    PROFILE_RAW_CROP_PPM,
    PeptideSlice,
    RAW_CHANNEL_CROP_PPM,
    TimsSparseData,
    _channel_crop_bands,
    find_xic_peaks,
    target_channel_mzs,
)
from hxscope.models import MSFileSpec, MeasurementResult, PeptideTarget


@lru_cache(maxsize=256)
def _scan_count(path: Path, revision: tuple) -> int:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as conn:
        row = conn.execute("SELECT NumScans FROM Frames WHERE MsMsType=0 LIMIT 1").fetchone()
        return int(row[0]) if row else 0


def source_revision(path: str) -> tuple | None:
    if not path:
        return None
    root = Path(path)
    if root.suffix.lower() != ".d":
        return None
    try:
        tdf = root.absolute() / "analysis.tdf"
        files = [tdf, tdf.with_name("analysis.tdf_bin")]
        wal = tdf.with_name("analysis.tdf-wal")
        if wal.exists() and wal.stat().st_size:
            files.append(wal)
        revision = tuple((s.st_size, s.st_mtime_ns) for s in map(Path.stat, files))
        if _scan_count(tdf, revision) > 1:
            return revision
    except (OSError, sqlite3.Error, ValueError, TypeError):
        pass
    return None


@dataclass(frozen=True)
class Window:
    start: float
    end: float
    channels: tuple[float, ...]
    ppm: float

    @classmethod
    def for_row(cls, target: PeptideTarget, run: MSFileSpec, row: MeasurementResult, ppm: float):
        centers = target_channel_mzs(target, is_reference=run.role == "reference")
        return cls(row.rt_start_min, row.rt_end_min, tuple(map(float, centers)), ppm)

    def key(self, path: str, revision: tuple) -> str:
        data = (1, path, revision, self.start, self.end, self.channels, self.ppm)
        return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def extract_profiles(path: str, windows: list[Window]) -> list[dict]:
    """Decode each active frame once. Sum the union of isotope bands before masking."""
    import opentimstdf

    reader = opentimstdf.Reader(path)
    starts = np.array([w.start for w in windows])
    ends = np.array([w.end for w in windows])
    bands = []
    for window in windows:
        centers = np.asarray(window.channels)
        radius = centers * (window.ppm * 1e-6)
        bands.append((centers - radius, centers + radius))
    profiles = [dict() for _ in windows]
    scans = 0
    max_end = float(ends.max()) if len(ends) else -math.inf
    for frame in reader.frames():
        if frame.msms_type:
            continue
        scans = max(scans, frame.num_scans)
        rt = float(np.float32(frame.time / 60))
        if rt > max_end:
            break
        active = np.flatnonzero((starts <= rt) & (rt <= ends))
        if not active.size:
            continue
        decoded = reader.decode_spectrum(frame)
        order = np.argsort(decoded.mz)
        mz = decoded.mz[order]
        for index in active:
            lo, hi = bands[index]
            left = np.searchsorted(mz, lo)
            right = np.searchsorted(mz, hi, side="right")
            left[1:] = np.maximum(left[1:], right[:-1])
            segments = [order[left[k]:right[k]] for k in np.flatnonzero(right > left)]
            if not segments:
                continue
            selected = np.concatenate(segments)
            im, inverse = np.unique(decoded.inv_mobility[selected], return_inverse=True)
            sums = np.bincount(inverse, weights=decoded.intensity[selected])
            profile = profiles[index]
            for x, y in zip(im.tolist(), sums.tolist()):
                profile[x] = profile.get(x, 0) + int(y)
    cal = reader.calibration()
    axis_values = {cal.scan_to_inv_mobility(i) for i in range(scans)}
    for profile in profiles:
        axis_values.update(profile)
    axis = sorted(axis_values)
    return [dict(axis=axis, intensity=[p.get(x, 0) for x in axis]) for p in profiles]


def pick_mobility_window(profile: dict, anchor: float | None = None) -> list[float] | None:
    """Select a supported peak near the reference on the reader's 1/K0 axis."""
    from scipy.ndimage import gaussian_filter1d

    x = np.asarray(profile["axis"], dtype=float)
    y = np.asarray(profile["intensity"], dtype=float)
    if len(x) < 5 or len(y) != len(x) or np.count_nonzero(y > 0) < 4:
        return None
    spacing = float(np.median(np.diff(x)))
    if spacing <= 0:
        return None
    smooth = gaussian_filter1d(y, min(5, 0.003 / spacing))
    peaks = find_xic_peaks(x, smooth, min_width_min=0.025, max_width_min=0.12, max_candidates=16)
    best = None
    score = 0.0
    for p in peaks:
        delta = abs(p.apex_rt_min - anchor) if anchor is not None else 0.0
        if delta > 0.08 or p.snr < 4:
            continue
        weight = p.area * math.exp(-0.5 * (delta / 0.035) ** 2)
        if weight <= score:
            continue
        pad = (p.rt_end_min - p.rt_start_min) * 0.22
        lo = max(float(x[0]), p.rt_start_min - pad)
        hi = min(float(x[-1]), p.rt_end_min + pad)
        signal = y[(x >= lo) & (x <= hi)]
        if np.count_nonzero(signal > 0) < 4 or signal.max() > 0.8 * signal.sum():
            continue
        score, best = weight, [lo, hi]
    return best


def save_profile(project: Path, key: str, profile: dict) -> None:
    directory = project / ".hxscope-mobility" / key[:2]
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as temp:
        json.dump(profile, temp, separators=(",", ":"))
    Path(temp.name).replace(directory / key)


def read_profile(project: Path, path: str, window: Window) -> dict | None:
    revision = source_revision(path)
    if revision is None:
        return None
    key = window.key(path, revision)
    try:
        profile = json.loads((project / ".hxscope-mobility" / key[:2] / key).read_bytes())
        x, y = profile["axis"], profile["intensity"]
        if (isinstance(x, list) and isinstance(y, list) and len(x) == len(y)
                and all(isinstance(v, (int, float)) and math.isfinite(v) for v in x + y)):
            return profile
    except (OSError, KeyError, ValueError, TypeError):
        pass
    profile = extract_profiles(path, [window])[0]
    if revision != source_revision(path):
        return None
    try:
        save_profile(project, key, profile)
    except OSError:
        pass
    return profile


_frame_lock = Lock()


@lru_cache(maxsize=16)
def _raw_frames(path: str, revision: tuple, start: float, end: float, low: float, high: float):
    import opentimstdf

    reader = opentimstdf.Reader(path)
    frames = []
    for frame in reader.frames():
        if frame.msms_type:
            continue
        rt = float(np.float32(frame.time / 60))
        if rt < start:
            continue
        if rt > end:
            break
        spectrum = reader.decode_spectrum(frame)
        keep = (spectrum.mz >= low) & (spectrum.mz <= high) & (spectrum.intensity > 0)
        mz = spectrum.mz[keep]
        intensity = spectrum.intensity[keep]
        im = spectrum.inv_mobility[keep]
        if len(mz) > 1:
            order = np.argsort(mz)
            mz, intensity, im = mz[order], intensity[order], im[order]
        frames.append((frame.id, rt, mz, intensity, im))
    if source_revision(path) != revision:
        raise ValueError("The TIMS file changed during extraction.")
    return frames


def gated_slice(
    path: str,
    target: PeptideTarget,
    base: PeptideSlice,
    ppm: float,
    window: list[float],
    *,
    rt_window: tuple[float, float] | None = None,
) -> PeptideSlice:
    """Filter native peaks before combining equal m/z values or building profiles."""
    revision = source_revision(path)
    if revision is None or not len(base.scan_rts):
        raise ValueError("An accessible TIMS ON file is required for mobility selection.")
    expected_rts = base.scan_rts
    if rt_window is not None:
        w_lo, w_hi = min(rt_window), max(rt_window)
        idx = np.flatnonzero((base.scan_rts >= w_lo) & (base.scan_rts <= w_hi))
        if len(idx) > 0:
            expected_rts = base.scan_rts[idx]
    start, end = float(expected_rts[0]), float(expected_rts[-1])
    masses = base.isotope_mzs
    with _frame_lock:
        frames = _raw_frames(
            path, revision, start, end, float(masses[0] - 1.5 / target.charge),
            float(masses[-1] + 2 / target.charge),
        )
    if not np.array_equal([frame[1] for frame in frames], expected_rts):
        raise ValueError("TIMS frame times differ from the original slice.")

    lo_im, hi_im = float(window[0]), float(window[1])
    rows = []
    for _, _, mz, intensity, im in frames:
        keep = (im >= lo_im) & (im <= hi_im)
        rows.append((mz[keep], intensity[keep]))
    return _assemble_slice(
        target, base.file_id, expected_rts.copy(), masses.copy(), base.is_centroided, rows, ppm
    )


def _assemble_slice(target, fid, times, centers, centroid, rows, ppm):
    from hxscope.core.xic import extract_slices_single_pass
    from hxscope.io.ms_reader import ScanRecord
    from hxscope.io.vendor_readers import _merge_duplicate_mz

    pid = target.peptide_id
    n = len(times)
    if len(rows) != n:
        raise ValueError("Incomplete TIMS frame sequence.")
    if not centroid or len(centers) < 2 or np.any(np.diff(centers) <= centers[1:] * 2e-6 * ppm):
        def scans():
            for i, (mz, y) in enumerate(rows):
                yield ScanRecord(i, 1, float(times[i]), *_merge_duplicate_mz(mz, y), is_centroided=centroid)

        return extract_slices_single_pass(
            "", fid, [target], ppm, rt_windows={pid: (float(times[0]), float(times[-1]))},
            cached_isotope_mzs={pid: centers}, scans=scans(),
        )[0][pid]

    mz = np.concatenate([r[0] for r in rows])
    intensity = np.concatenate([r[1] for r in rows]).astype(np.float32)
    frame = np.repeat(np.arange(n), [len(r[0]) for r in rows])
    if len(mz):
        first = np.r_[0, 1 + np.flatnonzero((mz[1:] != mz[:-1]) | (frame[1:] != frame[:-1]))]
        mz = mz[first]
        intensity = np.add.reduceat(intensity, first, dtype=float).astype(np.float32)
        frame = frame[first]
    offsets = np.r_[0, np.cumsum(np.bincount(frame, minlength=n))].astype(np.int32)

    def collect(masses):
        tol = masses * (ppm * 1e-6)
        channel = np.searchsorted(masses + tol, mz)
        valid = (channel < len(masses)) & (mz >= (masses - tol)[np.minimum(len(masses) - 1, channel)])
        bins = frame[valid] * len(masses) + channel[valid]
        return np.bincount(bins, weights=intensity[valid], minlength=n * len(masses)).reshape(n, -1).astype(np.float32)

    alias = centers[:min(len(centers) - 1, 8)] + (centers[1] - centers[0]) * 0.5
    return PeptideSlice(pid, fid, target.charge, centers, times, collect(centers), collect(alias),
                        offsets, mz.astype(np.float32), intensity)


def gated_slices(run, targets, store, windows, ppm):
    """Decode each MS1 frame once and release completed targets as RT advances."""
    import opentimstdf

    specs, bounds, rows = [], [], []
    for pid, (lo, hi) in windows.items():
        target = targets[pid]
        base = store.read_slice(run.file_id, pid)
        if base is None or not len(base.scan_rts):
            raise ValueError("Missing base slice for TIMS extraction.")
        x = base.isotope_mzs
        specs.append((target, run.file_id, base.scan_rts.copy(), x.copy(), base.is_centroided))
        bounds.append([base.scan_rts[0], base.scan_rts[-1], x[0] - 1.5 / target.charge,
                       x[-1] + 2 / target.charge, lo, hi])
        rows.append([])
    if not specs:
        return
    starts, ends, low, high, lower_im, upper_im = np.array(bounds).T

    def finish(rt):
        for i in np.flatnonzero(ends < rt):
            yield _assemble_slice(*specs[i], rows[i], ppm)
            rows[i].clear()
            ends[i] = np.nan

    reader = opentimstdf.Reader(run.path)
    for frame in reader.frames():
        if frame.msms_type:
            continue
        rt = float(np.float32(frame.time / 60))
        yield from finish(rt)
        active = np.flatnonzero((starts <= rt) & (rt <= ends))
        if not len(active):
            continue
        spectrum = reader.decode_spectrum(frame)
        order = np.argsort(spectrum.mz)
        mz = spectrum.mz[order]
        im = spectrum.inv_mobility[order]
        intensity = spectrum.intensity[order]
        left = np.searchsorted(mz, low[active])
        right = np.searchsorted(mz, high[active], side="right")
        for i, a, b in zip(active, left, right):
            times = specs[i][2]
            if len(rows[i]) >= len(times) or times[len(rows[i])] != rt:
                raise ValueError("TIMS frame times differ from the original slice.")
            x = im[a:b]
            keep = (x >= lower_im[i]) & (x <= upper_im[i]) & (intensity[a:b] > 0)
            rows[i].append((mz[a:b][keep], intensity[a:b][keep]))
    yield from finish(np.inf)


def _calibrated_im_axis(cal, num_scans: int) -> tuple[np.ndarray, bool]:
    """Return sorted ascending float32 1/K0 axis and whether raw scan index is descending."""
    if num_scans <= 0:
        return np.empty(0, dtype=np.float32), False
    raw = np.array([cal.scan_to_inv_mobility(i) for i in range(num_scans)], dtype=np.float64)
    if len(raw) > 1 and raw[0] > raw[-1]:
        return raw[::-1].astype(np.float32), True
    return np.sort(raw).astype(np.float32), False


def _frame_im_indices(im: np.ndarray, cal, max_scans: int, descending: bool) -> np.ndarray:
    """Vectorized O(1) per-frame conversion from 1/K0 to sorted ascending im_axis index."""
    if max_scans <= 0 or len(im) == 0:
        return np.empty(len(im), dtype=np.uint16)
    raw_idx = np.rint((im - cal.im_intercept) / cal.im_slope).astype(np.int32)
    np.clip(raw_idx, 0, max_scans - 1, out=raw_idx)
    if descending:
        raw_idx = (max_scans - 1) - raw_idx
    dtype = np.uint16 if max_scans < 65535 else np.uint32
    return raw_idx.astype(dtype, copy=False)


def _extract_tims_frame_targets(
    mz: np.ndarray,
    im_idx: np.ndarray,
    inten: np.ndarray,
    active: np.ndarray,
    band_starts: np.ndarray,
    band_counts: np.ndarray,
    flat_lo: np.ndarray,
    flat_hi: np.ndarray,
    rts_acc,
    sc_acc,
    im_acc,
    mz_acc,
    int_acc,
    rt: float,
) -> None:
    """Extract channel-cropped peaks for all active targets in one vectorized searchsorted pass."""
    # Narrow the frame once to active peptides' band ranges via per-target slices on pre-indexed bands
    for idx in active.tolist():
        s_i = len(rts_acc[idx])
        rts_acc[idx].append(rt)
        b0 = int(band_starts[idx])
        b1 = b0 + int(band_counts[idx])
        if b1 <= b0:
            continue
        # Quick coarse slice on peptide's [first_lo, last_hi] before per-band searchsorted
        p0 = int(np.searchsorted(mz, flat_lo[b0], side="left"))
        p1 = int(np.searchsorted(mz, flat_hi[b1 - 1], side="right"))
        if p1 <= p0:
            continue
        sub_mz = mz[p0:p1]
        left = np.searchsorted(sub_mz, flat_lo[b0:b1], side="left")
        right = np.searchsorted(sub_mz, flat_hi[b0:b1], side="right")
        nonempty = np.flatnonzero(right > left)
        if not len(nonempty):
            continue
        sub_im = im_idx[p0:p1]
        sub_y = inten[p0:p1]
        if len(nonempty) == 1:
            k = int(nonempty[0])
            a, b = int(left[k]), int(right[k])
            m_p = sub_mz[a:b]
            im_p = sub_im[a:b]
            y_p = sub_y[a:b]
        else:
            m_p = np.concatenate([sub_mz[int(left[k]) : int(right[k])] for k in nonempty])
            im_p = np.concatenate([sub_im[int(left[k]) : int(right[k])] for k in nonempty])
            y_p = np.concatenate([sub_y[int(left[k]) : int(right[k])] for k in nonempty])
        sc_acc[idx].append(np.full(len(m_p), s_i, dtype=np.uint16 if s_i < 65535 else np.uint32))
        im_acc[idx].append(im_p)
        mz_acc[idx].append(m_p)
        int_acc[idx].append(y_p)


def _collect_channel_matrix(
    scan_idx: np.ndarray,
    mz: np.ndarray,
    intensity: np.ndarray,
    n_scans: int,
    masses: np.ndarray,
    ppm: float,
) -> np.ndarray:
    """Vectorized [n_scans, len(masses)] channel summation from sparse peaks."""
    k = len(masses)
    if n_scans == 0 or k == 0 or len(mz) == 0:
        return np.zeros((n_scans, k), dtype=np.float32)
    tol = masses * (ppm * 1e-6)
    if k > 1 and np.any(np.diff(masses) <= masses[1:] * 2e-6 * ppm):
        out = np.zeros((n_scans, k), dtype=np.float32)
        for j in range(k):
            lo, hi = masses[j] - tol[j], masses[j] + tol[j]
            m = (mz >= lo) & (mz <= hi)
            if np.any(m):
                out[:, j] = np.bincount(
                    scan_idx[m].astype(np.int32), weights=intensity[m], minlength=n_scans
                )
        return out
    ch = np.searchsorted(masses + tol, mz)
    valid = (ch < k) & (mz >= (masses - tol)[np.minimum(k - 1, ch)])
    if not np.any(valid):
        return np.zeros((n_scans, k), dtype=np.float32)
    bins = scan_idx[valid].astype(np.int64) * k + ch[valid].astype(np.int64)
    return (
        np.bincount(bins, weights=intensity[valid], minlength=n_scans * k)
        .reshape(n_scans, k)
        .astype(np.float32)
    )


def profile_from_tims_sparse(
    slc: PeptideSlice,
    rt_start: float,
    rt_end: float,
    ppm: float,
    channels: np.ndarray | None = None,
) -> dict | None:
    """Compute a 1/K0 mobilogram offline (<1 ms) directly from SliceStore v3 tims_sparse."""
    ts = slc.tims_sparse
    if ts is None or len(ts.im_axis) == 0:
        return None
    lo, hi = min(rt_start, rt_end), max(rt_start, rt_end)
    axis = ts.im_axis.astype(np.float64).tolist()
    if len(slc.scan_rts) == 0 or len(ts.mz) == 0:
        return {"axis": axis, "intensity": [0] * len(axis)}
    s0 = int(np.searchsorted(slc.scan_rts, lo, side="left"))
    s1 = int(np.searchsorted(slc.scan_rts, hi, side="right")) - 1
    if s1 < s0:
        return {"axis": axis, "intensity": [0] * len(axis)}
    p0 = int(np.searchsorted(ts.scan_idx, s0, side="left"))
    p1 = int(np.searchsorted(ts.scan_idx, s1, side="right"))
    if p1 <= p0:
        return {"axis": axis, "intensity": [0] * len(axis)}

    mz = ts.mz[p0:p1]
    im_idx = ts.im_idx[p0:p1]
    inten = ts.intensity[p0:p1]
    centers = np.asarray(channels if channels is not None else slc.isotope_mzs, dtype=np.float64)
    if len(centers) == 0:
        return {"axis": axis, "intensity": [0] * len(axis)}
    tol = centers * (ppm * 1e-6)
    ch = np.searchsorted(centers + tol, mz)
    valid = (ch < len(centers)) & (mz >= (centers - tol)[np.minimum(len(centers) - 1, ch)])
    if not np.any(valid):
        return {"axis": axis, "intensity": [0] * len(axis)}
    sums = np.bincount(
        im_idx[valid].astype(np.int32),
        weights=inten[valid],
        minlength=len(ts.im_axis),
    )
    return {"axis": axis, "intensity": [int(round(v)) for v in sums.tolist()]}


def gate_from_tims_sparse(
    slc: PeptideSlice,
    window: list[float] | tuple[float, float],
    ppm: float,
    *,
    rt_window: tuple[float, float] | None = None,
) -> PeptideSlice:
    """Apply a 1/K0 mobility gate offline (~1-2 ms) directly from SliceStore v3 tims_sparse."""
    from hxscope.core.peak_picking import PROFILE_GRID_LEN, extract_scan_local_profiles

    ts = slc.tims_sparse
    if ts is None or len(ts.im_axis) == 0:
        raise ValueError("Slice does not contain v3 TIMS sparse data.")
    lo_im, hi_im = float(window[0]), float(window[1])
    im_lo_idx = int(np.searchsorted(ts.im_axis, lo_im, side="left"))
    im_hi_idx = int(np.searchsorted(ts.im_axis, hi_im, side="right")) - 1

    rts = slc.scan_rts
    s_offset = 0
    if rt_window is not None and len(rts) > 0:
        w_lo, w_hi = min(rt_window), max(rt_window)
        s0 = int(np.searchsorted(rts, w_lo, side="left"))
        s1 = int(np.searchsorted(rts, w_hi, side="right"))
        if s1 > s0:
            rts = rts[s0:s1]
            s_offset = s0
            p0 = int(np.searchsorted(ts.scan_idx, s0, side="left"))
            p1 = int(np.searchsorted(ts.scan_idx, s1 - 1, side="right"))
            sc_slice = ts.scan_idx[p0:p1]
            im_slice = ts.im_idx[p0:p1]
            mz_slice = ts.mz[p0:p1]
            int_slice = ts.intensity[p0:p1]
        else:
            sc_slice = ts.scan_idx
            im_slice = ts.im_idx
            mz_slice = ts.mz
            int_slice = ts.intensity
    else:
        sc_slice = ts.scan_idx
        im_slice = ts.im_idx
        mz_slice = ts.mz
        int_slice = ts.intensity

    n_scans = len(rts)
    centers = slc.isotope_mzs
    k_ch = len(centers)
    step = (centers[1] - centers[0]) if k_ch > 1 else (1.0 / max(1, slc.charge))
    k_al = slc.aliasing_intensities.shape[1] if slc.aliasing_intensities.ndim == 2 else min(max(k_ch - 1, 0), 8)
    alias = centers[:k_al] + 0.5 * step

    if im_hi_idx < im_lo_idx or len(sc_slice) == 0:
        keep_mask = np.zeros(len(sc_slice), dtype=bool)
    else:
        keep_mask = (im_slice >= im_lo_idx) & (im_slice <= im_hi_idx)

    sc_k = (sc_slice[keep_mask].astype(np.int32) - s_offset)
    im_k = im_slice[keep_mask]
    mz_k = mz_slice[keep_mask]
    y_k = int_slice[keep_mask]

    if slc.is_centroided:
        ch_mat = _collect_channel_matrix(sc_k, mz_k, y_k, n_scans, centers, ppm)
        al_mat = _collect_channel_matrix(sc_k, mz_k, y_k, n_scans, alias, ppm)
        prof_grids = None
    else:
        # Profile TIMS reference runs (small scan count): rebuild 41-bin local profile grids
        prof_grids = np.zeros((n_scans, k_ch, PROFILE_GRID_LEN), dtype=np.float32)
        ch_mat = np.zeros((n_scans, k_ch), dtype=np.float32)
        al_mat = np.zeros((n_scans, k_al), dtype=np.float32)
        if len(sc_k) > 0:
            counts = np.bincount(sc_k, minlength=n_scans)
            offs = np.r_[0, np.cumsum(counts)]
            for i in np.flatnonzero(counts > 0):
                a, b = int(offs[i]), int(offs[i + 1])
                smz = mz_k[a:b].astype(np.float64)
                sy = y_k[a:b].astype(np.float64)
                if len(smz) > 1:
                    uniq_mask = np.r_[True, smz[1:] != smz[:-1]]
                    if not np.all(uniq_mask):
                        starts_u = np.flatnonzero(uniq_mask)
                        smz = smz[starts_u]
                        sy = np.add.reduceat(sy, starts_u)
                pg, xv = extract_scan_local_profiles(smz, sy, centers)
                prof_grids[i] = pg
                ch_mat[i] = xv
                if k_al > 0:
                    _, av = extract_scan_local_profiles(smz, sy, alias)
                    al_mat[i] = av

    sc_dtype = np.uint16 if n_scans < 65535 else np.uint32
    gated_sparse = TimsSparseData(
        im_axis=ts.im_axis,
        scan_idx=sc_k.astype(sc_dtype, copy=False),
        im_idx=im_k.copy(),
        mz=mz_k.copy(),
        intensity=y_k.copy(),
    )
    return PeptideSlice(
        peptide_id=slc.peptide_id,
        file_id=slc.file_id,
        charge=slc.charge,
        isotope_mzs=centers.copy(),
        scan_rts=rts.copy(),
        channel_intensities=ch_mat,
        aliasing_intensities=al_mat,
        raw_offsets=np.zeros(n_scans + 1, dtype=np.int32),
        raw_mz=np.empty(0, dtype=np.float32),
        raw_intensity=np.empty(0, dtype=np.float32),
        profile_grids=prof_grids,
        is_centroided=slc.is_centroided,
        tims_sparse=gated_sparse,
    )


def extract_tims_slices_single_pass(
    path: str,
    file_id: int,
    targets: list[PeptideTarget],
    ppm_tolerance: float,
    rt_windows: dict[int, tuple[float, float]] | None = None,
    *,
    is_reference: bool = False,
    cached_isotope_mzs: dict[int, np.ndarray] | None = None,
) -> tuple[dict[int, PeptideSlice], dict]:
    """Single-pass extraction of channel-cropped (+/-40 ppm) 4D TIMS PeptideSlices."""
    import opentimstdf

    reader = opentimstdf.Reader(str(path))
    cal = reader.calibration()
    crop_ppm = max(RAW_CHANNEL_CROP_PPM, ppm_tolerance * 1.5)

    n_targets = len(targets)
    pids = [t.peptide_id for t in targets]
    channels_list: list[np.ndarray] = []
    aliases_list: list[np.ndarray] = []
    bands_lo: list[np.ndarray] = []
    bands_hi: list[np.ndarray] = []
    starts = np.full(n_targets, -np.inf, dtype=np.float64)
    ends = np.full(n_targets, np.inf, dtype=np.float64)

    for idx, t in enumerate(targets):
        pid = t.peptide_id
        ch = (
            cached_isotope_mzs[pid]
            if (cached_isotope_mzs is not None and pid in cached_isotope_mzs)
            else target_channel_mzs(t, is_reference=is_reference)
        )
        step = (ch[1] - ch[0]) if len(ch) > 1 else (1.0 / t.charge)
        al = ch[: min(len(ch) - 1, 8)] + 0.5 * step
        blo, bhi = _channel_crop_bands(ch, al, crop_ppm)
        channels_list.append(ch)
        aliases_list.append(al)
        bands_lo.append(blo)
        bands_hi.append(bhi)
        if rt_windows is not None and pid in rt_windows:
            starts[idx], ends[idx] = rt_windows[pid]

    rts_acc: list[list[float]] = [[] for _ in range(n_targets)]
    sc_acc: list[list[np.ndarray]] = [[] for _ in range(n_targets)]
    im_acc: list[list[np.ndarray]] = [[] for _ in range(n_targets)]
    mz_acc: list[list[np.ndarray]] = [[] for _ in range(n_targets)]
    int_acc: list[list[np.ndarray]] = [[] for _ in range(n_targets)]

    band_starts = np.zeros(n_targets, dtype=np.int32)
    band_counts = np.zeros(n_targets, dtype=np.int32)
    cursor = 0
    for idx in range(n_targets):
        band_starts[idx] = cursor
        cnt = len(bands_lo[idx])
        band_counts[idx] = cnt
        cursor += cnt
    flat_lo = np.concatenate(bands_lo) if cursor else np.empty(0, dtype=np.float64)
    flat_hi = np.concatenate(bands_hi) if cursor else np.empty(0, dtype=np.float64)

    ms1_count = 0
    ms2_count = 0
    max_scans = 0
    rt_start_file = float("inf")
    rt_end_file = float("-inf")
    im_axis: np.ndarray | None = None
    im_descending = False
    max_end = float(ends.max()) if n_targets and np.all(np.isfinite(ends)) else float("inf")

    for frame in reader.frames():
        if frame.msms_type:
            ms2_count += 1
            continue
        ms1_count += 1
        rt = float(np.float32(frame.time / 60.0))
        if rt < rt_start_file:
            rt_start_file = rt
        if rt > rt_end_file:
            rt_end_file = rt
        if frame.num_scans > max_scans:
            max_scans = int(frame.num_scans)
            im_axis, im_descending = _calibrated_im_axis(cal, max_scans)
        if rt > max_end:
            continue
        active = np.flatnonzero((starts <= rt) & (rt <= ends))
        if not len(active):
            continue
        sp = reader.decode_spectrum(frame)
        if len(sp.mz) == 0:
            for idx in active.tolist():
                rts_acc[idx].append(rt)
            continue
        pos = sp.intensity > 0
        if not np.any(pos):
            for idx in active.tolist():
                rts_acc[idx].append(rt)
            continue
        raw_mz = sp.mz[pos]
        order = np.argsort(raw_mz)
        mz = raw_mz[order].astype(np.float32, copy=False)
        inten = sp.intensity[pos][order].astype(np.float32, copy=False)
        im_idx_frame = _frame_im_indices(sp.inv_mobility[pos][order], cal, max_scans, im_descending)
        _extract_tims_frame_targets(
            mz,
            im_idx_frame,
            inten,
            active,
            band_starts,
            band_counts,
            flat_lo,
            flat_hi,
            rts_acc,
            sc_acc,
            im_acc,
            mz_acc,
            int_acc,
            rt,
        )

    if im_axis is None:
        im_axis = np.empty(0, dtype=np.float32)

    slices: dict[int, PeptideSlice] = {}
    for idx, t in enumerate(targets):
        pid = pids[idx]
        scan_rts = np.asarray(rts_acc[idx], dtype=np.float32)
        n_scans = len(scan_rts)
        ch = channels_list[idx]
        al = aliases_list[idx]
        if sc_acc[idx]:
            sc_dtype = np.uint16 if n_scans < 65535 else np.uint32
            sc_all = np.concatenate(sc_acc[idx]).astype(sc_dtype, copy=False)
            im_all = np.concatenate(im_acc[idx])
            mz_all = np.concatenate(mz_acc[idx])
            y_all = np.concatenate(int_acc[idx])
        else:
            sc_all = np.empty(0, dtype=np.uint16)
            im_all = np.empty(0, dtype=np.uint16)
            mz_all = np.empty(0, dtype=np.float32)
            y_all = np.empty(0, dtype=np.float32)

        ch_mat = _collect_channel_matrix(sc_all, mz_all, y_all, n_scans, ch, ppm_tolerance)
        al_mat = _collect_channel_matrix(sc_all, mz_all, y_all, n_scans, al, ppm_tolerance)
        slices[pid] = PeptideSlice(
            peptide_id=pid,
            file_id=file_id,
            charge=t.charge,
            isotope_mzs=ch,
            scan_rts=scan_rts,
            channel_intensities=ch_mat,
            aliasing_intensities=al_mat,
            raw_offsets=np.zeros(n_scans + 1, dtype=np.int32),
            raw_mz=np.empty(0, dtype=np.float32),
            raw_intensity=np.empty(0, dtype=np.float32),
            profile_grids=None,
            is_centroided=True,
            tims_sparse=TimsSparseData(
                im_axis=im_axis,
                scan_idx=sc_all,
                im_idx=im_all,
                mz=mz_all,
                intensity=y_all,
            ),
        )

    stats = {
        "ms1_count": ms1_count,
        "ms2_count": ms2_count,
        "rt_min_start": 0.0 if rt_start_file == float("inf") else rt_start_file,
        "rt_min_end": 0.0 if rt_end_file == float("-inf") else rt_end_file,
        "is_centroided": True,
    }
    return slices, stats


def attach_tims_sparse_to_slices(
    path: str,
    targets: list[PeptideTarget],
    slices: dict[int, PeptideSlice],
    ppm_tolerance: float,
) -> None:
    """Attach channel-cropped 4D TimsSparseData in-place to existing PeptideSlices (e.g. reference runs)."""
    import opentimstdf

    active_targets = [t for t in targets if t.peptide_id in slices and len(slices[t.peptide_id].scan_rts) > 0]
    if not active_targets:
        return
    reader = opentimstdf.Reader(str(path))
    cal = reader.calibration()

    n_t = len(active_targets)
    starts = np.empty(n_t, dtype=np.float64)
    ends = np.empty(n_t, dtype=np.float64)
    bands_lo: list[np.ndarray] = []
    bands_hi: list[np.ndarray] = []
    expected_rts: list[np.ndarray] = []
    cursors = [0] * n_t

    for i, t in enumerate(active_targets):
        slc = slices[t.peptide_id]
        expected_rts.append(slc.scan_rts)
        starts[i] = float(slc.scan_rts[0])
        ends[i] = float(slc.scan_rts[-1])
        ch = slc.isotope_mzs
        step = (ch[1] - ch[0]) if len(ch) > 1 else (1.0 / t.charge)
        k_al = slc.aliasing_intensities.shape[1] if slc.aliasing_intensities.ndim == 2 else min(max(len(ch) - 1, 0), 8)
        al = ch[:k_al] + 0.5 * step
        base_crop = RAW_CHANNEL_CROP_PPM if slc.is_centroided else PROFILE_RAW_CROP_PPM
        crop_ppm = max(base_crop, ppm_tolerance * 1.5)
        blo, bhi = _channel_crop_bands(ch, al, crop_ppm)
        bands_lo.append(blo)
        bands_hi.append(bhi)

    sc_acc: list[list[np.ndarray]] = [[] for _ in range(n_t)]
    im_acc: list[list[np.ndarray]] = [[] for _ in range(n_t)]
    mz_acc: list[list[np.ndarray]] = [[] for _ in range(n_t)]
    int_acc: list[list[np.ndarray]] = [[] for _ in range(n_t)]
    im_axis: np.ndarray | None = None
    im_descending = False
    max_scans = 0
    max_end = float(ends.max())

    for frame in reader.frames():
        if frame.msms_type:
            continue
        if frame.num_scans > max_scans:
            max_scans = int(frame.num_scans)
            im_axis, im_descending = _calibrated_im_axis(cal, max_scans)
        rt = float(np.float32(frame.time / 60.0))
        if rt > max_end:
            break
        active = np.flatnonzero((starts <= rt) & (rt <= ends))
        if not len(active):
            continue
        sp = reader.decode_spectrum(frame)
        if len(sp.mz) == 0:
            for i in active.tolist():
                if cursors[i] < len(expected_rts[i]) and expected_rts[i][cursors[i]] == rt:
                    cursors[i] += 1
            continue
        pos = sp.intensity > 0
        if not np.any(pos):
            for i in active.tolist():
                if cursors[i] < len(expected_rts[i]) and expected_rts[i][cursors[i]] == rt:
                    cursors[i] += 1
            continue
        raw_mz = sp.mz[pos]
        order = np.argsort(raw_mz)
        mz = raw_mz[order].astype(np.float32, copy=False)
        inten = sp.intensity[pos][order].astype(np.float32, copy=False)
        im_idx_frame = _frame_im_indices(sp.inv_mobility[pos][order], cal, max_scans, im_descending)
        for i in active.tolist():
            rts_i = expected_rts[i]
            cur = cursors[i]
            while cur < len(rts_i) and rts_i[cur] < rt:
                cur += 1
            if cur >= len(rts_i) or rts_i[cur] != rt:
                cursors[i] = cur
                continue
            s_i = cur
            cursors[i] = cur + 1
            blo, bhi = bands_lo[i], bands_hi[i]
            if not len(blo):
                continue
            p0 = int(np.searchsorted(mz, blo[0], side="left"))
            p1 = int(np.searchsorted(mz, bhi[-1], side="right"))
            if p1 <= p0:
                continue
            sub_mz = mz[p0:p1]
            left = np.searchsorted(sub_mz, blo, side="left")
            right = np.searchsorted(sub_mz, bhi, side="right")
            nonempty = np.flatnonzero(right > left)
            if not len(nonempty):
                continue
            sub_im = im_idx_frame[p0:p1]
            sub_y = inten[p0:p1]
            if len(nonempty) == 1:
                k = int(nonempty[0])
                a, b = int(left[k]), int(right[k])
                m_p = sub_mz[a:b]
                im_p = sub_im[a:b]
                y_p = sub_y[a:b]
            else:
                m_p = np.concatenate([sub_mz[int(left[k]) : int(right[k])] for k in nonempty])
                im_p = np.concatenate([sub_im[int(left[k]) : int(right[k])] for k in nonempty])
                y_p = np.concatenate([sub_y[int(left[k]) : int(right[k])] for k in nonempty])
            sc_acc[i].append(np.full(len(m_p), s_i, dtype=np.uint16 if s_i < 65535 else np.uint32))
            im_acc[i].append(im_p)
            mz_acc[i].append(m_p)
            int_acc[i].append(y_p)

    if im_axis is None:
        return
    for i, t in enumerate(active_targets):
        slc = slices[t.peptide_id]
        n_scans = len(slc.scan_rts)
        if sc_acc[i]:
            sc_dtype = np.uint16 if n_scans < 65535 else np.uint32
            sc_all = np.concatenate(sc_acc[i]).astype(sc_dtype, copy=False)
            im_all = np.concatenate(im_acc[i])
            mz_all = np.concatenate(mz_acc[i])
            y_all = np.concatenate(int_acc[i])
        else:
            sc_all = np.empty(0, dtype=np.uint16)
            im_all = np.empty(0, dtype=np.uint16)
            mz_all = np.empty(0, dtype=np.float32)
            y_all = np.empty(0, dtype=np.float32)
        slc.tims_sparse = TimsSparseData(
            im_axis=im_axis,
            scan_idx=sc_all,
            im_idx=im_all,
            mz=mz_all,
            intensity=y_all,
        )
        # TimsSparseData supersedes raw_mz/raw_intensity for display spectrum rendering.
        slc.raw_offsets = np.zeros(n_scans + 1, dtype=np.int32)
        slc.raw_mz = np.empty(0, dtype=np.float32)
        slc.raw_intensity = np.empty(0, dtype=np.float32)
