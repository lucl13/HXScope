"""Project-local PFNet reuse and fresh MCP outlier rankings."""

import gc
from unittest.mock import Mock
from weakref import ref

import pytest

from hxscope.api.state import ProjectSession
from hxscope.demo import create_demo_project
from hxscope.mcp import workflow
from hxscope.storage.slice_store import SliceStore


@pytest.fixture
def session(tmp_path):
    project = tmp_path / "review.hdxproj"
    create_demo_project(project)
    session = ProjectSession(project)
    with session.open_db() as db:
        seq = db.get_meta("protein_sequence")
        db.set_meta("pfnet_result", {
            "protein_sequence": seq, "log_kex": [-2.2] * len(seq), "seq_mask": [False] * len(seq),
        })
    return session


def _scan(session, **opts):
    return workflow.find_outliers(session, workflow.Outliers(top_n=200, max_ae=0.0001, **opts))


def test_parallel_cold_scan_matches_serial_without_switching_selection(session, monkeypatch):
    with session.open_db() as db:
        pid = db.list_peptides()[0].peptide_id
        fids = [f.file_id for f in db.list_files()]
    store = session.slice_store
    active = store.read_peptide_across_files(pid, fids)
    monkeypatch.setattr(workflow.os, "process_cpu_count", lambda: 4, raising=False)
    parallel = _scan(session)
    assert all(store.read_slice(fid, pid) is item for fid, item in active.items())
    monkeypatch.setattr(workflow.os, "process_cpu_count", lambda: 1)
    assert parallel == _scan(ProjectSession(session.project_dir))


def test_ae_reuse_reranks_and_refreshes_only_edited_peptide(session, monkeypatch):
    compute = Mock(wraps=workflow.compute_peptide_pfnet_ae_summary)
    monkeypatch.setattr(workflow, "compute_peptide_pfnet_ae_summary", compute)
    read = Mock(wraps=session.slice_store.read_slice)
    monkeypatch.setattr(session.slice_store, "read_slice", read)
    original = _scan(session)
    assert original["has_pfnet"] and original["outliers"]
    assert compute.call_count == 6
    assert read.called
    read.reset_mock()
    compute.reset_mock()
    assert _scan(session) == original
    assert _scan(session, min_r2=1)["outliers"] != original["outliers"]
    assert not compute.called and not read.called

    row = original["outliers"][0]
    with session.open_db() as db:
        m = db.get_measurement(row["peptide_id"], row["file_id"])
        m.masked_channels = [0, 1]
        db.apply_manual_override(m)
    edited = _scan(session)
    assert compute.call_count == 1 and compute.call_args.args[0].peptide_id == m.peptide_id
    assert {call.args[1] for call in read.call_args_list} == {m.peptide_id}
    assert edited != original
    assert edited == _scan(ProjectSession(session.project_dir))


def test_ae_invalidates_on_metadata_or_archive_change(session, monkeypatch):
    compute = Mock(wraps=workflow.compute_peptide_pfnet_ae_summary)
    monkeypatch.setattr(workflow, "compute_peptide_pfnet_ae_summary", compute)
    original = _scan(session)
    with session.open_db() as db:
        pf = db.get_meta("pfnet_result")
        pf["log_kex"] = [-3.0] * len(pf["log_kex"])
        db.set_meta("pfnet_result", pf)
    compute.reset_mock()
    assert _scan(session) != original
    assert compute.call_count == 6
    with session.open_db() as db:
        config = db.load_config()
        config.nterm_fast_exchange += 1
        db.save_config(config)
    compute.reset_mock()
    _scan(session)
    assert compute.call_count == 6
    with session.open_db() as db:
        ref_run = next(f for f in db.list_files() if f.role == "reference")
        db.update_file_metadata(
            ref_run.file_id, role="reference", state=ref_run.state, timepoint_sec=0.0,
            replicate=ref_run.replicate, reference_group="alternative",
        )
    compute.reset_mock()
    before = _scan(session)
    assert compute.call_count == 6
    other = SliceStore(session.project_dir)
    data = other.read_all_file_slices(ref_run.file_id)
    other.write_file_slices(ref_run.file_id, data)
    compute.reset_mock()
    assert _scan(session) == before and compute.call_count == 6


def test_ae_discards_partial_pass_and_releases_closed_projects(session, monkeypatch):
    original = workflow.compute_peptide_pfnet_ae_summary
    store = session.slice_store
    revision = store.archive_revision
    changed = False

    def alter(*args, **kwargs):
        nonlocal changed
        changed = True
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(store, "archive_revision", lambda fid: revision(fid) + (changed,))
        patch.setattr(workflow, "compute_peptide_pfnet_ae_summary", alter)
        with pytest.raises(ValueError, match="changed"):
            _scan(session)
        assert store not in workflow._ae_cache

    monkeypatch.setattr(workflow, "_AE_ROW_LIMIT", 1)
    expected = _scan(session)
    assert not workflow._ae_cache[store]
    old = ref(store)
    del revision, store
    session.open(session.project_dir)
    gc.collect()
    assert old() is None
    assert _scan(session) == expected
