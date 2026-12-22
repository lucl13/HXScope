"""Server-side active project session manager for FastAPI."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from open_hde.storage.project_db import ProjectDB
from open_hde.storage.slice_store import SliceStore


class ProjectSession:
    """Tracks the currently open `.hdxproj` bundle and caches its slice index."""

    def __init__(self, project_dir: Optional[str | Path] = None) -> None:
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

    def open(self, project_dir: str | Path) -> Path:
        p = Path(project_dir).resolve()
        db_file = p / "project.sqlite"
        if not p.is_dir() or not db_file.exists():
            raise FileNotFoundError(
                f"Valid .hdxproj directory not found (missing project.sqlite): {p}"
            )
        self._project_dir = p
        self._slice_store = SliceStore(p)
        return p

    def require_open(self) -> tuple[Path, SliceStore]:
        if self._project_dir is None or self._slice_store is None:
            raise RuntimeError("No .hdxproj project is currently open.")
        return self._project_dir, self._slice_store

    def open_db(self) -> ProjectDB:
        proj_dir, _ = self.require_open()
        return ProjectDB(proj_dir)
