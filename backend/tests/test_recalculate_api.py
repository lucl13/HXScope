"""Exercise Save & Recalculate as a single operation."""

from threading import Event

import pytest
from fastapi.testclient import TestClient

from hxscope import pipeline
from hxscope.api.app import create_app
from hxscope.storage.project_db import ProjectDB
from tests.test_project_management import _make_base_project, _wait_job


@pytest.mark.parametrize("raw", [False, True])
def test_save_and_recalculate_rolls_back_and_releases_project(tmp_path, monkeypatch, raw):
    project, _ = _make_base_project(tmp_path)
    app = create_app(project_dir=project)
    started, resume = Event(), Event()
    with TestClient(app) as client:
        before = client.get("/api/project").json()
        settings = {
            "name": "Recalculated",
            "nterm_fast_exchange": 2,
            "files": [{**before["files"][1], "timepoint_sec": 120}],
        }
        body = {"settings": settings, "reextract_raw": raw}

        def interrupt(*args, **kwargs):
            started.set()
            assert resume.wait(10)
            raise RuntimeError("Interrupted fit")

        with monkeypatch.context() as patch:
            patch.setattr(pipeline, "analyze_deuterated_peptide", interrupt)
            job = client.post("/api/project/recalculate", json=body).json()
            try:
                assert started.wait(10)
                assert client.get("/api/jobs/" + job["job_id"]).json()["status"] == "running"
                assert client.get("/api/health").status_code == 200
                assert client.get("/api/export/csv").status_code == 409
                assert client.put("/api/project/settings", json={"name": "Overlap"}).status_code == 409
                assert client.post("/api/project/recalculate", json=body).status_code == 409
            finally:
                resume.set()
            assert _wait_job(client, job["job_id"])["error"] == "Interrupted fit"
        assert client.get("/api/project").json() == before
        job = client.post("/api/project/recalculate", json=body).json()
        assert _wait_job(client, job["job_id"])["status"] == "completed"
        summary = client.get("/api/project").json()
        assert summary["name"] == "Recalculated"
        assert summary["config"]["nterm_fast_exchange"] == 2
        assert summary["files"][1]["timepoint_sec"] == 120


def test_invalid_recalculation_does_not_save_settings(tmp_path):
    project, paths = _make_base_project(tmp_path)
    with TestClient(create_app(project_dir=project)) as client:
        paths["ref"].unlink()
        settings = {"name": "Should not persist", "ppm_tolerance": 8}
        for raw, status in [(False, 409), (True, 404)]:
            response = client.post("/api/project/recalculate", json={
                "settings": settings, "reextract_raw": raw,
            })
            assert response.status_code == status
        with ProjectDB(project) as db:
            assert db.get_meta("name") == "IncDemo"
            assert db.load_config().ppm_tolerance == 10
