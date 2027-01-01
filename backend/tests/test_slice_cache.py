"""Archive validation, active selection lifetime and revision checks."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from weakref import ref

import numpy as np
import pytest

from hxscope.api.state import ProjectSession
from hxscope.storage import slice_store
from hxscope.storage.slice_store import SliceArchiveError, SliceStore
from tests.test_rt_extension import _make_slice


def _archives(path, ids=(1, 2, 3)):
    store = SliceStore(path)
    for fid in ids:
        store.write_file_slices(fid, {
            pid: _make_slice([1, 2], file_id=fid, peptide_id=pid, with_profile=pid == 1)
            for pid in (1, 2)
        })
    return store


@pytest.mark.parametrize("cores", [1, 8])
def test_validation_and_reads_keep_order_and_validate_all_blocks(tmp_path, monkeypatch, cores):
    monkeypatch.setattr(slice_store.os, "process_cpu_count", lambda: cores, raising=False)
    ids = [4, 2, 1, 5, 3]
    store = _archives(tmp_path, ids)
    expected = {fid: {1} for fid in ids}
    store.validate_files(expected)
    assert list(store._index_cache) == ids
    assert list(store.read_peptide_across_files(1, ids)) == ids
    assert store.read_peptide_across_files(3, ids) == {}

    path = store._file_path(2)
    start, size = store._index_cache[2][2]
    with path.open("r+b") as fh:
        fh.seek(start)
        fh.write(bytes(size))
    store.delete_file_slices(1)
    fresh = SliceStore(tmp_path)
    with pytest.raises(SliceArchiveError, match="file_0002"):
        fresh.validate_files(expected)
    assert fresh._index_cache == {}


def test_windows_archive_versions_use_consistent_timestamps(tmp_path, monkeypatch):
    store = _archives(tmp_path, [1])
    monkeypatch.setattr(slice_store, "_WINDOWS", True)
    fstat = slice_store.os.fstat

    def handle_stat(fd):
        st = fstat(fd)
        return SimpleNamespace(
            st_dev=st.st_dev, st_ino=st.st_ino, st_size=st.st_size,
            st_mtime_ns=st.st_mtime_ns, st_ctime_ns=st.st_ctime_ns + 100,
        )

    monkeypatch.setattr(slice_store.os, "fstat", handle_stat)
    store.validate(1, {1})
    item = store.read_peptide_across_files(1, [1])[1]
    assert item._archive_revision == store.archive_revision(1)
    assert store.read_slice(1, 1) is item


@pytest.mark.parametrize("validate", [True, False])
def test_windows_rejects_archive_changes_during_decode(tmp_path, monkeypatch, validate):
    store = _archives(tmp_path, [1])
    monkeypatch.setattr(slice_store, "_WINDOWS", True)
    decode = store._decode

    def mutate(*args):
        item = decode(*args)
        with store._file_path(1).open("ab") as fh:
            fh.write(b"x")
        return item

    monkeypatch.setattr(store, "_decode", mutate)
    with pytest.raises(SliceArchiveError, match="Archive changed during"):
        if validate:
            store.validate(1, {1})
        else:
            store.read_slice(1, 1)
    assert not store._index_cache


def test_lru_cache_retains_across_peptides_and_is_read_only(tmp_path):
    store = _archives(tmp_path)
    assert store.active_cache_bytes == slice_store.DEFAULT_SLICE_CACHE_MB * 1024 * 1024
    first = store.read_peptide_across_files(1, [1, 2, 3])
    for fid, item in first.items():
        assert store.read_slice(fid, 1) is item
        for array in vars(item).values():
            if isinstance(array, np.ndarray):
                assert not array.flags.writeable
    other = store.read_slice(1, 2)
    assert other is store.read_slice(1, 2)
    assert store.read_slice(1, 1) is first[1]
    second = store.read_peptide_across_files(2, [1, 2])
    assert store.read_slice(1, 1) is first[1]
    assert store.read_slice(1, 2) is second[1]
    store.invalidate_file()
    assert store.read_slice(1, 2) is not second[1]


def test_integrals_survive_eviction_but_not_archive_changes(tmp_path):
    store = _archives(tmp_path)
    first = store.read_peptide_across_files(1, [1])[1]
    original = store.integral_cache(first, 1, 2)
    weak = ref(first)
    del first
    store.set_active_cache_bytes(0)
    assert weak() is None
    store.set_active_cache_bytes(None)
    again = store.read_peptide_across_files(1, [1])[1]
    assert store.integral_cache(again, 1, 2) is original
    assert store.integral_cache(replace(again), 1, 2) is not original
    store.set_active_cache_bytes(0)
    changed = _make_slice([1, 2], file_id=1)
    changed.channel_intensities *= 4
    SliceStore(tmp_path).write_file_slices(1, {1: changed})
    store.set_active_cache_bytes(None)
    fresh = store.read_peptide_across_files(1, [1])[1]
    np.testing.assert_array_equal(store.integral_cache(fresh, 1, 2)[0], original[0] * 4)
    store.invalidate_file()
    assert store.integral_cache(again, 1, 2) is not original


def test_decoded_budget_lru_eviction_and_oversized_slice_bypass(tmp_path, monkeypatch):
    store = _archives(tmp_path)
    sample = store.read_slice(1, 1)
    size = sum(a.nbytes for a in vars(sample).values() if isinstance(a, np.ndarray))
    store.invalidate_file()
    monkeypatch.setattr(slice_store, "_ACTIVE_BYTES", size)
    items = store.read_peptide_across_files(1, [1, 2, 3])
    assert store._active_bytes == size
    assert len(store._active) == 1
    retained_fid, retained_pid = next(iter(store._active))
    assert retained_pid == 1
    assert store.read_slice(retained_fid, 1) is items[retained_fid]
    store.invalidate_file()
    monkeypatch.setattr(slice_store, "_ACTIVE_BYTES", size - 1)
    first = store.read_peptide_across_files(1, [1])[1]
    assert store.read_slice(1, 1) is not first
    assert store._active_bytes == 0


def test_dynamic_cache_limit_evicts_and_persists_via_api(tmp_path):
    from fastapi.testclient import TestClient
    from hxscope.api.app import create_app
    from hxscope.demo import create_demo_project

    proj = tmp_path / "demo.hdxproj"
    create_demo_project(proj)
    app = create_app(project_dir=proj)
    with TestClient(app) as client:
        resp = client.get("/api/project/cache")
        assert resp.status_code == 200
        data = resp.json()
        assert data["slice_cache_mb"] == 2048
        assert data["limit_mb"] == 2048

        bad = client.put("/api/project/cache", json={"slice_cache_mb": 16})
        assert bad.status_code == 422

        upd = client.put("/api/project/cache", json={"slice_cache_mb": 512})
        assert upd.status_code == 200
        assert upd.json()["slice_cache_mb"] == 512
        assert app.state.session.slice_store.active_cache_bytes == 512 * 1024 * 1024

    reopened = ProjectSession(proj)
    assert reopened.slice_store.active_cache_bytes == 512 * 1024 * 1024


@pytest.mark.parametrize("external", [False, True])
def test_replacement_and_deletion_cannot_reuse_old_offsets_or_arrays(tmp_path, external):
    store = _archives(tmp_path)
    writer = SliceStore(tmp_path) if external else store
    store.read_peptide_across_files(2, [2])
    writer.append_peptides_to_file_slices(2, {
        1: _make_slice([1, 2, 3, 4, 5], with_profile=True),
        2: _make_slice([4, 5, 6], peptide_id=2),
    })
    np.testing.assert_array_equal(store.read_slice(2, 2).scan_rts, [4, 5, 6])
    writer.delete_file_slices(2)
    with pytest.raises(SliceArchiveError):
        store.read_slice(2, 2)


def test_invalidation_during_decode_does_not_revive_old_selection(tmp_path, monkeypatch):
    store = _archives(tmp_path)
    store.validate(2, {1})
    started, resume = Event(), Event()
    decode = store._decode

    def pause(*args):
        started.set()
        assert resume.wait(timeout=5)
        return decode(*args)

    monkeypatch.setattr(store, "_decode", pause)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(store.read_peptide_across_files, 1, [2])
        assert started.wait(timeout=5)
        store.invalidate_file(2)
        resume.set()
        first = future.result()[2]
    assert store.read_slice(2, 1) is not first


def test_failed_open_preserves_session_and_releases_new_desktop_claim(tmp_path, monkeypatch):
    monkeypatch.setenv("HXSCOPE_DESKTOP_SESSION", "1")
    for name in ("old", "new"):
        project = tmp_path / name
        project.mkdir()
        db = sqlite3.connect(project / "project.sqlite")
        try:
            db.executescript("""
                CREATE TABLE project_meta (key TEXT);
                CREATE TABLE peptides (peptide_id INTEGER);
                CREATE TABLE ms_files (file_id INTEGER);
                CREATE TABLE measurements (file_id INTEGER, peptide_id INTEGER);
                INSERT INTO ms_files VALUES (1);
                INSERT INTO measurements VALUES (1, 1);
            """)
        finally:
            db.close()
    _archives(tmp_path / "old")
    session = ProjectSession(tmp_path / "old")
    original = session.require_open()
    with pytest.raises(SliceArchiveError) as error:
        session.open(tmp_path / "new")
    assert session.require_open() == original
    _archives(tmp_path / "new")
    # Keep the exception traceback alive to detect leaked claims.
    assert error.value
    other = ProjectSession(tmp_path / "new")
    assert other.project_dir == (tmp_path / "new").resolve()
