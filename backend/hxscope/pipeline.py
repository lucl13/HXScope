"""End-to-end HX-MS project indexing and automated initial analysis pipeline."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import nullcontext
from dataclasses import dataclass
import multiprocessing
from pathlib import Path
from typing import Callable, Optional

from hxscope import __version__
from hxscope.core.deuterated import (
    analyze_deuterated_peptide,
    estimate_run_rt_drift,
    reference_centroid,
)
from hxscope.core.reference import analyze_reference_peptide, reference_rank, reference_sources
from hxscope.core.tims import refine_project as refine_tims
from hxscope.core.uptake import compute_raw_uptake, fd_control_centroid
from hxscope.core.xic import extract_slices_single_pass, trim_slice_to_rt_window
from hxscope.io.fasta import FastaEntry, project_protein
from hxscope.io.mobility import (
    attach_tims_sparse_to_slices,
    extract_tims_slices_single_pass,
    source_revision,
)
from hxscope.io.peptide_list import (
    PeptideColumnMapping,
    PeptideImportReport,
    load_peptide_list,
    parse_peptides_text,
    preview_peptide_list,
)
from hxscope.io.vendor_readers import check_ms_path_readable, ms_path_size_bytes
from hxscope.models import AnalysisConfig, FileRole, MSFileSpec, MeasurementResult, PeptideTarget
from hxscope.storage.project_db import ProjectDB
from hxscope.storage.reextract import stage_reextraction
from hxscope.storage.slice_store import SliceStore

ProgressCallback = Callable[[str, int, int, str], None]


@dataclass
class InputFileEntry:
    """User-supplied MS file specification before project indexing."""

    path: str
    role: FileRole
    state: str = "default"
    timepoint_sec: float = 0.0
    replicate: int = 1
    reference_group: str = "default"
    name: Optional[str] = None


@dataclass
class BuildSummary:
    """Summary returned after building an .hdxproj archive."""

    project_dir: str
    peptides_count: int
    files_count: int
    confidence_counts: dict[str, int]
    import_report: PeptideImportReport


def _is_real_tims_bundle(path: str | Path) -> bool:
    p = Path(path)
    return p.suffix.lower() == ".d" and (p / "analysis.tdf").is_file() and source_revision(str(p)) is not None


def _extract_non_ref_slices(
    path: str,
    file_id: int,
    targets: list[PeptideTarget],
    cfg: AnalysisConfig,
    rt_windows: dict[int, tuple[float, float]] | None,
) -> tuple[dict, dict]:
    if _is_real_tims_bundle(path):
        return extract_tims_slices_single_pass(
            path,
            file_id=file_id,
            targets=targets,
            ppm_tolerance=cfg.ppm_tolerance,
            rt_windows=rt_windows if rt_windows else None,
            is_reference=False,
        )
    slices, _, stats = extract_slices_single_pass(
        path,
        file_id=file_id,
        targets=targets,
        ppm_tolerance=cfg.ppm_tolerance,
        rt_windows=rt_windows if rt_windows else None,
        is_reference=False,
        capture_raw_window=True,
    )
    return slices, stats


def _process_deuterated_file_worker(
    fid: int,
    entry: InputFileEntry,
    targets: list[PeptideTarget],
    group_refs: dict[int, MeasurementResult],
    group_fds: dict[int, float],
    cfg: AnalysisConfig,
    is_fd: bool,
) -> tuple[int, MSFileSpec, float, list[MeasurementResult], dict]:
    """Worker function for parallel single-pass extraction and analysis of one deuterated/FD file."""
    fname = entry.name or Path(entry.path).name
    rt_windows: dict[int, tuple[float, float]] = {}
    for t in targets:
        ref = group_refs.get(t.peptide_id)
        center = ref.apex_rt_min if (ref and ref.apex_rt_min > 0) else t.input_rt_min
        if center is not None and center > 0:
            w = cfg.slice_rt_half_width_min
            rt_windows[t.peptide_id] = (max(0.0, center - w), center + w)

    slices, stats = _extract_non_ref_slices(entry.path, fid, targets, cfg, rt_windows)
    drift = estimate_run_rt_drift(targets, slices, group_refs, cfg)

    spec = MSFileSpec(
        file_id=fid,
        path=str(Path(entry.path).resolve()),
        name=fname,
        role="fully_deuterated" if is_fd else "deuterated",
        state=entry.state,
        timepoint_sec=-1.0 if is_fd else entry.timepoint_sec,
        replicate=entry.replicate,
        reference_group=entry.reference_group,
        rt_min_start=stats["rt_min_start"],
        rt_min_end=stats["rt_min_end"],
        ms1_count=stats["ms1_count"],
        ms2_count=stats["ms2_count"],
        is_centroided=stats["is_centroided"],
    )

    results_batch: list[MeasurementResult] = []
    for t in targets:
        res, _ = analyze_deuterated_peptide(
            t,
            slices[t.peptide_id],
            group_refs.get(t.peptide_id),
            run_drift_min=drift,
            config=cfg,
            fd_centroid_mz=None if is_fd else group_fds.get(t.peptide_id),
        )
        results_batch.append(res)

    return fid, spec, drift, results_batch, slices


def _index_tims_run(directory, fid, entry, targets, refs, cfg):
    # Keep multi-GB archives in the worker. FD normalization follows mobility selection.
    _, spec, drift, rows, slices = _process_deuterated_file_worker(
        fid, entry, targets, refs, {}, cfg, entry.role == "fully_deuterated",
    )
    SliceStore(directory).write_file_slices(fid, slices)
    return spec, drift, rows


def _index_tims_runs(db, store, entries, targets, refs, cfg, workers, emit, preserve_manual=True):
    directory = store.slices_dir.parent
    jobs = [(directory, fid, entry, targets, refs(entry.reference_group), cfg) for fid, entry in entries]
    total = len(jobs)
    if not total:
        return
    count = min(max(1, workers), total)
    pool = (ProcessPoolExecutor(count, mp_context=multiprocessing.get_context("spawn"))
            if count > 1 else nullcontext())
    with pool as executor:
        if executor:
            futures = [executor.submit(_index_tims_run, *job) for job in jobs]
            results = (f.result() for f in as_completed(futures))
        else:
            results = (_index_tims_run(*job) for job in jobs)
        for index, (spec, drift, rows) in enumerate(results, 1):
            emit(spec.role, index, total, f"Indexed: {spec.name}")
            db.save_file(spec, run_drift_min=drift)
            db.save_auto_measurements(rows, overwrite_manual=not preserve_manual)


def build_project(
    project_dir: str | Path,
    project_name: str,
    peptide_list_path: str | Path,
    column_mapping: PeptideColumnMapping,
    input_files: list[InputFileEntry],
    fasta_path: Optional[str | Path] = None,
    config: Optional[AnalysisConfig] = None,
    progress_callback: Optional[ProgressCallback] = None,
    max_workers: int = 4,
    *,
    protein: FastaEntry | None = None,
) -> BuildSummary:
    """Build a complete .hdxproj cache and run reference-guided automated analysis."""
    if protein is None:
        protein = project_protein(fasta_path)
    elif fasta_path is not None or not protein.sequence.strip():
        raise ValueError("Provide one full protein sequence.")
    cfg = config or AnalysisConfig()
    proj_path = Path(project_dir)
    proj_path.mkdir(parents=True, exist_ok=True)

    def emit(stage: str, cur: int, tot: int, msg: str) -> None:
        if progress_callback is not None:
            progress_callback(stage, cur, tot, msg)

    emit("peptides", 0, 1, "Loading and validating peptide list")
    import_report = load_peptide_list(
        peptide_list_path,
        mapping=column_mapping,
        protein_sequence=protein.sequence,
        nterm_fast_exchange=cfg.nterm_fast_exchange,
    )
    targets = import_report.targets
    if not targets:
        raise ValueError("Peptide list yielded zero valid peptide targets.")
    emit("peptides", 1, 1, f"Loaded {len(targets)} peptide targets")

    slice_store = SliceStore(proj_path)
    total_files = len(input_files)

    # Split files by processing dependency order: reference -> FD -> deuterated
    indexed_inputs = list(enumerate(input_files, start=1))
    ref_inputs = [(fid, f) for fid, f in indexed_inputs if f.role == "reference"]
    fd_inputs = [(fid, f) for fid, f in indexed_inputs if f.role == "fully_deuterated"]
    deut_inputs = [(fid, f) for fid, f in indexed_inputs if f.role == "deuterated"]

    with ProjectDB(proj_path) as db:
        db.set_meta("name", project_name)
        db.set_meta("protein_name", protein.name)
        db.set_meta("protein_sequence", protein.sequence)
        db.set_meta("version", __version__)
        db.save_config(cfg)
        db.save_peptides(targets)

        # Reference results indexed by reference_group -> peptide_id -> MeasurementResult
        ref_by_group: dict[str, dict[int, MeasurementResult]] = {}
        # FD centroids indexed by reference_group -> peptide_id -> float
        fd_by_group: dict[str, dict[int, float]] = {}
        fd_counts: dict[str, dict[int, int]] = {}

        processed = 0

        # 1. Process Non-Deuterated Reference files
        for fid, entry in ref_inputs:
            processed += 1
            fname = entry.name or Path(entry.path).name
            emit("reference", processed, total_files, f"Indexing reference: {fname}")

            # Use input RT window when provided to keep extraction fast; full gradient if missing
            rt_windows: dict[int, tuple[float, float]] = {}
            for t in targets:
                if t.input_rt_min is not None:
                    w = max(cfg.slice_rt_half_width_min, cfg.ref_rt_search_half_width_min + 1.0)
                    rt_windows[t.peptide_id] = (max(0.0, t.input_rt_min - w), t.input_rt_min + w)

            raw_slices, ms2_triggers, stats = extract_slices_single_pass(
                entry.path,
                file_id=fid,
                targets=targets,
                ppm_tolerance=cfg.ppm_tolerance,
                rt_windows=rt_windows if rt_windows else None,
                is_reference=True,
                capture_raw_window=True,
            )

            spec = MSFileSpec(
                file_id=fid,
                path=str(Path(entry.path).resolve()),
                name=fname,
                role="reference",
                state=entry.state,
                timepoint_sec=0.0,
                replicate=entry.replicate,
                reference_group=entry.reference_group,
                rt_min_start=stats["rt_min_start"],
                rt_min_end=stats["rt_min_end"],
                ms1_count=stats["ms1_count"],
                ms2_count=stats["ms2_count"],
                is_centroided=stats["is_centroided"],
            )
            db.save_file(spec, run_drift_min=0.0)

            group_refs = ref_by_group.setdefault(entry.reference_group, {})
            results_batch: list[MeasurementResult] = []
            trimmed_slices = {}

            for t in targets:
                slc = raw_slices[t.peptide_id]
                res, _ = analyze_reference_peptide(t, slc, ms2_triggers, cfg)
                results_batch.append(res)
                # Keep best reference if multiple reference files exist in same group
                prev = group_refs.get(t.peptide_id)
                if prev is None or reference_rank(res) > reference_rank(prev):
                    group_refs[t.peptide_id] = res

                # Trim full-gradient slice around detected apex before saving cache
                center_rt = res.apex_rt_min if res.apex_rt_min > 0 else (t.input_rt_min or 0.0)
                if center_rt > 0 and len(slc.scan_rts) > 0:
                    w = cfg.slice_rt_half_width_min
                    trimmed_slices[t.peptide_id] = trim_slice_to_rt_window(
                        slc, max(0.0, center_rt - w), center_rt + w
                    )
                else:
                    trimmed_slices[t.peptide_id] = slc

            if _is_real_tims_bundle(entry.path):
                attach_tims_sparse_to_slices(entry.path, targets, trimmed_slices, cfg.ppm_tolerance)
            slice_store.write_file_slices(fid, trimmed_slices)
            db.save_auto_measurements(results_batch)

        sources = reference_sources((f.reference_group for _, f in indexed_inputs), ref_by_group)

        def _get_group_refs(group: str) -> dict[int, MeasurementResult]:
            return ref_by_group.get(sources[group], {})

        tims = [fid for fid, entry in indexed_inputs if source_revision(entry.path)]
        if tims and len(tims) == len(indexed_inputs):
            _index_tims_runs(db, slice_store, fd_inputs + deut_inputs, targets, _get_group_refs,
                             cfg, max_workers, emit)
            fd_inputs, deut_inputs = [], []

        # 2. Process Fully Deuterated (FD) controls first so deuterated %D can normalize to FD
        for fid, entry in fd_inputs:
            processed += 1
            fname = entry.name or Path(entry.path).name
            emit("fully_deuterated", processed, total_files, f"Indexing FD control: {fname}")

            group_refs = _get_group_refs(entry.reference_group)
            rt_windows = {}
            for t in targets:
                ref = group_refs.get(t.peptide_id)
                center = ref.apex_rt_min if (ref and ref.apex_rt_min > 0) else t.input_rt_min
                if center is not None and center > 0:
                    w = cfg.slice_rt_half_width_min
                    rt_windows[t.peptide_id] = (max(0.0, center - w), center + w)

            slices, stats = _extract_non_ref_slices(entry.path, fid, targets, cfg, rt_windows)
            drift = estimate_run_rt_drift(targets, slices, group_refs, cfg)

            spec = MSFileSpec(
                file_id=fid,
                path=str(Path(entry.path).resolve()),
                name=fname,
                role="fully_deuterated",
                state=entry.state,
                timepoint_sec=-1.0,
                replicate=entry.replicate,
                reference_group=entry.reference_group,
                rt_min_start=stats["rt_min_start"],
                rt_min_end=stats["rt_min_end"],
                ms1_count=stats["ms1_count"],
                ms2_count=stats["ms2_count"],
                is_centroided=stats["is_centroided"],
            )
            db.save_file(spec, run_drift_min=drift)

            group_fds = fd_by_group.setdefault(entry.reference_group, {})
            results_batch = []
            for t in targets:
                res, _ = analyze_deuterated_peptide(
                    t,
                    slices[t.peptide_id],
                    group_refs.get(t.peptide_id),
                    run_drift_min=drift,
                    config=cfg,
                    fd_centroid_mz=None,
                )
                results_batch.append(res)
                _add_fd(group_fds, fd_counts.setdefault(entry.reference_group, {}), res)

            slice_store.write_file_slices(fid, slices)
            db.save_auto_measurements(results_batch)

        # 3. Process Deuterated Timepoint samples (parallel via spawn when large files & max_workers > 1)
        n_deut_workers = min(max(1, max_workers), max(1, len(deut_inputs)))
        deut_total_bytes = sum(
            ms_path_size_bytes(Path(entry.path)) for _, entry in deut_inputs if Path(entry.path).exists()
        )
        use_parallel = n_deut_workers > 1 and len(deut_inputs) > 1 and deut_total_bytes >= 20 * 1024 * 1024
        if use_parallel:
            emit("deuterated", processed, total_files, f"Indexing {len(deut_inputs)} deuterated samples")
            mp_ctx = multiprocessing.get_context("spawn")
            with ProcessPoolExecutor(max_workers=n_deut_workers, mp_context=mp_ctx) as pool:
                future_map = {
                    pool.submit(
                        _process_deuterated_file_worker,
                        fid,
                        entry,
                        targets,
                        _get_group_refs(entry.reference_group),
                        fd_by_group.get(entry.reference_group, {}),
                        cfg,
                        False,
                    ): (fid, entry)
                    for fid, entry in deut_inputs
                }
                for fut in as_completed(future_map):
                    fid, spec, drift, results_batch, slices = fut.result()
                    processed += 1
                    emit("deuterated", processed, total_files, f"Indexed deuterated: {spec.name}")
                    db.save_file(spec, run_drift_min=drift)
                    slice_store.write_file_slices(fid, slices)
                    db.save_auto_measurements(results_batch)
        else:
            for fid, entry in deut_inputs:
                processed += 1
                fname = entry.name or Path(entry.path).name
                emit("deuterated", processed, total_files, f"Indexing deuterated: {fname}")
                fid_out, spec, drift, results_batch, slices = _process_deuterated_file_worker(
                    fid,
                    entry,
                    targets,
                    _get_group_refs(entry.reference_group),
                    fd_by_group.get(entry.reference_group, {}),
                    cfg,
                    False,
                )
                db.save_file(spec, run_drift_min=drift)
                slice_store.write_file_slices(fid_out, slices)
                db.save_auto_measurements(results_batch)

        if tims:
            db.set_meta("tims_scans", import_report.tims_scans)
            files = db.list_files()
            refine_tims(db, slice_store, targets, files, cfg, max_workers, emit, preserve_manual=False)
            _recompute_all_uptake_in_db(db, targets, files, cfg)
        summary = BuildSummary(
            project_dir=str(proj_path.resolve()),
            peptides_count=len(targets),
            files_count=total_files,
            confidence_counts=db.confidence_summary(),
            import_report=import_report,
        )

    emit("done", total_files, total_files, "Project build complete")
    return summary


# ---------------------------------------------------------------------------
# Incremental Project Maintenance: Recalculate, Add/Replace/Delete Runs, Append Peptides
# ---------------------------------------------------------------------------


def _add_fd(means, counts, result):
    centroid = fd_control_centroid(result)
    if centroid is None:
        return
    pid = result.peptide_id
    n = counts.get(pid, 0) + 1
    counts[pid] = n
    means[pid] = means.get(pid, 0.0) + (centroid - means.get(pid, 0.0)) / n


def _collect_active_group_refs_and_fds(
    db: ProjectDB,
    files: list[MSFileSpec],
    *,
    exclude_file_id: Optional[int] = None,
) -> tuple[dict[str, dict[int, MeasurementResult]], dict[str, dict[int, float]]]:
    """Build active reference_group -> peptide_id maps from persisted active measurements."""
    files_by_id = {f.file_id: f for f in files if f.file_id != exclude_file_id}
    ref_by_group: dict[str, dict[int, MeasurementResult]] = {}
    fd_by_group: dict[str, dict[int, float]] = {}
    fd_counts: dict[str, dict[int, int]] = {}

    all_meas = db.get_all_measurements()
    meas_by_fid: dict[int, list[MeasurementResult]] = {}
    for m in all_meas:
        if m.file_id in files_by_id:
            meas_by_fid.setdefault(m.file_id, []).append(m)

    for f in files:
        if f.file_id == exclude_file_id:
            continue
        rows = meas_by_fid.get(f.file_id, [])
        if f.role == "reference":
            g = ref_by_group.setdefault(f.reference_group, {})
            for m in rows:
                prev = g.get(m.peptide_id)
                if prev is None or reference_rank(m) > reference_rank(prev):
                    g[m.peptide_id] = m
        elif f.role == "fully_deuterated":
            g_fd = fd_by_group.setdefault(f.reference_group, {})
            for m in rows:
                _add_fd(g_fd, fd_counts.setdefault(f.reference_group, {}), m)

    return ref_by_group, fd_by_group


def _recompute_all_uptake_in_db(
    db: ProjectDB,
    targets: list[PeptideTarget],
    files: list[MSFileSpec],
    cfg: AnalysisConfig,
) -> None:
    """Recompute #D and %D uptake across all active measurements without altering manual locks."""
    if not files or not targets:
        return
    ref_by_group, fd_by_group = _collect_active_group_refs_and_fds(db, files)
    sources = reference_sources((f.reference_group for f in files), ref_by_group)
    files_by_id = {f.file_id: f for f in files}
    selections = db.automatic_rows_by_file(selected_only=True) if db.manual_counts_by_file() else {}

    for target in targets:
        meas_list = db.get_peptide_measurements(target.peptide_id)
        # Normalize the gated reset baseline behind a manual edit as well.
        meas_list += [selections[m.file_id][m.peptide_id] for m in meas_list
                      if m.is_manual and m.peptide_id in selections.get(m.file_id, {})]
        auto_updated: list[MeasurementResult] = []
        for m in meas_list:
            f = files_by_id.get(m.file_id)
            if f is None:
                continue
            if f.role == "reference":
                new_da, new_pct = 0.0, 0.0
            else:
                src_grp = sources.get(f.reference_group, f.reference_group)
                ref_m = ref_by_group.get(src_grp, {}).get(target.peptide_id)
                ref_c = reference_centroid(target, ref_m)
                fd_c = (
                    fd_by_group.get(f.reference_group, {}).get(target.peptide_id)
                    if f.role == "deuterated"
                    else None
                )
                new_da, new_pct = compute_raw_uptake(
                    sample_centroid_mz=(
                        m.observed_centroid_mz if m.fit_mode == "centroid" else m.fitted_centroid_mz
                    ),
                    ref_centroid_mz=ref_c,
                    charge=target.charge,
                    max_exchangeable=target.max_exchangeable,
                    d2o_fraction=cfg.d2o_fraction,
                    fd_centroid_mz=fd_c,
                )
            if m.uptake_da != new_da or m.uptake_pct != new_pct:
                m.uptake_da = new_da
                m.uptake_pct = new_pct
                if m.is_manual:
                    db.apply_manual_override(m, action="project_uptake_cascade")
                else:
                    auto_updated.append(m)
        if auto_updated:
            db.save_auto_measurements(auto_updated)


def _index_reference_entry(
    fid: int,
    entry: InputFileEntry,
    targets: list[PeptideTarget],
    cfg: AnalysisConfig,
) -> tuple[MSFileSpec, list[MeasurementResult], dict]:
    """Extract and analyze one reference MS run."""
    fname = entry.name or Path(entry.path).name
    rt_windows: dict[int, tuple[float, float]] = {}
    for t in targets:
        if t.input_rt_min is not None:
            w = max(cfg.slice_rt_half_width_min, cfg.ref_rt_search_half_width_min + 1.0)
            rt_windows[t.peptide_id] = (max(0.0, t.input_rt_min - w), t.input_rt_min + w)

    raw_slices, ms2_triggers, stats = extract_slices_single_pass(
        entry.path,
        file_id=fid,
        targets=targets,
        ppm_tolerance=cfg.ppm_tolerance,
        rt_windows=rt_windows if rt_windows else None,
        is_reference=True,
        capture_raw_window=True,
    )
    spec = MSFileSpec(
        file_id=fid,
        path=str(Path(entry.path).resolve()),
        name=fname,
        role="reference",
        state=entry.state,
        timepoint_sec=0.0,
        replicate=entry.replicate,
        reference_group=entry.reference_group,
        rt_min_start=stats["rt_min_start"],
        rt_min_end=stats["rt_min_end"],
        ms1_count=stats["ms1_count"],
        ms2_count=stats["ms2_count"],
        is_centroided=stats["is_centroided"],
    )

    results_batch: list[MeasurementResult] = []
    trimmed_slices = {}
    for t in targets:
        slc = raw_slices[t.peptide_id]
        res, _ = analyze_reference_peptide(t, slc, ms2_triggers, cfg)
        results_batch.append(res)
        center_rt = res.apex_rt_min if res.apex_rt_min > 0 else (t.input_rt_min or 0.0)
        if center_rt > 0 and len(slc.scan_rts) > 0:
            w = cfg.slice_rt_half_width_min
            trimmed_slices[t.peptide_id] = trim_slice_to_rt_window(
                slc, max(0.0, center_rt - w), center_rt + w
            )
        else:
            trimmed_slices[t.peptide_id] = slc
    if _is_real_tims_bundle(entry.path):
        attach_tims_sparse_to_slices(entry.path, targets, trimmed_slices, cfg.ppm_tolerance)
    return spec, results_batch, trimmed_slices


def recalculate_project(
    project_dir: str | Path,
    *,
    preserve_manual: bool = True,
    reextract_raw: bool = False,
    max_workers: int = 4,
    progress_callback: Optional[ProgressCallback] = None,
    apply_settings: Optional[Callable[[ProjectDB], None]] = None,
) -> dict:
    """Recalculate automated peak picking and fits using current project-level config.

    By default (``preserve_manual=True``, ``reextract_raw=False``), re-runs fast
    slice-based analysis while preserving 100% of manual RT, mask, QC, and Reviewed
    overrides and updating uptake percentages consistently.
    """
    proj_path = Path(project_dir)

    def emit(stage: str, cur: int, tot: int, msg: str) -> None:
        if progress_callback is not None:
            progress_callback(stage, cur, tot, msg)

    edit_label = "" if reextract_raw else (
        "Recalculate project (preserve manual)" if preserve_manual else "Recalculate project (reset all)"
    )
    with (
        ProjectDB(proj_path, edit=edit_label) as db,
        (stage_reextraction(db) if reextract_raw else nullcontext(SliceStore(proj_path))) as slice_store,
    ):
        if apply_settings is not None:
            apply_settings(db)
        targets = db.list_peptides()
        files = db.list_files()
        cfg = db.load_config()

        if not files or not targets:
            raise ValueError("Project has no MS files or peptides to recalculate.")

        ref_files = [f for f in files if f.role == "reference"]
        fd_files = [f for f in files if f.role == "fully_deuterated"]
        deut_files = [f for f in files if f.role == "deuterated"]
        total_files = len(files)
        processed = 0
        unanchored_references = 0

        saved_windows = db.automatic_rows_by_file(selected_only=True)
        legacy = {}
        if reextract_raw and saved_windows and db.get_meta("tims_scans") is None:
            legacy = {fid: rows for fid, rows in db.automatic_rows_by_file().items() if fid in saved_windows}
        raw_tims = []
        if reextract_raw:
            for f in files:
                check_ms_path_readable(f.path)
                if source_revision(f.path):
                    raw_tims.append(f.file_id)
                elif f.file_id in saved_windows:
                    raise ValueError(f"Cannot re-extract mobility windows from {f.name}. Check the TIMS source.")
        if not preserve_manual:
            db.reset_all_peptide_qc()

        # 1. Reference files
        rt_refs: dict[str, dict[int, MeasurementResult]] = {}
        for f in ref_files:
            processed += 1
            emit("reference", processed, total_files, f"Recalculating reference: {f.name}")
            if reextract_raw:
                entry = InputFileEntry(
                    path=f.path,
                    role="reference",
                    state=f.state,
                    timepoint_sec=0.0,
                    replicate=f.replicate,
                    reference_group=f.reference_group,
                    name=f.name,
                )
                spec, results_batch, trimmed = _index_reference_entry(f.file_id, entry, targets, cfg)
                db.save_file(spec, run_drift_min=0.0)
                slice_store.write_file_slices(f.file_id, trimmed)
                db.save_auto_measurements(results_batch, overwrite_manual=not preserve_manual)
            else:
                slices = slice_store.read_all_file_slices(f.file_id)
                anchors = db.reference_anchors(f.file_id)
                results_batch = []
                for t in targets:
                    slc = slices.get(t.peptide_id)
                    if slc is None:
                        continue
                    res, _ = analyze_reference_peptide(
                        t, slc, [], cfg, cached_anchor=anchors.get(t.peptide_id)
                    )
                    if res.expected_rt_min is None:
                        unanchored_references += 1
                    results_batch.append(res)
                if results_batch:
                    db.save_auto_measurements(results_batch, overwrite_manual=not preserve_manual)
            if f.file_id in saved_windows or f.file_id in raw_tims:
                group = rt_refs.setdefault(f.reference_group, {})
                for result in results_batch:
                    prior = group.get(result.peptide_id)
                    if prior is None or reference_rank(result) > reference_rank(prior):
                        group[result.peptide_id] = result

        # A saved mobility gate belongs to the automatic RT peak. Use the curated
        # reference for uptake after fitting, without moving the gate to another peak.
        ref_by_group, _ = _collect_active_group_refs_and_fds(db, files)
        ref_by_group.update(rt_refs)
        sources = reference_sources((f.reference_group for f in files), ref_by_group)

        def _get_group_refs(group: str) -> dict[int, MeasurementResult]:
            return ref_by_group.get(sources.get(group, group), {})

        if raw_tims and len(raw_tims) == len(files):
            entries = [(f.file_id, InputFileEntry(f.path, f.role, f.state, f.timepoint_sec,
                                                  f.replicate, f.reference_group, f.name))
                       for f in fd_files + deut_files]
            _index_tims_runs(db, slice_store, entries, targets, _get_group_refs, cfg,
                             max_workers, emit, preserve_manual)
            fd_files, deut_files = [], []

        # 2. Fully Deuterated (FD) controls
        for f in fd_files:
            processed += 1
            emit("fully_deuterated", processed, total_files, f"Recalculating FD: {f.name}")
            group_refs = _get_group_refs(f.reference_group)
            if reextract_raw:
                entry = InputFileEntry(
                    path=f.path,
                    role="fully_deuterated",
                    state=f.state,
                    timepoint_sec=-1.0,
                    replicate=f.replicate,
                    reference_group=f.reference_group,
                    name=f.name,
                )
                _, spec, drift, results_batch, slices = _process_deuterated_file_worker(
                    f.file_id, entry, targets, group_refs, {}, cfg, True
                )
                db.save_file(spec, run_drift_min=drift)
                slice_store.write_file_slices(f.file_id, slices)
                db.save_auto_measurements(results_batch, overwrite_manual=not preserve_manual)
            else:
                slices = slice_store.read_all_file_slices(f.file_id)
                drift = estimate_run_rt_drift(targets, slices, group_refs, cfg)
                db.save_file(f, run_drift_min=drift)
                results_batch = []
                for t in targets:
                    slc = slices.get(t.peptide_id)
                    if slc is None:
                        continue
                    res, _ = analyze_deuterated_peptide(
                        t, slc, group_refs.get(t.peptide_id), run_drift_min=drift, config=cfg, fd_centroid_mz=None
                    )
                    results_batch.append(res)
                if results_batch:
                    db.save_auto_measurements(results_batch, overwrite_manual=not preserve_manual)

        # Refresh active FD map after FD recalculation
        _, fd_by_group = _collect_active_group_refs_and_fds(db, files)

        # 3. Deuterated timepoints
        if reextract_raw:
            deut_entries = [
                (
                    f.file_id,
                    InputFileEntry(
                        path=f.path,
                        role="deuterated",
                        state=f.state,
                        timepoint_sec=f.timepoint_sec,
                        replicate=f.replicate,
                        reference_group=f.reference_group,
                        name=f.name,
                    ),
                )
                for f in deut_files
            ]
            n_workers = min(max(1, max_workers), max(1, len(deut_entries)))
            total_bytes = sum(ms_path_size_bytes(Path(e.path)) for _, e in deut_entries if Path(e.path).exists())
            use_parallel = n_workers > 1 and len(deut_entries) > 1 and total_bytes >= 20 * 1024 * 1024
            if use_parallel:
                mp_ctx = multiprocessing.get_context("spawn")
                with ProcessPoolExecutor(max_workers=n_workers, mp_context=mp_ctx) as pool:
                    fut_map = {
                        pool.submit(
                            _process_deuterated_file_worker,
                            fid,
                            entry,
                            targets,
                            _get_group_refs(entry.reference_group),
                            fd_by_group.get(entry.reference_group, {}),
                            cfg,
                            False,
                        ): fid
                        for fid, entry in deut_entries
                    }
                    for fut in as_completed(fut_map):
                        fid_out, spec, drift, results_batch, slices = fut.result()
                        processed += 1
                        emit("deuterated", processed, total_files, f"Recalculated: {spec.name}")
                        db.save_file(spec, run_drift_min=drift)
                        slice_store.write_file_slices(fid_out, slices)
                        db.save_auto_measurements(results_batch, overwrite_manual=not preserve_manual)
            else:
                for fid, entry in deut_entries:
                    processed += 1
                    emit("deuterated", processed, total_files, f"Recalculating: {entry.name}")
                    fid_out, spec, drift, results_batch, slices = _process_deuterated_file_worker(
                        fid,
                        entry,
                        targets,
                        _get_group_refs(entry.reference_group),
                        fd_by_group.get(entry.reference_group, {}),
                        cfg,
                        False,
                    )
                    db.save_file(spec, run_drift_min=drift)
                    slice_store.write_file_slices(fid_out, slices)
                    db.save_auto_measurements(results_batch, overwrite_manual=not preserve_manual)
        else:
            for f in deut_files:
                processed += 1
                emit("deuterated", processed, total_files, f"Recalculating: {f.name}")
                group_refs = _get_group_refs(f.reference_group)
                group_fds = fd_by_group.get(f.reference_group, {})
                slices = slice_store.read_all_file_slices(f.file_id)
                drift = estimate_run_rt_drift(targets, slices, group_refs, cfg)
                db.save_file(f, run_drift_min=drift)
                results_batch = []
                for t in targets:
                    slc = slices.get(t.peptide_id)
                    if slc is None:
                        continue
                    res, _ = analyze_deuterated_peptide(
                        t,
                        slc,
                        group_refs.get(t.peptide_id),
                        run_drift_min=drift,
                        config=cfg,
                        fd_centroid_mz=group_fds.get(t.peptide_id),
                    )
                    results_batch.append(res)
                if results_batch:
                    db.save_auto_measurements(results_batch, overwrite_manual=not preserve_manual)

        # Ensure all manual + auto rows have up-to-date #D and %D
        updated_files = db.list_files()
        if raw_tims or saved_windows:
            refine_tims(db, slice_store, targets, updated_files, cfg, max_workers, emit,
                        preserve_manual, cached=None if reextract_raw else saved_windows, legacy=legacy)
        _recompute_all_uptake_in_db(db, targets, updated_files, cfg)
        manual_total = sum(db.manual_counts_by_file().values())
        conf_counts = db.confidence_summary()
        if reextract_raw:
            emit("publishing", total_files, total_files, "Verifying and publishing new slice archives")

    emit("done", total_files, total_files, "Recalculation complete")
    return {
        "files_processed": total_files,
        "peptides_count": len(targets),
        "preserved_manual_rows": manual_total,
        "reextracted_raw": reextract_raw,
        "unanchored_cached_references": unanchored_references,
        "confidence_counts": conf_counts,
    }


def add_runs_to_project(
    project_dir: str | Path,
    input_files: list[InputFileEntry],
    *,
    max_workers: int = 4,
    progress_callback: Optional[ProgressCallback] = None,
) -> dict:
    """Incrementally append new MS runs to an existing .hdxproj while preserving all manual overrides."""
    if not input_files:
        raise ValueError("At least one MS acquisition is required.")
    for entry in input_files:
        check_ms_path_readable(entry.path)

    proj_path = Path(project_dir)
    slice_store = SliceStore(proj_path)

    def emit(stage: str, cur: int, tot: int, msg: str) -> None:
        if progress_callback is not None:
            progress_callback(stage, cur, tot, msg)

    with ProjectDB(proj_path) as db:
        targets = db.list_peptides()
        existing_files = db.list_files()
        cfg = db.load_config()
        start_fid = db.next_file_id()
        ref_by_group, fd_by_group = _collect_active_group_refs_and_fds(db, existing_files)

    if not targets:
        raise ValueError("Cannot add MS runs to a project without peptides.")

    indexed_new = [(start_fid + i, entry) for i, entry in enumerate(input_files)]
    ref_inputs = [(fid, e) for fid, e in indexed_new if e.role == "reference"]
    fd_inputs = [(fid, e) for fid, e in indexed_new if e.role == "fully_deuterated"]
    deut_inputs = [(fid, e) for fid, e in indexed_new if e.role == "deuterated"]

    total_new = len(indexed_new)
    processed = 0
    added_ids: list[int] = []

    with ProjectDB(proj_path) as db:
        db.clear_review_edits()

        # 1. New Reference runs
        for fid, entry in ref_inputs:
            processed += 1
            fname = entry.name or Path(entry.path).name
            emit("reference", processed, total_new, f"Indexing new reference: {fname}")
            spec, results_batch, trimmed = _index_reference_entry(fid, entry, targets, cfg)
            db.save_file(spec, run_drift_min=0.0)
            slice_store.write_file_slices(fid, trimmed)
            db.save_auto_measurements(results_batch)
            added_ids.append(fid)

            g_refs = ref_by_group.setdefault(entry.reference_group, {})
            for res in results_batch:
                prev = g_refs.get(res.peptide_id)
                if prev is None or reference_rank(res) > reference_rank(prev):
                    g_refs[res.peptide_id] = res

        all_groups = [f.reference_group for f in existing_files] + [e.reference_group for _, e in indexed_new]
        sources = reference_sources(all_groups, ref_by_group)

        def _get_group_refs(group: str) -> dict[int, MeasurementResult]:
            return ref_by_group.get(sources.get(group, group), {})

        # 2. New FD runs
        for fid, entry in fd_inputs:
            processed += 1
            fname = entry.name or Path(entry.path).name
            emit("fully_deuterated", processed, total_new, f"Indexing new FD control: {fname}")
            group_refs = _get_group_refs(entry.reference_group)
            _, spec, drift, results_batch, slices = _process_deuterated_file_worker(
                fid, entry, targets, group_refs, {}, cfg, True
            )
            db.save_file(spec, run_drift_min=drift)
            slice_store.write_file_slices(fid, slices)
            db.save_auto_measurements(results_batch)
            added_ids.append(fid)

        if fd_inputs:
            _, fd_by_group = _collect_active_group_refs_and_fds(db, db.list_files())

        # 3. New Deuterated runs
        n_workers = min(max(1, max_workers), max(1, len(deut_inputs)))
        deut_bytes = sum(ms_path_size_bytes(Path(e.path)) for _, e in deut_inputs if Path(e.path).exists())
        use_parallel = n_workers > 1 and len(deut_inputs) > 1 and deut_bytes >= 20 * 1024 * 1024
        if use_parallel:
            mp_ctx = multiprocessing.get_context("spawn")
            with ProcessPoolExecutor(max_workers=n_workers, mp_context=mp_ctx) as pool:
                fut_map = {
                    pool.submit(
                        _process_deuterated_file_worker,
                        fid,
                        entry,
                        targets,
                        _get_group_refs(entry.reference_group),
                        fd_by_group.get(entry.reference_group, {}),
                        cfg,
                        False,
                    ): fid
                    for fid, entry in deut_inputs
                }
                for fut in as_completed(fut_map):
                    fid_out, spec, drift, results_batch, slices = fut.result()
                    processed += 1
                    emit("deuterated", processed, total_new, f"Indexed new run: {spec.name}")
                    db.save_file(spec, run_drift_min=drift)
                    slice_store.write_file_slices(fid_out, slices)
                    db.save_auto_measurements(results_batch)
                    added_ids.append(fid_out)
        else:
            for fid, entry in deut_inputs:
                processed += 1
                fname = entry.name or Path(entry.path).name
                emit("deuterated", processed, total_new, f"Indexing new run: {fname}")
                fid_out, spec, drift, results_batch, slices = _process_deuterated_file_worker(
                    fid,
                    entry,
                    targets,
                    _get_group_refs(entry.reference_group),
                    fd_by_group.get(entry.reference_group, {}),
                    cfg,
                    False,
                )
                db.save_file(spec, run_drift_min=drift)
                slice_store.write_file_slices(fid_out, slices)
                db.save_auto_measurements(results_batch)
                added_ids.append(fid_out)

        all_files = db.list_files()
        if ref_inputs or fd_inputs:
            _recompute_all_uptake_in_db(db, targets, all_files, cfg)
        conf_counts = db.confidence_summary()

    emit("done", total_new, total_new, f"Added {len(added_ids)} MS run(s)")
    return {
        "added_file_ids": sorted(added_ids),
        "files_count": len(all_files),
        "confidence_counts": conf_counts,
    }


def replace_run_in_project(
    project_dir: str | Path,
    file_id: int,
    entry: InputFileEntry,
    *,
    preserve_manual: bool = False,
    progress_callback: Optional[ProgressCallback] = None,
) -> dict:
    """Replace one existing MS run's acquisition file and re-extract only that file."""
    check_ms_path_readable(entry.path)
    proj_path = Path(project_dir)
    slice_store = SliceStore(proj_path)

    def emit(stage: str, cur: int, tot: int, msg: str) -> None:
        if progress_callback is not None:
            progress_callback(stage, cur, tot, msg)

    with ProjectDB(proj_path) as db:
        targets = db.list_peptides()
        files = db.list_files()
        existing = next((f for f in files if f.file_id == file_id), None)
        if existing is None:
            raise KeyError(f"MS file_id {file_id} not found.")
        cfg = db.load_config()
        ref_by_group, fd_by_group = _collect_active_group_refs_and_fds(
            db, files, exclude_file_id=file_id
        )

    fname = entry.name or Path(entry.path).name
    emit("replace", 0, 1, f"Re-indexing {fname}")

    if entry.role == "reference":
        spec, results_batch, slices = _index_reference_entry(file_id, entry, targets, cfg)
        drift = 0.0
    else:
        all_groups = [f.reference_group for f in files if f.file_id != file_id] + [entry.reference_group]
        sources = reference_sources(all_groups, ref_by_group)
        group_refs = ref_by_group.get(sources.get(entry.reference_group, entry.reference_group), {})
        is_fd = entry.role == "fully_deuterated"
        group_fds = {} if is_fd else fd_by_group.get(entry.reference_group, {})
        _, spec, drift, results_batch, slices = _process_deuterated_file_worker(
            file_id, entry, targets, group_refs, group_fds, cfg, is_fd
        )

    with ProjectDB(proj_path) as db:
        db.clear_review_edits()
        db.save_file(spec, run_drift_min=drift)
        slice_store.write_file_slices(file_id, slices)
        db.save_auto_measurements(results_batch, overwrite_manual=not preserve_manual)
        updated_files = db.list_files()
        _recompute_all_uptake_in_db(db, targets, updated_files, cfg)
        conf_counts = db.confidence_summary()

    emit("done", 1, 1, f"Replaced MS run: {spec.name}")
    return {
        "file_id": file_id,
        "name": spec.name,
        "confidence_counts": conf_counts,
    }


def delete_run_from_project(project_dir: str | Path, file_id: int) -> dict:
    """Delete one MS run, remove its .slices archive, and refresh linked uptake values."""
    proj_path = Path(project_dir)
    slice_store = SliceStore(proj_path)

    with ProjectDB(proj_path) as db:
        files = db.list_files()
        target_file = next((f for f in files if f.file_id == file_id), None)
        if target_file is None:
            raise KeyError(f"MS file_id {file_id} not found.")
        if len(files) <= 1:
            raise ValueError("Cannot delete the last remaining MS run in the project.")
        targets = db.list_peptides()
        cfg = db.load_config()

        db.clear_review_edits()
        db.delete_file(file_id)
        slice_store.delete_file_slices(file_id)

        remaining_files = db.list_files()
        if target_file.role in ("reference", "fully_deuterated"):
            _recompute_all_uptake_in_db(db, targets, remaining_files, cfg)
        conf_counts = db.confidence_summary()

    return {
        "deleted_file_id": file_id,
        "files_count": len(remaining_files),
        "confidence_counts": conf_counts,
    }


def append_peptides_to_project(
    project_dir: str | Path,
    *,
    sequences_text: Optional[str] = None,
    default_charges: Optional[list[int]] = None,
    peptide_list_path: Optional[str | Path] = None,
    column_mapping: Optional[PeptideColumnMapping] = None,
    progress_callback: Optional[ProgressCallback] = None,
) -> dict:
    """Append new peptides to an existing .hdxproj by extracting only new slices from MS files.

    Existing peptides, cached slices, and all manual overrides remain completely untouched.
    """
    proj_path = Path(project_dir)
    slice_store = SliceStore(proj_path)

    def emit(stage: str, cur: int, tot: int, msg: str) -> None:
        if progress_callback is not None:
            progress_callback(stage, cur, tot, msg)

    with ProjectDB(proj_path) as db:
        existing_peptides = db.list_peptides()
        files = db.list_files()
        file_drifts = db.file_drifts()
        cfg = db.load_config()
        protein_seq = str(db.get_meta("protein_sequence") or "")
        next_pid = db.next_peptide_id()

    if not files:
        raise ValueError("Project has no MS runs to extract peptides from.")

    warnings: list[str] = []
    if peptide_list_path:
        p_path = Path(peptide_list_path).expanduser()
        if not p_path.is_file():
            raise FileNotFoundError(f"Peptide list not found: {p_path}")
        if column_mapping is None:
            prev = preview_peptide_list(p_path, max_rows=10)
            seq_col = prev.suggested_mapping.get("sequence") or (prev.columns[0] if prev.columns else "")
            if not seq_col:
                raise ValueError("Could not detect a Sequence column in the peptide list.")
            column_mapping = PeptideColumnMapping(
                sequence=seq_col,
                start=prev.suggested_mapping.get("start"),
                end=prev.suggested_mapping.get("end"),
                charge=prev.suggested_mapping.get("charge"),
                rt=prev.suggested_mapping.get("rt"),
                protein=prev.suggested_mapping.get("protein"),
                rt_unit=prev.suggested_rt_unit,
                default_charges=default_charges or [1, 2, 3],
            )
        rep = load_peptide_list(
            p_path,
            mapping=column_mapping,
            protein_sequence=protein_seq or None,
            nterm_fast_exchange=cfg.nterm_fast_exchange,
        )
        candidates = rep.targets
        warnings.extend(rep.warnings)
    elif sequences_text and sequences_text.strip():
        candidates, w = parse_peptides_text(
            sequences_text,
            protein_sequence=protein_seq or None,
            default_charges=default_charges,
            nterm_fast_exchange=cfg.nterm_fast_exchange,
            start_peptide_id=next_pid,
        )
        warnings.extend(w)
    else:
        raise ValueError("Provide either pasted peptide sequences or a peptide list file.")

    existing_keys = {(p.sequence.upper(), int(p.charge)) for p in existing_peptides}
    new_targets: list[PeptideTarget] = []
    skipped_duplicates = 0
    pid_cursor = next_pid
    for cand in candidates:
        key = (cand.sequence.upper(), int(cand.charge))
        if key in existing_keys:
            skipped_duplicates += 1
            continue
        existing_keys.add(key)
        cand.peptide_id = pid_cursor
        pid_cursor += 1
        new_targets.append(cand)

    if not new_targets:
        raise ValueError(
            "No new peptides to add (all supplied sequence/charge pairs already exist or were invalid)."
        )

    # Validate every MS acquisition is readable before mutating disk/DB
    for f in files:
        check_ms_path_readable(f.path)

    ref_files = [f for f in files if f.role == "reference"]
    fd_files = [f for f in files if f.role == "fully_deuterated"]
    deut_files = [f for f in files if f.role == "deuterated"]
    total_files = len(files)
    processed = 0

    ref_by_group: dict[str, dict[int, MeasurementResult]] = {}
    fd_by_group: dict[str, dict[int, float]] = {}
    fd_counts: dict[str, dict[int, int]] = {}

    with ProjectDB(proj_path) as db:
        db.clear_review_edits()
        db.append_peptides(new_targets)

        # 1. Extract & analyze new peptides on Reference runs
        for f in ref_files:
            processed += 1
            emit("reference", processed, total_files, f"Extracting {len(new_targets)} new peptides: {f.name}")
            entry = InputFileEntry(
                path=f.path,
                role="reference",
                state=f.state,
                timepoint_sec=0.0,
                replicate=f.replicate,
                reference_group=f.reference_group,
                name=f.name,
            )
            _, results_batch, trimmed = _index_reference_entry(f.file_id, entry, new_targets, cfg)
            slice_store.append_peptides_to_file_slices(f.file_id, trimmed)
            db.save_auto_measurements(results_batch)
            g_refs = ref_by_group.setdefault(f.reference_group, {})
            for res in results_batch:
                prev = g_refs.get(res.peptide_id)
                if prev is None or reference_rank(res) > reference_rank(prev):
                    g_refs[res.peptide_id] = res

        sources = reference_sources((f.reference_group for f in files), ref_by_group)

        def _get_group_refs(group: str) -> dict[int, MeasurementResult]:
            return ref_by_group.get(sources.get(group, group), {})

        # 2. Extract & analyze new peptides on FD runs (reusing stored run_drift_min!)
        for f in fd_files:
            processed += 1
            emit("fully_deuterated", processed, total_files, f"Extracting {len(new_targets)} new peptides: {f.name}")
            group_refs = _get_group_refs(f.reference_group)
            rt_windows: dict[int, tuple[float, float]] = {}
            for t in new_targets:
                ref = group_refs.get(t.peptide_id)
                center = ref.apex_rt_min if (ref and ref.apex_rt_min > 0) else t.input_rt_min
                if center is not None and center > 0:
                    w = cfg.slice_rt_half_width_min
                    rt_windows[t.peptide_id] = (max(0.0, center - w), center + w)
            slices, _ = _extract_non_ref_slices(f.path, f.file_id, new_targets, cfg, rt_windows)
            stored_drift = file_drifts.get(f.file_id, 0.0)
            drift = stored_drift if abs(stored_drift) > 1e-9 else estimate_run_rt_drift(
                new_targets, slices, group_refs, cfg
            )
            results_batch = []
            g_fds = fd_by_group.setdefault(f.reference_group, {})
            for t in new_targets:
                res, _ = analyze_deuterated_peptide(
                    t, slices[t.peptide_id], group_refs.get(t.peptide_id), run_drift_min=drift, config=cfg, fd_centroid_mz=None
                )
                results_batch.append(res)
                _add_fd(g_fds, fd_counts.setdefault(f.reference_group, {}), res)
            slice_store.append_peptides_to_file_slices(f.file_id, slices)
            db.save_auto_measurements(results_batch)

        # 3. Extract & analyze new peptides on Deuterated runs
        for f in deut_files:
            processed += 1
            emit("deuterated", processed, total_files, f"Extracting {len(new_targets)} new peptides: {f.name}")
            group_refs = _get_group_refs(f.reference_group)
            group_fds = fd_by_group.get(f.reference_group, {})
            rt_windows = {}
            for t in new_targets:
                ref = group_refs.get(t.peptide_id)
                center = ref.apex_rt_min if (ref and ref.apex_rt_min > 0) else t.input_rt_min
                if center is not None and center > 0:
                    w = cfg.slice_rt_half_width_min
                    rt_windows[t.peptide_id] = (max(0.0, center - w), center + w)
            slices, _ = _extract_non_ref_slices(f.path, f.file_id, new_targets, cfg, rt_windows)
            stored_drift = file_drifts.get(f.file_id, 0.0)
            drift = stored_drift if abs(stored_drift) > 1e-9 else estimate_run_rt_drift(
                new_targets, slices, group_refs, cfg
            )
            results_batch = []
            for t in new_targets:
                res, _ = analyze_deuterated_peptide(
                    t,
                    slices[t.peptide_id],
                    group_refs.get(t.peptide_id),
                    run_drift_min=drift,
                    config=cfg,
                    fd_centroid_mz=group_fds.get(t.peptide_id),
                )
                results_batch.append(res)
            slice_store.append_peptides_to_file_slices(f.file_id, slices)
            db.save_auto_measurements(results_batch)

        total_peptides = len(db.list_peptides())
        conf_counts = db.confidence_summary()

    emit("done", total_files, total_files, f"Added {len(new_targets)} new peptide(s)")
    return {
        "added_peptides": len(new_targets),
        "skipped_duplicates": skipped_duplicates,
        "total_peptides": total_peptides,
        "warnings": warnings[:25],
        "confidence_counts": conf_counts,
    }
