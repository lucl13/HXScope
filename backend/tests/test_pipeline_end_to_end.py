"""End-to-end integration test building a .hdxproj from synthetic .mzXML and .mzML files."""

from __future__ import annotations

from pathlib import Path

import pytest

from hxscope.core.chemistry import DEUTERIUM_SHIFT, max_exchangeable_amides
from hxscope.core.deuterated import evaluate_window_override
from hxscope.core.uptake import build_raw_uptake_series
from hxscope.core.xic import sum_raw_spectrum_in_rt_window
from hxscope.io.peptide_list import PeptideColumnMapping
from hxscope.models import AnalysisConfig
from hxscope.pipeline import InputFileEntry, build_project
from hxscope.storage.project_db import ProjectDB
from hxscope.storage.slice_store import SliceStore
from tests.synthetic_ms import (
    SyntheticPeptideSignal,
    write_synthetic_mzml,
    write_synthetic_mzxml,
)


def test_build_without_protein_leaves_no_project(tmp_path: Path):
    out = tmp_path / "empty.hdxproj"
    with pytest.raises(ValueError, match="full protein sequence"):
        build_project(out, "Empty", tmp_path / "pool.csv", PeptideColumnMapping(sequence="Seq"), [])
    assert not out.exists()


def test_full_pipeline_mzxml_and_mzml_with_drift_and_manual_override(tmp_path: Path):
    # 1. Arbitrary peptide list WITHOUT RT (force MS2 anchor discovery for first peptide)
    pep_csv = tmp_path / "pool.csv"
    pep_csv.write_text(
        "Seq,Z,ExpectedMin\n"
        "VHVDGVTYT,2,\n"
        "TYTFSNPEEAKK,2,5.0\n"
        "KFADEMAK,2,7.5\n",
        encoding="utf-8",
    )

    # 2. Generate synthetic Reference (.mzXML with MS2), 60s Deuterated (.mzML with +0.25 min drift), and FD (.mzXML)
    ref_path = write_synthetic_mzxml(
        tmp_path / "ref_0s.mzXML",
        signals=[
            SyntheticPeptideSignal("VHVDGVTYT", 2, 2.5, 0.12, 8e4, 0.0, include_ms2=True),
            SyntheticPeptideSignal("TYTFSNPEEAKK", 2, 5.0, 0.12, 1e5, 0.0, include_ms2=True),
            SyntheticPeptideSignal("KFADEMAK", 2, 7.5, 0.12, 9e4, 0.0, include_ms2=True),
        ],
        is_reference=True,
    )

    drift = 0.25  # +15 seconds global LC shift
    deut_60s_path = write_synthetic_mzml(
        tmp_path / "deut_60s.mzML",
        signals=[
            SyntheticPeptideSignal("VHVDGVTYT", 2, 2.5 + drift, 0.12, 8e4, 0.50),
            SyntheticPeptideSignal("TYTFSNPEEAKK", 2, 5.0 + drift, 0.12, 1e5, 0.35),
            SyntheticPeptideSignal("KFADEMAK", 2, 7.5 + drift, 0.12, 9e4, 0.70),
        ],
        is_reference=False,
    )

    fd_path = write_synthetic_mzxml(
        tmp_path / "fd_ctrl.mzXML",
        signals=[
            SyntheticPeptideSignal("VHVDGVTYT", 2, 2.5, 0.12, 8e4, 0.90),
            SyntheticPeptideSignal("TYTFSNPEEAKK", 2, 5.0, 0.12, 1e5, 0.90),
            SyntheticPeptideSignal("KFADEMAK", 2, 7.5, 0.12, 9e4, 0.90),
        ],
        is_reference=False,
    )

    proj_dir = tmp_path / "demo.hdxproj"
    fasta = tmp_path / "protein.fasta"
    fasta.write_text(">Protein\nGSHMTQVHVDGVTYTFSNPEEAKKFADEMAK\n")
    summary = build_project(
        project_dir=proj_dir,
        project_name="SyntheticDemo",
        peptide_list_path=pep_csv,
        fasta_path=fasta,
        column_mapping=PeptideColumnMapping(sequence="Seq", charge="Z", rt="ExpectedMin"),
        input_files=[
            InputFileEntry(str(ref_path), role="reference", state="Apo", timepoint_sec=0.0, replicate=1),
            InputFileEntry(str(deut_60s_path), role="deuterated", state="Apo", timepoint_sec=60.0, replicate=1),
            InputFileEntry(str(fd_path), role="fully_deuterated", state="Apo", timepoint_sec=-1.0, replicate=1),
        ],
        config=AnalysisConfig(d2o_fraction=0.90),
    )

    assert summary.peptides_count == 3
    assert summary.files_count == 3
    assert summary.confidence_counts.get("high", 0) == 9  # all 3 peptides x 3 files should be high confidence

    # 3. Verify SQLite accuracy, SliceStore readback, and raw uptake
    slice_store = SliceStore(proj_dir)
    with ProjectDB(proj_dir) as db:
        peptides = {p.sequence: p for p in db.list_peptides()}
        files = {f.role: f for f in db.list_files()}
        files_by_id = {f.file_id: f for f in db.list_files()}

        # Check VHVDGVTYT (no input RT -> anchored via MS2 trigger!)
        vhv = peptides["VHVDGVTYT"]
        ref_m = db.get_measurement(vhv.peptide_id, files["reference"].file_id)
        deut_m = db.get_measurement(vhv.peptide_id, files["deuterated"].file_id)
        assert ref_m is not None and deut_m is not None
        assert ref_m.apex_rt_min == pytest.approx(2.5, abs=0.1)
        assert deut_m.apex_rt_min == pytest.approx(2.5 + drift, abs=0.1)

        # True uptake = 0.50 * max_exch * DEUTERIUM_SHIFT
        expected_d = 0.50 * max_exchangeable_amides("VHVDGVTYT") * DEUTERIUM_SHIFT
        assert deut_m.uptake_da == pytest.approx(expected_d, abs=0.05)
        # %D normalized to FD (0.90): 0.50 / 0.90 * 100 = 55.56%
        assert deut_m.uptake_pct == pytest.approx(50.0 / 0.90, abs=1.5)

        # Check O(1) SliceStore readback & raw MS1 spectrum aggregation
        slc = slice_store.read_slice(files["deuterated"].file_id, vhv.peptide_id)
        assert slc is not None
        raw_mz, raw_int = sum_raw_spectrum_in_rt_window(slc, deut_m.rt_start_min, deut_m.rt_end_min)
        assert len(raw_mz) >= 5 and raw_int.sum() > 0

        # Check live manual RT window adjustment + manual lock + reset_to_auto
        new_m, _ = evaluate_window_override(
            target=vhv,
            slc=slc,
            rt_start_min=2.60,
            rt_end_min=2.90,
            fit_mode="nnls",
            masked_channels=[],
            ref_result=ref_m,
            expected_rt_min=deut_m.expected_rt_min,
            config=db.load_config(),
            is_manual=True,
        )
        db.apply_manual_override(new_m, action="rt_drag")
        cur = db.get_measurement(vhv.peptide_id, files["deuterated"].file_id)
        assert cur is not None and cur.is_manual is True and cur.fit_mode == "nnls"

        restored = db.reset_to_auto(vhv.peptide_id, files["deuterated"].file_id)
        assert restored is not None and restored.is_manual is False and restored.fit_mode == "unimodal"

        # Check raw uptake series (no curve fitting)
        pts, summaries = build_raw_uptake_series(db.get_peptide_measurements(vhv.peptide_id), files_by_id)
        assert len(pts) == 3
        assert len(summaries) == 1
        assert summaries[0].timepoint_sec == 60.0
        assert summaries[0].mean_da == pytest.approx(expected_d, abs=0.05)

        # Check CSV export
        csv_out = db.export_uptake_csv(tmp_path / "export.csv")
        assert csv_out.exists()
        lines = csv_out.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 10  # header + 9 measurements
