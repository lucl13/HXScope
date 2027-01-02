"""Refine RT-based fits with per-run TIMS windows."""

from __future__ import annotations

import multiprocessing
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import nullcontext

import numpy as np

from hxscope.core.deuterated import evaluate_window_override
from hxscope.core.reference import best_references, file_reference_sources
from hxscope.io import mobility
from hxscope.storage.slice_store import SliceStore


def _refit(target, row, slc, cfg, reference, is_reference):
    return evaluate_window_override(
        target, slc, row.rt_start_min, row.rt_end_min, row.fit_mode, None, reference,
        row.expected_rt_min, cfg, is_reference=is_reference, is_manual=False,
    )


def _cached_file(project, run, targets, rows, cfg, refs, saved):
    store = SliceStore(project)
    results = []
    for pid, old in saved.items():
        slc = store.selected_slice(old, None, ppm=cfg.ppm_tolerance)
        result, _ = _refit(targets[pid], rows[pid], slc, cfg, refs.get(pid), run.role == "reference")
        result.mobility_window = old.mobility_window
        result.mobility_slice = None if (slc is not None and slc.tims_sparse is not None) else old.mobility_slice
        results.append(result)
    return run.file_id, results, {}


def _refine_file(project, archive, run, targets, rows, cfg, refs, anchors, scans, prior=None):
    store = SliceStore(project)
    archive_store = SliceStore(archive)
    is_ref = run.role == "reference"

    # Fast offline SliceStore v3 path: compute mobilograms and gate directly from embedded tims_sparse.
    if archive_store.file_has_tims(run.file_id):
        if is_ref and scans and mobility.source_revision(run.path):
            import opentimstdf

            cal = opentimstdf.Reader(run.path).calibration()
            for pid in rows:
                scan = scans.get(str(pid), {}).get(run.reference_group)
                if scan is not None:
                    anchors[pid] = float(cal.im_intercept + scan * cal.im_slope)
        all_slices = archive_store.read_all_file_slices(run.file_id)
        results = []
        for pid, row in rows.items():
            base = all_slices.get(pid)
            if base is None or base.tims_sparse is None:
                continue
            old = prior.get(pid) if prior else None
            if old and (old.rt_start_min, old.rt_end_min) == (row.rt_start_min, row.rt_end_min):
                window = old.mobility_window
            else:
                profile = mobility.profile_from_tims_sparse(
                    base, row.rt_start_min, row.rt_end_min, cfg.ppm_tolerance
                )
                window = mobility.pick_mobility_window(profile, anchors.get(pid)) if profile else None
            if not window:
                continue
            if is_ref:
                anchors[pid] = sum(window) / 2
            slc = mobility.gate_from_tims_sparse(base, window, cfg.ppm_tolerance)
            result, fit = _refit(targets[pid], row, slc, cfg, refs.get(pid), is_ref)
            if not np.isfinite(result.r2) or not np.isfinite(fit.total_intensity) or fit.total_intensity <= 0:
                continue
            if row.r2 > 0.9 and result.r2 < row.r2 - 0.15:
                continue
            result.mobility_window = window
            result.mobility_slice = None
            results.append(result)
        return run.file_id, results, anchors

    revision = mobility.source_revision(run.path)
    if not revision:
        raise ValueError("TIMS data are no longer available.")
    if is_ref and scans:
        import opentimstdf

        cal = opentimstdf.Reader(run.path).calibration()
        for pid in rows:
            scan = scans.get(str(pid), {}).get(run.reference_group)
            if scan is not None:
                anchors[pid] = float(cal.im_intercept + scan * cal.im_slope)
    bands = [mobility.Window.for_row(targets[pid], run, row, cfg.ppm_tolerance)
             for pid, row in rows.items()]
    profiles = mobility.extract_profiles(run.path, bands)
    selected = {}
    for pid, band, profile in zip(rows, bands, profiles, strict=True):
        mobility.save_profile(project, band.key(run.path, revision), profile)
        old = prior.get(pid) if prior else None
        if old and (old.rt_start_min, old.rt_end_min) == (band.start, band.end):
            # Older projects have selections but no matched precursor scans.
            window = old.mobility_window
        else:
            window = mobility.pick_mobility_window(profile, anchors.get(pid))
        if window:
            selected[pid] = window
            if is_ref:
                anchors[pid] = sum(window) / 2

    results = []
    for slc in mobility.gated_slices(run, targets, archive_store, selected, cfg.ppm_tolerance):
        pid = slc.peptide_id
        row = rows[pid]
        result, fit = _refit(targets[pid], row, slc, cfg, refs.get(pid), is_ref)
        if not np.isfinite(result.r2) or not np.isfinite(fit.total_intensity) or fit.total_intensity <= 0:
            continue
        if row.r2 > 0.9 and result.r2 < row.r2 - 0.15:
            continue
        result.mobility_window = selected[pid]
        result.mobility_slice = store.save_mobility_slice(slc)
        results.append(result)
    if revision != mobility.source_revision(run.path):
        raise ValueError("TIMS data changed during mobility extraction.")
    return run.file_id, results, anchors


def refine_project(db, store, targets, files, cfg, workers, emit, preserve_manual,
                   *, cached=None, legacy=None):
    """Refit references first so every sample uses its own group on the same mobility axis."""
    if cached is None:
        runs = [f for f in files if store.file_has_tims(f.file_id) or mobility.source_revision(f.path)]
        worker = _refine_file
    else:
        runs = [f for f in files if f.file_id in cached]
        worker = _cached_file
    if not runs:
        return
    lookup = {t.peptide_id: t for t in targets}
    rows = db.automatic_rows_by_file()
    manual = {(m.file_id, m.peptide_id): m for m in db.get_all_measurements() if m.is_manual}
    scans = db.get_meta("tims_scans", {})
    sources = file_reference_sources(files, fallback=True)
    evidence = {}
    progress = 0
    n_refs = sum(f.role == "reference" for f in runs)
    count = min(max(1, workers), max(n_refs, len(runs) - n_refs))
    pool = (ProcessPoolExecutor(count, mp_context=multiprocessing.get_context("spawn"))
            if count > 1 else nullcontext())
    with pool as executor:
        for is_ref in (True, False):
            best = {}
            if not is_ref:
                for pid in lookup:
                    active = {fid: manual.get((fid, pid), group[pid])
                              for fid, group in rows.items() if pid in group}
                    best[pid] = best_references(files, active)
            jobs = []
            for run in runs:
                if (run.role == "reference") != is_ref:
                    continue
                group = sources[run.reference_group]
                refs = {pid: choices[group] for pid, choices in best.items() if group in choices}
                if cached is not None:
                    jobs.append((db.project_dir, run, lookup, rows[run.file_id], cfg, refs,
                                 cached[run.file_id]))
                    continue
                anchors = {} if is_ref else {pid: evidence.get(ref.file_id, {}).get(pid)
                                             for pid, ref in refs.items()}
                jobs.append((db.project_dir, store.slices_dir.parent, run, lookup, rows[run.file_id],
                             cfg, refs, anchors, scans, legacy.get(run.file_id) if legacy else None))
            if executor:
                futures = [executor.submit(worker, *job) for job in jobs]
                batches = (f.result() for f in as_completed(futures))
            else:
                batches = (worker(*job) for job in jobs)
            for fid, results, anchors in batches:
                evidence[fid] = anchors
                rows[fid].update({m.peptide_id: m for m in results})
                db.save_auto_measurements(results, overwrite_manual=not preserve_manual)
                progress += 1
                emit("mobility", progress, len(runs), f"Selected {len(results)} mobility windows")
