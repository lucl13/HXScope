"""Atomic review edits and project-wide undo."""

from contextlib import closing
from contextvars import ContextVar
import hashlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

_KEYS = {
    "peptides": ("peptide_id",),
    "measurements": ("peptide_id", "file_id"),
    "ms_files": ("file_id",),
    "project_meta": ("key",),
    "override_history": ("id",),
}


def backup(folder: Path, *, prune: bool = True):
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
    if prune:
        prune_backups(folder)


def prune_backups(folder: Path) -> None:
    for old in sorted((folder / ".hxscope-backups").glob("review-????-??-??.sqlite"))[:-3]:
        old.unlink(missing_ok=True)


def ensure_history(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS review_edits(
        id INTEGER PRIMARY KEY, label TEXT, created TEXT, changes TEXT, applied INTEGER
    )""")


# Propagated only through the in-process MCP client, never from HTTP headers.
ai_edit = ContextVar("ai_edit", default=None)


def version(conn, pid):
    """Fingerprint all fit inputs and sibling rows within a SQLite snapshot."""
    h = hashlib.sha256()
    for sql, args in (
        ("SELECT * FROM peptides WHERE peptide_id=?", (pid,)),
        ("SELECT * FROM measurements WHERE peptide_id=? ORDER BY file_id", (pid,)),
        ("SELECT * FROM ms_files ORDER BY file_id", ()),
        ("SELECT * FROM project_meta WHERE key IN ('config','analysis_config','source_type')", ()),
    ):
        for row in conn.execute(sql, args):
            h.update(json.dumps(list(row)).encode())
    return h.hexdigest()


def _peptide_label(row) -> str:
    seq = str(row["sequence"] or "")
    if len(seq) > 15:
        seq = f"{seq[:6]}...{seq[-6:]}"
    start, end = row["start_pos"], row["end_pos"]
    base = f"{start}–{end} {seq}" if start is not None and end is not None else seq
    charge = row["charge"]
    return f"{base} (+{charge})" if charge is not None else base


def _table_cols(conn, table: str, cache: dict[str, list[str]]) -> list[str]:
    if table not in cache:
        cache[table] = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
    return cache[table]


def _changes_peptide_scope(conn, changes, cols_cache: dict[str, list[str]]) -> tuple[int | None, bool]:
    """Return (single_peptide_id_or_None, revertible_for_single_peptide)."""
    if not changes:
        return None, False
    pids: set[int] = set()
    single_pep_only = True
    for table, old, new in changes:
        if table not in {"override_history", "measurements", "peptides"}:
            single_pep_only = False
            continue
        cols = _table_cols(conn, table, cols_cache)
        raw = new or old
        if not raw or "peptide_id" not in cols:
            single_pep_only = False
            continue
        pids.add(int(json.loads(raw)[cols.index("peptide_id")]))
    if len(pids) == 1:
        return next(iter(pids)), single_pep_only
    return None, False


def history_limit(conn) -> int:
    row = conn.execute("SELECT value_json FROM project_meta WHERE key='max_history'").fetchone()
    return int(row[0]) if row else 100


def history_status(conn) -> dict:
    ensure_history(conn)
    undo, redo = conn.execute("""
        SELECT EXISTS(SELECT 1 FROM review_edits WHERE applied=1),
               EXISTS(SELECT 1 FROM review_edits WHERE applied=0)
    """).fetchone()
    return {"undo": bool(undo), "redo": bool(redo), "max_history": history_limit(conn)}


def history_page(conn, actor="all", limit=None, offset=0) -> dict:
    ensure_history(conn)
    has_ai = conn.execute("SELECT 1 FROM sqlite_master WHERE name='ai_journal'").fetchone()
    source = "review_edits e"
    agent = "coalesce(e.label, '') GLOB 'AI · *'"
    fields = "NULL AS pid, NULL AS reason, NULL AS details"
    if has_ai:
        source += " LEFT JOIN ai_journal a ON a.created=e.created"
        agent = f"(a.created IS NOT NULL OR {agent})"
        fields = "a.pid, a.reason, a.details"
    result = {}
    if limit is not None:
        total, agents = conn.execute(
            f"SELECT count(*), coalesce(sum({agent}), 0) FROM {source}"
        ).fetchone()
        counts = {"all": total, "agent": agents, "human": total - agents}
        offset = min(offset, max(0, counts[actor] - 1) // limit * limit)
        result.update(counts=counts, offset=offset)
    condition = {"all": "1", "agent": agent, "human": f"NOT ({agent})"}[actor]
    rows = conn.execute(
        f"""SELECT e.id, e.label, e.created, e.changes, e.applied, {agent} AS is_agent, {fields}
            FROM {source} WHERE {condition} ORDER BY e.id DESC LIMIT ? OFFSET ?""",
        (limit if limit is not None else -1, offset),
    )
    result["entries"] = _history_entries(conn, rows)
    return result


def project_history(conn) -> list[dict]:
    return history_page(conn)["entries"]


def _history_entries(conn, rows) -> list[dict]:
    reverted_originals: set[str] = set()
    revert_created: set[str] = set()
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='review_reverts'").fetchone():
        for r in conn.execute(
            "SELECT r.created, r.original, e.applied FROM review_reverts r "
            "JOIN review_edits e USING(created)"
        ):
            revert_created.add(r["created"])
            if r["applied"] == 1:
                reverted_originals.add(r["original"])
    peptide_labels: dict[int, str] = {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='peptides'").fetchone():
        for r in conn.execute("SELECT peptide_id, sequence, charge, start_pos, end_pos FROM peptides"):
            peptide_labels[int(r["peptide_id"])] = _peptide_label(r)

    cols_cache: dict[str, list[str]] = {}
    entries: list[dict] = []
    for row in rows:
        created = row["created"]
        raw_label = str(row["label"] or "")
        actor = "agent" if row["is_agent"] else "human"
        changes = json.loads(row["changes"]) if row["changes"] else []
        inferred_pid, revertible_scope = _changes_peptide_scope(conn, changes, cols_cache)
        pid = int(row["pid"]) if row["pid"] is not None else inferred_pid
        details = json.loads(row["details"]) if row["details"] else _audit_rows(conn, changes)
        display_label = raw_label[5:] if raw_label.startswith("AI · ") else raw_label
        display_label = re.sub(
            r"\bpeptide (\d+)\b",
            lambda m: peptide_labels.get(int(m.group(1)), m.group(0)),
            display_label,
        )
        is_revert = (
            created in revert_created
            or raw_label.endswith(" · undo last override")
            or raw_label.startswith("Revert ")
        )
        reverted = created in reverted_originals
        applied = int(row["applied"])
        entries.append(
            {
                "id": int(row["id"]),
                "label": display_label,
                "created": created,
                "applied": applied,
                "actor": actor,
                "pid": pid,
                "reason": row["reason"],
                "details": details,
                "reverted": reverted,
                "is_revert": is_revert,
                "can_revert": bool(
                    applied == 1 and not reverted and not is_revert and pid is not None and revertible_scope
                ),
            }
        )
    return entries


def journal(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='ai_journal'").fetchone():
        return []
    rows = conn.execute("""SELECT a.*, r.applied FROM ai_journal a LEFT JOIN review_edits r
                           ON r.created=a.created ORDER BY a.created DESC LIMIT 100""")
    reverted = set()
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='review_reverts'").fetchone():
        reverted = {r[0] for r in conn.execute("""SELECT original FROM review_reverts
            JOIN review_edits USING(created) WHERE applied=1""")}
    entries = []
    for row in rows:
        if row["label"].endswith(" · undo last override"):
            continue
        item = dict(row)
        if item["created"] in reverted:
            item["applied"] = 0
        item["details"] = json.loads(row["details"])
        entries.append(item)
    return entries


def _audit_rows(conn, changes):
    keys = ("rt_start_min", "rt_end_min", "mobility_window", "masked_channels", "fit_mode", "confidence",
            "r2", "cosine", "snr", "uptake_da", "uptake_pct", "is_manual")
    result = []
    for table, old, new in changes:
        if not old or not new or table not in {"measurements", "peptides"}:
            continue
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        def values(raw):
            row = dict(zip(cols, json.loads(raw)))
            if table == "peptides":
                return {k: row[k] for k in ("qc_status", "reviewed")}
            m = json.loads(row["active_json"])
            return {k: m.get(k) for k in keys}
        result.append({"file_id": dict(zip(cols, json.loads(new))).get("file_id"),
                       "before": values(old), "after": values(new)})
    return result


class ReviewEdit:
    def __init__(self, conn, directory, label):
        self.conn = conn
        self.label = label
        self.changes = []
        self.reverted = None
        backup(directory)
        ensure_history(conn)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_review_applied ON review_edits(applied)")
        conn.execute("BEGIN IMMEDIATE")
        self.ai = ai_edit.get()
        if self.ai:
            ctx = self.ai
            if directory != ctx["project"] or version(conn, ctx["pid"]) != ctx["version"]:
                conn.rollback()
                raise ValueError("Project or measurement changed. Inspect and preview again.")
            self.label = ctx["label"]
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
            created = datetime.now(timezone.utc).isoformat()
            self.conn.execute("INSERT INTO review_edits(label,created,changes,applied) VALUES(?,?,?,1)",
                              (self.label, created, json.dumps(self.changes)))
            if self.reverted:
                self.conn.execute("CREATE TABLE IF NOT EXISTS review_reverts(created TEXT PRIMARY KEY, original TEXT)")
                self.conn.execute("INSERT INTO review_reverts VALUES(?,?)", (created, self.reverted))
            if self.ai:
                self.conn.execute("""CREATE TABLE IF NOT EXISTS ai_journal(
                    created TEXT PRIMARY KEY, pid INTEGER, label TEXT, reason TEXT, details TEXT)""")
                self.conn.execute("INSERT INTO ai_journal VALUES(?,?,?,?,?)", (
                    created, self.ai["pid"], self.label, self.ai["reason"],
                    json.dumps(_audit_rows(self.conn, self.changes))))
            # Prune only on a new edit so changing the limit never splits the redo chain.
            self.conn.execute(
                "DELETE FROM review_edits WHERE id <= (SELECT id FROM review_edits "
                "ORDER BY id DESC LIMIT 1 OFFSET ?)", (history_limit(self.conn),)
            )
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
    _apply(conn, changes, undo)
    conn.execute("UPDATE review_edits SET applied=? WHERE id=?", (int(not undo), entry["id"]))
    conn.commit()


def _apply(conn, changes, undo):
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


def revert_peptide(conn, pid, created=None, *, ai_only=False):
    """Restore one complete edit inside an enclosing ReviewEdit, preserving unrelated edits."""
    last = conn.execute("SELECT max(id) FROM override_history WHERE peptide_id=?", (pid,)).fetchone()[0]
    if ai_only:
        entries = journal(conn)
        item = next((e for e in entries if e["pid"] == pid and e["applied"]
                     and (not created or e["created"] == created)), None)
        if not item:
            raise ValueError("No matching AI edit available.")
        created = item["created"]
    elif created:
        reverted = set()
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='review_reverts'").fetchone():
            reverted = {r[0] for r in conn.execute(
                "SELECT original FROM review_reverts JOIN review_edits USING(created) WHERE applied=1"
            )}
        if created in reverted:
            raise ValueError("Edit has already been reverted.")
    elif last is None:
        raise ValueError("No measurement edit available.")
    sql = "SELECT created,changes FROM review_edits WHERE applied=1"
    if created:
        sql += " AND created=?"
    for row in conn.execute(sql + " ORDER BY id DESC", (created,) if created else ()):
        changes = json.loads(row["changes"])
        if not created and not any(t == "override_history" and not old and new
                                   and json.loads(new)[0] == last for t, old, new in changes):
            continue
        for table, old, new in changes:
            if table not in {"override_history", "measurements", "peptides"}:
                raise ValueError("Use project history for project-wide edits.")
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            if json.loads(new or old)[cols.index("peptide_id")] != pid:
                raise ValueError("Cannot split an edit across peptides.")
        _apply(conn, changes, True)
        return row["created"]
    raise ValueError("Complete edit unavailable. Use project history.")
