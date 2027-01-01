"""Unit tests for .raw and .d vendor format detection, API browsing, and reader adapters."""

from __future__ import annotations

from pathlib import Path
import hashlib
from http.client import IncompleteRead
import io
import sys
import types
from urllib.error import URLError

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

        def decode_spectrum(self, frame: FakeFrame):
            assert isinstance(frame, FakeFrame)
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

    ms2 = list(iter_scans(tdf_dir, ms_levels=(2,), load_arrays_for_ms2=True))
    assert len(ms2) == 1 and ms2[0].scan_num == 2
    np.testing.assert_allclose(ms2[0].intensity, [40.0, 100.0])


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


@pytest.fixture
def baf_host(tmp_path, monkeypatch):
    from hxscope.io import vendor_readers as vendor

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(vendor.platform, "system", lambda: "Linux")
    monkeypatch.setattr(vendor.platform, "machine", lambda: "x86_64")
    monkeypatch.delenv("HXSCOPE_BAF2SQL_LIB", raising=False)
    monkeypatch.setattr(vendor, "resolve_msconvert_binary", lambda: None)
    monkeypatch.setattr(vendor, "urlopen", lambda *a, **kw: pytest.fail("Unexpected download"))
    return vendor


def mock_baf_download(vendor, monkeypatch, content=b"verified test library", download=None):
    digest = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(vendor, "_BAF2SQL_DOWNLOADS", {
        "Linux": ("libbaf2sql_c.so", digest, 20.4),
        "Windows": ("baf2sql_c.dll", digest, 16.9),
    })
    calls = []

    def fetch(url, timeout):
        calls.append(url)
        response = io.BytesIO(content if download is None else download)
        response.status = 200
        response.url = url
        return response

    monkeypatch.setattr(vendor, "urlopen", fetch)
    return calls


@pytest.mark.parametrize("system,machine,installable", [
    ("Linux", "x86_64", True), ("Windows", "AMD64", True),
    ("Darwin", "arm64", False), ("Linux", "aarch64", False),
    ("Windows", "ARM64", False), ("Linux", "i686", False),
])
def test_baf_status_platforms_without_download(baf_host, monkeypatch, system, machine, installable):
    monkeypatch.setattr(baf_host.platform, "system", lambda: system)
    monkeypatch.setattr(baf_host.platform, "machine", lambda: machine)
    with TestClient(create_app()) as client:
        response = client.get("/api/import/baf2sql/status")
        assert response.status_code == 200
        status = response.json()
    assert status["installable"] is installable
    assert status["platform"] == f"{system}-{machine}"
    assert status["available"] is False
    assert status["via"] is None
    assert status["library_path"] is None
    if not installable:
        assert "Remote SSH" in status["reason"]
        assert "profile .mzML" in status["reason"]
        with pytest.raises(ValueError, match="Direct installation is unavailable"):
            baf_host.install_baf2sql_library(accepted_terms=True)


def test_baf_status_prefers_library_over_msconvert(baf_host, monkeypatch, tmp_path):
    library = tmp_path / "existing.so"
    monkeypatch.setattr(baf_host, "resolve_baf2sql_library", lambda: library)
    monkeypatch.setattr(baf_host, "resolve_msconvert_binary", lambda: Path("msconvert"))
    status = baf_host.get_baf2sql_status()
    assert status["available"] and status["via"] == "baf2sql"
    assert status["library_path"] == str(library)
    assert baf_host.install_baf2sql_library(accepted_terms=True) == status
    monkeypatch.setattr(baf_host, "resolve_baf2sql_library", lambda: None)
    status = baf_host.get_baf2sql_status()
    assert status["available"] and status["via"] == "msconvert"
    assert status["library_path"] is None


@pytest.mark.parametrize("system,machine,filename", [
    ("Linux", "x86_64", "libbaf2sql_c.so"),
    ("Windows", "AMD64", "baf2sql_c.dll"),
])
def test_baf_install_verifies_probes_and_activates_atomically(baf_host, monkeypatch, tmp_path, system, machine, filename):
    monkeypatch.setattr(baf_host.platform, "system", lambda: system)
    monkeypatch.setattr(baf_host.platform, "machine", lambda: machine)
    calls = mock_baf_download(baf_host, monkeypatch)
    target = tmp_path / ".hxscope" / "lib" / filename
    probes = []

    def probe(args, **kwargs):
        staged = Path(args[-1])
        assert staged.parent == target.parent
        assert staged.read_bytes() == b"verified test library"
        assert not target.exists()
        assert "ctypes.CDLL" in args[-2]
        if system == "Linux":
            assert staged.stat().st_mode & 0o777 == 0o755
        probes.append(staged)
        return types.SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(baf_host.subprocess, "run", probe)
    with TestClient(create_app()) as client:
        response = client.post("/api/import/baf2sql/install", json={"accepted_terms": True})
        assert response.status_code == 200, response.text
        assert response.json()["available"] is True
        assert client.get("/api/import/baf2sql/status").json()["via"] == "baf2sql"
        assert client.post("/api/import/baf2sql/install", json={"accepted_terms": True}).status_code == 200
    assert len(calls) == len(probes) == 1
    assert calls[0].endswith("/b9fdcca8e78693245af304a8561f5abf8e18e95c/Baf2Sql/" + filename)
    assert list(target.parent.iterdir()) == [target]
    acquisition = tmp_path / "run.d"
    acquisition.mkdir()
    (acquisition / "analysis.baf").touch()
    baf_host.check_ms_path_readable(acquisition)


def test_baf_checksum_rejection_keeps_existing_file_and_cleans_partial(baf_host, monkeypatch, tmp_path):
    target = tmp_path / ".hxscope" / "lib" / "libbaf2sql_c.so"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"previous file")
    monkeypatch.setattr(baf_host, "resolve_baf2sql_library", lambda: None)
    mock_baf_download(baf_host, monkeypatch, download=b"corrupted library")
    monkeypatch.setattr(baf_host.subprocess, "run", lambda *a, **kw: pytest.fail("Loaded unverified bytes"))
    with TestClient(create_app()) as client:
        response = client.post("/api/import/baf2sql/install", json={"accepted_terms": True})
    assert response.status_code == 503
    assert "SHA-256 verification failed" in response.json()["detail"]
    assert target.read_bytes() == b"previous file"
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize("failure", ["offline", "interrupted", "loader", "timeout", "replace"])
def test_baf_install_failures_clean_up_and_explain_offline_copy(baf_host, monkeypatch, tmp_path, failure):
    mock_baf_download(baf_host, monkeypatch)

    def fail_download(*args, **kwargs):
        if failure == "interrupted":
            raise IncompleteRead(b"partial", 1024)
        raise URLError("No outbound internet")

    def probe(*args, **kwargs):
        if failure == "timeout":
            raise baf_host.subprocess.TimeoutExpired("probe", 30)
        return types.SimpleNamespace(returncode=1 if failure == "loader" else 0, stderr="Missing dependency")

    def fail_replace(*args):
        raise PermissionError("Target is locked")

    monkeypatch.setattr(baf_host.subprocess, "run", probe)
    if failure in {"offline", "interrupted"}:
        monkeypatch.setattr(baf_host, "urlopen", fail_download)
    if failure == "replace":
        monkeypatch.setattr(baf_host.os, "replace", fail_replace)
    with TestClient(create_app()) as client:
        response = client.post("/api/import/baf2sql/install", json={"accepted_terms": True})
    assert response.status_code == 503
    detail = response.json()["detail"]
    assert "Offline installation" in detail
    assert baf_host._BAF2SQL_BASE_URL + "libbaf2sql_c.so" in detail
    assert baf_host._BAF2SQL_DOWNLOADS["Linux"][1] in detail
    assert str(tmp_path / ".hxscope" / "lib" / "libbaf2sql_c.so") in detail
    assert list((tmp_path / ".hxscope" / "lib").iterdir()) == []


@pytest.mark.parametrize("payload,code", [
    ({"accepted_terms": False}, 400), ({}, 422),
    ({"accepted_terms": "true"}, 422), ({"accepted_terms": 1}, 422),
])
def test_baf_install_requires_explicit_boolean_consent(baf_host, payload, code):
    with TestClient(create_app()) as client:
        response = client.post("/api/import/baf2sql/install", json=payload)
        assert response.status_code == code
    with pytest.raises(ValueError, match="Accept Bruker's license terms"):
        baf_host.install_baf2sql_library()


def test_baf_cli_consent_and_headless_install(baf_host, monkeypatch, capsys):
    from hxscope.cli import main

    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert main(["install-baf2sql"]) == 1
    assert "--accept-terms" in capsys.readouterr().err
    calls = mock_baf_download(baf_host, monkeypatch)
    monkeypatch.setattr(baf_host.subprocess, "run", lambda *a, **kw: types.SimpleNamespace(returncode=0, stderr=""))
    assert main(["install-baf2sql", "--accept-terms"]) == 0
    assert len(calls) == 1
    assert '"available": true' in capsys.readouterr().out


def test_agilent_d_indexed_raw_reader_skips_out_of_window_scans(tmp_path: Path, monkeypatch):
    ag_dir = tmp_path / "ag_fast.d"
    (ag_dir / "AcqData").mkdir(parents=True)
    (ag_dir / "AcqData" / "MSScan.bin").write_bytes(b"hdr")

    decoded_indices: list[int] = []

    class FakeRawReader:
        def __init__(self, path: str):
            self.path = path

        def scan_index(self):
            return {
                "records": [
                    {"scan_id": i + 1, "retention_time_min": float(i + 1)}
                    for i in range(20)
                ]
            }

        def read_spectrum(self, idx: int):
            decoded_indices.append(idx)
            return types.SimpleNamespace(
                scan_number=idx + 1,
                ms_level=1,
                retention_time_sec=(idx + 1) * 60.0,
                scan_mode="profile",
                mz=np.array([400.0, 580.0, 585.0, 900.0]),
                intensity=np.array([10.0, 120.0, 200.0, 50.0]),
                precursor=None,
            )

    fake_mod = types.SimpleNamespace(
        RawReader=FakeRawReader,
        iter_spectra=lambda _: pytest.fail("Should use RawReader indexed fast path"),
    )
    monkeypatch.setitem(sys.modules, "openaraw", fake_mod)

    scans = list(iter_scans(ag_dir, ms_levels=(1,), rt_bounds=(14.0, 16.0), mz_bounds=(575.0, 595.0)))
    assert [s.scan_num for s in scans] == [14, 15, 16]
    # Only scans in [14, 16] were decoded (index 13, 14, 15)
    assert decoded_indices == [13, 14, 15]
    for s in scans:
        np.testing.assert_allclose(s.mz, [580.0, 585.0])
        np.testing.assert_allclose(s.intensity, [120.0, 200.0])


def test_thermo_raw_caches_scan_table_and_applies_mz_bounds(tmp_path: Path, monkeypatch):
    fake_raw = tmp_path / "cached_orbitrap.raw"
    fake_raw.write_bytes(b"mock-raw")
    table_calls = 0

    class FakeRawFile:
        def __init__(self, path: str):
            self.path = path

        def scan_table(self):
            nonlocal table_calls
            table_calls += 1
            return {
                "scan_number": [1, 2, 3, 4, 5],
                "ms_level": [1, 1, 1, 1, 1],
                "retention_time": [1.0, 5.0, 10.0, 15.0, 20.0],
                "scan_mode": ["profile"] * 5,
                "precursor_mz": [None] * 5,
                "charge": [None] * 5,
            }

        def profile(self, scan_num: int):
            return np.array([300.0, 580.0, 585.0, 1000.0]), np.array([5.0, 50.0, 80.0, 10.0])

        def peaks(self, scan_num: int):
            return np.empty(0), np.empty(0)

    monkeypatch.setitem(sys.modules, "opentfraw", types.SimpleNamespace(RawFile=FakeRawFile))

    s1 = list(iter_scans(fake_raw, ms_levels=(1,), rt_bounds=(9.0, 16.0), mz_bounds=(575.0, 590.0)))
    s2 = list(iter_scans(fake_raw, ms_levels=(1,), rt_bounds=(14.0, 21.0), mz_bounds=(575.0, 590.0)))
    assert table_calls == 1
    assert [s.scan_num for s in s1] == [3, 4]
    assert [s.scan_num for s in s2] == [4, 5]
    np.testing.assert_allclose(s1[0].mz, [580.0, 585.0])


def test_bruker_tdf_bisects_rt_and_filters_mz_bounds(tmp_path: Path, monkeypatch):
    tdf_dir = tmp_path / "fast_tims.d"
    tdf_dir.mkdir()
    (tdf_dir / "analysis.tdf").write_bytes(b"mock")
    decoded_frames: list[int] = []

    class FakeFrame:
        def __init__(self, fid: int, time_sec: float, msms_type: int):
            self.id = fid
            self.time = time_sec
            self.msms_type = msms_type

    class FakeReader:
        def __init__(self, path: str):
            self.path = path

        def frames(self):
            return [FakeFrame(i + 1, (i + 1) * 60.0, 0) for i in range(15)]

        def decode_spectrum(self, frame: FakeFrame):
            decoded_frames.append(frame.id)
            return types.SimpleNamespace(
                mz=np.array([200.0, 580.1, 580.1, 1200.0]),
                intensity=np.array([10.0, 40.0, 60.0, 99.0]),
            )

    monkeypatch.setitem(sys.modules, "opentimstdf", types.SimpleNamespace(Reader=FakeReader))
    scans = list(iter_scans(tdf_dir, ms_levels=(1,), rt_bounds=(11.0, 13.0), mz_bounds=(575.0, 590.0)))
    assert decoded_frames == [11, 12, 13]
    assert [s.scan_num for s in scans] == [11, 12, 13]
    np.testing.assert_allclose(scans[0].mz, [580.1])
    np.testing.assert_allclose(scans[0].intensity, [100.0])


def test_bruker_baf_msconvert_fallback_passes_scan_time_and_ms_level_filters(tmp_path: Path, monkeypatch):
    from hxscope.io import vendor_readers as vendor
    from tests.synthetic_ms import write_synthetic_mzml

    baf_dir = tmp_path / "qtof_fb.d"
    baf_dir.mkdir()
    (baf_dir / "analysis.baf").write_bytes(b"mock")
    captured_cmd: list[str] = []

    monkeypatch.setattr(vendor, "resolve_baf2sql_library", lambda: None)
    monkeypatch.setattr(vendor, "resolve_msconvert_binary", lambda: Path("/usr/bin/msconvert"))

    def fake_run(cmd, **kwargs):
        captured_cmd.extend(cmd)
        out_dir = Path(cmd[cmd.index("-o") + 1])
        write_synthetic_mzml(out_dir / "qtof_fb.mzML", [], n_scans=5, rt_start_min=10.0, rt_end_min=13.0)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(vendor.subprocess, "run", fake_run)
    scans = list(iter_scans(baf_dir, ms_levels=(1,), rt_bounds=(10.0, 13.0)))
    assert len(scans) == 5
    assert "msLevel 1-1" in captured_cmd
    assert "scanTime [600.000,780.000]" in captured_cmd
