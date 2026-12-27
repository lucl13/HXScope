"""Atomic review edits and project-wide undo."""

from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile

_KEYS = {
    "peptides": ("peptide_id",),
    "measurements": ("peptide_id", "file_id"),
    "ms_files": ("file_id",),
    "project_meta": ("key",),
    "override_history": ("id",),
}


def backup(folder: Path):
    directory = folder / ".hxscope-backups"
    directory.mkdir(mode=0o700, exist_ok=True)
    today = directory / datetime.now(timezone.utc).strftime("review-%Y-%m-%d.sqlite")
    if today.exists():
        return
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        stage = Path(tmp) / "snapshot"
        with closing(sqlite3.connect(folder / "project.sqlite")) as source:
            with closing(sqlite3.connect(stage)) as target:
                source.backup(target)
        os.replace(stage, today)
    for old in sorted(directory.glob("review-????-??-??.sqlite"))[:-3]:
        old.unlink(missing_ok=True)


def ensure_history(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS review_edits(
        id INTEGER PRIMARY KEY, label TEXT, created TEXT, changes TEXT, applied INTEGER
    )""")


class ReviewEdit:
    def __init__(self, conn, directory, label):
        self.conn = conn
        self.label = label
        self.changes = []
        backup(directory)
        ensure_history(conn)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("PRAGMA recursive_triggers=ON")
        conn.create_function("row_json", -1, lambda *args: json.dumps(args, separators=(",", ":")))
        for table in _KEYS:
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            for event in ("INSERT", "UPDATE", "DELETE"):
                def row(prefix):
                    names = ",".join(f'{prefix}."{c.replace(chr(34), chr(34)*2)}"' for c in cols)
                    return "row_json(" + names + ")"
                before = row("old") if event != "INSERT" else "NULL"
                after = row("new") if event != "DELETE" else "NULL"
                conn.execute(f"""CREATE TEMP TRIGGER log_{table}_{event} AFTER {event} ON {table}
                    BEGIN SELECT record_edit('{table}', {before}, {after}); END""")
        conn.create_function("record_edit", 3, self.record)

    def record(self, table, before, after):
        if before != after:
            self.changes.append((table, before, after))

    def finish(self):
        if self.changes:
            self.conn.execute("DELETE FROM review_edits WHERE applied=0")
            self.conn.execute("INSERT INTO review_edits(label,created,changes,applied) VALUES(?,?,?,1)",
                              (self.label, datetime.now(timezone.utc).isoformat(), json.dumps(self.changes)))
            self.conn.execute("DELETE FROM review_edits WHERE id <= (SELECT max(id)-100 FROM review_edits)")
        self.conn.commit()


def move(conn, undo):
    ensure_history(conn)
    conn.execute("BEGIN IMMEDIATE")
    order = "DESC" if undo else "ASC"
    entry = conn.execute(f"SELECT id, changes FROM review_edits WHERE applied=? ORDER BY id {order} LIMIT 1",
                         (int(undo),)).fetchone()
    if not entry:
        raise ValueError("No edits available.")
    changes = json.loads(entry["changes"])
    for table, before, after in reversed(changes) if undo else changes:
        keys = _KEYS[table]
        columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        current, desired = (after, before) if undo else (before, after)
        values = json.loads(current or desired)
        ids = [values[columns.index(key)] for key in keys]
        where = " AND ".join(f"{key}=?" for key in keys)
        row = conn.execute(f"SELECT * FROM {table} WHERE {where}", ids).fetchone()
        if (list(row) if row else None) != (json.loads(current) if current else None):
            raise ValueError("Another edit changed these records. Reload the project.")
        if desired is None:
            conn.execute(f"DELETE FROM {table} WHERE {where}", ids)
        elif current is None:
            placeholders = ",".join("?" for _ in columns)
            conn.execute(f"INSERT INTO {table} VALUES ({placeholders})", json.loads(desired))
        else:
            fields = ",".join('"' + col.replace('"', '""') + '"=?' for col in columns)
            conn.execute(f"UPDATE {table} SET {fields} WHERE {where}", json.loads(desired) + ids)
    conn.execute("UPDATE review_edits SET applied=? WHERE id=?", (int(not undo), entry["id"]))
    conn.commit()
