"""Server-side active project session manager for FastAPI."""

from __future__ import annotations

import os
import sqlite3
import stat
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Optional

from hxscope.storage.project_db import ProjectDB
from hxscope.storage.slice_store import SliceStore


BACKEND_ID = uuid.uuid4().hex


class ProjectBusyError(Exception):
    def __init__(self, path: Path, owner: bytes):
        super().__init__(f"This project is already open in another session. {path}")
        self.owner = owner.decode("ascii") if len(owner) == 32 and all(
            c in b"0123456789abcdef" for c in owner
        ) else None


def _claim(path: Path):
    import fcntl

    fd = os.open(path / ".hxscope-review.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    handle = os.fdopen(fd, "r+b")
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Invalid HXScope review lock.")
        for attempt in range(5):
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                # The owner ID is only meaningful while the lock is held.
                os.pwrite(fd, BACKEND_ID.encode("ascii"), 0)
                return handle
            except BlockingIOError:
                if attempt == 4:
                    raise ProjectBusyError(path, os.pread(fd, 32, 0))
                time.sleep(0.1)
    except BaseException:
        handle.close()
        raise


class ProjectSession:
    """Tracks the currently open `.hdxproj` bundle and caches its slice index."""

    def __init__(self, project_dir: Optional[str | Path] = None) -> None:
        self._claim = None
        self._project_dir: Optional[Path] = None
        self._slice_store: Optional[SliceStore] = None
        if project_dir is not None:
            self.open(project_dir)

    @property
    def project_dir(self) -> Optional[Path]:
        return self._project_dir

    @property
    def slice_store(self) -> Optional[SliceStore]:
        return self._slice_store

    def open(self, project_dir: str | Path, previous: Optional[ProjectSession] = None) -> Path:
        p = Path(project_dir).resolve()
        db_file = p / "project.sqlite"
        if not p.is_dir() or not db_file.exists():
            raise FileNotFoundError(
                f"Valid .hdxproj directory not found (missing project.sqlite): {p}"
            )
        owner = previous or self
        claim = None
        if os.environ.get("HXSCOPE_DESKTOP_SESSION") == "1":
            claim = owner._claim if owner.project_dir == p else _claim(p)
        with closing(sqlite3.connect(db_file.as_uri() + "?mode=ro", uri=True)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"project_meta", "peptides", "ms_files", "measurements"} <= tables:
                raise ValueError("Incomplete HX-MS database.")
            expected = {fid: set() for (fid,) in db.execute("SELECT file_id FROM ms_files")}
            for fid, pid in db.execute("SELECT file_id, peptide_id FROM measurements"):
                expected.setdefault(fid, set()).add(pid)
        store = SliceStore(p)
        for fid, peptides in expected.items():
            store.validate(fid, peptides)
        self._claim = claim
        self._project_dir = p
        self._slice_store = store
        return p

    def require_open(self) -> tuple[Path, SliceStore]:
        if self._project_dir is None or self._slice_store is None:
            raise RuntimeError("No .hdxproj project is currently open.")
        return self._project_dir, self._slice_store

    def open_db(self, edit: str = "") -> ProjectDB:
        proj_dir, _ = self.require_open()
        return ProjectDB(proj_dir, edit)
