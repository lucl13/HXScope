"""Server-side active project session manager for FastAPI."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import time
import uuid
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Optional

from hxscope.storage.project_db import ProjectDB
from hxscope.storage.reextract import recover_reextraction
from hxscope.storage.slice_store import (
    DEFAULT_SLICE_CACHE_MB,
    MAX_SLICE_CACHE_MB,
    MIN_SLICE_CACHE_MB,
    SliceStore,
)


BACKEND_ID = uuid.uuid4().hex


class ProjectBusyError(Exception):
    def __init__(self, path: Path, owner: bytes):
        super().__init__(f"This project is already open in another session. {path}")
        self.owner = owner.decode("ascii") if len(owner) == 32 and all(
            c in b"0123456789abcdef" for c in owner
        ) else None


def _lock_writer(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        # Leave the owner ID readable while the next byte is locked.
        os.lseek(fd, 32, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _claim(path: Path):
    lock = path / ".hxscope-review.lock"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    if lock.is_symlink():
        raise ValueError("Invalid HXScope review lock.")
    fd = os.open(lock, flags, 0o600)
    handle = os.fdopen(fd, "r+b", buffering=0)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not os.path.samestat(info, lock.lstat()):
            raise ValueError("Invalid HXScope review lock.")
        for attempt in range(5):
            try:
                _lock_writer(fd)
            except (BlockingIOError, PermissionError):
                if attempt == 4:
                    handle.seek(0)
                    raise ProjectBusyError(path, handle.read(32))
                time.sleep(0.1)
            else:
                handle.seek(0)
                handle.write(BACKEND_ID.encode("ascii"))
                return handle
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
        with ExitStack() as stack:
            claim = None
            if os.environ.get("HXSCOPE_DESKTOP_SESSION") == "1":
                claim = owner._claim if owner.project_dir == p else stack.enter_context(_claim(p))
            recover_reextraction(p)
            with closing(sqlite3.connect(db_file.as_uri() + "?mode=ro", uri=True)) as db:
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"project_meta", "peptides", "ms_files", "measurements"} <= tables:
                    raise ValueError("Incomplete HX-MS database.")
                expected = {fid: set() for (fid,) in db.execute("SELECT file_id FROM ms_files")}
                for fid, pid in db.execute("SELECT file_id, peptide_id FROM measurements"):
                    expected.setdefault(fid, set()).add(pid)
                cache_mb = DEFAULT_SLICE_CACHE_MB
                cols = {r[1] for r in db.execute("PRAGMA table_info(project_meta)").fetchall()}
                if "value_json" in cols:
                    row = db.execute(
                        "SELECT value_json FROM project_meta WHERE key = 'slice_cache_mb'"
                    ).fetchone()
                    if row is not None and row[0]:
                        try:
                            parsed = json.loads(row[0])
                            if isinstance(parsed, int) and not isinstance(parsed, bool):
                                cache_mb = max(MIN_SLICE_CACHE_MB, min(MAX_SLICE_CACHE_MB, parsed))
                        except (ValueError, TypeError):
                            pass
            store = SliceStore(p, max_active_bytes=cache_mb * 1024 * 1024)
            store.validate_files(expected)
            stack.pop_all()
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

    def invalidate_slice_cache(self, file_id: Optional[int] = None) -> None:
        if self._slice_store is None:
            return
        self._slice_store.invalidate_file(file_id)

    def set_slice_cache_mb(self, cache_mb: int) -> dict[str, int]:
        _, store = self.require_open()
        clamped = max(MIN_SLICE_CACHE_MB, min(MAX_SLICE_CACHE_MB, int(cache_mb)))
        store.set_active_cache_bytes(clamped * 1024 * 1024)
        return store.cache_stats()
