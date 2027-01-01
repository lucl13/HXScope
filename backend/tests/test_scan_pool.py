"""Parallel and serial scan orchestration on a disposable demo."""

from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from threading import Event

import pytest

from hxscope.api.state import ProjectSession
from hxscope.demo import create_demo_project
from hxscope.mcp import qc, scan_pool


@pytest.fixture
def scan(tmp_path):
    path = tmp_path / "scan.hdxproj"
    create_demo_project(path)
    session = ProjectSession(path)
    with session.open_db() as db:
        pid = db.list_peptides()[0].peptide_id
        ids = [m.file_id for m in db.get_peptide_measurements(pid)]
    jobs = qc.prepare_scan(session, pid, ids[::-1], max_candidates=5)
    store = session.slice_store
    expected = [qc.score_job(job, qc.Progress(), store) for job in jobs]
    progress = qc.Progress()
    progress.start(len(jobs), store)
    focused = []

    def focus(job):
        focused.append(job.params.file_id)
        progress.check(store, row=(pid, job.params.file_id))

    pool = scan_pool.ScanPool()
    pool._workers = 2
    try:
        yield pool, jobs, progress, store, focus, focused, expected
    finally:
        pool.close()


def test_spawned_scan_reuses_workers_and_preserves_order(scan, monkeypatch):
    pool, jobs, progress, store, focus, focused, expected = scan
    assert pool.run(jobs[:1], progress, store, focus) == expected[:1]
    assert pool._pool is None
    assert pool.run(jobs[1:3], progress, store, focus) == expected[1:3]
    executor = pool._pool
    assert executor is not None
    monkeypatch.setattr(scan_pool, "_IDLE_SECONDS", 0.1)
    assert pool.run(jobs[3:], progress, store, focus) == expected[3:]
    assert pool._pool is executor
    timer = pool._timer
    assert focused == [job.params.file_id for job in jobs]
    assert progress.data["current"] == len(jobs)
    assert progress.data["evaluated"] == sum(1 + len(r["candidates"]) for r in expected)
    assert progress.worker_control is None
    timer.join(10)
    assert pool._pool is None and pool._timer is None


def test_pause_resume_and_stop_before_worker_completion(scan):
    pool, jobs, progress, store, focus, focused, expected = scan
    paused = Event()

    def pause(job):
        focus(job)
        if job is jobs[1]:
            progress.control("pause")
            paused.set()

    with ThreadPoolExecutor(1) as executor:
        task = executor.submit(pool.run, jobs, progress, store, pause)
        assert paused.wait(5)
        assert not pool._controls.ready.is_set()
        assert not task.done() and not progress.data["evaluated"]
        progress.control("resume")
        assert task.result(timeout=30) == expected
        paused.clear()
        task = executor.submit(pool.run, jobs, progress, store, pause)
        assert paused.wait(5)
        progress.control("stop")
        with pytest.raises(ValueError, match="QC stopped"):
            task.result(timeout=10)
        assert progress.data["evaluated"] == sum(1 + len(r["candidates"]) for r in expected)
        assert pool._pool is None and progress.worker_control is None


def test_broken_pool_retries_only_unreported_rows(scan, monkeypatch):
    pool, jobs, progress, store, focus, focused, expected = scan

    class Broken:
        def __init__(self, **kwargs):
            self.first = True

        def submit(self, fn, job):
            future = Future()
            if self.first:
                future.set_result(expected[0])
                self.first = False
            elif job.params == jobs[2].params:
                raise BrokenProcessPool()
            return future

        def shutdown(self, **kwargs):
            pass

    monkeypatch.setattr(scan_pool, "ProcessPoolExecutor", Broken)
    assert pool.run(jobs, progress, store, focus) == expected
    assert focused == [job.params.file_id for job in jobs]
    assert progress.data["evaluated"] == sum(1 + len(r["candidates"]) for r in expected)
    assert pool._pool is None and progress.worker_control is None


def test_spawn_unavailable_uses_serial_scoring(scan, monkeypatch):
    pool, jobs, progress, store, focus, focused, expected = scan

    def unavailable(**kwargs):
        raise OSError("Semaphore not available")

    monkeypatch.setattr(scan_pool, "ProcessPoolExecutor", unavailable)
    assert pool.run(jobs, progress, store, focus) == expected
    assert pool._pool is None
    assert focused == [job.params.file_id for job in jobs]


@pytest.mark.parametrize("cpus, expected", [(None, 1), (1, 1), (3, 3), (16, 4)])
def test_process_budget_respects_available_cpus(monkeypatch, cpus, expected):
    monkeypatch.setattr(scan_pool.os, "process_cpu_count", lambda: cpus, raising=False)
    assert scan_pool.ScanPool()._workers == expected
