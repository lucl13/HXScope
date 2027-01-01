import sqlite3
import sys
from types import SimpleNamespace

import numpy as np
from fastapi.testclient import TestClient

from hxscope.api.analysis import _build_file_labels
from hxscope.api.app import create_app
from hxscope.demo import create_demo_project
from hxscope.io import mobility
from hxscope.models import MSFileSpec


def test_mobility_peak_follows_reference_without_fixing_its_position():
    x = np.linspace(0.6, 1.6, 1001)
    y = 400 * np.exp(-0.5 * ((x - 1.24) / 0.012) ** 2)
    y += 900 * np.exp(-0.5 * ((x - 0.92) / 0.013) ** 2)
    profile = dict(axis=x, intensity=y)
    lo, hi = mobility.pick_mobility_window(profile)
    assert lo < 0.92 < hi < 1.0
    lo, hi = mobility.pick_mobility_window(profile, anchor=1.215)
    assert 1.19 < lo < 1.24 < hi < 1.29
    assert abs((lo + hi) / 2 - 1.24) < 0.002
    assert mobility.pick_mobility_window(profile, anchor=1.5) is None


def test_mobility_no_peak_or_single_spike_keeps_full_range():
    x = np.linspace(0.6, 1.6, 1001)
    y = np.zeros_like(x)
    for baseline in (0, 100):
        assert mobility.pick_mobility_window(dict(axis=x, intensity=y + baseline)) is None
    y[500] = 50000
    assert mobility.pick_mobility_window(dict(axis=x, intensity=y)) is None


def test_shared_controls_and_seconds():
    runs = [
        MSFileSpec(1, "", "", "deuterated", "APO", 4000),
        MSFileSpec(2, "", "", "deuterated", "DNA", 55555),
        MSFileSpec(3, "", "", "fully_deuterated", "FD", -1),
        MSFileSpec(4, "", "", "fully_deuterated", "FD", -1, 2),
        MSFileSpec(5, "", "", "fully_deuterated", "DNA", -1),
    ]
    assert list(_build_file_labels(runs).values()) == [
        "APO · 4000s", "DNA · 55555s", "FD #1", "FD #2", "DNA · FD"
    ]


def test_mobility_bands_and_cache(tmp_path, monkeypatch):
    root = tmp_path / "run.d"
    root.mkdir()
    binary = root / "analysis.tdf_bin"
    binary.write_bytes(b"data")
    conn = sqlite3.connect(root / "analysis.tdf")
    conn.executescript("CREATE TABLE Frames (NumScans, MsMsType); INSERT INTO Frames VALUES (1,0);")
    assert mobility.source_revision(str(root)) is None
    conn.execute("UPDATE Frames SET NumScans=3")
    conn.commit()
    conn.close()
    calls = []

    class Reader:
        def __init__(self, path):
            assert path == str(root)

        def frames(self):
            for rt, mode in [(60, 0), (70, 8), (90, 0), (120, 0)]:
                yield SimpleNamespace(time=rt, msms_type=mode, num_scans=3)

        def calibration(self):
            return SimpleNamespace(scan_to_inv_mobility=lambda i: [1.2, 1.1, 1.0][i])

        def decode_spectrum(self, frame):
            calls.append(frame.time)
            return SimpleNamespace(
                mz=np.array([500.0, 499.0, 501.0, 500.001]),
                inv_mobility=np.array([1.1, 1.1, 1.2, 1.1]),
                intensity=np.array([3, 90, 7, 9]),
            )

    monkeypatch.setitem(sys.modules, "opentimstdf", SimpleNamespace(Reader=Reader))
    window = mobility.Window(1, 1.5, (500, 500.001, 501), 10)
    result = mobility.read_profile(tmp_path, str(root), window)
    assert calls == [60, 90]
    assert result == {"axis": [1.0, 1.1, 1.2], "intensity": [0, 24, 14]}
    assert mobility.read_profile(tmp_path, str(root), window) == result
    assert calls == [60, 90]
    narrow = mobility.Window(1, 1, (500,), 1)
    assert mobility.read_profile(tmp_path, str(root), narrow)["intensity"] == [0, 3, 0]
    binary.write_bytes(b"changed")
    assert mobility.read_profile(tmp_path, str(root), window) == result
    assert calls == [60, 90, 60, 60, 90]


def test_mobilogram_api(tmp_path, monkeypatch):
    root = tmp_path / "demo.hdxproj"
    create_demo_project(root)
    with TestClient(create_app(project_dir=root)) as client:
        summary = client.get("/api/project").json()
        assert not any(f["has_mobility"] for f in summary["files"])
        url = f"/api/peptides/{summary['peptides'][0]['peptide_id']}"
        before = client.get(url).json()
        assert client.get(url + "/mobilograms").json() == {"axes": [], "traces": {}}
        monkeypatch.setattr(mobility, "read_profile", lambda *_: dict(axis=[1, 2], intensity=[0, 7]))
        result = client.get(url + "/mobilograms").json()
        assert result["axes"] == [[1, 2]]
        for row in before["rows"]:
            trace = result["traces"][str(row["file"]["file_id"])]
            assert trace["intensity"] == [0, 7]
            assert trace["start"] == row["measurement"]["rt_start_min"]
        assert client.get(url).json() == before


def test_mobility_filters_before_mz_merge(tmp_path, monkeypatch):
    from hxscope.core.xic import extract_slices_single_pass
    from hxscope.io.ms_reader import ScanRecord
    from hxscope.storage.project_db import ProjectDB

    root = tmp_path / "demo.hdxproj"
    create_demo_project(root)
    with ProjectDB(root) as db:
        target = db.list_peptides()[0]
    mz = target.monoisotopic_mz
    scans = [ScanRecord(1, 1, 2.0, np.array([mz]), np.array([14.0]))]
    slices, _, _ = extract_slices_single_pass("test.d", 1, [target], 10, scans=scans)
    base = slices[target.peptide_id]
    frames = [(1, 2.0, np.array([mz, mz, mz]), np.array([3, 6, 5]), np.array([0.9, 1.1, 1.2]))]
    monkeypatch.setattr(mobility, "source_revision", lambda _: (1,))
    monkeypatch.setattr(mobility, "_raw_frames", lambda *_: frames)
    selected = mobility.gated_slice("test.d", target, base, 10, [1.1, 1.2])
    assert selected.channel_intensities[0, 0] == 11
    assert selected.raw_intensity.tolist() == [11]
    assert base.channel_intensities[0, 0] == 14


def test_mobility_curation_round_trip(tmp_path, monkeypatch):
    from dataclasses import replace

    root = tmp_path / "demo.hdxproj"
    create_demo_project(root)

    def select(path, target, slc, ppm, window):
        assert window == [0.8, 1.1]
        channels = slc.channel_intensities.copy()
        channels[:, 1:] *= 0.2
        return replace(slc, channel_intensities=channels, profile_grids=None)

    monkeypatch.setattr(mobility, "gated_slice", select)
    with TestClient(create_app(project_dir=root)) as client:
        pid = client.get("/api/project").json()["peptides"][0]["peptide_id"]
        url = f"/api/peptides/{pid}"

        def sample():
            return next(r for r in client.get(url).json()["rows"] if r["file"]["role"] == "deuterated")

        original = sample()
        m = original["measurement"]
        endpoint = url + f"/files/{m['file_id']}"
        body = {k: m[k] for k in ("rt_start_min", "rt_end_min", "fit_mode", "masked_channels")}
        selection = dict(body, mobility_window=[0.8, 1.1])
        assert client.post(endpoint + "/evaluate", json=dict(body, mobility_window=[1, 0])).status_code == 422
        preview = client.post(endpoint + "/evaluate", json=dict(selection, commit=False)).json()
        assert sample() == original
        assert client.post(endpoint + "/evaluate", json=selection).is_success
        gated = sample()
        assert gated["envelope"]["observed_intensities"] == preview["envelope"]["observed_intensities"]
        assert gated["measurement"]["uptake_da"] == preview["measurement"]["uptake_da"]
        assert gated["xic"] != original["xic"]
        assert client.post("/api/project/history/undo").is_success
        assert sample() == original
        assert client.post("/api/project/history/redo").is_success
        assert sample() == gated
    with TestClient(create_app(project_dir=root)) as client:
        assert sample() == gated
        assert client.post(endpoint + "/evaluate", json=body).is_success
        assert sample()["measurement"]["mobility_window"] == [0.8, 1.1]
        assert client.post(endpoint + "/evaluate", json=dict(body, mobility_window=None)).is_success
        assert sample()["xic"] == original["xic"]
        assert client.post("/api/project/history/undo").is_success
        assert sample()["measurement"]["mobility_window"] == [0.8, 1.1]
        assert client.post(endpoint + "/reset").is_success
        assert sample()["measurement"]["mobility_window"] is None
