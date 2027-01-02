"""Validated MCP tools for project-wide HX-MS review and local export."""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from statistics import median
from threading import Lock
from typing import Literal
from weakref import WeakKeyDictionary

from pydantic import BaseModel, ConfigDict, Field

from hxscope.core.pfnet_runner import compute_peptide_pfnet_ae_summary
from hxscope.core.reference import file_reference_sources
from hxscope.io.hxms_export import HxmsExportOptions, build_hxms_text
from hxscope.mcp.local import atomic_text
from hxscope.storage.project_db import derive_peptide_qc
from hxscope.storage.slice_store import SliceArchiveError, SliceStore


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Focus(Arguments):
    """Focus the normal row when starting live QC and continue immediately. Pass preview_id only for explicitly requested unsaved previews."""

    peptide_id: int
    file_id: int | None = None
    tab: Literal["detail", "grid", "structure"] = "detail"
    preview_id: str | None = None


class Curve(Arguments):
    """Plot replicate uptake and state means against log time, with measured FD and available PFNet."""

    peptide_id: int
    unit: Literal["da", "pct"] = "da"


class Outliers(Arguments):
    """Rank non-rejected rows by uptake drops, replicate disagreement, low R2 and high PFNet AE."""

    top_n: int = Field(20, ge=1, le=200)
    min_r2: float = Field(0.9, ge=0, le=1)
    max_ae: float = Field(0.35, gt=0)
    max_drop_da: float = Field(0.3, gt=0)
    max_replicate_delta_da: float = Field(0.5, gt=0)


class AnalysisOptions(Arguments):
    protein_name: str | None = Field(None, max_length=128, pattern=r"^[^\r\n]+$")
    protein_state: str = Field("APO", max_length=128, pattern=r"^[^\r\n]+$")
    temperature_k: float = Field(293.15, gt=0)
    ph_read: float = Field(6.17, ge=0, le=14)
    d2o_saturation: float | None = Field(None, gt=0, le=1)
    include_confidences: list[Literal["high", "medium", "low"]] = Field(
        default=["high", "medium", "low"], min_length=1, max_length=3
    )
    respect_peptide_qc: bool = True


class RunPfnet(AnalysisOptions):
    """Start local PFNet inference. Reuse previous options by default. Poll get_pfnet_job for AE change."""

    model_type: Literal["envelope", "centroid"] = "envelope"


class PfnetJob(Arguments):
    """Check a PFNet job and compare its global AE mean with the previous run (after minus before)."""

    job_id: str = Field(pattern=r"^[a-f0-9]{12}$")


class Export(AnalysisOptions):
    """Create a new HXMS file in the active project's exports directory. Never overwrite files."""

    filename: str | None = Field(None, pattern=r"^[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,119}\.hxms$")
    envelope_source: Literal["observed", "fitted"] = "observed"
    match_mode: Literal["fine", "centroid", "none"] = "fine"


TOOLS = {
    "focus_ui": Focus,
    "find_qc_outliers": Outliers,
    "render_uptake_curve": Curve,
    "run_pfnet": RunPfnet,
    "get_pfnet_job": PfnetJob,
    "export_hxms": Export,
}


def export_project(session, args: Export) -> dict:
    root, store = session.require_open()
    folder = root / "exports"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.resolve() != folder:
        raise ValueError("Expected a project-local exports directory.")
    name = args.filename or datetime.now(timezone.utc).strftime("hxscope-%Y%m%d-%H%M%S-%f.hxms")
    path = folder / name
    opts = HxmsExportOptions(
        **args.model_dump(exclude={"filename", "include_confidences"}),
        include_confidences=tuple(args.include_confidences),
    )
    with session.open_db() as db:
        text, stats = build_hxms_text(db, store, options=opts)
    atomic_text(path, text, exclusive=True)
    return {"path": str(path), **stats}


def rank_rows(rows: list[dict], opts: Outliers) -> list[dict]:
    """Compare adjacent times within a replicate and exact times across replicates."""
    courses = defaultdict(list)
    repeats = defaultdict(list)
    for row in rows:
        row.update(score=0.0, reasons=[])
        if row["role"] == "deuterated" and row["timepoint_sec"] > 0 and row["uptake_da"] is not None:
            courses[row["state"], row["replicate"], row["reference_group"]].append(row)
            repeats[row["state"], row["timepoint_sec"]].append(row)

    def flag(row, reason, value, severity, **context):
        row["score"] += severity
        row["reasons"].append({"rule": reason, "value": round(value, 5), **context})

    for row in rows:
        if row["r2"] is not None and row["r2"] < opts.min_r2:
            flag(row, "low_r2", row["r2"], (1 - row["r2"]) / max(0.01, 1 - opts.min_r2))
        if row["pfnet_ae"] is not None and row["pfnet_ae"] > opts.max_ae:
            flag(row, "high_pfnet_ae", row["pfnet_ae"], row["pfnet_ae"] / opts.max_ae)
    for course in courses.values():
        course.sort(key=lambda r: r["timepoint_sec"])
        for prev, cur in zip(course, course[1:]):
            drop = prev["uptake_da"] - cur["uptake_da"]
            if cur["timepoint_sec"] > prev["timepoint_sec"] and drop > opts.max_drop_da:
                flag(
                    cur,
                    "uptake_drop_da",
                    drop,
                    drop / opts.max_drop_da,
                    previous_file_id=prev["file_id"],
                )
    for group in repeats.values():
        if len({r["replicate"] for r in group}) < 2:
            continue
        for row in group:
            others = [r["uptake_da"] for r in group if r["replicate"] != row["replicate"]]
            delta = abs(row["uptake_da"] - median(others))
            if delta > opts.max_replicate_delta_da:
                flag(
                    row,
                    "replicate_delta_da",
                    delta,
                    delta / opts.max_replicate_delta_da,
                    peer_median_da=round(median(others), 5),
                )
    return [row for row in rows if row["reasons"]]


_AE_ROW_LIMIT = 65536
_AECache = dict[int, tuple[bytes, dict[int, float]]]
_ae_cache: WeakKeyDictionary[SliceStore, _AECache] = WeakKeyDictionary()
_ae_lock = Lock()


def _revisions(store, files):
    try:
        return {f.file_id: store.archive_revision(f.file_id) for f in files if f.role != "fully_deuterated"}
    except SliceArchiveError:
        # Unused archives may be missing. Let the normal reader validate required ones.
        return None


def _outlier_ae(store, peptides, by_peptide, files, pf, protein, sources, settings, ppm: float = 10.0):
    revisions = _revisions(store, files)
    with _ae_lock:
        previous = _ae_cache.get(store, {})
    shared = hashlib.sha256(json.dumps((protein, pf, settings, sources)).encode())
    by_id = {f.file_id: f for f in files}
    keys = {}
    errors = {}
    pending = []
    for pep in peptides:
        pid = pep.peptide_id
        if revisions is not None:
            inputs = [(vars(m), vars(by_id[m.file_id]), revisions.get(m.file_id)) for m in by_peptide[pid]]
            fingerprint = shared.copy()
            fingerprint.update(json.dumps((vars(pep), inputs)).encode())
            keys[pid] = fingerprint.digest()
            cached = previous.get(pid)
            if cached and keys[pid] == cached[0]:
                errors[pid] = cached[1]
                continue
        pending.append(pep)

    def compute(pep):
        ae = {}
        compute_peptide_pfnet_ae_summary(
            pep, files, by_peptide[pep.peptide_id], store, pf, protein, sources, row_ae=ae, ppm=ppm
        )
        return pep.peptide_id, ae

    # Parallelize independent reads without selecting or retaining whole peptides.
    cpu_count = getattr(os, "process_cpu_count", os.cpu_count)
    workers = min(4, cpu_count() or 1, len(pending))
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            errors.update(pool.map(compute, pending))
    else:
        errors.update(map(compute, pending))

    if revisions is not None and _revisions(store, files) != revisions:
        raise ValueError("Spectra changed during QC. Scan again.")
    updated: _AECache = {}
    retained = 0
    for pid, key in keys.items():
        size = len(errors[pid]) + 1
        if retained + size <= _AE_ROW_LIMIT:
            updated[pid] = key, errors[pid]
            retained += size
    return errors, updated


def find_outliers(session, opts: Outliers) -> dict:
    _, store = session.require_open()
    with session.open_db() as db:
        db.conn.execute("BEGIN")
        files = db.list_files()
        by_id = {f.file_id: f for f in files}
        sources = file_reference_sources(files, fallback=db.get_meta("source_type") != "hxms")
        protein = db.get_meta("protein_sequence") or ""
        pf = db.get_meta("pfnet_result") or {}
        cfg = db.load_config()
        settings = db.get_meta("config"), db.get_meta("analysis_config")
        peptides = db.list_peptides()
        by_peptide = defaultdict(list)
        for m in db.get_all_measurements():
            by_peptide[m.peptide_id].append(m)

    active = [
        pep for pep in peptides if derive_peptide_qc(pep, by_peptide[pep.peptide_id], by_id)[0] != "excluded"
    ]
    errors, updated = {}, {}
    if pf.get("log_kex"):
        errors, updated = _outlier_ae(
            store, active, by_peptide, files, pf, protein, sources, settings, ppm=cfg.ppm_tolerance
        )
    if session.slice_store is not store:
        raise ValueError("Project changed during QC. Scan again.")
    with _ae_lock:
        _ae_cache[store] = updated
    flagged = []
    scanned = 0
    for pep in active:
        measurements = by_peptide[pep.peptide_id]
        ae = errors.get(pep.peptide_id, {})
        rows = []
        for m in measurements:
            if m.confidence == "excluded":
                continue
            f = by_id[m.file_id]
            rows.append(
                {
                    "peptide_id": pep.peptide_id,
                    "file_id": f.file_id,
                    "state": f.state,
                    "replicate": f.replicate,
                    "reference_group": f.reference_group,
                    "timepoint_sec": f.timepoint_sec,
                    "role": f.role,
                    "r2": m.r2,
                    "pfnet_ae": ae.get(f.file_id),
                    "uptake_da": m.uptake_da,
                    "confidence": m.confidence,
                    "is_manual": m.is_manual,
                    "reviewed": pep.reviewed,
                }
            )
        scanned += len(rows)
        flagged.extend(rank_rows(rows, opts))

    flagged.sort(key=lambda r: (-r["score"], r["peptide_id"], r["file_id"]))
    return {
        "scanned": scanned,
        "total_flagged": len(flagged),
        "thresholds": opts.model_dump(),
        "has_pfnet": bool(pf.get("log_kex")),
        "outliers": flagged[: opts.top_n],
    }
