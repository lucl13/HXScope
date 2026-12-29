"""Unit tests for .raw and .d vendor format detection, API browsing, and reader adapters."""

from __future__ import annotations

from pathlib import Path
import sys
import types

from fastapi.testclient import TestClient
import numpy as np
import pytest

from hxscope.api.app import create_app
from hxscope.io.ms_reader import iter_scans
from hxscope.io.vendor_readers import (
    detect_ms_format,
    is_ms_bundle_dir,
    ms_path_size_bytes,
)


def test_detect_ms_format_and_bundle_sizes(tmp_path: Path):
    mzml = tmp_path / "run.mzML"
    mzml.write_bytes(b"x" * 100)
    assert detect_ms_format(mzml).format_id == "mzml"
    assert not is_ms_bundle_dir(mzml)

    thermo = tmp_path / "sample_30s.raw"
    thermo.write_bytes(b"y" * 256)
    info_th = detect_ms_format(thermo)
    assert info_th.format_id == "thermo_raw"
    assert info_th.supported is True
    assert info_th.is_bundle is False

    waters = tmp_path / "waters_30s.raw"
    waters.mkdir()
    (waters / "_FUNC001.DAT").write_bytes(b"w" * 50)
    info_w = detect_ms_format(waters)
    assert info_w.format_id == "waters_raw"
    assert info_w.supported is False
    assert is_ms_bundle_dir(waters)

    tdf_dir = tmp_path / "tims_100s.d"
    tdf_dir.mkdir()
    (tdf_dir / "analysis.tdf").write_bytes(b"t" * 500)
    info_tdf = detect_ms_format(tdf_dir)
    assert info_tdf.format_id == "bruker_tdf"
    assert info_tdf.supported is True
    assert is_ms_bundle_dir(tdf_dir)
    assert ms_path_size_bytes(tdf_dir) == 500

    baf_dir = tmp_path / "qtof_FD.d"
    baf_dir.mkdir()
    (baf_dir / "analysis.baf").write_bytes(b"b" * 1024)
    info_baf = detect_ms_format(baf_dir)
    assert info_baf.format_id == "bruker_baf"
    assert info_baf.supported is True
    assert ms_path_size_bytes(baf_dir) == 1024

    agilent_dir = tmp_path / "agilent_10s.d"
    (agilent_dir / "AcqData").mkdir(parents=True)
    (agilent_dir / "AcqData" / "MSScan.bin").write_bytes(b"a" * 300)
    info_ag = detect_ms_format(agilent_dir)
    assert info_ag.format_id == "agilent_d"
    assert info_ag.supported is True
    assert ms_path_size_bytes(agilent_dir) == 300


def test_browse_and_suggest_metadata_include_d_bundles_and_raw(tmp_path: Path):
    thermo = tmp_path / "prot_30s_np.raw"
    thermo.write_bytes(b"raw" * 100)

    baf_dir = tmp_path / "prot_FD_np.d"
    baf_dir.mkdir()
    (baf_dir / "analysis.baf").write_bytes(b"baf" * 200)

    plain_dir = tmp_path / "subdir"
    plain_dir.mkdir()

    with TestClient(create_app()) as client:
        resp = client.post(
            "/api/import/browse",
            json={"directory": str(tmp_path), "extensions": [".mzXML", ".mzML", ".raw", ".d"]},
        )
        assert resp.status_code == 200
        body = resp.json()
        dir_names = [d["name"] for d in body["directories"]]
        assert "subdir" in dir_names
        assert "prot_FD_np.d" not in dir_names

        files_by_name = {f["name"]: f for f in body["files"]}
        assert files_by_name["prot_30s_np.raw"]["is_bundle"] is False
        assert files_by_name["prot_30s_np.raw"]["format_label"] == "Thermo RAW"
        assert files_by_name["prot_FD_np.d"]["is_bundle"] is True
        assert files_by_name["prot_FD_np.d"]["format_label"] == "Bruker BAF (.d)"

        sug = client.post(
            "/api/import/suggest-ms-metadata",
            json={"paths": [str(thermo), str(baf_dir)]},
        ).json()["files"]
        assert sug[0]["timepoint_sec"] == 30.0
        assert sug[0]["format_label"] == "Thermo RAW"
        assert sug[1]["role"] == "fully_deuterated"
        assert sug[1]["format_label"] == "Bruker BAF (.d)"


def test_thermo_raw_adapter_profile_and_nan_fallback(tmp_path: Path, monkeypatch):
    fake_raw = tmp_path / "orbitrap.raw"
    fake_raw.write_bytes(b"mock")

    class FakeRawFile:
        def __init__(self, path: str):
            self.path = path

        def scan_table(self):
            return {
                "scan_number": [1, 2, 3],
                "ms_level": [1, 1, 2],
                "retention_time": [1.0, 2.0, 2.1],
                "scan_mode": ["profile", "profile", "centroid"],
                "precursor_mz": [None, None, 512.25],
                "charge": [None, None, 2],
            }

        def profile(self, scan_num: int):
            if scan_num == 1:
                return np.array([500.0, 500.01, 500.02]), np.array([10.0, 100.0, 15.0])
            # Simulate unrecognized calibration layout returning NaN m/z
            return np.array([np.nan, np.nan]), np.array([50.0, 60.0])

        def peaks(self, scan_num: int):
            return np.array([500.01], dtype=np.float64), np.array([99.0], dtype=np.float32)

    fake_mod = types.SimpleNamespace(RawFile=FakeRawFile)
    monkeypatch.setitem(sys.modules, "opentfraw", fake_mod)

    scans = list(iter_scans(fake_raw, ms_levels=(1, 2), load_arrays_for_ms2=False))
    assert len(scans) == 3
    assert scans[0].is_centroided is False
    assert len(scans[0].mz) == 3
    # Scan 2 had NaN profile m/z -> must cleanly fall back to centroid peaks
    assert scans[1].is_centroided is True
    assert scans[1].mz.tolist() == pytest.approx([500.01])
    # Scan 3 MS2 trigger
    assert scans[2].ms_level == 2
    assert scans[2].precursor_mz == pytest.approx(512.25)
    assert scans[2].precursor_charge == 2
    assert len(scans[2].mz) == 0


def test_bruker_tdf_adapter_merges_duplicate_mz(tmp_path: Path, monkeypatch):
    tdf_dir = tmp_path / "sample.d"
    tdf_dir.mkdir()
    (tdf_dir / "analysis.tdf").write_bytes(b"mock")

    class FakeFrame:
        def __init__(self, fid: int, time_sec: float, msms_type: int):
            self.id = fid
            self.time = time_sec
            self.msms_type = msms_type

    class FakeReader:
        def __init__(self, path: str):
            self.path = path

        def frames(self):
            return [FakeFrame(1, 120.0, 0), FakeFrame(2, 121.0, 8)]

        def decode_spectrum(self, fid: int):
            return types.SimpleNamespace(
                mz=np.array([600.1, 500.0, 600.1]),
                intensity=np.array([25.0, 40.0, 75.0]),
                inv_mobility=np.array([0.8, 0.9, 1.0]),
            )

        def pasef_msms_info_for_frame(self, fid: int):
            return [types.SimpleNamespace(precursor_id=11, isolation_mz=555.3)]

        def precursor(self, pid: int):
            return types.SimpleNamespace(monoisotopic_mz=555.28, largest_peak_mz=555.29, charge=2)

    monkeypatch.setitem(sys.modules, "opentimstdf", types.SimpleNamespace(Reader=FakeReader))
    scans = list(iter_scans(tdf_dir, ms_levels=(1, 2), load_arrays_for_ms2=False))
    assert len(scans) == 2
    assert scans[0].rt_min == pytest.approx(2.0)
    assert scans[0].mz.tolist() == pytest.approx([500.0, 600.1])
    assert scans[0].intensity.tolist() == pytest.approx([40.0, 100.0])
    assert scans[1].ms_level == 2
    assert scans[1].precursor_mz == pytest.approx(555.28)
    assert scans[1].precursor_charge == 2


def test_agilent_d_adapter(tmp_path: Path, monkeypatch):
    ag_dir = tmp_path / "ag.d"
    (ag_dir / "AcqData").mkdir(parents=True)

    def fake_iter_spectra(path: str):
        yield types.SimpleNamespace(
            scan_number=1,
            ms_level=1,
            retention_time_sec=90.0,
            scan_mode="profile",
            mz=np.array([400.0, 400.01]),
            intensity=np.array([10.0, 80.0]),
            precursor=None,
        )

    monkeypatch.setitem(sys.modules, "openaraw", types.SimpleNamespace(iter_spectra=fake_iter_spectra))
    scans = list(iter_scans(ag_dir, ms_levels=(1,)))
    assert len(scans) == 1
    assert scans[0].rt_min == pytest.approx(1.5)
    assert scans[0].is_centroided is False
    assert scans[0].intensity.tolist() == pytest.approx([10.0, 80.0])
