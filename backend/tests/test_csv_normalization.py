"""CSV and Uptake Grid must use the same peptide-wide FD controls."""

import csv
import io
from dataclasses import replace

from fastapi.testclient import TestClient

from hxscope.api.app import create_app
from hxscope.models import AnalysisConfig, MeasurementResult, MSFileSpec, PeptideTarget
from hxscope.storage.project_db import ProjectDB
from hxscope.storage.slice_store import SliceStore
from tests.test_rt_extension import _make_slice


def test_csv_normalizes_active_samples_without_changing_project(tmp_path):
    project = tmp_path / "controls.hdxproj"
    store = SliceStore(project)
    targets = [
        PeptideTarget(1, "GSHMTQVHVDGV", 2, max_exchangeable=10),
        PeptideTarget(2, "VHVDGVTYT", 2, max_exchangeable=8),
    ]
    runs = [
        ("reference", "A", 0.0, 0.0),
        ("deuterated", "A", 1.0, 99.0),
        ("deuterated", "B", 2.0, None),
        ("fully_deuterated", "A", 2.0, 25.0),
        ("fully_deuterated", "A", 4.0, 50.0),
        ("fully_deuterated", "B", 6.0, 75.0),
        ("fully_deuterated", "B", 7.0, 87.5),
    ]
    with ProjectDB(project) as db:
        db.save_config(AnalysisConfig(d2o_fraction=0.8))
        db.save_peptides(targets)
        for fid, (role, group, da, pct) in enumerate(runs, 1):
            db.save_file(
                MSFileSpec(
                    fid,
                    "",
                    str(fid),
                    role,
                    state=group,
                    reference_group=group,
                    timepoint_sec=30 if role == "deuterated" else 0,
                )
            )
            store.write_file_slices(
                fid,
                {p.peptide_id: _make_slice([1, 2], file_id=fid, peptide_id=p.peptide_id) for p in targets},
            )
            row = MeasurementResult(
                peptide_id=1,
                file_id=fid,
                rt_start_min=1,
                rt_end_min=2,
                apex_rt_min=1.5,
                expected_rt_min=None,
                fit_mode="unimodal",
                masked_channels=[],
                observed_centroid_mz=501,
                fitted_centroid_mz=501,
                uptake_da=da,
                uptake_pct=pct,
                r2=1,
                cosine=1,
                snr=10,
                rt_delta_min=None,
                rt_iou=None,
                aliasing_ratio=0,
                confidence="high",
            )
            second = replace(row, peptide_id=2, fitted_centroid_mz=0 if role == "fully_deuterated" else 501)
            db.save_auto_measurements([row, second])
        db.apply_manual_override(replace(db.get_measurement(1, 7), confidence="excluded"))
        db.apply_manual_override(replace(db.get_measurement(1, 2), uptake_da=1.25))
        before = db.get_all_measurements()

    with TestClient(create_app(project_dir=project)) as client:
        grid = client.get("/api/uptake-grid").json()["peptides"]
        response = client.get("/api/export/csv")
        assert response.status_code == 200
    rows = {
        (int(r["peptide_id"]), int(r["file_id"])): r for r in csv.DictReader(io.StringIO(response.text))
    }
    assert len(rows) == len(before)
    for m in before:
        row = rows[m.peptide_id, m.file_id]
        assert float(row["uptake_da"]) == m.uptake_da
        assert int(row["is_manual"]) == m.is_manual
        if m.file_id not in (2, 3):
            assert float(row["uptake_pct"]) == m.uptake_pct
    # Mean of three valid replicates is 4.0. The second peptide uses 8 * 0.8.
    expected = {(1, 2): 31.25, (1, 3): 50.0, (2, 2): 15.62, (2, 3): 31.25}
    assert {
        (p["peptide_id"], x["file_id"]): round(x["uptake_pct"], 2) for p in grid for x in p["points"]
    } == expected
    assert {key: float(rows[key]["uptake_pct"]) for key in expected} == expected
    with ProjectDB(project) as db:
        assert db.get_all_measurements() == before
