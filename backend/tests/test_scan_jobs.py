"""Peptide snapshot and worker parity for MCP scans."""

import pickle
from dataclasses import replace
from unittest.mock import Mock

import pytest

from hxscope.api.state import ProjectSession
from hxscope.demo import create_demo_project
from hxscope.mcp import qc


@pytest.fixture
def session(tmp_path):
    path = tmp_path / "scan.hdxproj"
    create_demo_project(path)
    return ProjectSession(path)


def test_prepare_scan_one_snapshot_and_worker_parity(session, monkeypatch):
    with session.open_db() as db:
        target = db.list_peptides()[0]
        pid = target.peptide_id
        files = db.list_files()
        ids = [f.file_id for f in reversed(files)]
        sample = next(f.file_id for f in files if f.role == "deuterated")
        row = db.get_measurement(pid, sample)
        peer = replace(target, charge=target.charge + 1, peptide_id=db.next_peptide_id())
        db.append_peptides([peer])
        db.save_auto_measurements([replace(row, peptide_id=peer.peptide_id, uptake_da=1.25)])
        db.apply_manual_override(replace(row, masked_channels=[0]))
        db.set_peptide_reviewed(pid, True)

    expected = {
        fid: qc.evaluate(session, qc.Optimize(peptide_id=pid, file_id=fid, max_candidates=5), qc.Progress())
        for fid in ids
    }
    assert expected[sample]["other_charges_da"][peer.charge] == 1.25
    assert expected[sample]["manual"] and expected[sample]["reviewed"]
    open_db = Mock(wraps=session.open_db)
    monkeypatch.setattr(session, "open_db", open_db)
    jobs = qc.prepare_scan(session, pid, ids, 5)
    assert [job.params.file_id for job in jobs] == ids
    assert len({job.token for job in jobs}) == 1
    for job in jobs:
        worker = pickle.loads(pickle.dumps(job.for_worker()))
        assert len(worker.slc.raw_offsets) == len(worker.slc.raw_mz) == len(worker.slc.raw_intensity) == 0
        assert qc.score_job(worker, qc.Progress(), None) == expected[job.params.file_id]
    open_db.assert_called_once()

    selected = qc.prepare_scan(session, pid, [sample], 5)
    assert qc.score_job(selected[0], qc.Progress(), None) == expected[sample]


def test_prepared_job_keeps_old_version_after_edit(session):
    with session.open_db() as db:
        pid = db.list_peptides()[0].peptide_id
        fid = db.list_files()[0].file_id
    original, = qc.prepare_scan(session, pid, [fid])
    with session.open_db() as db:
        db.set_peptide_reviewed(pid, True)
    updated, = qc.prepare_scan(session, pid, [fid])
    assert original.token != updated.token
    result = qc.score_job(original, qc.Progress(), None)
    assert result["version"] == original.token
    assert not result["reviewed"] and updated.target.reviewed


def test_prepare_scan_rejects_invalid_or_missing_rows(session, monkeypatch):
    with session.open_db() as db:
        pid = db.list_peptides()[0].peptide_id
        fid = db.list_files()[0].file_id
    for ids in ([], [fid, fid], [fid, -1]):
        with pytest.raises(ValueError):
            qc.prepare_scan(session, pid, ids)
    monkeypatch.setattr(session.slice_store, "read_peptide_across_files", lambda *args: {})
    with pytest.raises(ValueError, match="No usable scan range"):
        qc.prepare_scan(session, pid, [fid])


def test_scan_cache_checks_peer_charge_and_limits_memory(session):
    with session.open_db() as db:
        pid = db.list_peptides()[0].peptide_id
        ids = [f.file_id for f in db.list_files()[:2]]
    jobs = qc.prepare_scan(session, pid, ids, 4)
    store = session.slice_store
    revisions = {fid: store.archive_revision(fid) for fid in ids}
    cache = qc.ScanCache(max_bytes=10)
    key = cache.key(store, jobs, revisions)
    reverse = cache.key(store, jobs[::-1], revisions)
    changed = cache.key(store, [replace(jobs[0], charges={9: 1.23}), jobs[1]], revisions)
    assert len({key, reverse, changed}) == 3
    cache.put(key, [123])
    cache.put(reverse, [456])
    cache.get(key).clear()
    cache.put(changed, [789])
    assert cache.get(reverse) is None and cache.get(key) == [123]
    cache.put(reverse, list(range(10)))
    assert cache.get(reverse) is None and cache.get(changed) == [789]
