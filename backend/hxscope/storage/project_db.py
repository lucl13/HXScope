"""SQLite storage repository for .hdxproj metadata, results, manual locks, and audit history."""

from __future__ import annotations

import csv
import dataclasses
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple, Optional, Sequence

from hxscope.core.uptake import normalize_peptide_uptake
from hxscope.models import (
    AnalysisConfig,
    ConfidenceLevel,
    MSFileSpec,
    MeasurementResult,
    PeptideTarget,
)
from hxscope.storage.reextract import recover_reextraction

_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS project_meta (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS peptides (
    peptide_id INTEGER PRIMARY KEY,
    sequence TEXT NOT NULL,
    charge INTEGER NOT NULL,
    start_pos INTEGER,
    end_pos INTEGER,
    input_rt_min REAL,
    protein TEXT,
    monoisotopic_mz REAL NOT NULL,
    max_exchangeable INTEGER NOT NULL,
    natural_envelope_json TEXT NOT NULL,
    natural_centroid_mz REAL NOT NULL,
    qc_status TEXT DEFAULT NULL,
    reviewed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS ms_files (
    file_id INTEGER PRIMARY KEY,
    path TEXT NOT NULL,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    state TEXT NOT NULL,
    timepoint_sec REAL NOT NULL,
    replicate INTEGER NOT NULL,
    reference_group TEXT NOT NULL,
    rt_min_start REAL NOT NULL,
    rt_min_end REAL NOT NULL,
    ms1_count INTEGER NOT NULL,
    ms2_count INTEGER NOT NULL,
    is_centroided INTEGER NOT NULL,
    run_drift_min REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS measurements (
    peptide_id INTEGER NOT NULL,
    file_id INTEGER NOT NULL,
    auto_json TEXT NOT NULL,
    active_json TEXT NOT NULL,
    is_manual INTEGER NOT NULL DEFAULT 0,
    confidence TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (peptide_id, file_id),
    FOREIGN KEY (peptide_id) REFERENCES peptides(peptide_id) ON DELETE CASCADE,
    FOREIGN KEY (file_id) REFERENCES ms_files(file_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS override_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    peptide_id INTEGER NOT NULL,
    file_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    before_json TEXT NOT NULL,
    after_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_measurements_file ON measurements(file_id);
CREATE INDEX IF NOT EXISTS idx_measurements_conf ON measurements(confidence);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _measurement_to_json(m: MeasurementResult) -> str:
    values = dataclasses.asdict(m)
    if m.mobility_window is None:
        del values["mobility_window"], values["mobility_slice"]
    return json.dumps(values, separators=(",", ":"))


def _measurement_from_json(raw: str) -> MeasurementResult:
    data = json.loads(raw)
    return MeasurementResult(**data)


class MeasurementSummary(NamedTuple):
    peptide_id: int
    file_id: int
    confidence: ConfidenceLevel
    is_manual: bool
    r2: float
    uptake_da: Optional[float]


def derive_peptide_qc(
    target: PeptideTarget,
    measurements: Sequence[MeasurementResult | MeasurementSummary],
    files_by_id: dict[int, MSFileSpec],
) -> tuple[ConfidenceLevel, bool]:
    """Return ``(effective_peptide_qc, is_manual)``.

    If the user explicitly set ``target.qc_status``, preserve that override.
    Otherwise derive an intuitive summary rating from the peptide's timepoints.
    """
    if target.qc_status in {"high", "medium", "low", "excluded"}:
        return target.qc_status, True
    if not measurements:
        return "low", False
    active = [m for m in measurements if m.confidence != "excluded"]
    if not active:
        return "excluded", False

    # Reference failure or >= half of active timepoints low -> peptide Low
    ref_low = any(
        m.confidence == "low"
        and (files_by_id.get(m.file_id) is not None and files_by_id[m.file_id].role == "reference")
        for m in active
    )
    n_low = sum(1 for m in active if m.confidence == "low")
    n_med = sum(1 for m in active if m.confidence == "medium")
    if ref_low or n_low * 2 >= len(active):
        return "low", False
    if n_low > 0 or n_med > 0:
        return "medium", False
    return "high", False


class ProjectDB:
    """SQLite persistence layer for an HXScope `.hdxproj` bundle."""

    def __init__(self, project_dir: str | Path, edit: str = "") -> None:
        self.edit = None
        self._defer_commits = False
        self.project_dir = Path(project_dir)
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.project_dir / "project.sqlite"
        recover_reextraction(self.project_dir)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA_SQL)
        self._ensure_migrations()
        self._commit()

        if edit:
            from hxscope.storage.history import ReviewEdit
            self.edit = ReviewEdit(self.conn, self.project_dir, edit)

    def _commit(self):
        if self.edit is None and not self._defer_commits:
            self.conn.commit()

    @contextmanager
    def transaction(self):
        """Group repository writes outside the undo stack."""
        self.conn.execute("BEGIN IMMEDIATE")
        self._defer_commits = True
        try:
            with self.conn:
                yield
        finally:
            self._defer_commits = False

    def _ensure_migrations(self) -> None:
        cols = {
            str(r["name"])
            for r in self.conn.execute("PRAGMA table_info(peptides)").fetchall()
        }
        if "qc_status" not in cols:
            self.conn.execute("ALTER TABLE peptides ADD COLUMN qc_status TEXT DEFAULT NULL")
        if "reviewed" not in cols:
            self.conn.execute(
                "ALTER TABLE peptides ADD COLUMN reviewed INTEGER NOT NULL DEFAULT 0"
            )

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "ProjectDB":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if self.edit and exc_type is None:
                self.edit.finish()
        finally:
            self.close()

    # -- Metadata --

    def set_meta(self, key: str, value: object) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO project_meta(key, value_json) VALUES (?, ?)",
            (key, json.dumps(value)),
        )
        self._commit()

    def get_meta(self, key: str, default: object = None) -> object:
        row = self.conn.execute(
            "SELECT value_json FROM project_meta WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return default
        return json.loads(row["value_json"])

    def save_config(self, config: AnalysisConfig) -> None:
        self.set_meta("config", dataclasses.asdict(config))

    def load_config(self) -> AnalysisConfig:
        raw = self.get_meta("config")
        if not isinstance(raw, dict):
            return AnalysisConfig()
        return AnalysisConfig(**raw)

    # -- Peptides --

    def save_peptides(self, targets: list[PeptideTarget]) -> None:
        self.conn.execute("DELETE FROM peptides")
        self.conn.executemany(
            """
            INSERT INTO peptides(
                peptide_id, sequence, charge, start_pos, end_pos, input_rt_min,
                protein, monoisotopic_mz, max_exchangeable,
                natural_envelope_json, natural_centroid_mz, qc_status, reviewed
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    t.peptide_id,
                    t.sequence,
                    t.charge,
                    t.start,
                    t.end,
                    t.input_rt_min,
                    t.protein,
                    t.monoisotopic_mz,
                    t.max_exchangeable,
                    json.dumps(t.natural_envelope),
                    t.natural_centroid_mz,
                    t.qc_status,
                    int(bool(t.reviewed)),
                )
                for t in targets
            ],
        )
        self._commit()

    def list_peptides(self) -> list[PeptideTarget]:
        rows = self.conn.execute(
            "SELECT * FROM peptides ORDER BY peptide_id ASC"
        ).fetchall()
        return [
            PeptideTarget(
                peptide_id=int(r["peptide_id"]),
                sequence=str(r["sequence"]),
                charge=int(r["charge"]),
                start=r["start_pos"],
                end=r["end_pos"],
                input_rt_min=r["input_rt_min"],
                protein=r["protein"],
                monoisotopic_mz=float(r["monoisotopic_mz"]),
                max_exchangeable=int(r["max_exchangeable"]),
                natural_envelope=json.loads(r["natural_envelope_json"]),
                natural_centroid_mz=float(r["natural_centroid_mz"]),
                qc_status=r["qc_status"],
                reviewed=bool(r["reviewed"]),
            )
            for r in rows
        ]

    def get_peptide(self, peptide_id: int) -> Optional[PeptideTarget]:
        r = self.conn.execute(
            "SELECT * FROM peptides WHERE peptide_id = ?", (peptide_id,)
        ).fetchone()
        if r is None:
            return None
        return PeptideTarget(
            peptide_id=int(r["peptide_id"]),
            sequence=str(r["sequence"]),
            charge=int(r["charge"]),
            start=r["start_pos"],
            end=r["end_pos"],
            input_rt_min=r["input_rt_min"],
            protein=r["protein"],
            monoisotopic_mz=float(r["monoisotopic_mz"]),
            max_exchangeable=int(r["max_exchangeable"]),
            natural_envelope=json.loads(r["natural_envelope_json"]),
            natural_centroid_mz=float(r["natural_centroid_mz"]),
            qc_status=r["qc_status"],
            reviewed=bool(r["reviewed"]),
        )

    def other_charge_peptides(self, target: PeptideTarget) -> list[tuple[int, int]]:
        rows = self.conn.execute(
            """SELECT peptide_id, charge FROM peptides
               WHERE sequence = ? AND start_pos IS ? AND end_pos IS ? AND charge != ?
               ORDER BY peptide_id""",
            (target.sequence, target.start, target.end, target.charge),
        )
        return [(int(pid), int(charge)) for pid, charge in rows]

    def set_peptide_qc(
        self, peptide_id: int, qc_status: Optional[ConfidenceLevel]
    ) -> bool:
        """Set or clear (None = auto) the peptide-level QC rating."""
        cur = self.conn.execute(
            "UPDATE peptides SET qc_status = ? WHERE peptide_id = ?",
            (qc_status, peptide_id),
        )
        self._commit()
        return cur.rowcount > 0

    def set_peptide_reviewed(self, peptide_id: int, reviewed: bool) -> bool:
        """Mark or unmark a peptide as explicitly reviewed by the user."""
        cur = self.conn.execute(
            "UPDATE peptides SET reviewed = ? WHERE peptide_id = ?",
            (int(bool(reviewed)), peptide_id),
        )
        self._commit()
        return cur.rowcount > 0

    def update_peptide_max_exchangeable(
        self, peptide_id: int, max_exchangeable: int
    ) -> bool:
        """Update a peptide's theoretical max exchangeable amide count in place."""
        cur = self.conn.execute(
            "UPDATE peptides SET max_exchangeable = ? WHERE peptide_id = ?",
            (max(0, int(max_exchangeable)), peptide_id),
        )
        self._commit()
        return cur.rowcount > 0

    def next_peptide_id(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(peptide_id), 0) FROM peptides").fetchone()
        return int(row[0]) + 1

    def append_peptides(self, targets: list[PeptideTarget]) -> None:
        """Insert additional peptides without touching existing peptides or manual locks."""
        if not targets:
            return
        self.conn.executemany(
            """
            INSERT INTO peptides(
                peptide_id, sequence, charge, start_pos, end_pos, input_rt_min,
                protein, monoisotopic_mz, max_exchangeable,
                natural_envelope_json, natural_centroid_mz, qc_status, reviewed
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    t.peptide_id,
                    t.sequence,
                    t.charge,
                    t.start,
                    t.end,
                    t.input_rt_min,
                    t.protein,
                    t.monoisotopic_mz,
                    t.max_exchangeable,
                    json.dumps(t.natural_envelope),
                    t.natural_centroid_mz,
                    t.qc_status,
                    int(bool(t.reviewed)),
                )
                for t in targets
            ],
        )
        self._commit()

    def reset_all_peptide_qc(self) -> None:
        """Clear manual peptide-level QC overrides back to Auto."""
        self.conn.execute("UPDATE peptides SET qc_status = NULL")
        self._commit()

    def next_file_id(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(file_id), 0) FROM ms_files").fetchone()
        return int(row[0]) + 1

    def delete_file(self, file_id: int) -> bool:
        """Delete an MS file record along with its measurements and override history."""
        self.conn.execute("DELETE FROM override_history WHERE file_id = ?", (int(file_id),))
        cur = self.conn.execute("DELETE FROM ms_files WHERE file_id = ?", (int(file_id),))
        self._commit()
        return cur.rowcount > 0

    def manual_counts_by_file(self) -> dict[int, int]:
        rows = self.conn.execute(
            "SELECT file_id, COUNT(*) AS n FROM measurements WHERE is_manual = 1 GROUP BY file_id"
        ).fetchall()
        return {int(r["file_id"]): int(r["n"]) for r in rows}

    def file_drifts(self) -> dict[int, float]:
        rows = self.conn.execute("SELECT file_id, run_drift_min FROM ms_files").fetchall()
        return {int(r["file_id"]): float(r["run_drift_min"] or 0.0) for r in rows}

    def clear_review_edits(self) -> None:
        """Clear project-wide undo stack after disk-level structural changes (.slices mutated)."""
        from hxscope.storage.history import backup, ensure_history

        backup(self.project_dir, prune=not self._defer_commits)
        ensure_history(self.conn)
        self.conn.execute("DELETE FROM review_edits")
        self._commit()

    def _invalidate_sample_rt(self, file_id: int, role: str) -> None:
        # A sample's drift-corrected RT is not evidence of an MS2 trigger.
        if role != "reference" or not self.conn.execute(
            "SELECT 1 FROM ms_files WHERE file_id = ? AND role != 'reference'", (file_id,)
        ).fetchone():
            return
        self.conn.execute(
            """
            UPDATE measurements
            SET auto_json = json_set(auto_json, '$.expected_rt_min', NULL, '$.rt_delta_min', NULL),
                active_json = CASE WHEN is_manual THEN active_json
                    ELSE json_set(active_json, '$.expected_rt_min', NULL, '$.rt_delta_min', NULL) END
            WHERE file_id = ?
            """,
            (file_id,),
        )

    def update_file_metadata(
        self,
        file_id: int,
        *,
        role: str,
        state: str,
        timepoint_sec: float,
        replicate: int,
        reference_group: str,
    ) -> bool:
        """Update editable sample metadata in place without triggering cascade deletes."""
        self._invalidate_sample_rt(file_id, role)
        cur = self.conn.execute(
            """
            UPDATE ms_files
            SET role = ?, state = ?, timepoint_sec = ?, replicate = ?, reference_group = ?
            WHERE file_id = ?
            """,
            (
                role,
                state,
                float(timepoint_sec),
                int(replicate),
                reference_group,
                int(file_id),
            ),
        )
        self._commit()
        return cur.rowcount > 0

    # -- MS Files --

    def save_file(self, spec: MSFileSpec, run_drift_min: float = 0.0) -> None:
        self._invalidate_sample_rt(spec.file_id, spec.role)
        self.conn.execute(
            """
            INSERT INTO ms_files(
                file_id, path, name, role, state, timepoint_sec, replicate,
                reference_group, rt_min_start, rt_min_end, ms1_count, ms2_count,
                is_centroided, run_drift_min
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(file_id) DO UPDATE SET
                path = excluded.path,
                name = excluded.name,
                role = excluded.role,
                state = excluded.state,
                timepoint_sec = excluded.timepoint_sec,
                replicate = excluded.replicate,
                reference_group = excluded.reference_group,
                rt_min_start = excluded.rt_min_start,
                rt_min_end = excluded.rt_min_end,
                ms1_count = excluded.ms1_count,
                ms2_count = excluded.ms2_count,
                is_centroided = excluded.is_centroided,
                run_drift_min = excluded.run_drift_min
            """,
            (
                spec.file_id,
                spec.path,
                spec.name,
                spec.role,
                spec.state,
                spec.timepoint_sec,
                spec.replicate,
                spec.reference_group,
                spec.rt_min_start,
                spec.rt_min_end,
                spec.ms1_count,
                spec.ms2_count,
                int(spec.is_centroided),
                float(run_drift_min),
            ),
        )
        self._commit()

    def list_files(self) -> list[MSFileSpec]:
        rows = self.conn.execute(
            "SELECT * FROM ms_files ORDER BY state, role != 'reference', timepoint_sec, replicate, file_id"
        ).fetchall()
        return [
            MSFileSpec(
                file_id=int(r["file_id"]),
                path=str(r["path"]),
                name=str(r["name"]),
                role=r["role"],
                state=str(r["state"]),
                timepoint_sec=float(r["timepoint_sec"]),
                replicate=int(r["replicate"]),
                reference_group=str(r["reference_group"]),
                rt_min_start=float(r["rt_min_start"]),
                rt_min_end=float(r["rt_min_end"]),
                ms1_count=int(r["ms1_count"]),
                ms2_count=int(r["ms2_count"]),
                is_centroided=bool(r["is_centroided"]),
            )
            for r in rows
        ]

    # -- Measurements & Manual Overrides --

    def save_auto_measurements(
        self,
        results: list[MeasurementResult],
        *,
        overwrite_manual: bool = False,
    ) -> None:
        now = _utc_now()
        if overwrite_manual:
            sql = """
            INSERT INTO measurements(
                peptide_id, file_id, auto_json, active_json, is_manual, confidence, updated_at
            ) VALUES (?, ?, ?, ?, 0, ?, ?)
            ON CONFLICT(peptide_id, file_id) DO UPDATE SET
                auto_json = excluded.auto_json,
                active_json = excluded.active_json,
                is_manual = 0,
                confidence = excluded.confidence,
                updated_at = excluded.updated_at
            """
        else:
            sql = """
            INSERT INTO measurements(
                peptide_id, file_id, auto_json, active_json, is_manual, confidence, updated_at
            ) VALUES (?, ?, ?, ?, 0, ?, ?)
            ON CONFLICT(peptide_id, file_id) DO UPDATE SET
                auto_json = excluded.auto_json,
                active_json = CASE WHEN measurements.is_manual = 1 THEN measurements.active_json ELSE excluded.active_json END,
                confidence = CASE WHEN measurements.is_manual = 1 THEN measurements.confidence ELSE excluded.confidence END,
                updated_at = excluded.updated_at
            """
        self.conn.executemany(
            sql,
            [
                (
                    r.peptide_id,
                    r.file_id,
                    _measurement_to_json(r),
                    _measurement_to_json(r),
                    r.confidence,
                    now,
                )
                for r in results
            ],
        )
        self._commit()

    def apply_manual_override(
        self, result: MeasurementResult, action: str = "manual_edit"
    ) -> None:
        """Persist a manually curated measurement with manual lock & audit journal entry."""
        result.is_manual = True
        now = _utc_now()
        new_json = _measurement_to_json(result)

        existing = self.conn.execute(
            "SELECT active_json FROM measurements WHERE peptide_id = ? AND file_id = ?",
            (result.peptide_id, result.file_id),
        ).fetchone()
        before_json = existing["active_json"] if existing else new_json

        self.conn.execute(
            """
            UPDATE measurements
            SET active_json = ?, is_manual = 1, confidence = ?, updated_at = ?
            WHERE peptide_id = ? AND file_id = ?
            """,
            (new_json, result.confidence, now, result.peptide_id, result.file_id),
        )
        self.conn.execute(
            """
            INSERT INTO override_history(peptide_id, file_id, action, before_json, after_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (result.peptide_id, result.file_id, action, before_json, new_json, now),
        )
        self._commit()

    def reset_to_auto(self, peptide_id: int, file_id: int) -> Optional[MeasurementResult]:
        """Unlock a manually edited measurement and restore its original automated result."""
        row = self.conn.execute(
            "SELECT auto_json, active_json FROM measurements WHERE peptide_id = ? AND file_id = ?",
            (peptide_id, file_id),
        ).fetchone()
        if row is None:
            return None
        auto_res = _measurement_from_json(row["auto_json"])
        auto_res.is_manual = False
        now = _utc_now()
        self.conn.execute(
            """
            UPDATE measurements
            SET active_json = auto_json, is_manual = 0, confidence = ?, updated_at = ?
            WHERE peptide_id = ? AND file_id = ?
            """,
            (auto_res.confidence, now, peptide_id, file_id),
        )
        self.conn.execute(
            """
            INSERT INTO override_history(peptide_id, file_id, action, before_json, after_json, created_at)
            VALUES (?, ?, 'reset_to_auto', ?, ?, ?)
            """,
            (peptide_id, file_id, row["active_json"], row["auto_json"], now),
        )
        self._commit()
        return auto_res

    def has_undo_history(self, peptide_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM override_history WHERE peptide_id = ? LIMIT 1",
            (peptide_id,),
        ).fetchone()
        return row is not None

    def undo_last_override(self, peptide_id: int) -> Optional[tuple[int, MeasurementResult]]:
        """Pop the latest override_history entry for peptide_id and restore its before_json."""
        hist = self.conn.execute(
            """
            SELECT id, file_id, before_json
            FROM override_history
            WHERE peptide_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (peptide_id,),
        ).fetchone()
        if hist is None:
            return None

        hist_id = int(hist["id"])
        file_id = int(hist["file_id"])
        before_json = str(hist["before_json"])
        restored = _measurement_from_json(before_json)

        meas_row = self.conn.execute(
            "SELECT auto_json FROM measurements WHERE peptide_id = ? AND file_id = ?",
            (peptide_id, file_id),
        ).fetchone()
        is_manual = int(restored.is_manual)
        if meas_row is not None and meas_row["auto_json"] == before_json:
            is_manual = 0
            restored.is_manual = False

        now = _utc_now()
        self.conn.execute(
            """
            UPDATE measurements
            SET active_json = ?, is_manual = ?, confidence = ?, updated_at = ?
            WHERE peptide_id = ? AND file_id = ?
            """,
            (_measurement_to_json(restored), is_manual, restored.confidence, now, peptide_id, file_id),
        )
        self.conn.execute("DELETE FROM override_history WHERE id = ?", (hist_id,))
        self._commit()
        return file_id, restored

    def reference_anchors(self, file_id: int) -> dict[int, tuple[float, str]]:
        """Load reference RT evidence independently of active manual windows."""
        rows = self.conn.execute(
            """
            SELECT peptide_id, auto_json
            FROM measurements JOIN peptides USING (peptide_id) JOIN ms_files USING (file_id)
            WHERE file_id = ? AND role = 'reference' AND input_rt_min IS NULL
            """,
            (file_id,),
        )
        anchors = {}
        for pid, raw in rows:
            auto = json.loads(raw)
            rt = auto.get("expected_rt_min")
            if rt is not None:
                # Some legacy auto payloads contain a manual fit with an unverified RT source.
                legacy = auto.get("is_manual") or auto.get("status_note", "").endswith("(cached_rt)")
                anchors[pid] = rt, "cached_rt" if legacy else "ms2_trigger"
        return anchors

    def get_measurement(
        self, peptide_id: int, file_id: int
    ) -> Optional[MeasurementResult]:
        row = self.conn.execute(
            "SELECT active_json FROM measurements WHERE peptide_id = ? AND file_id = ?",
            (peptide_id, file_id),
        ).fetchone()
        return _measurement_from_json(row["active_json"]) if row else None

    def get_peptide_measurements(self, peptide_id: int) -> list[MeasurementResult]:
        rows = self.conn.execute(
            "SELECT active_json FROM measurements WHERE peptide_id = ? ORDER BY file_id ASC",
            (peptide_id,),
        ).fetchall()
        return [_measurement_from_json(r["active_json"]) for r in rows]

    def measurement_index(self) -> dict[tuple[int, int], MeasurementSummary]:
        rows = self.conn.execute("""
            SELECT peptide_id, file_id, confidence, is_manual,
                   json_extract(active_json, '$.r2'), json_extract(active_json, '$.uptake_da')
            FROM measurements
        """)
        return {(p, f): MeasurementSummary(p, f, c, bool(m), r, u) for p, f, c, m, r, u in rows}

    def get_all_measurements(self) -> list[MeasurementResult]:
        rows = self.conn.execute(
            "SELECT active_json FROM measurements ORDER BY peptide_id, file_id"
        ).fetchall()
        return [_measurement_from_json(r["active_json"]) for r in rows]

    def automatic_rows_by_file(self, *, selected_only: bool = False) -> dict[int, dict[int, MeasurementResult]]:
        """Read the reset baseline even where a manual override is active."""
        sql = "SELECT file_id, peptide_id, auto_json FROM measurements"
        if selected_only:
            sql += " WHERE json_extract(auto_json, '$.mobility_window') IS NOT NULL"
        rows: dict[int, dict[int, MeasurementResult]] = {}
        for fid, pid, raw in self.conn.execute(sql):
            rows.setdefault(fid, {})[pid] = _measurement_from_json(raw)
        return rows

    def confidence_summary(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT confidence, COUNT(*) AS n FROM measurements GROUP BY confidence"
        ).fetchall()
        return {str(r["confidence"]): int(r["n"]) for r in rows}

    def export_uptake_csv(self, output_path: str | Path) -> Path:
        """Export all curated measurements and provenance into a flat CSV table."""
        out = Path(output_path)
        peptides = {p.peptide_id: p for p in self.list_peptides()}
        files = {f.file_id: f for f in self.list_files()}
        measurements = self.get_all_measurements()

        fieldnames = [
            "peptide_id",
            "start",
            "end",
            "sequence",
            "charge",
            "max_exchangeable",
            "peptide_qc",
            "peptide_qc_manual",
            "file_id",
            "file_name",
            "role",
            "state",
            "timepoint_sec",
            "replicate",
            "rt_start_min",
            "rt_end_min",
            "apex_rt_min",
            "expected_rt_min",
            "fit_mode",
            "observed_centroid_mz",
            "fitted_centroid_mz",
            "uptake_da",
            "uptake_pct",
            "r2",
            "cosine",
            "snr",
            "rt_delta_min",
            "rt_iou",
            "aliasing_ratio",
            "confidence",
            "is_manual",
            "status_note",
        ]

        meas_by_pid: dict[int, list[MeasurementResult]] = {}
        for m in measurements:
            meas_by_pid.setdefault(m.peptide_id, []).append(m)
        cfg = self.load_config()
        for pid, rows in meas_by_pid.items():
            normalize_peptide_uptake(rows, files, peptides[pid], cfg)
        pep_qc_cache: dict[int, tuple[ConfidenceLevel, bool]] = {
            pid: derive_peptide_qc(p, meas_by_pid.get(pid, []), files)
            for pid, p in peptides.items()
        }

        with open(out, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            for m in measurements:
                p = peptides[m.peptide_id]
                f = files[m.file_id]
                pep_qc, pep_qc_manual = pep_qc_cache[p.peptide_id]
                writer.writerow(
                    {
                        "peptide_id": p.peptide_id,
                        "start": p.start,
                        "end": p.end,
                        "sequence": p.sequence,
                        "charge": p.charge,
                        "max_exchangeable": p.max_exchangeable,
                        "peptide_qc": pep_qc,
                        "peptide_qc_manual": int(pep_qc_manual),
                        "file_id": f.file_id,
                        "file_name": f.name,
                        "role": f.role,
                        "state": f.state,
                        "timepoint_sec": f.timepoint_sec,
                        "replicate": f.replicate,
                        "rt_start_min": round(m.rt_start_min, 4),
                        "rt_end_min": round(m.rt_end_min, 4),
                        "apex_rt_min": round(m.apex_rt_min, 4),
                        "expected_rt_min": round(m.expected_rt_min, 4) if m.expected_rt_min is not None else "",
                        "fit_mode": m.fit_mode,
                        "observed_centroid_mz": round(m.observed_centroid_mz, 6),
                        "fitted_centroid_mz": round(m.fitted_centroid_mz, 6),
                        "uptake_da": round(m.uptake_da, 4) if m.uptake_da is not None else "",
                        "uptake_pct": round(m.uptake_pct, 2) if m.uptake_pct is not None else "",
                        "r2": round(m.r2, 4),
                        "cosine": round(m.cosine, 4),
                        "snr": round(m.snr, 2),
                        "rt_delta_min": round(m.rt_delta_min, 4) if m.rt_delta_min is not None else "",
                        "rt_iou": round(m.rt_iou, 4) if m.rt_iou is not None else "",
                        "aliasing_ratio": round(m.aliasing_ratio, 4),
                        "confidence": m.confidence,
                        "is_manual": int(m.is_manual),
                        "status_note": m.status_note,
                    }
                )
        return out
