"""Read-only candidate scoring and live QC controls."""
import math
from statistics import median
from threading import Condition
from typing import Literal

import numpy as np
from pydantic import Field

from hxscope.core.deuterated import evaluate_window_override
from hxscope.core.xic import WindowIntegralCache, find_xic_peaks, slice_xic_trace
from hxscope.mcp.workflow import Arguments
from hxscope.models import FitMode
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
    """Evaluate 1–64 explicit RT, fit and mask candidates against one cached slice. No writes."""

    windows: list[Window] = Field(min_length=1, max_length=64)


class Optimize(Row):
    """Rank XIC peak cores and nearby windows against the original fit. Preview before saving."""

    max_candidates: int = Field(default=12, ge=2, le=48)


class Diagnose(Row):
    """Inspect channel residuals, possible secondary populations, drift and controls. No writes."""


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

    def start(self, total, store):
        with self.cv:
            if self.data.get("state") in ("running", "paused"):
                raise ValueError("QC already active")
            self.store = store
            self.seen.clear()
            self.data = dict(state="running", current=0, total=total, evaluated=0,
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
            self.cv.notify_all()
            return self.data.copy()

    def check(self, store, stage=None, row=None, label=None, evaluated=False):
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


def evaluate(session, params, progress):
    from hxscope.api.analysis import _linked_references, _find_linked_fd_centroid, _normalize_display
    pid, fid = params.peptide_id, params.file_id
    _, store = session.require_open()
    with session.open_db() as db:
        db.conn.execute("BEGIN")
        token = version(db.conn, pid)
        target, files, cfg = db.get_peptide(pid), db.list_files(), db.load_config()
        rows = {m.file_id: m for m in db.get_peptide_measurements(pid)}
        by_id = {f.file_id: f for f in files}
        if not target or fid not in rows:
            raise ValueError("Unknown measurement")
        f, cur = by_id[fid], rows[fid]
        ref = _linked_references(db, files, rows).get(f.reference_group)
        fd = _find_linked_fd_centroid(f, files, rows) if f.role == "deuterated" else None
        fd_summary = _normalize_display(rows.values(), by_id, target, cfg)
        fd_mean = fd_summary["fd_uptake_da"]
        slc = store.read_slice(fid, pid)
        if slc is None or len(slc.scan_rts) < 2:
            raise ValueError("No usable scan range")
        peers = [t for t in db.list_peptides() if t.sequence == target.sequence and
                 (t.start, t.end) == (target.start, target.end) and t.charge != target.charge]
        charges = {t.charge: m.uptake_da for t in peers if
                   (m := db.get_measurement(t.peptide_id, fid)) and m.confidence != "excluded"}
    controls = [m.uptake_da for i,m in rows.items() if by_id[i].role == "fully_deuterated"
                and by_id[i].reference_group == f.reference_group and m.confidence != "excluded"
                and m.uptake_da and m.uptake_da > 0]
    siblings = [m for i,m in rows.items() if i != fid and by_id[i].reference_group == f.reference_group
                and by_id[i].state == f.state and m.confidence != "excluded"
                and by_id[i].role == "deuterated" and m.uptake_da is not None]
    drift = [m.rt_delta_min for m in siblings if m.rt_delta_min is not None and m.snr >= 5]
    drift = median(drift) if len(drift) >= 2 else 0
    expected = cur.expected_rt_min
    anchor = expected + drift if expected is not None else (ref.apex_rt_min if ref else cur.apex_rt_min)
    baseline = Window(rt_start_min=cur.rt_start_min, rt_end_min=cur.rt_end_min)
    windows = []
    if isinstance(params, Batch):
        windows = params.windows
    elif isinstance(params, Optimize):
        peaks = find_xic_peaks(slc.scan_rts, slice_xic_trace(slc))
        for peak in peaks:
            windows.append(Window(rt_start_min=peak.rt_start_min, rt_end_min=peak.rt_end_min))
        for scale in (.8, 1.15, .65, 1.35):
            for w in [baseline, *windows[:len(peaks)]]:
                center = (w.rt_start_min + w.rt_end_min)/2
                half = scale*(w.rt_end_min-w.rt_start_min)/2
                windows.append(Window(rt_start_min=max(float(slc.scan_rts[0]), center-half),
                                      rt_end_min=min(float(slc.scan_rts[-1]), center+half)))
        windows = windows[:params.max_candidates-1]

    integral_cache = WindowIntegralCache()

    def score(w):
        progress.check(store)
        lo, hi = w.rt_start_min, w.rt_end_min
        mask = cur.masked_channels if w.masked_channels is None else sorted(set(w.masked_channels))
        if lo >= hi or any(k < 0 or k >= len(slc.isotope_mzs) for k in mask):
            raise ValueError("Invalid RT or mask index")
        n = int(np.count_nonzero((slc.scan_rts >= lo) & (slc.scan_rts <= hi)))
        m, fit = evaluate_window_override(target, slc, lo, hi, w.fit_mode or cur.fit_mode, mask,
                                          ref, expected, cfg, fd, f.role == "reference",
                                          integral_cache=integral_cache)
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
            for other in siblings:
                spec = by_id[other.file_id]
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
        return dict(rt_start_min=lo, rt_end_min=hi, fit_mode=m.fit_mode, masked_channels=m.masked_channels,
                    r2=round(m.r2,5), cosine=round(m.cosine,5), snr=round(m.snr,2),
                    uptake_da=m.uptake_da, uptake_pct=m.uptake_pct, apex=m.apex_rt_min,
                    scans=n, score=round(rank,5), flags=flags, **diag)

    original = score(baseline)
    candidates = [dict(score(w), index=i) for i,w in enumerate(windows)]
    if isinstance(params, Optimize):
        candidates.sort(key=lambda c:c["score"], reverse=True)
    return dict(peptide_id=pid, file_id=fid, baseline=original, candidates=candidates,
                group_drift=drift, anchor_rt=anchor, group_fd_da=fd_summary["fd_by_group"].get(f.reference_group),
                fd_mean_da=fd_mean,
                fd_replicates=controls, other_charges_da=charges, manual=cur.is_manual,
                reviewed=target.reviewed, version=token)
