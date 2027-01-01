"""Raw re-extraction commits settings, results and validated archives together."""

import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from hxscope.api.state import ProjectSession
from hxscope.pipeline import recalculate_project
from hxscope.storage.project_db import ProjectDB
from hxscope.storage.slice_store import SliceArchiveError
from tests.test_project_management import _make_base_project


@pytest.fixture
def edited_project(tmp_path):
    project, paths = _make_base_project(tmp_path)
    with ProjectDB(project, edit="Review") as db:
        target = db.list_peptides()[0]
        fid = next(f.file_id for f in db.list_files() if f.role == "deuterated")
        row = db.get_measurement(target.peptide_id, fid)
        row.masked_channels = [11]
        db.apply_manual_override(row, action="review")
        db.set_peptide_reviewed(target.peptide_id, True)
    shutil.copyfile(paths["d30_repl"], paths["d30"])
    return project


def _snapshot(project):
    with closing(sqlite3.connect(project / "project.sqlite")) as conn:
        sql = list(conn.iterdump())
    return sql, {p.name: p.read_bytes() for p in (project / "slices").iterdir()}


def _settings(db):
    cfg = db.load_config()
    cfg.ppm_tolerance = 8.0
    db.save_config(cfg)


@pytest.mark.parametrize("raw", [False, True])
def test_cancellation_preserves_database_history_and_archives(edited_project, raw):
    project = edited_project
    before = _snapshot(project)

    def cancel(stage, current, total, message):
        if current == 2:
            assert _snapshot(project) == before
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        recalculate_project(project, reextract_raw=raw, preserve_manual=False,
                            apply_settings=_settings, progress_callback=cancel)
    assert _snapshot(project) == before
    assert not (project / ".hxscope-reextract").exists()


def test_corrupt_staged_archive_cannot_be_published(edited_project):
    project = edited_project
    before = _snapshot(project)

    def corrupt(stage, current, total, message):
        if stage == "publishing":
            next((project / ".hxscope-reextract").glob("*/slices/*.slices")).write_bytes(b"broken")

    with pytest.raises(SliceArchiveError):
        recalculate_project(project, reextract_raw=True, progress_callback=corrupt)
    assert _snapshot(project) == before
    assert not (project / ".hxscope-reextract").exists()


def test_archive_publish_failure_restores_already_replaced_files(edited_project, monkeypatch):
    project = edited_project
    before = _snapshot(project)
    replace = os.replace
    attempts = []

    def fail_second(source, destination):
        if Path(source).parent.name == "slices" and Path(destination).parent == project / "slices":
            attempts.append(source)
            if len(attempts) == 2:
                raise OSError("Out of space")
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_second)
    with pytest.raises(OSError, match="Out of space"):
        recalculate_project(project, reextract_raw=True, apply_settings=_settings)
    assert len(attempts) == 2
    assert _snapshot(project) == before
    assert not (project / ".hxscope-reextract").exists()


def test_sqlite_commit_failure_restores_published_archives(edited_project):
    project = edited_project
    backups = project / ".hxscope-backups"
    for path in backups.glob("*.sqlite"):
        path.unlink()
    for day in (1, 2, 3):
        (backups / f"review-2020-01-0{day}.sqlite").touch()
    before = _snapshot(project)

    def configure(db):
        _settings(db)

        def deny_commit(action, arg, *_):
            if action == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.conn.set_authorizer(deny_commit)

    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        recalculate_project(project, reextract_raw=True, apply_settings=configure)
    assert _snapshot(project) == before
    assert not (project / ".hxscope-reextract").exists()
    assert len(list(backups.glob("review-2020-*.sqlite"))) == 3
    with closing(sqlite3.connect(max(backups.glob("*.sqlite")))) as conn:
        assert list(conn.iterdump()) == before[0]


@pytest.mark.parametrize("committed", [False, True])
def test_project_open_recovers_after_process_exit(edited_project, committed):
    project = edited_project
    before = _snapshot(project)
    script = """
import os
import sys
from hxscope.pipeline import recalculate_project
from hxscope.storage import reextract

publish = reextract._publish
def interrupt(*args):
    if sys.argv[2] == "before":
        publish(*args)
    os._exit(42)

if sys.argv[2] == "before":
    reextract._publish = interrupt
else:
    reextract._discard = interrupt
recalculate_project(sys.argv[1], reextract_raw=True, max_workers=1)
"""
    child = subprocess.run(
        [sys.executable, "-c", script, str(project), "after" if committed else "before"],
        cwd=Path(__file__).resolve().parents[1], timeout=60,
    )
    assert child.returncode == 42
    assert (project / ".hxscope-reextract").exists()
    session = ProjectSession(project)
    assert not (project / ".hxscope-reextract").exists()
    after = _snapshot(project)
    if committed:
        assert after[1] != before[1]
        with session.open_db() as db:
            assert db.list_peptides()[0].reviewed
            assert sum(db.manual_counts_by_file().values()) == 1
            assert db.conn.execute("SELECT count(*) FROM review_edits").fetchone()[0] == 0
    else:
        assert after == before


def test_symlinked_recovery_cannot_replace_external_data(edited_project, tmp_path):
    project = edited_project
    outside = tmp_path / "outside"
    outside.mkdir()
    archive = outside / "file_0001.slices"
    archive.write_bytes(b"external")
    stage = project / ".hxscope-reextract" / ("a" * 32)
    stage.mkdir(parents=True)
    try:
        (stage / "previous").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks unavailable")
    with pytest.raises(ValueError, match="Invalid re-extraction path"):
        ProjectSession(project)
    assert archive.read_bytes() == b"external"


def test_cleanup_failure_keeps_commit_and_retries_on_reopen(edited_project, monkeypatch):
    project = edited_project
    before = _snapshot(project)
    clean = shutil.rmtree

    def busy(path, *args, **kwargs):
        if Path(path).parent.name == ".hxscope-reextract":
            raise PermissionError("Sharing violation")
        return clean(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", busy)
        recalculate_project(project, reextract_raw=True, apply_settings=_settings)
    assert (project / ".hxscope-reextract").exists()
    current = _snapshot(project)
    assert current[1] != before[1]
    with ProjectDB(project) as db:
        assert db.load_config().ppm_tolerance == 8
    assert not (project / ".hxscope-reextract").exists()
    assert _snapshot(project) == current
