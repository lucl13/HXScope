"""Unit and API tests for PFNet forward envelope reconstruction and QC overlay integration."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from hxscope.api.app import create_app
from hxscope.core.chemistry import isotope_channel_mzs, monoisotopic_mz
from hxscope.core.isotopes import natural_isotope_distribution
from hxscope.core.pfnet_runner import predict_pfnet_uptake_curve, reconstruct_pfnet_envelope
from hxscope.demo import create_demo_project
from hxscope.storage.project_db import ProjectDB


def test_pfnet_forward_envelope_reconstruction_and_curve():
    seq = "VHVDGVTYT"
    charge = 2
    p0 = natural_isotope_distribution(seq, charge)
    mono = monoisotopic_mz(seq, charge)
    mzs = np.asarray(isotope_channel_mzs(mono, charge, len(p0) + 10, use_deuterium_spacing=True))

    pfnet_result = {
        "protein_sequence": "GSHMTQVHVDGVTYTFSNPEEAKK",
        "d2o_saturation": 0.90,
        "log_kex": [-2.0] * 24,
        "seq_mask": [False] * 24,
        "peptide_deut_rent": {
            "7-15": [0.0, 0.0, 0.85, 0.85, 0.85, 0.85, 0.85, 0.85, 0.85],
        },
        "mean_deut_rent": 0.85,
    }

    # First pass to generate exact target envelope, then test zero-error recovery + masking
    probe = reconstruct_pfnet_envelope(
        start_pos=7,
        end_pos=15,
        time_sec=100.0,
        t0_env=p0,
        isotope_mzs=mzs,
        obs_intensities=np.ones_like(mzs) * 1e4,
        masked_channels=[],
        pfnet_result=pfnet_result,
    )
    assert probe is not None
    assert probe["uptake_da"] > 2.0

    # Inject a huge interference spike at channel 12 and mask it -> AE must be ~0
    obs = np.asarray(probe["normalized"]) * 2.5e5
    obs_with_spike = obs.copy()
    obs_with_spike[12] = 9.0e5
    rec = reconstruct_pfnet_envelope(
        start_pos=7,
        end_pos=15,
        time_sec=100.0,
        t0_env=p0,
        isotope_mzs=mzs,
        obs_intensities=obs_with_spike,
        masked_channels=[12],
        pfnet_result=pfnet_result,
        obs_uptake_da=probe["uptake_da"] + 0.15,
    )
    assert rec is not None
    assert rec["ae"] is not None and rec["ae"] < 1e-4
    assert rec["delta_d"] == pytest.approx(0.15, abs=1e-4)
    assert float(np.sum(rec["intensities"])) == pytest.approx(float(np.sum(obs)), rel=1e-3)

    curve = predict_pfnet_uptake_curve(7, 15, pfnet_result, t_min=10.0, t_max=10000.0, n_points=12)
    assert len(curve) == 12
    assert curve[-1]["uptake_da"] > curve[0]["uptake_da"]


def test_pfnet_api_overlay_on_demo_project(tmp_path: Path):
    proj_dir = tmp_path / "pfnet_demo.hdxproj"
    create_demo_project(proj_dir)

    with ProjectDB(proj_dir) as db:
        prot_seq = str(db.get_meta("protein_sequence") or "") or "GSHMTQVHVDGVTYTFSNPEEAKKFADEMAKRKGGTWEIKDGHIHVE"
        db.set_meta("protein_sequence", prot_seq)
        n_res = len(prot_seq)
        db.set_meta(
            "pfnet_result",
            {
                "protein_sequence": prot_seq,
                "temperature_k": 293.15,
                "ph_read": 6.17,
                "d2o_saturation": 0.90,
                "model_type": "envelope",
                "ae_mean": 0.18,
                "ae_median": 0.15,
                "log_kex": [-2.2] * n_res,
                "confidence": [0.9] * n_res,
                "seq_mask": [False] * n_res,
                "peptide_deut_rent": {},
                "mean_deut_rent": 0.90,
                "n_covered_residues": n_res,
                "n_high_conf_residues": n_res,
                "peptide_ae": {},
            },
        )

    client = TestClient(create_app(project_dir=proj_dir))
    st = client.get("/api/pfnet/status").json()
    assert st["result"]["ae_mean"] == 0.18

    proj = client.get("/api/project").json()
    assert proj["pfnet_summary"]["ae_mean"] == 0.18
    pid = proj["peptides"][0]["peptide_id"]

    det = client.get(f"/api/peptides/{pid}").json()
    assert len(det["raw_uptake"]["pfnet_curve"]) > 10
    deut_rows = [r for r in det["rows"] if r["file"]["role"] == "deuterated"]
    assert all(r["envelope"]["pfnet"] is not None for r in deut_rows)
    assert all(r["envelope"]["pfnet"]["ae"] is not None for r in deut_rows)

    # Low row still displays PFNet overlay; Rej row hides PFNet overlay
    fid0 = deut_rows[0]["file"]["file_id"]
    det_low = client.post(
        f"/api/peptides/{pid}/files/{fid0}/confidence", json={"confidence": "low"}
    ).json()
    r_low = next(r for r in det_low["rows"] if r["file"]["file_id"] == fid0)
    assert r_low["envelope"]["pfnet"] is not None

    det_rej = client.post(
        f"/api/peptides/{pid}/files/{fid0}/confidence", json={"confidence": "excluded"}
    ).json()
    r_rej = next(r for r in det_rej["rows"] if r["file"]["file_id"] == fid0)
    assert r_rej["envelope"]["pfnet"] is None

    # Rejected peptide hides PFNet overlay and curve completely
    det_pep_rej = client.post(f"/api/peptides/{pid}/qc", json={"confidence": "excluded"}).json()
    assert det_pep_rej["raw_uptake"]["pfnet_curve"] == []
    assert all(r["envelope"]["pfnet"] is None for r in det_pep_rej["rows"])

    # Clear PFNet overlay
    clr = client.delete("/api/pfnet")
    assert clr.status_code == 200
    assert client.get("/api/pfnet/status").json()["result"] is None
    assert client.get("/api/pfnet/status").json()["pfnet_repo_url"] == "https://github.com/glasgowlab/PFNet"


def test_pfnet_environment_discovery(tmp_path: Path, monkeypatch):
    from hxscope.core.pfnet_runner import resolve_pfnet_environment

    monkeypatch.delenv("HXSCOPE_PFNET_ROOT", raising=False)
    monkeypatch.delenv("HXSCOPE_PFNET_PYTHON", raising=False)

    fake_root = tmp_path / "PFNet"
    fake_py = fake_root / ".pixi" / "envs" / "cuda" / "bin" / "python"
    fake_py.parent.mkdir(parents=True)
    fake_py.write_text("#!/bin/sh\n", encoding="utf-8")

    root, py = resolve_pfnet_environment(str(fake_root))
    assert root == fake_root
    assert py == fake_py

    monkeypatch.setenv("HXSCOPE_PFNET_ROOT", str(fake_root))
    root2, py2 = resolve_pfnet_environment()
    assert root2 == fake_root
    assert py2 == fake_py
