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

from hxscope.core.xic import PeptideSlice, find_xic_peaks, target_channel_mzs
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
