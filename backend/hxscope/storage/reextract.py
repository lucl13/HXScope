"""Coordinate raw archive replacement with a SQLite transaction."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import uuid
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

from hxscope.storage.history import prune_backups
from hxscope.storage.slice_store import SliceStore

if TYPE_CHECKING:
    from hxscope.storage.project_db import ProjectDB


_PENDING = ".hxscope-reextract"
_GENERATION = "slice_generation"


def _check_paths(*paths: Path) -> None:
    for path in paths:
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError(f"Invalid re-extraction path: {path}")


def _discard(stage: Path) -> None:
    try:
        shutil.rmtree(stage)
        stage.parent.rmdir()
    except OSError:
        # An interrupted cleanup is retried on the next writable open.
        pass


def _restore(stage: Path, live: Path) -> None:
    previous = stage / "previous"
    _check_paths(previous, live)
    if not previous.exists():
        return
    saved = list(previous.iterdir())
    for entry in saved:
        _check_paths(entry)
        if not re.fullmatch(r"file_[0-9]+\.(slices|missing)", entry.name) or not entry.is_file():
            raise ValueError("Invalid re-extraction archive.")
    for entry in saved:
        current = live / entry.with_suffix(".slices").name
        if entry.suffix == ".missing":
            current.unlink(missing_ok=True)
        else:
            os.replace(entry, current)


def _stages(pending: Path) -> list[Path]:
    if not pending.exists():
        return []
    stages = list(pending.iterdir())
    for stage in stages:
        _check_paths(stage)
        if not re.fullmatch("[a-f0-9]{32}", stage.name) or not stage.is_dir():
            raise ValueError("Invalid re-extraction stage.")
    return stages


def _committed(conn: sqlite3.Connection, stage: Path) -> bool:
    return conn.execute(
        "SELECT 1 FROM project_meta WHERE key=? AND json_extract(value_json, '$')=?",
        (_GENERATION, stage.name),
    ).fetchone() is not None


def recover_reextraction(project: Path) -> None:
    """Resolve interrupted publication before readers can see mixed generations."""
    pending = project / _PENDING
    if not pending.is_dir():
        return
    database = project / "project.sqlite"
    _check_paths(pending, database)
    db = database.resolve().as_uri()
    try:
        with closing(sqlite3.connect(db + "?mode=rw", uri=True, timeout=0)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for stage in _stages(pending):
                if not _committed(conn, stage):
                    _restore(stage, project / "slices")
                _discard(stage)
                if stage.exists():
                    raise OSError(f"Cannot clean up interrupted re-extraction: {stage}")
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN):
            raise
        # Read-only bundles and active jobs may still have a consistent live generation.
        with closing(sqlite3.connect(db + "?mode=ro", uri=True)) as conn:
            for stage in _stages(pending):
                if (stage / "previous").exists() and not _committed(conn, stage):
                    raise


def _publish(stage: Path, live: Path) -> None:
    previous = stage / "previous"
    _check_paths(live)
    previous.mkdir()
    live.mkdir(exist_ok=True)
    for fresh in sorted((stage / "slices").iterdir()):
        current = live / fresh.name
        _check_paths(current, fresh)
        if not re.fullmatch(r"file_[0-9]+\.slices", fresh.name) or not fresh.is_file():
            raise ValueError("Invalid staged archive.")
        if current.exists():
            os.replace(current, previous / current.name)
        else:
            (previous / fresh.with_suffix(".missing").name).touch()
        os.replace(fresh, current)


@contextmanager
def stage_reextraction(db: ProjectDB):
    """Stage fresh archives only. SQLite's generation key decides crash recovery."""
    project = db.project_dir
    stage = project / _PENDING / uuid.uuid4().hex
    _check_paths(stage.parent, db.db_path, project / "slices", project / ".hxscope-backups")
    try:
        with db.transaction():
            if _stages(stage.parent):
                raise RuntimeError("Another re-extraction is pending.")
            stage.mkdir(mode=0o700, parents=True)
            store = SliceStore(stage)
            yield store
            expected = {f.file_id: set() for f in db.list_files()}
            for fid, pid in db.conn.execute("SELECT file_id, peptide_id FROM measurements"):
                expected[fid].add(pid)
            store.validate_files(expected)
            db.set_meta(_GENERATION, stage.name)
            _publish(stage, project / "slices")
            db.clear_review_edits()
    except BaseException:
        if stage.exists():
            recover_reextraction(project)
        raise
    _discard(stage)
    with suppress(OSError):
        prune_backups(project)
