import sys
from dataclasses import asdict, replace
from types import SimpleNamespace

import numpy as np
import pytest

from hxscope import pipeline
from hxscope.core import tims
from hxscope.core.xic import extract_slices_single_pass
from hxscope.io import mobility
from hxscope.io.ms_reader import ScanRecord
from hxscope.io.peptide_list import PeptideColumnMapping, load_peptide_list
from hxscope.storage.project_db import ProjectDB
from hxscope.storage.slice_store import SliceArchiveError, SliceStore
from tests.test_project_management import _make_base_project


def test_scan_evidence_tracks_sorted_targets(tmp_path):
    path = tmp_path / "targets.csv"
    path.write_text("Sequence,z,Start,TIMS scan [Apo],TIMS scan [DNA],1/K0\n"
                    "FADEMAKR,2,26,555.5,,1.2\nVHVDGVTYT,2,5,,450,1.1\n")
    report = load_peptide_list(path, PeptideColumnMapping("Sequence", charge="z", start="Start"))
    assert report.tims_scans == {"1": {"DNA": 450}, "2": {"Apo": 555.5}}


@pytest.mark.parametrize("centroid", [True, False])
def test_batch_matches_single_gate(tmp_path, monkeypatch, centroid):
    root, _ = _make_base_project(tmp_path)
    with ProjectDB(root) as db:
        targets = {t.peptide_id: t for t in db.list_peptides()}
        run = db.list_files()[0]
    store = SliceStore(root)
    specs = {}
    for t in targets.values():
        x = t.monoisotopic_mz
        specs[t.peptide_id] = [x, x, x, x + 0.001, x + 0.25]
    frames = [SimpleNamespace(id=i, time=60 * i, msms_type=0) for i in range(1, 4)]
    calls = []

    class Reader:
        def __init__(self, path):
            pass

        def frames(self):
            return frames

        def decode_spectrum(self, f):
            calls.append(f.id)
            return SimpleNamespace(
                mz=np.array(sum(specs.values(), [])),
                intensity=np.array([2, 3, 4, 5, 6] * 2) * f.id,
                inv_mobility=np.array([0.7, 0.9, 1.1, 0.9, 1.0] * 2) + (f.id == 2),
            )

    monkeypatch.setitem(sys.modules, "opentimstdf", SimpleNamespace(Reader=Reader))
    monkeypatch.setattr(mobility, "source_revision", lambda _: (centroid,))
    raw = [ScanRecord(f.id, 1, f.id, np.array([]), np.array([]), is_centroided=centroid) for f in frames]
    base = extract_slices_single_pass("", run.file_id, list(targets.values()), 10, scans=raw)[0]
    store.write_file_slices(run.file_id, base)
    windows = {1: [0.9, 1.1], 2: [0.7, 0.9]}
    selected = list(mobility.gated_slices(run, targets, store, windows, 10))
    assert calls == [1, 2, 3]
    assert len(selected) == 2
    for slc in selected:
        pid = slc.peptide_id
        single = mobility.gated_slice(run.path, targets[pid], base[pid], 10, windows[pid])
        for field, value in vars(single).items():
            np.testing.assert_array_equal(value, getattr(slc, field))


def test_tims_pipeline_build_cache_raw_and_manual(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "source_revision", lambda path: (1,))
    monkeypatch.setattr(mobility, "source_revision", lambda path: (1,))
    x = np.linspace(0.6, 1.6, 1001)
    seen = []

    def profiles(path, bands):
        assert len(bands) == 2
        y = 100 * np.exp(-0.5 * ((x - 1.21) / 0.01) ** 2)
        if "30s" in path:
            y += 500 * np.exp(-0.5 * ((x - 0.8) / 0.01) ** 2)
        return [dict(axis=x.tolist(), intensity=y.tolist()), dict(axis=x.tolist(), intensity=[0] * len(x))]

    def batch(run, targets, store, windows, ppm):
        seen.append((run.role, windows))
        assert set(windows) == {1}
        assert windows[1][0] < 1.21 < windows[1][1]
        s = store.read_slice(run.file_id, 1)
        yield replace(s, channel_intensities=s.channel_intensities * 0.5)

    monkeypatch.setattr(mobility, "extract_profiles", profiles)
    monkeypatch.setattr(mobility, "gated_slices", batch)
    root, paths = _make_base_project(tmp_path)
    assert [role for role, _ in seen] == ["reference", "deuterated"]

    def records():
        with ProjectDB(root) as db:
            return [asdict(m) for m in db.get_all_measurements()]

    before = records()
    assert sum(bool(m["mobility_window"]) for m in before) == 2
    pipeline.recalculate_project(root, reextract_raw=True, max_workers=1)
    assert records() == before
    assert len(seen) == 4
    for path in paths.values():
        path.unlink()
    pipeline.recalculate_project(root, max_workers=1)
    assert records() == before
    assert len(seen) == 4
    with ProjectDB(root) as db:
        ref = db.get_measurement(1, 1)
        ref.apex_rt_min += 1.5
        db.apply_manual_override(ref)
    pipeline.recalculate_project(root, max_workers=1)
    with ProjectDB(root) as db:
        assert db.get_measurement(1, 1) == ref
        expected = next(m for m in before if m["peptide_id"] == 1 and m["file_id"] == 2)
        assert asdict(db.get_measurement(1, 2)) == expected
        db.reset_to_auto(1, 1)
    with ProjectDB(root) as db:
        row = db.get_measurement(1, 2)
        row.mobility_window = row.mobility_slice = None
        row.confidence = "excluded"
        db.apply_manual_override(row)
    pipeline.recalculate_project(root, max_workers=1)
    with ProjectDB(root) as db:
        row = db.get_measurement(1, 2)
        assert row.is_manual and row.mobility_window is None and row.confidence == "excluded"
        assert db.reset_to_auto(1, 2).mobility_window
    digest = next(m["mobility_slice"] for m in before if m["mobility_window"])
    (root / "mobility" / digest).write_bytes(b"damaged")
    with pytest.raises(SliceArchiveError):
        pipeline.recalculate_project(root, max_workers=1)
    assert records() == before


@pytest.mark.parametrize("r2,total,accepted", [
    (0.80, 1000, False),
    (0.98, 0, False),
    (np.nan, 1000, False),
    (0.95, 1000, True),
])
def test_reference_scan_and_fit_guard(tmp_path, monkeypatch, r2, total, accepted):
    root, _ = _make_base_project(tmp_path)
    with ProjectDB(root) as db:
        run = db.list_files()[0]
        target = db.list_peptides()[0]
        row = replace(db.get_measurement(1, run.file_id), r2=0.98)
        cfg = db.load_config()
    cal = SimpleNamespace(im_intercept=1.6, im_slope=-0.001)
    reader = SimpleNamespace(calibration=lambda: cal)
    monkeypatch.setitem(sys.modules, "opentimstdf", SimpleNamespace(Reader=lambda path: reader))
    monkeypatch.setattr(mobility, "source_revision", lambda path: (1,))
    x = np.linspace(0.6, 1.6, 1001)
    y = 100 * np.exp(-0.5 * ((x - 1.21) / 0.01) ** 2)
    y += 500 * np.exp(-0.5 * ((x - 0.8) / 0.01) ** 2)
    profile = dict(axis=x.tolist(), intensity=y.tolist())
    monkeypatch.setattr(mobility, "extract_profiles", lambda path, bands: [profile])

    def batch(run, targets, store, windows, ppm):
        assert windows[1][0] < 1.21 < windows[1][1]
        yield store.read_slice(run.file_id, 1)

    monkeypatch.setattr(mobility, "gated_slices", batch)
    monkeypatch.setattr(tims, "_refit", lambda *args: (replace(row, r2=r2), SimpleNamespace(total_intensity=total)))
    _, results, anchors = tims._refine_file(
        root, root, run, {1: target}, {1: row}, cfg, {}, {}, {"1": {run.reference_group: 390}},
    )
    assert anchors[1] == pytest.approx(1.21, abs=0.002)
    assert bool(results) == accepted
