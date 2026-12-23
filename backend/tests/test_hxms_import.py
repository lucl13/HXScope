"""Unit and API tests for loading existing .hxms files directly into HXScope."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from hxscope.api.app import create_app


_SAMPLE_HXMS = """\
METADATA    PROTEIN_SEQUENCE    GSHMTQVHVDGVTYTFSNPEEAKK
METADATA    PROTEIN_NAME        TEST_PROT
METADATA    PROTEIN_STATE       APO
METADATA    TEMPERATURE(K)      293.15
METADATA    pH(READ)            6.17
METADATA    D2O_SATURATION      0.863
REMARK      DATATYPE            ENVELOPE
TITLE_TP    INDEX   MOD   START  END    REP  PTM_ID  TIME(Sec)       UPTAKE   ENVELOPE
TP          0       A     1      7      0    0000    0.000000e+00    0.00     0.660,0.243,0.074,0.019,0.004,0.000,0.000
TP          1       A     1      7      0    0000    4.200000e+01    0.67     0.358,0.365,0.188,0.062,0.021,0.006,0.000
TP          2       A     1      7      0    0000    4.200000e+01    0.70     0.340,0.370,0.195,0.065,0.024,0.006,0.000
TP          3       A     1      7      0    0000    1.000000e+03    2.10     0.030,0.178,0.366,0.270,0.116,0.032,0.008
TP          4       A     1      7      0    0000    inf             2.96
"""


def test_load_and_upload_hxms_preserves_duplicates_and_supports_curation(tmp_path: Path):
    hxms_file = tmp_path / "sample.hxms"
    hxms_file.write_text(_SAMPLE_HXMS, encoding="utf-8")

    client = TestClient(create_app())

    # 1. Load from server path
    out_proj = tmp_path / "imported.hdxproj"
    resp = client.post(
        "/api/import/load-hxms",
        json={"hxms_path": str(hxms_file), "output_dir": str(out_proj), "auto_open": True},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["peptides_count"] == 1
    assert body["measurements_count"] == 5  # all 5 rows retained including duplicate 42s and empty-env FD

    # 2. Check project summary and peptide detail
    proj = client.get("/api/project").json()
    assert proj["loaded"] is True
    assert len(proj["peptides"]) == 1
    pid = proj["peptides"][0]["peptide_id"]

    det = client.get(f"/api/peptides/{pid}").json()
    assert len(det["rows"]) == 5
    # No XIC traces, centroid fit mode, real uptake preserved
    assert all(len(r["xic"]["rts"]) == 0 for r in det["rows"])
    assert all(r["measurement"]["fit_mode"] == "centroid" for r in det["rows"])

    deut_rows = [r for r in det["rows"] if r["file"]["role"] == "deuterated"]
    assert len(deut_rows) == 3
    assert len(deut_rows[0]["envelope"]["isotope_mzs"]) >= 6

    # FD row had blank envelope -> empty isotope_mzs but preserves uptake_da = 2.96
    fd_row = next(r for r in det["rows"] if r["file"]["role"] == "fully_deuterated")
    assert fd_row["measurement"]["uptake_da"] == 2.96
    assert fd_row["envelope"]["isotope_mzs"] == []

    # 3. Upload via multipart form also works
    up_resp = client.post(
        "/api/import/upload-hxms",
        files={"file": ("uploaded.hxms", _SAMPLE_HXMS.encode("utf-8"), "text/plain")},
    )
    assert up_resp.status_code == 200
    assert up_resp.json()["measurements_count"] == 5

    # 4. Standard HXMS MATCH section round-trip (restores Z, RT, CONF, and raw fine m/z)
    hxms_with_match = (
        _SAMPLE_HXMS
        + "PTM         0000    NAN\n"
        + "TITLE_MATCH TP_ID   CONF    RT(min) Z    MONO_M          M/Z\n"
        + "MATCH       0       0.99    4.125   2    756.322473      379.1670:100.0;379.1685:900.0,379.6690:350.0\n"
        + "MATCH       1       0.97    4.130   2    756.322473      379.1670:500.0,379.6690:510.0\n"
    )
    m_file = tmp_path / "with_match.hxms"
    m_file.write_text(hxms_with_match, encoding="utf-8")
    m_proj = tmp_path / "with_match.hdxproj"
    r_m = client.post(
        "/api/import/load-hxms",
        json={"hxms_path": str(m_file), "output_dir": str(m_proj), "auto_open": True},
    )
    assert r_m.status_code == 200
    proj_m = client.get("/api/project").json()
    p_z2 = next(p for p in proj_m["peptides"] if p["charge"] == 2)
    det_m = client.get(f"/api/peptides/{p_z2['peptide_id']}").json()
    ref_m = next(r for r in det_m["rows"] if r["file"]["role"] == "reference")
    assert abs(ref_m["measurement"]["apex_rt_min"] - 4.125) < 1e-3
    assert abs(ref_m["measurement"]["r2"] - 0.99) < 1e-3
    assert len(ref_m["envelope"]["raw_mz"]) == 3
