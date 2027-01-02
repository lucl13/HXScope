"""Read-only candidate scoring and live QC controls."""
import json
import math
import weakref
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, replace
from statistics import median
from threading import Condition
from typing import Literal

import numpy as np
from pydantic import Field

from hxscope.core.deuterated import WindowSeries, evaluate_window_override
from hxscope.core.xic import PeptideSlice, WindowIntegralCache, find_xic_peaks
from hxscope.mcp.workflow import Arguments
from hxscope.models import AnalysisConfig, FitMode, MeasurementResult, MSFileSpec, PeptideTarget
from hxscope.storage.history import version


class Row(Arguments):
    peptide_id: int
    file_id: int


class Window(Arguments):
    rt_start_min: float
    rt_end_min: float
    fit_mode: FitMode | None = None
    masked_channels: list[int] | None = None


class Batch(Row):
    """Evaluate 1–64 RT, fit and mask candidates with baseline interference diagnostics. No writes."""

    windows: list[Window] = Field(min_length=1, max_length=64)


class Optimize(Row):
    """Run once per row for baseline interference diagnostics and ranked RT windows.

    Includes the full diagnose_interference result plus candidates. Preview before saving.
    """

    max_candidates: int = Field(default=12, ge=2, le=48)


class Diagnose(Row):
    """Inspect only the current window without searching for alternatives.

    Skip this call when using optimize_rt_window, batch_evaluate_windows or scan_peptide_qc
    on the same version. Each already includes these diagnostics.
    """


class Session(Arguments):
    """Start or finish continuous QC. Focus each row to advance. Stop and pause come from the UI."""

    action: Literal["start", "finish", "status"]
    total: int = Field(default=1, ge=1)


TOOLS = {"batch_evaluate_windows": Batch, "optimize_rt_window": Optimize,
         "diagnose_interference": Diagnose, "qc_session": Session}


class Progress:
    def __init__(self):
        self.cv = Condition()
        self.data = {}
        self.seen = set()
        self.store = None
        self.worker_control = None

    def start(self, total, store):
        with self.cv:
            if self.data.get("state") in ("running", "paused"):
                raise ValueError("QC already active")
            self.store = store
            self.seen.clear()
            self.data = dict(state="running", current=0, total=total, evaluated=0, reused=0,
                             label="", stage="Starting", project_dir="")
            return self.data.copy()

    def control(self, action):
        with self.cv:
            state = self.data.get("state")
            allowed = {"pause": ("running",), "resume": ("paused",),
                       "stop": ("running", "paused"), "finish": ("running",)}
            if state not in allowed.get(action, ()):
                raise ValueError("Invalid QC transition")
            self.data["state"] = {"pause": "paused", "resume": "running",
                                  "stop": "stopped", "finish": "finished"}[action]
            if self.worker_control is not None:
                self.worker_control(action)
            self.cv.notify_all()
            return self.data.copy()

    def check(self, store, stage=None, row=None, label=None, evaluated=False, reused=0):
        with self.cv:
            if not self.data or self.data["state"] == "finished":
                return
            if self.store is not store:
                self.data["state"] = "stopped"
            if not self.cv.wait_for(lambda: self.data["state"] != "paused", timeout=120):
                raise ValueError("QC paused. Resume before continuing.")
            if self.data["state"] == "stopped":
                raise ValueError("QC stopped. Start a new QC session before continuing.")
            if row:
                self.seen.add(row)
                self.data.update(current=len(self.seen), label=label)
            if stage:
                self.data["stage"] = stage
            if evaluated:
                self.data["evaluated"] += 1
            if reused:
                self.data["reused"] += reused


def diagnostics(fit, mask):
    y = np.asarray(fit.observed_intensities)
    pred = np.asarray(fit.fitted_intensities)
    scale = max(float(y.max(initial=0)), 1e-12)
    isolated = []
    for k, intensity in enumerate(y):
        if k in mask:
            continue
        adjacent = max(y[k-1] if k else 0, y[k+1] if k+1 < len(y) else 0)
        if intensity - pred[k] > .12 * scale and intensity > 2.5 * adjacent:
            isolated.append(k)
    modes = [k for k in range(1, len(y)-1) if k not in mask and
             y[k] > .15 * scale and y[k-1] < y[k] >= y[k+1] and
             min(y[k-1], y[k+1]) > .05 * scale]
    return dict(isolated_channels=isolated,
                possible_second_population=any(b-a >= 3 for a,b in zip(modes, modes[1:])),
                masked_signal_fraction=round(float(sum(y[k] for k in mask if 0 <= k < len(y))) /
                                             max(float(y.sum()), 1e-12), 4))


@dataclass(frozen=True)
class ScanJob:
    """A single row and its controls from one peptide snapshot."""

    params: Row
    slc: PeptideSlice
    token: str
    target: PeptideTarget
    cfg: AnalysisConfig
    file: MSFileSpec
    current: MeasurementResult
    reference: MeasurementResult | None
    fd_centroid: float | None
    group_fd: float | None
    fd_mean: float | None
    controls: list[float]
    neighbors: list[tuple[MSFileSpec, MeasurementResult]]
    charges: dict[int, float | None]

    def for_worker(self) -> "ScanJob":
        # Raw plotting spectra and sparse TIMS buffers never enter scoring.
        slc = replace(self.slc, raw_offsets=self.slc.raw_offsets[:0],
                      raw_mz=self.slc.raw_mz[:0], raw_intensity=self.slc.raw_intensity[:0],
                      tims_sparse=None)
        return replace(self, slc=slc)


class ScanCache:
    """Bounded full scores for one project, accessed under the MCP tool lock."""

    def __init__(self, max_bytes=32 * 1024 * 1024):
        self._limit = max_bytes
        self._store = None
        self._entries: OrderedDict[tuple, bytes] = OrderedDict()
        self._size = 0

    def key(self, store, jobs, revisions):
        if self._store is None or self._store() is not store:
            self._store = weakref.ref(store)
            self._entries.clear()
            self._size = 0
        # The DB version covers the target, its measurements, files and settings.
        # Cross-charge peers and slice revisions live outside that fingerprint.
        runs = tuple((job.file.file_id, revisions[job.file.file_id], tuple(job.charges.items()))
                     for job in jobs)
        return jobs[0].token, jobs[0].params.max_candidates, runs

    def get(self, key):
        data = self._entries.get(key)
        if data is None:
            return None
        self._entries.move_to_end(key)
        # Each response can be truncated independently without changing the cache.
        return json.loads(data)

    def put(self, key, results):
        data = json.dumps(results, separators=(",", ":")).encode()
        if len(data) > self._limit:
            return
        self._size -= len(self._entries.pop(key, b""))
        self._entries[key] = data
        self._size += len(data)
        while self._size > self._limit or len(self._entries) > 512:
            self._size -= len(self._entries.popitem(last=False)[1])


def _prepare_jobs(session, store, requests: list[Row], *, bulk: bool) -> list[ScanJob]:
    from hxscope.api.analysis import _linked_references, _find_linked_fd_centroid, _normalize_display
    pid = requests[0].peptide_id
    ids = [r.file_id for r in requests]
    with session.open_db() as db:
        db.conn.execute("BEGIN")
        token = version(db.conn, pid)
        target, files, cfg = db.get_peptide(pid), db.list_files(), db.load_config()
        rows = {m.file_id: m for m in db.get_peptide_measurements(pid)}
        by_id = {f.file_id: f for f in files}
        if not target or any(fid not in rows or fid not in by_id for fid in ids):
            raise ValueError("Unknown measurement")
        refs = _linked_references(db, files, rows)
        fd_summary = _normalize_display(rows.values(), by_id, target, cfg)
        charges = {fid: {} for fid in ids}
        for peer_id, charge in db.other_charge_peptides(target):
            measurements = (db.get_peptide_measurements(peer_id) if len(ids) > 1
                            else [db.get_measurement(peer_id, ids[0])])
            for m in measurements:
                if m and m.file_id in charges and m.confidence != "excluded":
                    charges[m.file_id][charge] = m.uptake_da
        slices = (store.read_peptide_across_files(pid, ids) if bulk
                  else {ids[0]: store.read_slice(ids[0], pid)})

    controls = defaultdict(list)
    neighbors = defaultdict(list)
    for m in rows.values():
        f = by_id[m.file_id]
        if m.confidence == "excluded" or m.uptake_da is None:
            continue
        if f.role == "fully_deuterated" and m.uptake_da > 0:
            controls[f.reference_group].append(m.uptake_da)
        if f.role == "deuterated":
            neighbors[f.reference_group, f.state].append((f, m))

    jobs = []
    centroids = {}
    for params in requests:
        fid = params.file_id
        slc = slices.get(fid)
        if rows[fid].mobility_window is not None:
            slc = store.selected_slice(rows[fid], slc, ppm=cfg.ppm_tolerance)
        if slc is None or len(slc.scan_rts) < 2:
            raise ValueError("No usable scan range")
        f = by_id[fid]
        group = f.reference_group
        if f.role == "deuterated" and group not in centroids:
            centroids[group] = _find_linked_fd_centroid(f, files, rows)
        jobs.append(ScanJob(
            params=params, slc=slc, token=token, target=target, cfg=cfg,
            file=f, current=rows[fid], reference=refs.get(group),
            fd_centroid=centroids.get(group) if f.role == "deuterated" else None,
            group_fd=fd_summary["fd_by_group"].get(group), fd_mean=fd_summary["fd_uptake_da"],
            controls=controls[group], neighbors=neighbors[group, f.state], charges=charges[fid],
        ))
    return jobs


def prepare_scan(session, peptide_id: int, file_ids: list[int], max_candidates: int = 12) -> list[ScanJob]:
    """Prepare selected rows in caller order, keeping unselected controls and siblings."""
    if not file_ids or len(set(file_ids)) != len(file_ids):
        raise ValueError("Select one or more distinct measurements.")
    requests = [Optimize(peptide_id=peptide_id, file_id=fid, max_candidates=max_candidates)
                for fid in file_ids]
    _, store = session.require_open()
    return _prepare_jobs(session, store, requests, bulk=True)


def evaluate(session, params, progress):
    _, store = session.require_open()
    job, = _prepare_jobs(session, store, [params], bulk=False)
    return score_job(job, progress, store)


def score_job(job: ScanJob, progress, store) -> dict:
    params, slc, target, cfg = job.params, job.slc, job.target, job.cfg
    pid, fid = params.peptide_id, params.file_id
    f, cur, ref = job.file, job.current, job.reference
    fd, fd_mean = job.fd_centroid, job.fd_mean
    siblings = [(spec, m) for spec, m in job.neighbors if m.file_id != fid]
    drift = [m.rt_delta_min for _, m in siblings if m.rt_delta_min is not None and m.snr >= 5]
    drift = median(drift) if len(drift) >= 2 else 0
    expected = cur.expected_rt_min
    anchor = expected + drift if expected is not None else (ref.apex_rt_min if ref else cur.apex_rt_min)
    baseline = Window(rt_start_min=cur.rt_start_min, rt_end_min=cur.rt_end_min)
    series = WindowSeries(target, slc)
    windows = []
    if isinstance(params, Batch):
        windows = params.windows
    elif isinstance(params, Optimize):
        peaks = find_xic_peaks(slc.scan_rts, series.xic)
        for peak in peaks:
            windows.append(Window(rt_start_min=peak.rt_start_min, rt_end_min=peak.rt_end_min))
        for scale in (.8, 1.15, .65, 1.35):
            for w in [baseline, *windows[:len(peaks)]]:
                center = (w.rt_start_min + w.rt_end_min)/2
                half = scale*(w.rt_end_min-w.rt_start_min)/2
                windows.append(Window(rt_start_min=max(float(slc.scan_rts[0]), center-half),
                                      rt_end_min=min(float(slc.scan_rts[-1]), center+half)))
        windows = windows[:params.max_candidates-1]

    integral_cache = store.integral_cache if store is not None else WindowIntegralCache()

    def score(w):
        progress.check(store)
        lo, hi = w.rt_start_min, w.rt_end_min
        mask = cur.masked_channels if w.masked_channels is None else sorted(set(w.masked_channels))
        if lo >= hi or any(k < 0 or k >= len(slc.isotope_mzs) for k in mask):
            raise ValueError("Invalid RT or mask index")
        n = int(np.count_nonzero((slc.scan_rts >= lo) & (slc.scan_rts <= hi)))
        m, fit = evaluate_window_override(target, slc, lo, hi, w.fit_mode or cur.fit_mode, mask,
                                          ref, expected, cfg, fd, f.role == "reference",
                                          integral_cache=integral_cache, series=series)
        m.mobility_window = cur.mobility_window
        m.mobility_slice = cur.mobility_slice
        if f.role == "deuterated" and fd_mean and m.uptake_da is not None:
            m.uptake_pct = 100 * m.uptake_da / fd_mean
        diag = diagnostics(fit, m.masked_channels)
        flags = []
        if n < 3 or hi-lo < .04:
            flags.append("too few scans")
        if m.snr < 3:
            flags.append("weak signal")
        if lo <= slc.scan_rts[0] or hi >= slc.scan_rts[-1]:
            flags.append("slice edge")
        if len(m.masked_channels) > .3 * len(fit.observed_intensities):
            flags.append("excess masking")
        if abs(m.apex_rt_min-anchor) > .4:
            flags.append("group RT mismatch")
        if m.aliasing_ratio > .15:
            flags.append("aliasing")
        if f.role == "deuterated" and m.uptake_da is not None:
            if m.uptake_da < -.1 or (m.uptake_pct or 0) > 103:
                flags.append("outside uptake bounds")
            for spec, other in siblings:
                delta = other.uptake_da - m.uptake_da
                if spec.timepoint_sec == f.timepoint_sec and abs(delta) > .5:
                    flags.append("replicate disagreement")
                if spec.replicate == f.replicate and (spec.timepoint_sec-f.timepoint_sec)*delta < 0 and abs(delta) > .2:
                    flags.append("kinetic reversal")
        flags = sorted(set(flags))
        rank = (m.r2 + .5*m.cosine + .025*math.log1p(min(m.snr,100))
                - .25*min(abs(m.apex_rt_min-anchor),1) - .5*m.aliasing_ratio
                - .2*diag["masked_signal_fraction"] - .3*len(flags))
        progress.check(store, evaluated=True)
        return dict(rt_start_min=lo, rt_end_min=hi, fit_mode=m.fit_mode, masked_channels=list(m.masked_channels),
                    r2=round(m.r2,5), cosine=round(m.cosine,5), snr=round(m.snr,2),
                    uptake_da=m.uptake_da, uptake_pct=m.uptake_pct, apex=m.apex_rt_min,
                    scans=n, score=round(rank,5), flags=flags, **diag)

    original = score(baseline)
    candidates = [dict(score(w), index=i) for i,w in enumerate(windows)]
    if isinstance(params, Optimize):
        candidates.sort(key=lambda c:c["score"], reverse=True)
    return dict(peptide_id=pid, file_id=fid, baseline=original, candidates=candidates,
                group_drift=drift, anchor_rt=anchor, group_fd_da=job.group_fd,
                fd_mean_da=fd_mean,
                fd_replicates=job.controls, other_charges_da=job.charges, manual=cur.is_manual,
                reviewed=target.reviewed, version=job.token)
