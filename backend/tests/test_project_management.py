"""End-to-end tests for incremental project management: recalculate, add/replace/delete runs, and append peptides."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from hxscope.api.app import create_app
from hxscope.io.fasta import FastaEntry
from hxscope.io.peptide_list import PeptideColumnMapping
from hxscope.models import AnalysisConfig
from hxscope.pipeline import (
    InputFileEntry,
    add_runs_to_project,
    append_peptides_to_project,
    build_project,
    delete_run_from_project,
    recalculate_project,
    replace_run_in_project,
)
from hxscope.storage.project_db import ProjectDB
from hxscope.storage.slice_store import SliceStore
from tests.synthetic_ms import SyntheticPeptideSignal, write_synthetic_mzxml


PROTEIN_SEQ = "GSHMTQVHVDGVTYTFSNPEEAKKFADEMAKRKGGTWEIKDGHIHVE"


def _make_base_project(tmp_path: Path) -> tuple[Path, dict[str, Path]]:
    pep_csv = tmp_path / "peptides.csv"
    pep_csv.write_text(
        "Sequence,Charge,RT_min\n"
        "VHVDGVTYT,2,3.0\n"
        "TYTFSNPEEAKK,2,5.0\n",
        encoding="utf-8",
    )
    ref_mzxml = write_synthetic_mzxml(
        tmp_path / "prot_0s_ref.mzXML",
        [
            SyntheticPeptideSignal("VHVDGVTYT", 2, 3.0, 0.12, 1.0e5, 0.0, include_ms2=True),
            SyntheticPeptideSignal("TYTFSNPEEAKK", 2, 5.0, 0.12, 1.1e5, 0.0, include_ms2=True),
            SyntheticPeptideSignal("FADEMAKR", 2, 7.0, 0.12, 9.0e4, 0.0, include_ms2=True),
        ],
        is_reference=True,
    )
    d30_mzxml = write_synthetic_mzxml(
        tmp_path / "prot_30s.mzXML",
        [
            SyntheticPeptideSignal("VHVDGVTYT", 2, 3.04, 0.12, 1.0e5, 0.30),
            SyntheticPeptideSignal("TYTFSNPEEAKK", 2, 5.04, 0.12, 1.1e5, 0.25),
            SyntheticPeptideSignal("FADEMAKR", 2, 7.04, 0.12, 9.0e4, 0.40),
        ],
        is_reference=False,
    )
    d300_mzxml = write_synthetic_mzxml(
        tmp_path / "prot_300s.mzXML",
        [
            SyntheticPeptideSignal("VHVDGVTYT", 2, 3.06, 0.12, 1.0e5, 0.65),
            SyntheticPeptideSignal("TYTFSNPEEAKK", 2, 5.06, 0.12, 1.1e5, 0.55),
            SyntheticPeptideSignal("FADEMAKR", 2, 7.06, 0.12, 9.0e4, 0.70),
        ],
        is_reference=False,
    )
    d30_repl_mzxml = write_synthetic_mzxml(
        tmp_path / "prot_30s_reinject.mzXML",
        [
            SyntheticPeptideSignal("VHVDGVTYT", 2, 3.05, 0.12, 1.0e5, 0.75),
            SyntheticPeptideSignal("TYTFSNPEEAKK", 2, 5.05, 0.12, 1.1e5, 0.60),
            SyntheticPeptideSignal("FADEMAKR", 2, 7.05, 0.12, 9.0e4, 0.72),
        ],
        is_reference=False,
    )

    proj_dir = tmp_path / "inc_demo.hdxproj"
    build_project(
        project_dir=proj_dir,
        project_name="IncDemo",
        peptide_list_path=pep_csv,
        column_mapping=PeptideColumnMapping(sequence="Sequence", charge="Charge", rt="RT_min"),
        input_files=[
            InputFileEntry(str(ref_mzxml), role="reference", state="Apo", timepoint_sec=0.0, replicate=1, reference_group="Apo"),
            InputFileEntry(str(d30_mzxml), role="deuterated", state="Apo", timepoint_sec=30.0, replicate=1, reference_group="Apo"),
        ],
        protein=FastaEntry(name="TestProt", header="TestProt", sequence=PROTEIN_SEQ),
        config=AnalysisConfig(default_fit_mode="unimodal", d2o_fraction=0.90),
    )
    return proj_dir, {
        "ref": ref_mzxml,
        "d30": d30_mzxml,
        "d300": d300_mzxml,
        "d30_repl": d30_repl_mzxml,
    }


def test_recalculate_preserves_and_resets_manual_overrides(tmp_path: Path):
    proj_dir, _ = _make_base_project(tmp_path)

    with ProjectDB(proj_dir) as db:
        peptides = db.list_peptides()
        p1, p2 = peptides[0], peptides[1]
        deut_fid = next(f.file_id for f in db.list_files() if f.role == "deuterated")
        # Manually lock peptide 1 deuterated row and mark reviewed
        m1 = db.get_measurement(p1.peptide_id, deut_fid)
        assert m1 is not None
        m1.masked_channels = [11]
        m1.confidence = "low"
        m1.fit_mode = "centroid"
        db.apply_manual_override(m1, action="test_lock")
        db.set_peptide_reviewed(p1.peptide_id, True)

        # Change project-level default fit mode to nnls
        cfg = db.load_config()
        cfg.default_fit_mode = "nnls"
        db.save_config(cfg)

    # 1. Fast slice-based recalculate preserving manual overrides
    res = recalculate_project(proj_dir, preserve_manual=True, reextract_raw=False)
    assert res["preserved_manual_rows"] == 1
    with ProjectDB(proj_dir) as db:
        m1_after = db.get_measurement(p1.peptide_id, deut_fid)
        m2_after = db.get_measurement(p2.peptide_id, deut_fid)
        assert m1_after is not None and m2_after is not None
        assert m1_after.is_manual is True
        assert m1_after.masked_channels == [11]
        assert m1_after.confidence == "low"
        assert m1_after.fit_mode == "centroid"
        assert db.get_peptide(p1.peptide_id).reviewed is True  # type: ignore[union-attr]
        # Non-locked peptide 2 picked up the new project-level fit mode!
        assert m2_after.is_manual is False
        assert m2_after.fit_mode == "nnls"

    # 2. Re-extract from original MS files while resetting manual overrides
    res2 = recalculate_project(proj_dir, preserve_manual=False, reextract_raw=True)
    assert res2["preserved_manual_rows"] == 0
    assert res2["reextracted_raw"] is True
    with ProjectDB(proj_dir) as db:
        m1_reset = db.get_measurement(p1.peptide_id, deut_fid)
        assert m1_reset is not None
        assert m1_reset.is_manual is False
        assert m1_reset.fit_mode == "nnls"


def test_add_replace_delete_runs_and_append_peptides(tmp_path: Path):
    proj_dir, files = _make_base_project(tmp_path)

    with ProjectDB(proj_dir) as db:
        p1 = db.list_peptides()[0]
        deut_fid = next(f.file_id for f in db.list_files() if f.role == "deuterated")
        orig_uptake = db.get_measurement(p1.peptide_id, deut_fid).uptake_da  # type: ignore[union-attr]
        m1 = db.get_measurement(p1.peptide_id, deut_fid)
        assert m1 is not None
        m1.confidence = "medium"
        db.apply_manual_override(m1, action="lock_before_add")

    # 1. Add a new 300s MS run
    add_res = add_runs_to_project(
        proj_dir,
        [
            InputFileEntry(
                str(files["d300"]),
                role="deuterated",
                state="Apo",
                timepoint_sec=300.0,
                replicate=1,
                reference_group="Apo",
            )
        ],
    )
    assert len(add_res["added_file_ids"]) == 1
    new_fid = add_res["added_file_ids"][0]
    assert add_res["files_count"] == 3

    with ProjectDB(proj_dir) as db:
        # Original manual lock preserved untouched
        m_old = db.get_measurement(p1.peptide_id, deut_fid)
        m_new = db.get_measurement(p1.peptide_id, new_fid)
        assert m_old is not None and m_old.is_manual is True and m_old.confidence == "medium"
        assert m_new is not None and m_new.uptake_da is not None and orig_uptake is not None
        assert m_new.uptake_da > orig_uptake

    # 2. Append a new peptide (and duplicate existing peptide -> skipped)
    app_res = append_peptides_to_project(
        proj_dir,
        sequences_text="VHVDGVTYT, 2, 3.0\nFADEMAKR, 2, 7.0\n",
    )
    assert app_res["added_peptides"] == 1
    assert app_res["skipped_duplicates"] == 1
    assert app_res["total_peptides"] == 3

    # Verify SliceStore validates every file for all 3 peptides!
    store = SliceStore(proj_dir)
    with ProjectDB(proj_dir) as db:
        all_pids = {p.peptide_id for p in db.list_peptides()}
        assert len(all_pids) == 3
        for f in db.list_files():
            store.validate(f.file_id, all_pids)
        new_pep = next(p for p in db.list_peptides() if p.sequence == "FADEMAKR")
        assert new_pep.start == 25 and new_pep.end == 32
        m_new_pep_300 = db.get_measurement(new_pep.peptide_id, new_fid)
        assert m_new_pep_300 is not None and m_new_pep_300.uptake_da is not None and m_new_pep_300.uptake_da > 2.0
        # Existing manual lock still intact
        assert db.get_measurement(p1.peptide_id, deut_fid).is_manual is True  # type: ignore[union-attr]

    # 3. Replace the 30s run with a higher-deuteration reinjection
    rep_res = replace_run_in_project(
        proj_dir,
        deut_fid,
        InputFileEntry(
            str(files["d30_repl"]),
            role="deuterated",
            state="Apo",
            timepoint_sec=30.0,
            replicate=1,
            reference_group="Apo",
        ),
        preserve_manual=False,
    )
    assert rep_res["file_id"] == deut_fid
    with ProjectDB(proj_dir) as db:
        m_repl = db.get_measurement(p1.peptide_id, deut_fid)
        assert m_repl is not None and m_repl.uptake_da is not None and orig_uptake is not None
        assert m_repl.uptake_da > orig_uptake + 1.0

    # 4. Delete the 300s run and verify .slices archive is removed
    del_res = delete_run_from_project(proj_dir, new_fid)
    assert del_res["files_count"] == 2
    assert not (proj_dir / "slices" / f"file_{new_fid:04d}.slices").exists()


def _wait_job(client: TestClient, job_id: str) -> dict:
    for _ in range(120):
        st = client.get(f"/api/jobs/{job_id}").json()
        if st["status"] in ("completed", "failed"):
            return st
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish in time")


def test_api_project_management_endpoints(tmp_path: Path):
    proj_dir, files = _make_base_project(tmp_path)

    with TestClient(create_app(project_dir=proj_dir)) as client:
        proj = client.get("/api/project").json()
        assert len(proj["files"]) == 2
        assert all(f["path_exists"] is True for f in proj["files"])

        # Update expanded project-level settings
        upd = client.put(
            "/api/project/settings",
            json={
                "default_fit_mode": "nnls",
                "ref_rt_search_half_width_min": 2.0,
                "deut_rt_search_half_width_min": 1.2,
            },
        )
        assert upd.status_code == 200
        assert upd.json()["config"]["default_fit_mode"] == "nnls"
        assert upd.json()["config"]["deut_rt_search_half_width_min"] == pytest.approx(1.2)

        # Recalculate via API job
        r = client.post(
            "/api/project/recalculate",
            json={"preserve_manual": True, "reextract_raw": False},
        )
        assert r.status_code == 200
        st = _wait_job(client, r.json()["job_id"])
        assert st["status"] == "completed", st

        # Add 300s run via API job
        r_add = client.post(
            "/api/project/files/add",
            json={
                "files": [
                    {
                        "path": str(files["d300"]),
                        "role": "deuterated",
                        "state": "Apo",
                        "timepoint_sec": 300.0,
                        "replicate": 1,
                        "reference_group": "Apo",
                    }
                ]
            },
        )
        assert r_add.status_code == 200
        st_add = _wait_job(client, r_add.json()["job_id"])
        assert st_add["status"] == "completed", st_add
        new_fid = st_add["result"]["added_file_ids"][0]

        # Append peptide via API job
        r_pep = client.post(
            "/api/project/peptides/append",
            json={"sequences_text": "FADEMAKR, 2, 7.0"},
        )
        assert r_pep.status_code == 200
        st_pep = _wait_job(client, r_pep.json()["job_id"])
        assert st_pep["status"] == "completed", st_pep
        assert st_pep["result"]["added_peptides"] == 1

        # Delete added run via API
        r_del = client.delete(f"/api/project/files/{new_fid}")
        assert r_del.status_code == 200
        assert len(r_del.json()["files"]) == 2
        assert len(r_del.json()["peptides"]) == 3

        # Persist and reload custom plot colors
        r_col = client.put(
            "/api/project/colors",
            json={
                "states": {"Apo": "#0072B2", "Bad": "not-a-color"},
                "pfnet": "#cc79a7",
                "fit": "#009e73",
                "fd_line": "#6b7280",
            },
        )
        assert r_col.status_code == 200
        assert r_col.json()["plot_colors"] == {
            "states": {"Apo": "#0072b2"},
            "pfnet": "#cc79a7",
            "fit": "#009e73",
            "fd_line": "#6b7280",
        }
        reloaded = client.get("/api/project").json()
        assert reloaded["plot_colors"]["states"]["Apo"] == "#0072b2"
