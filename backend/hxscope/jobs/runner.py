"""Thread-based background build job runner with live progress snapshots."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Literal, Optional

JobStatus = Literal["queued", "running", "completed", "failed"]


@dataclass
class JobState:
    job_id: str
    name: str = "HX-MS project"
    status: JobStatus = "queued"
    stage: str = "queued"
    current: int = 0
    total: int = 1
    message: str = "Queued"
    logs: list[str] = field(default_factory=list)
    result: Optional[dict] = None
    error: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "name": self.name,
            "status": self.status,
            "stage": self.stage,
            "current": self.current,
            "total": self.total,
            "message": self.message,
            "logs": list(self.logs[-60:]),
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class JobManager:
    """Tracks asynchronous background project indexing jobs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, JobState] = {}

    def submit(
        self,
        worker_fn: Callable[[Callable[[str, int, int, str], None]], dict],
        name: str = "HX-MS project",
    ) -> JobState:
        job_id = uuid.uuid4().hex[:12]
        state = JobState(job_id=job_id, name=name, status="running", stage="starting", message="Starting build")
        with self._lock:
            self._jobs[job_id] = state

        def on_progress(stage: str, cur: int, tot: int, msg: str) -> None:
            with self._lock:
                state.stage = stage
                state.current = cur
                state.total = max(1, tot)
                state.message = msg
                state.logs.append(f"[{stage} {cur}/{max(1, tot)}] {msg}")
                state.updated_at = datetime.now(timezone.utc).isoformat()

        def run() -> None:
            try:
                res = worker_fn(on_progress)
                with self._lock:
                    state.status = "completed"
                    state.stage = "done"
                    state.current = state.total
                    state.message = "Project build complete"
                    state.result = res
                    state.updated_at = datetime.now(timezone.utc).isoformat()
            except Exception as exc:
                with self._lock:
                    state.status = "failed"
                    state.error = str(exc)
                    state.message = f"Build failed: {exc}"
                    state.logs.append(f"[error] {exc}")
                    state.updated_at = datetime.now(timezone.utc).isoformat()

        thread = threading.Thread(target=run, daemon=True, name=f"openhde-job-{job_id}")
        thread.start()
        return state

    def recent(self) -> list[dict]:
        with self._lock:
            return [job.to_dict() for job in reversed(list(self._jobs.values())[-30:])]

    def busy(self) -> bool:
        with self._lock:
            return any(job.status in ("queued", "running") for job in self._jobs.values())

    def get(self, job_id: str) -> Optional[dict]:
        with self._lock:
            st = self._jobs.get(job_id)
            return st.to_dict() if st is not None else None
