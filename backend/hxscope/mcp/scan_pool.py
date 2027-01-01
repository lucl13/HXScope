"""Bounded, read-only QC workers owned by one MCP server."""

from __future__ import annotations

import multiprocessing as mp
import os
import threading
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from typing import Callable

from hxscope.mcp import qc

_IDLE_SECONDS = 60
MAX_WORKERS = 32


class _WorkerProgress:
    """Workers can only observe the parent's controls."""

    def __init__(self, context):
        self.ready = context.Event()
        self.stopped = context.Event()
        self.ready.set()

    def control(self, action):
        if action == "stop":
            self.stopped.set()
        if action == "pause":
            self.ready.clear()
        else:
            self.ready.set()

    def check(self, store, evaluated=False):
        if not self.ready.wait(125):
            raise ValueError("QC paused. Resume before continuing.")
        if self.stopped.is_set():
            raise ValueError("QC stopped. Start a new QC session before continuing.")


_controls: _WorkerProgress


def _init_worker(controls):
    global _controls
    _controls = controls


def _score(job):
    return qc.score_job(job, _controls, None)


class ScanPool:
    """Reuse a spawn pool across peptide scans, including unattended scans."""

    def __init__(self):
        cpu_count = getattr(os, "process_cpu_count", os.cpu_count)
        self.capacity = (min(MAX_WORKERS, cpu_count() or 1)
                         if mp.current_process().name == "MainProcess" else 1)
        self.limit = 4
        self._applied = self.limit
        self._workers = min(self.limit, self.capacity)
        self._pool = None
        self._timer = None
        self._lock = threading.RLock()

    def _open(self):
        if self._pool is not None:
            return
        try:
            ctx = mp.get_context("spawn")
            controls = _WorkerProgress(ctx)
            self._pool = ProcessPoolExecutor(
                max_workers=self._workers, mp_context=ctx,
                initializer=_init_worker, initargs=(controls,),
            )
            self._controls = controls
        except (ImportError, OSError, RuntimeError) as exc:
            raise BrokenProcessPool("Cannot initialize QC workers") from exc

    def _expire(self):
        with self._lock:
            if self._timer is threading.current_thread():
                self.close()

    def close(self):
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if self._pool is not None:
                self._controls.control("stop")
                self._pool.shutdown(wait=True, cancel_futures=True)
                self._pool = self._controls = None

    def run(self, jobs: list[qc.ScanJob], progress: qc.Progress, store,
            on_row: Callable[[qc.ScanJob], None]) -> list[dict]:
        with self._lock:
            # Resize only between scans. A paused scan must remain resumable.
            limit = self.limit
            if limit != self._applied:
                self.close()
                self._applied = limit
                self._workers = min(limit, self.capacity)
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            try:
                return self._run(jobs, progress, store, on_row)
            except BaseException:
                self.close()
                raise
            finally:
                if self._pool is not None:
                    self._timer = threading.Timer(_IDLE_SECONDS, self._expire)
                    self._timer.daemon = True
                    try:
                        self._timer.start()
                    except RuntimeError:
                        self.close()

    def _run(self, jobs, progress, store, on_row):
        results = {}
        started = 0
        progress.check(store)
        if self._workers > 1 and len(jobs) > 1:
            try:
                self._open()
                with progress.cv:
                    progress.check(store)
                    progress.worker_control = self._controls.control
                pending = {}
                while started < len(jobs) or pending:
                    progress.check(store)
                    while started < len(jobs) and len(pending) < self._workers:
                        job = jobs[started]
                        on_row(job)
                        progress.check(store)
                        started += 1
                        try:
                            task = self._pool.submit(_score, job.for_worker())
                        except (OSError, RuntimeError) as exc:
                            raise BrokenProcessPool("Cannot start QC worker") from exc
                        pending[task] = started - 1
                    done, _ = wait(pending, timeout=0.05, return_when=FIRST_COMPLETED)
                    for task in done:
                        result = task.result()
                        results[pending.pop(task)] = result
                        for _ in range(1 + len(result["candidates"])):
                            progress.check(store, evaluated=True)
            except BrokenProcessPool:
                self.close()
                self._workers = 1
            finally:
                with progress.cv:
                    progress.worker_control = None

        # Retry only unfinished rows, without duplicating focus or evaluated counts.
        for i, job in enumerate(jobs):
            if i not in results:
                progress.check(store)
                if i >= started:
                    on_row(job)
                results[i] = qc.score_job(job, progress, store)
        return [results[i] for i in range(len(jobs))]
