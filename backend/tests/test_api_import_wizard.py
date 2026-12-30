"""Integration tests for Phase 3 Import Wizard APIs: upload, browse, metadata guess, and async build."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hxscope.api.app import create_app
from tests.synthetic_ms import SyntheticPeptideSignal, write_synthetic_mzml, write_synthetic_mzxml


@pytest.mark.parametrize("source", ["missing", "blank", "header", "invalid", "multiple", "empty_file", "header_file"])
def test_project_requires_full_protein_before_build(tmp_path: Path, source: str):
    out = tmp_path / "new.hdxproj"
    payload = {
        "project_name": "Test",
        "output_dir": str(out),
        "peptide_list_path": str(tmp_path / "peptides.tsv"),
        "column_mapping": {"sequence": "Seq", "start": "Start", "end": "End"},
        "files": [{"path": str(tmp_path / "run.mzML"), "role": "reference"}],
    }
    if source.endswith("_file"):
        fasta = tmp_path / "protein.fasta"
        fasta.write_text(">protein\n" if source == "header_file" else "")
        payload["fasta_path"] = str(fasta)
    elif source != "missing":
        payload["protein_sequence"] = {
            "blank": " \t\n",
            "header": ">protein",
            "invalid": "123",
            "multiple": ">one\nABC\n>two\nDEF",
        }[source]
    with TestClient(create_app()) as client:
        response = client.post("/api/import/build", json=payload)
    assert response.status_code == 400
    assert "full protein sequence" in response.json()["detail"]
    assert not out.exists()


def test_import_wizard_upload_browse_suggest_and_async_build(tmp_path: Path):
    # Prepare arbitrary custom-header TSV peptide list + synthetic .mzXML & .mzML files
    tsv_bytes = (
        b"MyPeptide\tResA\tResB\tIonCharge\tElutionSec\n"
        b"VHVDGVTYT\t7\t15\t+2\t150\n"
        b"TYTFSNPEEAKK\t13\t24\t2+\t300\n"
    )
    ref_mzxml = write_synthetic_mzxml(
        tmp_path / "prot_0s_rep1.mzXML",
        [
            SyntheticPeptideSignal("VHVDGVTYT", 2, 2.5, 0.10, 9e4, 0.0, include_ms2=True),
            SyntheticPeptideSignal("TYTFSNPEEAKK", 2, 5.0, 0.10, 1e5, 0.0, include_ms2=True),
        ],
        is_reference=True,
    )
    deut_mzml = write_synthetic_mzml(
        tmp_path / "prot_10min_rep1.mzML",
        [
            SyntheticPeptideSignal("VHVDGVTYT", 2, 2.55, 0.10, 9e4, 0.45),
            SyntheticPeptideSignal("TYTFSNPEEAKK", 2, 5.05, 0.10, 1e5, 0.35),
        ],
        is_reference=False,
    )

    client = TestClient(create_app())

    # 1. Upload arbitrary TSV via multipart form
    up = client.post(
        "/api/import/upload-peptides",
        files={"file": ("my_list.tsv", tsv_bytes, "text/tab-separated-values")},
    )
    assert up.status_code == 200
    prev = up.json()
    assert prev["total_rows"] == 2
    assert prev["detected_delimiter"] == "\t"
    assert prev["suggested_rt_unit"] == "sec"
    assert "MyPeptide" in prev["columns"]
    uploaded_path = prev["path"]

    # 2. Browse server directory for .mzXML / .mzML
    br = client.post(
        "/api/import/browse",
        json={"directory": str(tmp_path), "extensions": [".mzXML", ".mzML"]},
    )
    assert br.status_code == 200
    found_names = sorted(f["name"] for f in br.json()["files"])
    assert found_names == ["prot_0s_rep1.mzXML", "prot_10min_rep1.mzML"]

    # 3. Auto-suggest MS file metadata from filenames
    sug = client.post(
        "/api/import/suggest-ms-metadata",
        json={"paths": [str(ref_mzxml), str(deut_mzml)]},
    )
    assert sug.status_code == 200
    items = sug.json()["files"]
    assert items[0]["role"] == "reference" and items[0]["timepoint_sec"] == 0.0
    assert items[1]["role"] == "deuterated" and items[1]["timepoint_sec"] == 600.0
    assert items[1]["replicate"] == 1

    # 4. Launch async project build with explicit custom column mapping
    out_proj = tmp_path / "wizard_built.hdxproj"
    bld = client.post(
        "/api/import/build",
        json={
            "project_name": "WizardTest",
            "protein_sequence": ">Protein\ngshmtqvhvdgv\nTYTFSNPEEAKK",
            "output_dir": str(out_proj),
            "peptide_list_path": uploaded_path,
            "column_mapping": {
                "sequence": "MyPeptide",
                "start": "ResA",
                "end": "ResB",
                "charge": "IonCharge",
                "rt": "ElutionSec",
                "rt_unit": "auto",
            },
            "files": items,
            "auto_open": True,
        },
    )
    assert bld.status_code == 200
    job_id = bld.json()["job_id"]

    # 5. Poll job until completion
    deadline = time.time() + 30.0
    status = None
    while time.time() < deadline:
        st_resp = client.get(f"/api/jobs/{job_id}")
        assert st_resp.status_code == 200
        status = st_resp.json()
        if status["status"] in {"completed", "failed"}:
            break
        time.sleep(0.1)

    assert status is not None and status["status"] == "completed", f"Job failed: {status}"
    assert status["result"]["peptides_count"] == 2
    assert status["result"]["files_count"] == 2

    # 6. Verify newly built project was auto-opened in the session
    proj_resp = client.get("/api/project")
    assert proj_resp.status_code == 200
    proj = proj_resp.json()
    assert proj["loaded"] is True
    assert proj["name"] == "WizardTest"
    assert proj["protein_sequence"] == "GSHMTQVHVDGVTYTFSNPEEAKK"
    assert len(proj["peptides"]) == 2
