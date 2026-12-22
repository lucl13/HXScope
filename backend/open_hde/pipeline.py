"""End-to-end HDX-MS project indexing and automated initial analysis pipeline."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
import multiprocessing
from pathlib import Path
from typing import Callable, Optional

from open_hde.core.deuterated import analyze_deuterated_peptide, estimate_run_rt_drift
from open_hde.core.reference import analyze_reference_peptide
from open_hde.core.xic import extract_slices_single_pass, trim_slice_to_rt_window
from open_hde.io.fasta import parse_fasta
from open_hde.io.peptide_list import (
    PeptideColumnMapping,
    PeptideImportReport,
    load_peptide_list,
)
from open_hde.models import AnalysisConfig, FileRole, MSFileSpec, MeasurementResult
from open_hde.storage.project_db import ProjectDB
from open_hde.storage.slice_store import SliceStore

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

    slices, _, stats = extract_slices_single_pass(
        entry.path,
        file_id=fid,
        targets=targets,
        ppm_tolerance=cfg.ppm_tolerance,
        rt_windows=rt_windows if rt_windows else None,
        is_reference=False,
        capture_raw_window=True,
    )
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
) -> BuildSummary:
    """Build a complete .hdxproj cache and run reference-guided automated analysis."""
    cfg = config or AnalysisConfig()
    proj_path = Path(project_dir)
    proj_path.mkdir(parents=True, exist_ok=True)

    def emit(stage: str, cur: int, tot: int, msg: str) -> None:
        if progress_callback is not None:
            progress_callback(stage, cur, tot, msg)

    protein_seq: Optional[str] = None
    protein_name: Optional[str] = None
    if fasta_path is not None:
        entries = parse_fasta(fasta_path)
        if entries:
            protein_seq = entries[0].sequence
            protein_name = entries[0].name

    emit("peptides", 0, 1, "Loading and validating peptide list")
    import_report = load_peptide_list(
        peptide_list_path,
        mapping=column_mapping,
        protein_sequence=protein_seq,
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
        db.set_meta("protein_name", protein_name)
        db.set_meta("protein_sequence", protein_seq)
        db.set_meta("version", "0.1.0")
        db.save_config(cfg)
        db.save_peptides(targets)

        # Reference results indexed by reference_group -> peptide_id -> MeasurementResult
        ref_by_group: dict[str, dict[int, MeasurementResult]] = {}
        # FD centroids indexed by reference_group -> peptide_id -> float
        fd_by_group: dict[str, dict[int, float]] = {}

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
                if prev is None or res.r2 > prev.r2:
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

            slice_store.write_file_slices(fid, trimmed_slices)
            db.save_auto_measurements(results_batch)

        def _get_group_refs(group: str) -> dict[int, MeasurementResult]:
            if group in ref_by_group:
                return ref_by_group[group]
            # Fallback to default or first available reference group
            if "default" in ref_by_group:
                return ref_by_group["default"]
            if ref_by_group:
                return next(iter(ref_by_group.values()))
            return {}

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

            slices, _, stats = extract_slices_single_pass(
                entry.path,
                file_id=fid,
                targets=targets,
                ppm_tolerance=cfg.ppm_tolerance,
                rt_windows=rt_windows if rt_windows else None,
                is_reference=False,
                capture_raw_window=True,
            )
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
                if res.confidence != "low" and res.fitted_centroid_mz > 0:
                    cent = (
                        res.observed_centroid_mz
                        if res.fit_mode == "centroid"
                        else res.fitted_centroid_mz
                    )
                    group_fds[t.peptide_id] = cent

            slice_store.write_file_slices(fid, slices)
            db.save_auto_measurements(results_batch)

        # 3. Process Deuterated Timepoint samples (parallel via spawn when large files & max_workers > 1)
        n_deut_workers = min(max(1, max_workers), max(1, len(deut_inputs)))
        deut_total_bytes = sum(
            Path(entry.path).stat().st_size for _, entry in deut_inputs if Path(entry.path).exists()
        )
        use_parallel = n_deut_workers > 1 and len(deut_inputs) > 1 and deut_total_bytes >= 20 * 1024 * 1024
        if use_parallel:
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

        summary = BuildSummary(
            project_dir=str(proj_path.resolve()),
            peptides_count=len(targets),
            files_count=total_files,
            confidence_counts=db.confidence_summary(),
            import_report=import_report,
        )

    emit("done", total_files, total_files, "Project build complete")
    return summary
