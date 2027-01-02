"""Integration reuse and per-candidate QC behavior."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from unittest.mock import Mock
from weakref import ref

import numpy as np

from hxscope.api.state import ProjectSession
from hxscope.core import deuterated, xic
from hxscope.core.peak_picking import PROFILE_GRID_PPM
from hxscope.demo import create_demo_project
from hxscope.mcp import qc
from hxscope.models import PeptideTarget


def _slice():
    signal = np.arange(20, dtype=np.float32).reshape(4, 5)
    return xic.PeptideSlice(
        peptide_id=1, file_id=1, charge=2, isotope_mzs=500.0 + np.arange(5) / 2,
        scan_rts=np.array([1.0, 1.1, 1.1, 1.2], dtype=np.float32),
        channel_intensities=signal, aliasing_intensities=signal[:, :2],
        raw_offsets=np.zeros(5, dtype=np.int32),
        raw_mz=np.empty(0, dtype=np.float32), raw_intensity=np.empty(0, dtype=np.float32),
        profile_grids=(signal[:, :, None] * np.exp(-0.5 * (PROFILE_GRID_PPM / 6) ** 2)).astype(np.float32),
        is_centroided=False,
    )


def test_cache_matches_inclusive_scan_sets_and_chemistry():
    slc = _slice()
    target = PeptideTarget(1, "FADE", 2, max_exchangeable=3, natural_envelope=[0.8, 0.2])
    cache = xic.WindowIntegralCache()
    edge = float(slc.scan_rts[1])
    result = cache(slc, edge, edge, target)
    assert result[2] == 2
    assert cache(slc, 1.15, 1.05, replace(target)) is result
    assert cache(slc, 1.0, edge, target)[2] == 3
    empty = cache(slc, 1.02, 1.04, target)
    assert empty[2] == 0 and cache(slc, 1.12, 1.14, target) is empty
    for array, expected in zip(result[:2], xic.sum_slice_in_rt_window(slc, edge, edge, target)):
        assert not array.flags.writeable and array.tobytes() == expected.tobytes()
    assert cache(slc, edge, edge, target, is_reference=True) is not result
    assert cache(slc, edge, edge, replace(target, max_exchangeable=2)) is not result
    target.natural_envelope[0] = 0.9
    assert cache(slc, edge, edge, target) is not result


def test_cache_is_bounded_and_does_not_retain_decoded_slices():
    slc = _slice()
    cache = xic.WindowIntegralCache(max_entries=2)
    first = cache(slc, 1.0, 1.05)
    other = replace(slc)
    assert cache(other, 1.0, 1.05) is not first
    weak = ref(other)
    del other
    assert weak() is None
    cache(slc, 1.0, 1.2)
    assert cache(slc, 1.0, 1.05) is not first


def test_clear_discards_in_flight_integrals(monkeypatch):
    slc, cache = _slice(), xic.WindowIntegralCache()
    started, finish = Event(), Event()
    original = xic.sum_slice_in_rt_window

    def delayed(*args, **kwargs):
        started.set()
        assert finish.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(xic, "sum_slice_in_rt_window", delayed)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(cache, slc, 1.0, 1.1)
        assert started.wait(5)
        cache.clear()
        finish.set()
        prior = pending.result()
        assert cache(slc, 1.0, 1.1) is not prior


def test_qc_reuses_scans_without_skipping_candidate_logic(tmp_path, monkeypatch):
    project = tmp_path / "demo.hdxproj"
    create_demo_project(project)
    session = ProjectSession(project)
    with session.open_db() as db:
        pid = db.list_peptides()[0].peptide_id
        fid = next(f.file_id for f in db.list_files() if f.role == "deuterated")
        row = db.get_measurement(pid, fid)
    lo, hi = row.rt_start_min, row.rt_end_min
    first = qc.Window(rt_start_min=lo, rt_end_min=hi)
    batch = qc.Batch(peptide_id=pid, file_id=fid, windows=[
        first, first,
        qc.Window(rt_start_min=lo, rt_end_min=hi, fit_mode="centroid", masked_channels=[0]),
        qc.Window(rt_start_min=20, rt_end_min=21),
        qc.Window(rt_start_min=22, rt_end_min=23),
    ])
    with monkeypatch.context() as uncached:
        uncached.setattr(session.slice_store, "integral_cache", None)
        uncached.setattr(qc, "WindowSeries", lambda *_: None)
        expected = qc.evaluate(session, batch, qc.Progress())

    integrate = Mock(wraps=xic.sum_slice_in_rt_window)
    monkeypatch.setattr(xic, "sum_slice_in_rt_window", integrate)
    progress = qc.Progress()
    progress.start(1, session.slice_store)
    for iteration in (1, 2):
        assert qc.evaluate(session, batch, progress) == expected
        assert integrate.call_count == 2
        assert progress.data["evaluated"] == (1 + len(batch.windows)) * iteration
    session.slice_store.invalidate_file(fid)
    assert qc.evaluate(session, batch, progress) == expected
    assert integrate.call_count == 4
    assert progress.data["evaluated"] == (1 + len(batch.windows)) * 3


def test_row_tools_share_only_active_integrals_and_refresh_after_edits(tmp_path, monkeypatch):
    project = tmp_path / "demo.hdxproj"
    create_demo_project(project)
    session = ProjectSession(project)
    with session.open_db() as db:
        pid = db.list_peptides()[0].peptide_id
        fid = next(f.file_id for f in db.list_files() if f.role == "deuterated")
        row = db.get_measurement(pid, fid)
    store = session.slice_store
    store.read_peptide_across_files(pid, [fid])
    integrate = Mock(wraps=xic.sum_slice_in_rt_window)
    monkeypatch.setattr(xic, "sum_slice_in_rt_window", integrate)
    args = dict(peptide_id=pid, file_id=fid)
    progress = qc.Progress()
    diagnosis = qc.evaluate(session, qc.Diagnose(**args), progress)
    assert integrate.call_count == 1
    search = qc.evaluate(session, qc.Optimize(**args), progress)
    assert dict(search, candidates=[]) == diagnosis
    count = integrate.call_count
    assert qc.evaluate(session, qc.Optimize(**args), progress) == search
    assert integrate.call_count == count
    with session.open_db() as db:
        db.apply_manual_override(replace(row, masked_channels=[0], is_manual=True))
    updated = qc.evaluate(session, qc.Diagnose(**args), progress)
    assert updated["version"] != diagnosis["version"] and updated["manual"]
    assert updated["baseline"]["masked_channels"] == [0]
    assert integrate.call_count == count
    store.invalidate_file(fid)
    assert qc.evaluate(session, qc.Diagnose(**args), progress) == updated
    assert integrate.call_count == count + 1


def test_window_series_matches_independent_fits_with_distinct_bounds_and_masks(tmp_path, monkeypatch):
    project = tmp_path / "demo.hdxproj"
    create_demo_project(project)
    session = ProjectSession(project)
    with session.open_db() as db:
        target = db.list_peptides()[0]
        cfg = db.load_config()
    slc = _slice()
    series = deuterated.WindowSeries(target, slc)
    cases = [
        (1.01, 1.17, "unimodal", []),
        (1.02, 1.18, "unimodal", []),
        (1.02, 1.18, "centroid", []),
        (1.02, 1.18, "unimodal", [0]),
        (1.02, 1.03, "unimodal", []),
        (1.04, 1.05, "unimodal", []),
    ]

    def evaluate(case, **kwargs):
        return deuterated.evaluate_window_override(target, slc, *case, None, 1.1, cfg, **kwargs)

    expected = [evaluate(case) for case in cases]
    fit = Mock(wraps=deuterated.fit_deuterated_envelope)
    monkeypatch.setattr(deuterated, "fit_deuterated_envelope", fit)
    actual = [evaluate(case, series=series) for case in cases]
    assert actual == expected
    assert fit.call_count == 4
    assert actual[-1][0].apex_rt_min != actual[-2][0].apex_rt_min
