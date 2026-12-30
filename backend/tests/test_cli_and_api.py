"""CLI, FastAPI health, and interactive refit latency tests."""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from hxscope.api.app import create_app
from hxscope.cli import main as cli_main
from hxscope.core.deuterated import evaluate_window_override
from hxscope.storage.project_db import ProjectDB
from hxscope.storage.slice_store import SliceStore
from tests.synthetic_ms import SyntheticPeptideSignal, write_synthetic_mzml, write_synthetic_mzxml


def test_fastapi_health():
    with TestClient(create_app()) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert "ui_available" in body


def test_frontend_dist_env_and_bundled_resolution(tmp_path: Path, monkeypatch):
    from hxscope.api.app import _resolve_default_frontend_dist

    custom_dist = tmp_path / "custom_ui"
    custom_dist.mkdir()
    (custom_dist / "index.html").write_text("<html><body>HXScope</body></html>", encoding="utf-8")

    monkeypatch.setenv("HXSCOPE_FRONTEND_DIST", str(custom_dist))
    assert _resolve_default_frontend_dist() == custom_dist

    with TestClient(create_app()) as client:
        assert client.get("/api/health").json()["ui_available"] is True
        assert "HXScope" in client.get("/").text


def test_cli_build_requires_protein(tmp_path: Path, capsys):
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"peptide_list":"pool.csv","column_mapping":{"sequence":"Seq"},"files":[]}')
    out = tmp_path / "missing.hdxproj"
    assert cli_main(["build", str(manifest), "-o", str(out)]) == 1
    assert "full protein sequence" in capsys.readouterr().err
    assert not out.exists()


def test_cli_inspect_build_export_and_live_refit_latency(tmp_path: Path, capsys):
    pep_tsv = tmp_path / "list.tsv"
    pep_tsv.write_text(
        "PeptideSeq\tZ\tRT_min\n"
        "VHVDGVTYT\t2\t2.5\n"
        "TYTFSNPEEAKK\t2\t5.0\n",
        encoding="utf-8",
    )

    assert cli_main(["inspect-peptides", str(pep_tsv)]) == 0
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["detected_delimiter"] == "\t"
    assert inspected["suggested_mapping"]["sequence"] == "PeptideSeq"

    ref_file = write_synthetic_mzxml(
        tmp_path / "ref.mzXML",
        [
            SyntheticPeptideSignal("VHVDGVTYT", 2, 2.5, 0.12, 8e4, 0.0, include_ms2=True),
            SyntheticPeptideSignal("TYTFSNPEEAKK", 2, 5.0, 0.12, 1e5, 0.0, include_ms2=True),
        ],
        is_reference=True,
    )
    deut_file = write_synthetic_mzml(
        tmp_path / "deut_30s.mzML",
        [
            SyntheticPeptideSignal("VHVDGVTYT", 2, 2.55, 0.12, 8e4, 0.45),
            SyntheticPeptideSignal("TYTFSNPEEAKK", 2, 5.05, 0.12, 1e5, 0.30),
        ],
        is_reference=False,
    )

    fasta = tmp_path / "protein.fasta"
    fasta.write_text(">Protein\nGSHMTQVHVDGVTYTFSNPEEAKK\n")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "project_name": "CliTest",
                "fasta": str(fasta),
                "peptide_list": str(pep_tsv),
                "column_mapping": {"sequence": "PeptideSeq", "charge": "Z", "rt": "RT_min"},
                "files": [
                    {"path": str(ref_file), "role": "reference", "state": "WT", "timepoint_sec": 0.0, "replicate": 1},
                    {"path": str(deut_file), "role": "deuterated", "state": "WT", "timepoint_sec": 30.0, "replicate": 1},
                ],
            }
        ),
        encoding="utf-8",
    )

    proj_dir = tmp_path / "cli_demo.hdxproj"
    assert cli_main(["build", str(manifest), "-o", str(proj_dir)]) == 0
    capsys.readouterr()

    out_csv = tmp_path / "out.csv"
    assert cli_main(["export-csv", str(proj_dir), "-o", str(out_csv)]) == 0
    assert out_csv.exists()

    # Measure O(1) slice read + live RT-drag refit latency (target: < 50 ms)
    store = SliceStore(proj_dir)
    with ProjectDB(proj_dir) as db:
        peptides = db.list_peptides()
        files = {f.role: f for f in db.list_files()}
        cfg = db.load_config()
        target = next(p for p in peptides if p.sequence == "VHVDGVTYT")
        ref_m = db.get_measurement(target.peptide_id, files["reference"].file_id)

        t0 = time.perf_counter()
        slc = store.read_slice(files["deuterated"].file_id, target.peptide_id)
        assert slc is not None
        res, fit = evaluate_window_override(
            target=target,
            slc=slc,
            rt_start_min=2.40,
            rt_end_min=2.70,
            fit_mode="unimodal",
            masked_channels=[],
            ref_result=ref_m,
            expected_rt_min=2.55,
            config=cfg,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert fit.r2 > 0.99
        assert res.uptake_da is not None and res.uptake_da > 0
        assert elapsed_ms < 50.0, f"Live refit too slow: {elapsed_ms:.1f} ms"
