"""Integration tests for Phase 2 FastAPI analysis, curation, demo, and CSV export endpoints."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hxscope.api.app import create_app
from hxscope.demo import create_demo_project


def test_history_limit_status_and_paging(tmp_path, monkeypatch):
    from hxscope.storage import history
    from hxscope.storage.project_db import ProjectDB

    root = tmp_path / "review.hdxproj"
    create_demo_project(root)
    url = "/api/project/history"
    with TestClient(create_app(project_dir=root)) as client:
        def status():
            return client.get(url, params={"summary": True}).json()

        def limit(n):
            return client.put(url + "/limit", json={"max_history": n})

        def mark(value):
            with ProjectDB(root, "Review · peptide 1") as db:
                assert db.set_peptide_reviewed(1, value)

        assert status() == {"undo": False, "redo": False, "max_history": 100}
        for invalid in (0, -1, 1.5, True, "500"):
            assert limit(invalid).status_code == 422
        for i in range(101):
            mark(i % 2 == 0)
        assert len(client.get(url).json()["entries"]) == 100
        assert limit(1000).is_success
        mark(False)
        entries = client.get(url).json()["entries"]
        assert len(entries) == 101
        assert client.get(url + "?limit=100").json()["entries"] == entries[:100]
        page = client.get(url + "?limit=100&offset=100").json()
        assert page["entries"] == entries[100:]
        assert page["counts"] == {"all": 101, "human": 101, "agent": 0}
        assert client.get(url + "?limit=0").status_code == 422
        assert client.get(url + "?offset=-1").status_code == 422
        with monkeypatch.context() as m:
            m.setattr(history, "_history_entries", lambda *_: pytest.fail("Decoded history"))
            assert status() == {"undo": True, "redo": False, "max_history": 1000}
        assert client.post(url + "/undo").is_success
        assert limit(2).is_success
        assert status() == {"undo": True, "redo": True, "max_history": 2}
        assert client.post(url + "/redo").is_success
        assert client.get(url).json()["entries"] == entries
        mark(True)
        assert len(client.get(url).json()["entries"]) == 2
        assert client.post(url + "/undo").is_success
        mark(True)
        assert not status()["redo"]
        with ProjectDB(root) as db:
            assert history.history_limit(db.conn) == 2


def test_full_analysis_api_workflow(tmp_path: Path):
    proj_dir = tmp_path / "demo_protein.hdxproj"
    summary = create_demo_project(proj_dir)
    assert summary.peptides_count == 6
    assert summary.files_count == 6

    app = create_app(project_dir=proj_dir)
    client = TestClient(app)

    # 1. Project summary
    resp = client.get("/api/project")
    assert resp.status_code == 200
    proj = resp.json()
    assert proj["loaded"] is True
    assert proj["name"] == "Demo_Protein"
    assert len(proj["peptides"]) == 6
    assert len(proj["files"]) == 6

    # Pick peptide 13-24 (TYTFSNPEEAKK) which has a co-eluting shoulder at 100s
    pep = next(p for p in proj["peptides"] if p["sequence"] == "TYTFSNPEEAKK")
    pid = pep["peptide_id"]

    # 2. Fetch full stacked timepoint detail
    det_resp = client.get(f"/api/peptides/{pid}")
    assert det_resp.status_code == 200
    det = det_resp.json()
    assert len(det["rows"]) == 6
    assert len(det["shared_rt_range"]) == 2
    assert len(det["shared_mz_range"]) == 2
    assert det["rows"][0]["file"]["role"] == "reference"
    assert det["rows"][-1]["file"]["role"] == "fully_deuterated"

    row_100s = next(r for r in det["rows"] if r["label"] == "100s")
    fid_100s = row_100s["file"]["file_id"]

    # 3. Live drag preview (commit=False must not lock SQLite)
    prev_resp = client.post(
        f"/api/peptides/{pid}/files/{fid_100s}/evaluate",
        json={
            "rt_start_min": 5.02,
            "rt_end_min": 5.26,
            "fit_mode": "unimodal",
            "masked_channels": [],
            "commit": False,
        },
    )
    assert prev_resp.status_code == 200
    prev = prev_resp.json()
    assert prev["preview"] is True
    assert prev["envelope"]["r2"] > 0.90

    # Verify DB is still unlocked after preview
    still_auto = client.get(f"/api/peptides/{pid}").json()
    still_100s = next(r for r in still_auto["rows"] if r["file"]["file_id"] == fid_100s)
    assert still_100s["measurement"]["is_manual"] is False

    # 4. Commit RT window + peak mask override
    comm_resp = client.post(
        f"/api/peptides/{pid}/files/{fid_100s}/evaluate",
        json={
            "rt_start_min": 5.02,
            "rt_end_min": 5.26,
            "fit_mode": "nnls",
            "masked_channels": [7],
            "commit": True,
        },
    )
    assert comm_resp.status_code == 200
    comm = comm_resp.json()
    c_row = next(r for r in comm["rows"] if r["file"]["file_id"] == fid_100s)
    assert c_row["measurement"]["is_manual"] is True
    assert c_row["measurement"]["fit_mode"] == "nnls"
    assert c_row["measurement"]["masked_channels"] == [7]

    # 5. Confidence override + Undo restores previous state
    conf_resp = client.post(
        f"/api/peptides/{pid}/files/{fid_100s}/confidence",
        json={"confidence": "excluded"},
    )
    assert conf_resp.status_code == 200
    assert conf_resp.json()["can_undo"] is True
    c_row2 = next(r for r in conf_resp.json()["rows"] if r["file"]["file_id"] == fid_100s)
    assert c_row2["measurement"]["confidence"] == "excluded"

    undo_resp = client.post(f"/api/peptides/{pid}/undo")
    assert undo_resp.status_code == 200
    u_row = next(r for r in undo_resp.json()["rows"] if r["file"]["file_id"] == fid_100s)
    assert u_row["measurement"]["confidence"] != "excluded"
    assert u_row["measurement"]["fit_mode"] == "nnls"

    # 6. Single-row reset restores auto result
    rst_resp = client.post(f"/api/peptides/{pid}/files/{fid_100s}/reset")
    assert rst_resp.status_code == 200
    r_row = next(r for r in rst_resp.json()["rows"] if r["file"]["file_id"] == fid_100s)
    assert r_row["measurement"]["is_manual"] is False
    assert r_row["measurement"]["fit_mode"] == "unimodal"

    # 7. Sync RT across all timepoints of the peptide
    sync_resp = client.post(
        f"/api/peptides/{pid}/sync-rt",
        json={"rt_start_min": 5.00, "rt_end_min": 5.30},
    )
    assert sync_resp.status_code == 200
    assert all(r["measurement"]["is_manual"] is True for r in sync_resp.json()["rows"])

    # 8. Peptide-level QC override, auto revert, and reset all
    qc_resp = client.post(f"/api/peptides/{pid}/qc", json={"confidence": "excluded"})
    assert qc_resp.status_code == 200
    assert qc_resp.json()["peptide_qc"] == "excluded"
    assert qc_resp.json()["peptide_qc_manual"] is True

    proj_after_qc = client.get("/api/project").json()
    pep_after_qc = next(p for p in proj_after_qc["peptides"] if p["peptide_id"] == pid)
    assert pep_after_qc["peptide_qc"] == "excluded"
    assert pep_after_qc["peptide_qc_manual"] is True

    qc_auto = client.post(f"/api/peptides/{pid}/qc", json={"confidence": None})
    assert qc_auto.status_code == 200
    assert qc_auto.json()["peptide_qc_manual"] is False

    # Set manual low and verify Reset All also clears peptide QC back to auto
    client.post(f"/api/peptides/{pid}/qc", json={"confidence": "low"})
    rst_all = client.post(f"/api/peptides/{pid}/reset")
    assert rst_all.status_code == 200
    assert all(r["measurement"]["is_manual"] is False for r in rst_all.json()["rows"])
    assert rst_all.json()["peptide_qc_manual"] is False

    # 9. Export CSV download (includes peptide_qc columns)
    client.post(f"/api/peptides/{pid}/qc", json={"confidence": "high"})
    csv_resp = client.get("/api/export/csv")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    lines = csv_resp.text.strip().splitlines()
    assert len(lines) == 37  # header + 6 peptides x 6 files
    assert "peptide_qc,peptide_qc_manual" in lines[0]

    # 10. Export HXMS v1.0 download (honors metadata, QC filters, and peptide Rej)
    hxms_resp = client.get(
        "/api/export/hxms",
        params={
            "protein_name": "DEMO",
            "protein_state": "APO",
            "temperature_k": 293.15,
            "ph_read": 6.17,
            "d2o_saturation": 0.863,
            "include_confidences": "high,medium",
        },
    )
    assert hxms_resp.status_code == 200
    assert ".hxms" in hxms_resp.headers["content-disposition"]
    hxms_text = hxms_resp.text
    assert "METADATA    PROTEIN_NAME        DEMO" in hxms_text
    assert "METADATA    D2O_SATURATION      0.863" in hxms_text
    assert "TITLE_TP    INDEX" in hxms_text
    assert "REMARK      ROW_" not in hxms_text
    assert "PTM         0000    NAN" in hxms_text
    assert "TITLE_MATCH TP_ID" in hxms_text
    tp_lines_all = [ln for ln in hxms_text.splitlines() if ln.startswith("TP ")]
    match_lines_all = [ln for ln in hxms_text.splitlines() if ln.startswith("MATCH ")]
    assert len(tp_lines_all) > 0
    assert len(match_lines_all) == len(tp_lines_all)

    # Rejecting a peptide excludes its TP rows from HXMS export
    client.post(f"/api/peptides/{pid}/qc", json={"confidence": "excluded"})
    hxms_rej = client.get("/api/export/hxms", params={"include_confidences": "high,medium"})
    assert hxms_rej.status_code == 200
    tp_lines_after_rej = [ln for ln in hxms_rej.text.splitlines() if ln.startswith("TP ")]
    assert len(tp_lines_after_rej) < len(tp_lines_all)

    # 11. Explicit peptide Reviewed flag (independent of Auto QC)
    rev_on = client.post(f"/api/peptides/{pid}/reviewed", json={"reviewed": True})
    assert rev_on.status_code == 200
    assert rev_on.json()["reviewed"] is True
    proj_after_rev = client.get("/api/project").json()
    assert proj_after_rev["reviewed_count"] == 1
    rev_off = client.post(f"/api/peptides/{pid}/reviewed", json={"reviewed": False})
    assert rev_off.status_code == 200
    assert rev_off.json()["reviewed"] is False

    # 12. Sync Mask across deuterated/FD rows (leaves 0s Ref unmasked unless requested)
    sm_resp = client.post(
        f"/api/peptides/{pid}/sync-mask",
        json={"masked_channels": [3], "include_reference": False},
    )
    assert sm_resp.status_code == 200
    sm_rows = sm_resp.json()["rows"]
    for row in sm_rows:
        if row["file"]["role"] == "reference":
            assert 3 not in row["measurement"]["masked_channels"]
        else:
            assert 3 in row["measurement"]["masked_channels"]

    # 13. Project Settings & Sample Table update (actual labeling timepoints preserved in place)
    deut_files = [f for f in proj_after_rev["files"] if f["role"] == "deuterated"]
    target_f = deut_files[0]
    new_time = float(target_f["timepoint_sec"]) + 12.0
    upd_resp = client.put(
        "/api/project/settings",
        json={
            "name": "Demo_Updated",
            "d2o_fraction": 0.863,
            "nterm_fast_exchange": 2,
            "files": [
                {
                    "file_id": target_f["file_id"],
                    "role": target_f["role"],
                    "state": target_f["state"],
                    "timepoint_sec": new_time,
                    "replicate": target_f["replicate"],
                    "reference_group": target_f["reference_group"],
                }
            ],
        },
    )
    assert upd_resp.status_code == 200
    upd_proj = upd_resp.json()
    assert upd_proj["name"] == "Demo_Updated"
    assert abs(upd_proj["config"]["d2o_fraction"] - 0.863) < 1e-6
    matched_f = next(f for f in upd_proj["files"] if f["file_id"] == target_f["file_id"])
    assert abs(matched_f["timepoint_sec"] - new_time) < 1e-6

    # 14. Batch Uptake Grid endpoint returns all peptides sorted by (start, end, charge)
    grid_resp = client.get("/api/uptake-grid")
    assert grid_resp.status_code == 200
    grid = grid_resp.json()
    assert len(grid["peptides"]) == 6
    assert grid["project_time_range"] is not None
    assert len(grid["project_time_range"]) == 2
    starts = [p["start"] for p in grid["peptides"] if p["start"] is not None]
    assert starts == sorted(starts)
    assert all(len(p["points"]) > 0 for p in grid["peptides"])

    # 15. Fast single-row patch mode for mask/evaluate and confidence overrides
    patch_eval = client.post(
        f"/api/peptides/{pid}/files/{fid_100s}/evaluate",
        json={
            "rt_start_min": 5.02,
            "rt_end_min": 5.26,
            "fit_mode": "unimodal",
            "masked_channels": [6],
            "commit": True,
            "fast_patch": True,
        },
    )
    assert patch_eval.status_code == 200
    pe = patch_eval.json()
    assert pe["patch"] is True
    assert pe["file_id"] == fid_100s
    assert pe["measurement"]["masked_channels"] == [6]
    assert pe["envelope"]["masked_channels"] == [6]
    assert pe["can_undo"] is True

    patch_conf = client.post(
        f"/api/peptides/{pid}/files/{fid_100s}/confidence",
        json={"confidence": "low", "fast_patch": True},
    )
    assert patch_conf.status_code == 200
    pc = patch_conf.json()
    assert pc["patch"] is True
    assert pc["measurement"]["confidence"] == "low"
    assert pc["envelope"] is None

    # Fast patch on FD row cascades updated %D across the group without rebuilding all slices
    fd_row = next(r for r in det["rows"] if r["file"]["role"] == "fully_deuterated")
    fid_fd = fd_row["file"]["file_id"]
    patch_fd = client.post(
        f"/api/peptides/{pid}/files/{fid_fd}/evaluate",
        json={
            "rt_start_min": fd_row["measurement"]["rt_start_min"],
            "rt_end_min": fd_row["measurement"]["rt_end_min"],
            "fit_mode": fd_row["measurement"]["fit_mode"],
            "masked_channels": [10],
            "commit": True,
            "fast_patch": True,
        },
    )
    assert patch_fd.status_code == 200
    pfd = patch_fd.json()
    assert pfd["patch"] is True
    assert pfd["file_id"] == fid_fd
    assert "updated_measurements" in pfd
    assert str(fid_100s) in pfd["updated_measurements"]


def test_active_peptide_reuses_only_pre_mask_data(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from hxscope.core import xic

    project = tmp_path / "warm.hdxproj"
    create_demo_project(project)
    app = create_app(project_dir=project)
    store = app.state.session.slice_store
    with TestClient(app) as client, TestClient(app) as editor:
        peptides = client.get("/api/project").json()["peptides"]
        path = f"/api/peptides/{peptides[0]['peptide_id']}"
        initial = client.get(path)
        row = next(r for r in initial.json()["rows"] if r["file"]["role"] == "deuterated")
        evaluate = f"{path}/files/{row['file']['file_id']}/evaluate"
        m = row["measurement"]
        payload = {
            "rt_start_min": m["rt_start_min"],
            "rt_end_min": m["rt_end_min"],
            "fit_mode": m["fit_mode"],
            "masked_channels": [0],
            "fast_patch": True,
        }
        decode = Mock(wraps=store._decode)
        integrate = Mock(wraps=xic.sum_slice_in_rt_window)
        monkeypatch.setattr(store, "_decode", decode)
        monkeypatch.setattr(xic, "sum_slice_in_rt_window", integrate)
        preview = client.post(evaluate, json={**payload, "commit": False}).json()
        assert preview["measurement"]["masked_channels"] == [0]
        assert client.get(path).content == initial.content
        saved = editor.post(evaluate, json=payload).json()
        assert saved["measurement"] == preview["measurement"]
        updated = client.get(path).content
        assert updated != initial.content
        assert editor.post("/api/project/history/undo").is_success
        assert client.get(path).content == initial.content
        assert editor.post("/api/project/history/redo").is_success
        assert client.get(path).content == updated
        decode.assert_not_called()
        integrate.assert_not_called()

        app.state.session.invalidate_slice_cache()
        assert client.get(path).content == updated
        assert decode.called and integrate.called
