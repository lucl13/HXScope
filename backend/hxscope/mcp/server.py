"""Standard Model Context Protocol (MCP) JSON-RPC 2.0 server for HXScope HX-MS curation."""

from __future__ import annotations

import json
import secrets
import sqlite3
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, asdict
from typing import Any, Callable, Optional

from pydantic import Field

from hxscope import __version__
from hxscope.mcp import workflow, qc
from hxscope.mcp.scan_pool import ScanPool
from hxscope.storage.history import version, ai_edit
from hxscope.mcp.client import AsgiBackendClient
from hxscope.mcp.render import (
    peptide_label,
    png_to_base64,
    render_peptide_rows_png,
    render_preview_comparison_png,
    render_uptake_png,
)

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

_MUTATING_TOOLS = {
    "open_project",
    "commit_window_override",
    "set_row_confidence",
    "sync_rt_window",
    "sync_masked_channels",
    "set_peptide_qc",
    "set_peptide_reviewed",
    "undo_or_reset",
    "run_pfnet",
}

_QC_PROMPT_TEXT = """\
You are an expert HX-MS (hydrogen-deuterium exchange mass spectrometry) data curation assistant connected to HXScope via MCP.

Identify peptides in reports by range and sequence (16–25 FSNPEEAKKF). Use the sequence alone when positions are missing. Keep numeric peptide IDs internal.
Follow this disciplined quality-control workflow:
1. **Triage**: Call `get_project_summary`, `find_qc_outliers` and `list_peptides(filter="needs_review")` to find peptides with low/medium confidence, unreviewed status, or high PFNet envelope error (AE).
2. Use scan_peptide_qc once per peptide for detail, interference diagnostics and ranked RT windows. For row-by-row QC, fetch get_peptide_detail once per peptide and call optimize_rt_window once per row. Both paths include baseline diagnostics. Skip diagnose_interference for the same version. Request xic_file_ids for additional traces. Compare XIC arrays, isotope residuals, SNR, R2, cosine, uptake and PFNet AE across related rows. Render PNGs only on explicit user request.
3. **Diagnose physical failure modes**:
   - **RT window drift / wrong peak**: Compare sample XIC against the linked 0s Ref XIC and `expected_rt_min`. Check whether shifting `[rt_start_min, rt_end_min]` cleanly isolates the true eluting peak.
   - **Single-channel co-eluting interference**: Look for an isolated spike in one isotope channel (channel `k`) breaking an otherwise smooth unimodal envelope. Mask only the contaminated channel index (`masked_channels`).
   - **Bimodal EX1 kinetics**: Two distinct isotopic populations separated by multiple m/z bins. Switch `fit_mode="bimodal"` instead of masking the second population.
   - **Unrecoverable noise / missing signal / severe overlap**: Mark `confidence="excluded"` rather than forcing a poor fit.
4. Dry-run with preview_window_override and the current scan version before committing. Refresh the scan after any edit. Compare metrics, channels and uptake with controls. During a live qc_session, scan_peptide_qc handles focus for each row. Use focus_ui only for separate row inspections or an explicitly requested unsaved preview.
5. **Commit cleanly & preserve human sign-off**: Call `commit_window_override` or `set_row_confidence` (and `sync_rt_window` / `sync_masked_channels` when the same fix applies across a reference group). Every edit is recorded in HXScope's Undo stack. Do NOT call `set_peptide_reviewed(reviewed=true)` unless the user explicitly requested automatic review sign-off.
"""


def _compact_row_summary(row: dict[str, Any]) -> dict[str, Any]:
    """Return a token-efficient, scientifically complete summary of one timepoint row."""
    f = row["file"]
    m = row["measurement"]
    env = row.get("envelope") or {}
    pf = env.get("pfnet")
    out: dict[str, Any] = {
        "file_id": f["file_id"],
        "label": row.get("label"),
        "role": f["role"],
        "state": f["state"],
        "timepoint_sec": f["timepoint_sec"],
        "replicate": f["replicate"],
        "reference_group": f["reference_group"],
        "confidence": m["confidence"],
        "is_manual": m["is_manual"],
        "fit_mode": m["fit_mode"],
        "rt_start_min": round(float(m["rt_start_min"]), 4),
        "rt_end_min": round(float(m["rt_end_min"]), 4),
        "apex_rt_min": round(float(m["apex_rt_min"]), 4),
        "expected_rt_min": (
            round(float(m["expected_rt_min"]), 4) if m.get("expected_rt_min") is not None else None
        ),
        "rt_delta_min": (
            round(float(m["rt_delta_min"]), 4) if m.get("rt_delta_min") is not None else None
        ),
        "rt_iou": (round(float(m["rt_iou"]), 3) if m.get("rt_iou") is not None else None),
        "r2": round(float(m["r2"]), 4),
        "cosine": round(float(m["cosine"]), 4),
        "snr": round(float(m["snr"]), 2),
        "aliasing_ratio": round(float(m["aliasing_ratio"]), 4),
        "uptake_da": (round(float(m["uptake_da"]), 3) if m.get("uptake_da") is not None else None),
        "uptake_pct": (round(float(m["uptake_pct"]), 2) if m.get("uptake_pct") is not None else None),
        "masked_channels": m.get("masked_channels") or [],
        "status_note": m.get("status_note") or "",
        "observed_intensities": [round(float(v), 1) for v in (env.get("observed_intensities") or [])],
        "fitted_intensities": [round(float(v), 1) for v in (env.get("fitted_intensities") or [])],
    }
    if isinstance(pf, dict):
        out["pfnet"] = {
            "uptake_da": round(float(pf["uptake_da"]), 3) if pf.get("uptake_da") is not None else None,
            "ae": round(float(pf["ae"]), 4) if pf.get("ae") is not None else None,
            "delta_d": round(float(pf["delta_d"]), 3) if pf.get("delta_d") is not None else None,
        }
    return out


class PeptideScan(workflow.Arguments):
    """Read peptide detail and score RT windows with interference diagnostics for every selected row.

    Returns detail and ordered results matching optimize_rt_window. Use each result's version
    for preview. Automatically follows rows during live QC. No measurements are changed.
    """

    peptide_id: int
    file_ids: list[int] | None = Field(default=None, min_length=1, description="Distinct runs in desired order. Omit for all measured runs.")
    max_candidates: int = Field(default=12, ge=2, le=48, description="Same search budget as optimize_rt_window, including baseline.")
    top_n: int | None = Field(default=None, ge=0, le=47, description="Limit returned alternatives per row after scoring. Omit for all.")
    include_detail: bool = Field(default=True, description="Include the same numeric summary as get_peptide_detail.")
    follow: bool = Field(default=True, description="Focus rows during an active qc_session. Disable for unattended scans.")


@dataclass
class McpActivityEntry:
    timestamp: float
    tool: str
    mutating: bool
    summary: str
    ok: bool


class HxscopeMCPServer:
    """Zero-dependency Model Context Protocol server wrapping HXScope's analysis API."""

    def __init__(
        self,
        client: AsgiBackendClient,
        *,
        on_mutation: Optional[Callable[[str, dict[str, Any]], None]] = None,
    ) -> None:
        self._client = client
        self._on_mutation = on_mutation
        self.revision: int = 0
        self.total_calls: int = 0
        self.activity: deque[McpActivityEntry] = deque(maxlen=25)

        self._label_store = None
        self._labels: dict[int, str] = {}
        self.progress = qc.Progress()
        self.scan_pool = ScanPool()
        self._scan_cache = qc.ScanCache()
        self.focus = None
        self._trials = deque(maxlen=32)
        self.sessions: dict[str, float] = {}
        self.session_ttl = 90
        self._session_lock = threading.Lock()
        self._tool_lock = threading.RLock()

    def active_sessions(self) -> int:
        with self._session_lock:
            cutoff = time.monotonic() - self.session_ttl
            self.sessions = {k: t for k, t in self.sessions.items() if t > cutoff}
            return len(self.sessions)

    def end_session(self, key: str | None = None) -> None:
        with self._session_lock:
            if key is None:
                self.sessions.clear()
            else:
                self.sessions.pop(key, None)

    def touch_session(self, key: str) -> None:
        with self._session_lock:
            self.sessions[key] = time.monotonic()
            if len(self.sessions) > 256:
                self.sessions.pop(min(self.sessions, key=self.sessions.get))

    def _activity_label(self, pid: int) -> str:
        session = self._client.session
        _, store = session.require_open()
        if self._label_store is not store:
            self._label_store = store
            self._labels.clear()
        if pid not in self._labels:
            with session.open_db() as db:
                target = db.get_peptide(pid)
            if target is None:
                return ""
            self._labels[pid] = f"{peptide_label(vars(target))} (+{target.charge})"
        return self._labels[pid]

    def _record_activity(self, tool: str, args: dict[str, Any], summary: str, ok: bool) -> None:
        self.total_calls += 1
        mut = tool in _MUTATING_TOOLS and ok
        if mut:
            self._trials.clear()
            if tool in {"commit_window_override", "set_row_confidence"}:
                self.focus = {
                    "id": secrets.token_hex(12), "project_dir": str(self._client.session.project_dir),
                    "peptide_id": int(args["peptide_id"]), "file_id": int(args["file_id"]),
                    "tab": "detail",
                }
            elif self.focus and self.focus.get("preview_id"):
                self.focus = None
            self.revision += 1
            if self._on_mutation:
                self._on_mutation(tool, args)
        if isinstance(args, dict) and args.get("peptide_id") is not None:
            try:
                label = self._activity_label(int(args["peptide_id"]))
            except (TypeError, ValueError, RuntimeError, OSError, OverflowError, sqlite3.Error):
                label = ""
            if label:
                fid = args.get("file_id")
                prefix = label if fid is None else f"{label} · F{fid}"
                summary = f"{prefix} · {summary}"
        self.activity.appendleft(
            McpActivityEntry(
                timestamp=time.time(),
                tool=tool,
                mutating=mut,
                summary=summary,
                ok=ok,
            )
        )

    def list_tools(self) -> list[dict[str, Any]]:
        tools = [
            {
                "name": "open_project",
                "description": "Open an existing HXScope .hdxproj directory on the host.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "project_dir": {
                            "type": "string",
                            "description": "Absolute path to the .hdxproj directory.",
                        }
                    },
                    "required": ["project_dir"],
                },
            },
            {
                "name": "get_project_summary",
                "description": (
                    "Get an overview of the currently open HX-MS project: name, protein sequence length, "
                    "MS files (states, roles, timepoints), confidence counts, reviewed progress, and PFNet summary."
                ),
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "list_peptides",
                "description": (
                    "List peptides in the open project with filtering for QC triage "
                    "(e.g. needs_review, unreviewed, low, medium, high, excluded, high_pfnet_ae)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "filter": {
                            "type": "string",
                            "enum": [
                                "all",
                                "needs_review",
                                "unreviewed",
                                "high",
                                "medium",
                                "low",
                                "excluded",
                                "high_pfnet_ae",
                            ],
                            "default": "all",
                            "description": "Filter mode for QC triage.",
                        },
                        "search": {
                            "type": "string",
                            "description": "Optional substring match on sequence or start-end range.",
                        },
                        "limit": {
                            "type": "integer",
                            "default": 50,
                            "minimum": 1,
                            "maximum": 200,
                        },
                        "offset": {"type": "integer", "default": 0, "minimum": 0},
                    },
                },
            },
            {
                "name": "get_peptide_detail",
                "description": (
                    "Get full quantitative QC diagnostics for one peptide across all timepoints: "
                    "RT windows, apex/expected RT, R2, Cosine, SNR, aliasing, uptake (#D/%D), "
                    "observed/fitted isotope channel intensities, masked channels, and PFNet AE. "
                    "Pass xic_file_ids for numeric sample and reference traces on selected rows."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "peptide_id": {"type": "integer"},
                        "xic_file_ids": {
                            "type": "array", "items": {"type": "integer"}, "default": [],
                            "description": "File IDs to include XIC arrays for. Omit for compact rows.",
                        },
                    },
                    "required": ["peptide_id"],
                },
            },
            {
                "name": "render_peptide_spectra",
                "description": (
                    "Render crisp XIC + MS1 isotopic envelope PNG plots for visual inspection of a peptide. "
                    "Returns an image content block plus compact row metrics. If file_ids is omitted, "
                    "automatically prioritizes flagged (low/medium/excluded) rows plus a 0s reference row."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "peptide_id": {"type": "integer"},
                        "file_ids": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "description": "Optional list of specific file_ids to render (max 8).",
                        },
                        "max_rows": {
                            "type": "integer",
                            "default": 6,
                            "minimum": 1,
                            "maximum": 8,
                        },
                    },
                    "required": ["peptide_id"],
                },
            },
            {
                "name": "preview_window_override",
                "description": (
                    "Dry-run (no database write) evaluation of a proposed RT window, fit mode, or "
                    "masked isotope channels for one measurement. Returns before/after metrics and "
                    "optionally a BEFORE vs PREVIEW PNG. Trials stay silent. Use focus_ui without preview_id for live QC. "
                    "Pass preview_id only when explicitly asked to display an unsaved trial."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "peptide_id": {"type": "integer"},
                        "file_id": {"type": "integer"},
                        "rt_start_min": {"type": "number"},
                        "rt_end_min": {"type": "number"},
                        "fit_mode": {
                            "type": "string",
                            "enum": ["unimodal", "nnls", "bimodal", "centroid"],
                            "default": "unimodal",
                        },
                        "masked_channels": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "default": [],
                        },
                        "render_comparison": {
                            "type": "boolean",
                            "default": False,
                            "description": "Opt in to a comparison PNG only on user request.",
                        },
                    },
                    "required": ["peptide_id", "file_id", "rt_start_min", "rt_end_min"],
                },
            },
            {
                "name": "commit_window_override",
                "description": (
                    "Save an exact preview_id to SQLite (recorded in Undo history; cascades automatically "
                    "when editing 0s reference or fully deuterated controls)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "peptide_id": {"type": "integer"},
                        "file_id": {"type": "integer"},
                        "rt_start_min": {"type": "number"},
                        "rt_end_min": {"type": "number"},
                        "fit_mode": {
                            "type": "string",
                            "enum": ["unimodal", "nnls", "bimodal", "centroid"],
                            "default": "unimodal",
                        },
                        "masked_channels": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "default": [],
                        },
                        "confidence_override": {
                            "type": ["string", "null"],
                            "enum": ["high", "medium", "low", "excluded", None],
                            "default": None,
                        },
                    },
                    "required": ["peptide_id", "file_id", "rt_start_min", "rt_end_min"],
                },
            },
            {
                "name": "set_row_confidence",
                "description": (
                    "Set the QC confidence level (high, medium, low, or excluded) for one timepoint "
                    "measurement, recorded in Undo history."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "peptide_id": {"type": "integer"},
                        "file_id": {"type": "integer"},
                        "confidence": {
                            "type": "string",
                            "enum": ["high", "medium", "low", "excluded"],
                        },
                    },
                    "required": ["peptide_id", "file_id", "confidence"],
                },
            },
            {
                "name": "sync_rt_window",
                "description": (
                    "Apply a verified RT integration window [rt_start_min, rt_end_min] across all "
                    "timepoints of a peptide (optionally restricted to one reference_group)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "peptide_id": {"type": "integer"},
                        "rt_start_min": {"type": "number"},
                        "rt_end_min": {"type": "number"},
                        "reference_group": {"type": ["string", "null"], "default": None},
                    },
                    "required": ["peptide_id", "rt_start_min", "rt_end_min"],
                },
            },
            {
                "name": "sync_masked_channels",
                "description": (
                    "Apply a verified list of masked isotope channel indices across deuterated "
                    "timepoints of a peptide (optionally restricted to one reference_group)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "peptide_id": {"type": "integer"},
                        "masked_channels": {
                            "type": "array",
                            "items": {"type": "integer"},
                        },
                        "reference_group": {"type": ["string", "null"], "default": None},
                        "include_reference": {"type": "boolean", "default": False},
                    },
                    "required": ["peptide_id", "masked_channels"],
                },
            },
            {
                "name": "set_peptide_qc",
                "description": (
                    "Set peptide-level QC override (high, medium, low, excluded) or restore automatic "
                    "derivation using 'auto'."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "peptide_id": {"type": "integer"},
                        "confidence": {
                            "type": "string",
                            "enum": ["high", "medium", "low", "excluded", "auto"],
                        },
                    },
                    "required": ["peptide_id", "confidence"],
                },
            },
            {
                "name": "set_peptide_reviewed",
                "description": (
                    "Mark or unmark a peptide as reviewed. Leave reviewed=false unless the user "
                    "explicitly asked to mark peptides reviewed automatically."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "peptide_id": {"type": "integer"},
                        "reviewed": {"type": "boolean"},
                    },
                    "required": ["peptide_id", "reviewed"],
                },
            },
            {
                "name": "undo_or_reset",
                "description": (
                    "Roll back edits safely: 'undo_last_override' reverts the most recent complete AI "
                    "override on a peptide, 'reset_row' resets one file_id to automated detection, "
                    "and 'reset_peptide' resets all rows of a peptide to automated detection."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "peptide_id": {"type": "integer"},
                        "action": {
                            "type": "string",
                            "enum": ["undo_last_override", "reset_row", "reset_peptide"],
                        },
                        "file_id": {
                            "type": "integer",
                            "description": "Required when action='reset_row'.",
                        },
                    },
                    "required": ["peptide_id", "action"],
                },
            },
        ]

        for name, model in {**workflow.TOOLS, **qc.TOOLS, "scan_peptide_qc": PeptideScan}.items():
            schema = model.model_json_schema()
            tools.append({"name": name, "description": schema.pop("description"), "inputSchema": schema})
        for tool in tools:
            name = tool["name"]
            schema = tool["inputSchema"]
            props = schema["properties"]
            if name in {"preview_window_override", "commit_window_override"}:
                for field in ("fit_mode", "masked_channels"):
                    props[field].pop("default", None)
                    props[field]["description"] = "Omit to preserve the existing selection."
            if name == "undo_or_reset":
                props["created"] = {"type": "string", "description": "Optional saved AI edit timestamp."}
            if name == "commit_window_override":
                props.pop("confidence_override", None)
                props["preview_id"] = {"type": "string", "description": "Exact numeric preview to save."}
                schema["required"] = ["peptide_id", "file_id", "preview_id"]
            if name == "preview_window_override":
                props["version"] = {"type": "string", "description": "Optional batch version to guard against edits."}
            if name in _MUTATING_TOOLS and "peptide_id" in props:
                props["reason"] = {"type": "string", "maxLength": 500}
                props["allow_manual"] = {"type": "boolean", "default": False,
                    "description": "Only with permission to replace reviewed or manually curated results."}
            readonly = name not in _MUTATING_TOOLS | {"focus_ui", "export_hxms", "qc_session"}
            tool["annotations"] = {
                "readOnlyHint": readonly,
                "destructiveHint": name in _MUTATING_TOOLS,
                "idempotentHint": readonly,
                "openWorldHint": name in {"open_project", "export_hxms", "run_pfnet"},
            }
        return tools

    def list_resources(self) -> list[dict[str, Any]]:
        return [
            {
                "uri": "hxscope://project/summary",
                "name": "Active HXScope Project Summary",
                "description": "Current open HX-MS project metadata, MS files, QC counts, and review progress.",
                "mimeType": "application/json",
            }
        ]

    def read_resource(self, uri: str) -> list[dict[str, Any]]:
        if uri == "hxscope://project/summary":
            data = self._tool_get_project_summary()
            return [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(data, indent=2),
                }
            ]
        raise ValueError(f"Unknown resource URI: {uri}")

    def list_prompts(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "hxms_auto_qc_workflow",
                "description": "Guided biophysical workflow for automated HX-MS spectral QC and peak curation in HXScope.",
                "arguments": [
                    {
                        "name": "scope",
                        "description": "Optional target scope, e.g. 'all flagged peptides' or 'peptide 12'.",
                        "required": False,
                    }
                ],
            }
        ]

    def get_prompt(self, name: str, arguments: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        if name != "hxms_auto_qc_workflow":
            raise ValueError(f"Unknown prompt: {name}")
        scope = (arguments or {}).get("scope") or "all flagged peptides in the active project"
        return {
            "description": "HXScope automated HX-MS spectral QC workflow",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": f"{_QC_PROMPT_TEXT}\nTarget scope: {scope}",
                    },
                }
            ],
        }

    # --- Tool Implementations ---

    def _tool_get_project_summary(self) -> dict[str, Any]:
        proj = self._client.get("/api/project")
        if not proj.get("loaded"):
            return {
                "loaded": False,
                "message": "No HXScope project is currently open. Call open_project first.",
            }
        peps = proj.get("peptides") or []
        files = proj.get("files") or []
        qc_dist = {"high": 0, "medium": 0, "low": 0, "excluded": 0}
        for p in peps:
            q = str(p.get("peptide_qc", "low"))
            qc_dist[q] = qc_dist.get(q, 0) + 1
        return {
            "loaded": True,
            "name": proj.get("name"),
            "project_dir": proj.get("project_dir"),
            "protein_name": proj.get("protein_name"),
            "protein_length": len(proj.get("protein_sequence") or ""),
            "config": proj.get("config"),
            "peptides_count": len(peps),
            "reviewed_count": proj.get("reviewed_count", 0),
            "peptide_qc_counts": qc_dist,
            "measurement_confidence_counts": proj.get("confidence_counts"),
            "pfnet_summary": proj.get("pfnet_summary"),
            "files": [
                {
                    "file_id": f["file_id"],
                    "label": f.get("label") or f.get("name"),
                    "role": f["role"],
                    "state": f["state"],
                    "timepoint_sec": f["timepoint_sec"],
                    "replicate": f["replicate"],
                    "reference_group": f["reference_group"],
                }
                for f in files
            ],
        }

    def _tool_list_peptides(self, args: dict[str, Any]) -> dict[str, Any]:
        proj = self._client.get("/api/project")
        if not proj.get("loaded"):
            raise ValueError("No project is open.")
        filt = str(args.get("filter") or "all")
        search = str(args.get("search") or "").strip().lower()
        limit = max(1, min(200, int(args.get("limit") or 50)))
        offset = max(0, int(args.get("offset") or 0))

        items = []
        for p in proj.get("peptides") or []:
            statuses = p.get("statuses") or []
            row_counts = {"high": 0, "medium": 0, "low": 0, "excluded": 0}
            manual_n = 0
            for st in statuses:
                c = str(st.get("confidence", "low"))
                row_counts[c] = row_counts.get(c, 0) + 1
                if st.get("is_manual"):
                    manual_n += 1
            p_qc = str(p.get("peptide_qc", "low"))
            reviewed = bool(p.get("reviewed"))
            pf_ae = p.get("pfnet_mean_ae")

            if filt == "needs_review":
                if reviewed and p_qc == "high" and row_counts["low"] == 0 and row_counts["medium"] == 0:
                    continue
                if not (p_qc in {"medium", "low"} or row_counts["low"] > 0 or row_counts["medium"] > 0):
                    continue
            elif filt == "unreviewed":
                if reviewed:
                    continue
            elif filt in {"high", "medium", "low", "excluded"}:
                if p_qc != filt:
                    continue
            elif filt == "high_pfnet_ae":
                if pf_ae is None or float(pf_ae) < 0.25:
                    continue

            rng_str = (
                f"{p.get('start')}-{p.get('end')}"
                if p.get("start") is not None and p.get("end") is not None
                else ""
            )
            if search and (
                search not in str(p.get("sequence", "")).lower()
                and search not in rng_str.lower()
                and search != str(p.get("peptide_id"))
            ):
                continue

            items.append(
                {
                    "peptide_id": p["peptide_id"],
                    "start": p.get("start"),
                    "end": p.get("end"),
                    "sequence": p["sequence"],
                    "charge": p["charge"],
                    "max_exchangeable": p.get("max_exchangeable"),
                    "peptide_qc": p_qc,
                    "peptide_qc_manual": bool(p.get("peptide_qc_manual")),
                    "reviewed": reviewed,
                    "manual_rows": manual_n,
                    "row_confidence_counts": row_counts,
                    "pfnet_mean_ae": round(float(pf_ae), 4) if pf_ae is not None else None,
                    "flagged_file_ids": [
                        st["file_id"] for st in statuses if st.get("confidence") in {"medium", "low"}
                    ],
                }
            )

        if filt == "high_pfnet_ae":
            items.sort(key=lambda x: -(x["pfnet_mean_ae"] or 0.0))
        elif filt == "needs_review":
            items.sort(
                key=lambda x: (
                    x["reviewed"],
                    -x["row_confidence_counts"]["low"],
                    -x["row_confidence_counts"]["medium"],
                    -(x["pfnet_mean_ae"] or 0.0),
                )
            )

        total = len(items)
        return {
            "filter": filt,
            "total_matching": total,
            "offset": offset,
            "returned": len(items[offset : offset + limit]),
            "peptides": items[offset : offset + limit],
        }

    def _tool_get_peptide_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        pid = int(args["peptide_id"])
        detail = self._client.get(f"/api/peptides/{pid}")
        pep = detail["peptide"]
        ids = set(args.get("xic_file_ids", []))
        rows = []
        for row in detail.get("rows") or []:
            summary = _compact_row_summary(row)
            if summary["file_id"] in ids:
                summary["xic"] = row["xic"]
            rows.append(summary)
        if ids.difference(r["file_id"] for r in rows):
            raise ValueError("Unknown XIC file ID for this peptide")
        return {
            "peptide": {
                "peptide_id": pep["peptide_id"],
                "sequence": pep["sequence"],
                "charge": pep["charge"],
                "start": pep.get("start"),
                "end": pep.get("end"),
                "max_exchangeable": pep.get("max_exchangeable"),
                "monoisotopic_mz": round(float(pep["monoisotopic_mz"]), 4),
            },
            "peptide_qc": detail.get("peptide_qc"),
            "peptide_qc_manual": detail.get("peptide_qc_manual"),
            "reviewed": detail.get("reviewed"),
            "can_undo": detail.get("can_undo"),
            "fd_by_group": detail.get("fd_by_group"),
            "fd_uptake_da": detail.get("fd_uptake_da"),
            "fd_uptake_pct": detail.get("fd_uptake_pct"),
            "pfnet_mean_ae": detail.get("pfnet_mean_ae"),
            "rows": rows,
        }

    def _scan_peptide(self, params: PeptideScan) -> dict:
        from hxscope.api.analysis import _build_file_labels, _sort_files

        session = self._client.session
        project, store = session.require_open()
        pid = params.peptide_id
        self.progress.check(store, "Loading peptide")

        def check_session():
            self.progress.check(store)
            if session is not self._client.session or session.slice_store is not store:
                raise ValueError("Project changed during scan. Inspect the active project again.")

        # Watch external commits without holding a read transaction across worker execution.
        with session.open_db() as db:
            def generation():
                return db.conn.execute("PRAGMA data_version").fetchone()[0]

            start = generation()
            files = _sort_files(db.list_files())
            labels = _build_file_labels(files)
            measured = {m.file_id for m in db.get_peptide_measurements(pid)}
            ids = params.file_ids or [f.file_id for f in files if f.file_id in measured]
            if not ids or not measured.issuperset(ids):
                raise ValueError("Unknown peptide or measurement.")
            tracked = measured if params.include_detail else ids
            revisions = {fid: store.archive_revision(fid) for fid in tracked}
            jobs = qc.prepare_scan(session, pid, ids, params.max_candidates)
            check_session()
            key = self._scan_cache.key(store, jobs, revisions)
            results = self._scan_cache.get(key)
            cached = results is not None
            peptide = self._activity_label(pid)

            def on_row(job):
                check_session()
                fid = job.params.file_id
                label = labels[fid]
                if not label.startswith(job.file.state + " · "):
                    label = f"{job.file.state} {label}".strip()
                stage = "Reusing scores" if cached else "Optimizing RT"
                self.progress.check(store, stage, (pid, fid), f"{peptide} · {label}")
                if params.follow and self.progress.data.get("state") == "running":
                    self.focus = dict(peptide_id=pid, file_id=fid, tab="detail",
                                      id=secrets.token_hex(12), project_dir=str(project))

            if cached:
                for job, result in zip(jobs, results):
                    on_row(job)
                    result["other_charges_da"] = job.charges
                    self.progress.check(store, reused=1 + len(result["candidates"]))
                detail = self._tool_get_peptide_detail({"peptide_id": pid}) if params.include_detail else None
            else:
                # Build fresh detail while workers score the same decoded slices.
                with ThreadPoolExecutor(max_workers=1) as reader:
                    pending = (reader.submit(self._tool_get_peptide_detail, {"peptide_id": pid})
                               if params.include_detail else None)
                    results = self.scan_pool.run(jobs, self.progress, store, on_row)
                    detail = pending.result() if pending else None
            check_session()
            if (generation() != start or
                    any(store.archive_revision(fid) != rev for fid, rev in revisions.items())):
                raise ValueError("Project data changed during scan. Scan the peptide again.")

        if not cached:
            self._scan_cache.put(key, results)
        if params.top_n is not None:
            for row in results:
                row["candidate_count"] = len(row["candidates"])
                row["candidates"] = row["candidates"][:params.top_n]
        return {"peptide_id": pid, "version": jobs[0].token, "detail": detail, "results": results}

    def close(self) -> None:
        with self.progress.cv:
            if self.progress.data.get("state") in {"running", "paused"}:
                self.progress.control("stop")
        self.scan_pool.close()

    def call_tool(self, name: str, arguments: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        with self._tool_lock:
            return self._call_tool(name, arguments or {})

    def _guard_edit(self, name, args):
        pid = int(args["peptide_id"])
        session = self._client.session
        project, store = session.require_open()
        fid = int(args["file_id"]) if args.get("file_id") is not None else None
        with session.open_db() as db:
            db.conn.execute("BEGIN")
            token = version(db.conn, pid)
            target = db.get_peptide(pid)
            if not target:
                raise ValueError("Unknown peptide")
            rows = db.get_peptide_measurements(pid)
            undo = name == "undo_or_reset" and args.get("action") == "undo_last_override"
            if not undo and args.get("allow_manual") is not True:
                if target.reviewed and name != "set_peptide_reviewed":
                    raise ValueError("Reviewed peptide protected")
                if name == "set_peptide_qc" and target.qc_status:
                    raise ValueError("Manual peptide QC protected")
                if name not in {"set_peptide_qc", "set_peptide_reviewed"}:
                    group = args.get("reference_group") if name in {"sync_rt_window", "sync_masked_channels"} else None
                    if group or name in {"sync_rt_window", "sync_masked_channels"} or args.get("action") == "reset_peptide":
                        fid = None
                    relevant = {f.file_id for f in db.list_files() if not group or f.reference_group == group}
                    if any(m.is_manual and m.file_id in relevant and (fid is None or m.file_id == fid)
                           for m in rows):
                        raise ValueError("Existing manual edit protected. Explicit authorization required.")
        if name == "commit_window_override":
            trial = next((t for t in self._trials if t["id"] == args.get("preview_id")), None)
            if (not trial or trial["session"] is not session or trial["store"] is not store or
                    trial["row"] != (pid, fid) or trial["version"] != token or
                    time.monotonic() > trial["expires"]):
                raise ValueError("Missing, expired or stale preview. Preview this row again.")
            for key, value in trial["params"].items():
                if key in args and args[key] != value:
                    raise ValueError("Parameters differ from the preview. Preview again.")
                args[key] = value
            if args.get("confidence_override") is not None:
                raise ValueError("Use set_row_confidence separately")
        label = self._activity_label(pid)
        if fid is not None:
            label += f" · F{fid}"
        return ai_edit.set(dict(pid=pid, project=project, version=token,
            label=f"AI · {label} · {(args['action'] if name == 'undo_or_reset' else name).replace('_', ' ')}",
            preview=trial["data"]["measurement"] if name == "commit_window_override" else None,
            reason=str(args.get("reason") or args.get("action") or name.replace("_", " "))[:500],
            created=args.get("created")))

    def _call_tool(self, name, args):
        try:
            if not isinstance(args, dict):
                raise ValueError("Tool arguments must be an object.")
            args = dict(args)
            ctx = None
            if name in _MUTATING_TOOLS and name not in {"run_pfnet", "open_project"}:
                if name != "undo_or_reset":
                    self.progress.check(self._client.session.slice_store, "Saving")
                ctx = self._guard_edit(name, args)
            try:
                content, summary = self._dispatch_tool(name, args)
            finally:
                if ctx is not None:
                    ai_edit.reset(ctx)
            self._record_activity(name, args, summary, ok=True)
            return {"content": content, "isError": False}
        except (RuntimeError, KeyError, ValueError, TypeError, OSError, sqlite3.Error, OverflowError) as exc:
            msg = str(exc)
            self._record_activity(name, args, f"Error: {msg[:100]}", ok=False)
            return {
                "content": [{"type": "text", "text": f"Error: {msg}"}],
                "isError": True,
            }

    def _dispatch_tool(self, name: str, args: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
        if name == "scan_peptide_qc":
            result = self._scan_peptide(PeptideScan.model_validate(args))
            text = json.dumps(result, separators=(",", ":"))
            return [{"type": "text", "text": text}], f"Scanned {len(result['results'])} rows"
        if name in qc.TOOLS:
            params = qc.TOOLS[name].model_validate(args)
            session = self._client.session
            if name == "qc_session":
                if params.action == "start":
                    result = self.progress.start(params.total, session.require_open()[1])
                    self.progress.data["project_dir"] = str(session.project_dir)
                elif params.action == "finish":
                    result = self.progress.control("finish")
                    self.scan_pool.close()
                else:
                    result = self.progress.data.copy()
                label = "QC " + params.action
            else:
                label = {"batch_evaluate_windows": "Comparing windows", "optimize_rt_window": "Optimizing RT",
                         "diagnose_interference": "Checking interference"}[name]
                self.progress.check(session.slice_store, label)
                result = qc.evaluate(session, params, self.progress)
                label += f" · {len(result['candidates']) + 1} fits"
            return [{"type": "text", "text": json.dumps(result)}], label
        if name in workflow.TOOLS:
            params = workflow.TOOLS[name].model_validate(args)
            if name == "focus_ui":
                session = self._client.session
                with session.open_db() as db:
                    if not db.get_peptide(params.peptide_id):
                        raise ValueError("Unknown peptide.")
                    if params.file_id is not None and not db.get_measurement(
                        params.peptide_id, params.file_id
                    ):
                        raise ValueError("Unknown file for peptide.")
                    trial = None
                    if params.preview_id is not None:
                        if params.file_id is None or params.tab != "detail":
                            raise ValueError("A preview requires a file and the detail tab.")
                        trial = next((t for t in self._trials if t["id"] == params.preview_id), None)
                        if (not trial or trial["session"] is not session or
                                trial["project"] != session.project_dir or trial["store"] is not session.slice_store or
                                trial["version"] != version(db.conn, params.peptide_id) or
                                trial["row"] != (params.peptide_id, params.file_id) or
                                time.monotonic() > trial["expires"]):
                            raise ValueError("Preview expired or belongs to a different row. Preview again.")
                        current = db.get_measurement(params.peptide_id, params.file_id)
                        if any(getattr(current, k) != trial["before"][k] for k in
                               ("rt_start_min", "rt_end_min", "fit_mode", "masked_channels", "uptake_da")):
                            raise ValueError("Measurement changed. Preview again.")
                focus = {
                    **params.model_dump(exclude_none=True),
                    "file_id": params.file_id,
                    "id": secrets.token_hex(12),
                    "project_dir": str(session.project_dir),
                }
                result = {"requested": True, **focus}
                if trial:
                    focus["_trial"] = trial
                if params.file_id is not None:
                    self.progress.check(session.slice_store, "Inspecting", (params.peptide_id, params.file_id),
                                        self._activity_label(params.peptide_id) + f" · F{params.file_id}")
                self.focus = focus
                label = f"Focus {params.tab}"
            elif name == "find_qc_outliers":
                result = workflow.find_outliers(self._client.session, params)
                label = f"Flagged {result['total_flagged']} of {result['scanned']} rows"
            elif name == "render_uptake_curve":
                detail = self._client.get(f"/api/peptides/{params.peptide_id}")
                png, caption = render_uptake_png(detail, params.unit)
                return [
                    {"type": "image", "mimeType": "image/png", "data": png_to_base64(png)},
                    {"type": "text", "text": json.dumps(caption)},
                ], "Rendered uptake"
            elif name == "export_hxms":
                result = workflow.export_project(self._client.session, params)
                label = f"Exported {result['total_rows']} HXMS rows"
            elif name == "run_pfnet":
                prior = self._client.get("/api/pfnet/status").get("result") or {}
                options = {
                    k: v
                    for k, v in (prior.get("options") or {}).items()
                    if k in workflow.RunPfnet.model_fields
                }
                options.update(args)
                payload = workflow.RunPfnet.model_validate(options).model_dump()
                result = self._client.post("/api/pfnet/run", payload)
                result["previous_ae_mean"] = prior.get("ae_mean")
                label = f"Started PFNet job {result['job_id']}"
            else:
                result = self._client.get(f"/api/jobs/{params.job_id}")
                if not result.get("name", "").startswith("PFNet "):
                    raise ValueError("Expected a PFNet job ID.")
                result.pop("logs", None)
                label = f"PFNet job {params.job_id} · {result['status']}"
            return [{"type": "text", "text": json.dumps(result)}], label

        if name == "open_project":
            pdir = str(args["project_dir"])
            res = self._client.post("/api/project/open", {"project_dir": pdir})
            self.focus = None
            summary_obj = {
                "loaded": res.get("loaded"),
                "name": res.get("name"),
                "project_dir": res.get("project_dir"),
                "peptides_count": len(res.get("peptides") or []),
                "files_count": len(res.get("files") or []),
            }
            return (
                [{"type": "text", "text": json.dumps(summary_obj, indent=2)}],
                f"Opened {summary_obj.get('name') or pdir}",
            )

        if name == "get_project_summary":
            obj = self._tool_get_project_summary()
            return (
                [{"type": "text", "text": json.dumps(obj, indent=2)}],
                f"Read project summary ({obj.get('name', 'unloaded')})",
            )

        if name == "list_peptides":
            obj = self._tool_list_peptides(args)
            return (
                [{"type": "text", "text": json.dumps(obj, indent=2)}],
                f"Listed {obj['returned']}/{obj['total_matching']} peptides ({obj['filter']})",
            )

        if name == "get_peptide_detail":
            obj = self._tool_get_peptide_detail(args)
            return (
                [{"type": "text", "text": json.dumps(obj, indent=2)}],
                "Inspected peptide",
            )

        if name == "render_peptide_spectra":
            pid = int(args["peptide_id"])
            file_ids = args.get("file_ids")
            max_rows = int(args.get("max_rows") or 6)
            detail = self._client.get(f"/api/peptides/{pid}")
            png_bytes, rendered_ids = render_peptide_rows_png(
                detail,
                file_ids=[int(f) for f in file_ids] if file_ids else None,
                max_rows=max_rows,
            )
            rendered_rows = [
                _compact_row_summary(r)
                for r in (detail.get("rows") or [])
                if int(r["file"]["file_id"]) in set(rendered_ids)
            ]
            # Strip full channel intensity arrays in image caption text to keep payload crisp
            caption_rows = [
                {k: v for k, v in rr.items() if k not in {"observed_intensities", "fitted_intensities"}}
                for rr in rendered_rows
            ]
            return (
                [
                    {
                        "type": "image",
                        "data": png_to_base64(png_bytes),
                        "mimeType": "image/png",
                    },
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "peptide_id": pid,
                                "sequence": detail["peptide"]["sequence"],
                                "charge": detail["peptide"]["charge"],
                                "rendered_file_ids": rendered_ids,
                                "rows": caption_rows,
                            },
                            indent=2,
                        ),
                    },
                ],
                f"Rendered {len(rendered_ids)} spectra",
            )

        if name == "preview_window_override":
            session = self._client.session
            project = session.project_dir
            pid = int(args["peptide_id"])
            fid = int(args["file_id"])
            from hxscope.api.analysis import _build_file_labels, _normalize_display, _sort_files
            store = session.slice_store
            self.progress.check(store, "Validating")
            with session.open_db() as db:
                db.conn.execute("BEGIN")
                token = version(db.conn, pid)
                if args.get("version", token) != token:
                    raise ValueError("Measurements changed since candidate search")
                files = _sort_files(db.list_files())
                rows = {m.file_id: m for m in db.get_peptide_measurements(pid)}
                if fid not in rows:
                    raise ValueError("Unknown measurement")
                _normalize_display(rows.values(), {f.file_id:f for f in files}, db.get_peptide(pid), db.load_config())
                bm = asdict(rows[fid])
                label = _build_file_labels(files).get(fid)
            w = qc.Window.model_validate({k: args[k] for k in qc.Window.model_fields if k in args})
            if w.masked_channels and min(w.masked_channels) < 0:
                raise ValueError("Invalid mask")
            if w.rt_start_min >= w.rt_end_min:
                raise ValueError("Invalid RT range")
            params = dict(rt_start_min=w.rt_start_min, rt_end_min=w.rt_end_min,
                          fit_mode=w.fit_mode or bm["fit_mode"],
                          masked_channels=bm["masked_channels"] if w.masked_channels is None else w.masked_channels)
            prev_resp = self._client.post(f"/api/peptides/{pid}/files/{fid}/evaluate",
                                          {**params, "commit": False, "fast_patch": True})
            am = prev_resp["measurement"]
            if any(k >= len(prev_resp["envelope"]["observed_intensities"]) for k in params["masked_channels"]):
                raise ValueError("Mask outside isotope range")
            diff_summary = {
                "peptide_id": pid,
                "file_id": fid,
                "label": label,
                "before": {
                    "rt_window": [round(bm["rt_start_min"], 4), round(bm["rt_end_min"], 4)],
                    "fit_mode": bm["fit_mode"],
                    "masked_channels": bm["masked_channels"],
                    "r2": round(bm["r2"], 4),
                    "cosine": round(bm["cosine"], 4),
                    "snr": round(bm["snr"], 2),
                    "uptake_da": bm["uptake_da"],
                    "uptake_pct": bm["uptake_pct"],
                    "confidence": bm["confidence"],
                },
                "preview": {
                    "rt_window": [round(am["rt_start_min"], 4), round(am["rt_end_min"], 4)],
                    "fit_mode": am["fit_mode"],
                    "masked_channels": am["masked_channels"],
                    "r2": round(am["r2"], 4),
                    "cosine": round(am["cosine"], 4),
                    "snr": round(am["snr"], 2),
                    "uptake_da": am["uptake_da"],
                    "uptake_pct": am["uptake_pct"],
                    "confidence": am["confidence"],
                    "status_note": am["status_note"],
                    "pfnet": prev_resp["envelope"].get("pfnet"),
                    **{key: prev_resp["envelope"][key] for key in (
                        "observed_intensities", "fitted_intensities", "residuals"
                    )},
                },
            }
            content: list[dict[str, Any]] = []
            if args.get("render_comparison") is True:
                detail = self._client.get(f"/api/peptides/{pid}")
                comp_png = render_preview_comparison_png(detail, fid, prev_resp)
                content.append(
                    {
                        "type": "image",
                        "data": png_to_base64(comp_png),
                        "mimeType": "image/png",
                    }
                )
            if self._client.session is not session or session.project_dir != project:
                raise ValueError("Project changed. Preview again.")
            with session.open_db() as db:
                if store is not session.slice_store or token != version(db.conn, pid):
                    raise ValueError("Measurement changed. Preview again.")
            self.progress.check(store, evaluated=True)
            preview_id = secrets.token_hex(12)
            self._trials.append({
                "id": preview_id, "session": session, "project": project, "row": (pid, fid),
                "expires": time.monotonic() + 300, "before": bm,
                "version": token, "params": params, "store": store,
                "data": {"measurement": am, "envelope": prev_resp["envelope"]},
            })
            diff_summary["preview_id"] = preview_id
            content.append({"type": "text", "text": json.dumps(diff_summary, indent=2)})
            return content, "Previewed override"

        if name == "commit_window_override":
            pid = int(args["peptide_id"])
            fid = int(args["file_id"])
            payload = {
                "rt_start_min": float(args["rt_start_min"]),
                "rt_end_min": float(args["rt_end_min"]),
                "fit_mode": str(args.get("fit_mode") or "unimodal"),
                "masked_channels": [int(k) for k in (args.get("masked_channels") or [])],
                "confidence_override": args.get("confidence_override"),
                "commit": True,
                "fast_patch": True,
            }
            resp = self._client.post(f"/api/peptides/{pid}/files/{fid}/evaluate", payload)
            m = resp.get("measurement")
            if m is None and resp.get("rows"):
                row = next((r for r in resp["rows"] if int(r["file"]["file_id"]) == fid), None)
                m = row["measurement"] if row else None
            out = {
                "committed": True,
                "peptide_id": pid,
                "file_id": fid,
                "peptide_qc": resp.get("peptide_qc"),
                "confidence_counts": resp.get("confidence_counts"),
                "measurement": {
                    "rt_start_min": m["rt_start_min"],
                    "rt_end_min": m["rt_end_min"],
                    "fit_mode": m["fit_mode"],
                    "masked_channels": m["masked_channels"],
                    "r2": round(m["r2"], 4),
                    "cosine": round(m["cosine"], 4),
                    "uptake_da": m["uptake_da"],
                    "uptake_pct": m["uptake_pct"],
                    "confidence": m["confidence"],
                }
                if m
                else None,
            }
            return (
                [{"type": "text", "text": json.dumps(out, indent=2)}],
                "Saved override",
            )

        if name == "set_row_confidence":
            pid = int(args["peptide_id"])
            fid = int(args["file_id"])
            conf = str(args["confidence"])
            resp = self._client.post(
                f"/api/peptides/{pid}/files/{fid}/confidence",
                {"confidence": conf, "fast_patch": True},
            )
            out = {
                "updated": True,
                "peptide_id": pid,
                "file_id": fid,
                "confidence": conf,
                "peptide_qc": resp.get("peptide_qc"),
                "confidence_counts": resp.get("confidence_counts"),
            }
            return (
                [{"type": "text", "text": json.dumps(out, indent=2)}],
                f"Set confidence to {conf}",
            )

        if name == "sync_rt_window":
            pid = int(args["peptide_id"])
            resp = self._client.post(
                f"/api/peptides/{pid}/sync-rt",
                {
                    "rt_start_min": float(args["rt_start_min"]),
                    "rt_end_min": float(args["rt_end_min"]),
                    "reference_group": args.get("reference_group"),
                },
            )
            out = {
                "synced": True,
                "peptide_id": pid,
                "peptide_qc": resp.get("peptide_qc"),
                "rows_count": len(resp.get("rows") or []),
            }
            return (
                [{"type": "text", "text": json.dumps(out, indent=2)}],
                "Synced RT window",
            )

        if name == "sync_masked_channels":
            pid = int(args["peptide_id"])
            mask = [int(k) for k in (args.get("masked_channels") or [])]
            resp = self._client.post(
                f"/api/peptides/{pid}/sync-mask",
                {
                    "masked_channels": mask,
                    "reference_group": args.get("reference_group"),
                    "include_reference": bool(args.get("include_reference", False)),
                },
            )
            out = {
                "synced": True,
                "peptide_id": pid,
                "masked_channels": mask,
                "peptide_qc": resp.get("peptide_qc"),
            }
            return (
                [{"type": "text", "text": json.dumps(out, indent=2)}],
                f"Synced mask {mask}",
            )

        if name == "set_peptide_qc":
            pid = int(args["peptide_id"])
            conf_raw = str(args["confidence"])
            conf_val = None if conf_raw == "auto" else conf_raw
            resp = self._client.post(f"/api/peptides/{pid}/qc", {"confidence": conf_val})
            out = {
                "updated": True,
                "peptide_id": pid,
                "peptide_qc": resp.get("peptide_qc"),
                "peptide_qc_manual": resp.get("peptide_qc_manual"),
            }
            return (
                [{"type": "text", "text": json.dumps(out, indent=2)}],
                f"Set peptide QC to {conf_raw}",
            )

        if name == "set_peptide_reviewed":
            pid = int(args["peptide_id"])
            rev = bool(args["reviewed"])
            resp = self._client.post(f"/api/peptides/{pid}/reviewed", {"reviewed": rev})
            out = {
                "updated": True,
                "peptide_id": pid,
                "reviewed": resp.get("reviewed"),
            }
            return (
                [{"type": "text", "text": json.dumps(out, indent=2)}],
                f"Set reviewed={rev}",
            )

        if name == "undo_or_reset":
            pid = int(args["peptide_id"])
            action = str(args["action"])
            if action == "undo_last_override":
                resp = self._client.post(f"/api/peptides/{pid}/undo", {})
                label = "Undid last override"
            elif action == "reset_row":
                if "file_id" not in args:
                    raise ValueError("file_id is required for action='reset_row'")
                fid = int(args["file_id"])
                resp = self._client.post(f"/api/peptides/{pid}/files/{fid}/reset", {})
                label = "Reset row to auto"
            elif action == "reset_peptide":
                resp = self._client.post(f"/api/peptides/{pid}/reset", {})
                label = "Reset all rows to auto"
            else:
                raise ValueError(f"Unsupported undo_or_reset action: {action}")
            out = {
                "ok": True,
                "action": action,
                "peptide_id": pid,
                "peptide_qc": resp.get("peptide_qc"),
                "can_undo": resp.get("can_undo"),
            }
            return [{"type": "text", "text": json.dumps(out, indent=2)}], label

        raise ValueError(f"Unknown MCP tool: {name}")

    # --- JSON-RPC 2.0 Dispatcher ---

    def handle_jsonrpc(self, msg: Any) -> Optional[dict[str, Any]]:
        """Process a single JSON-RPC 2.0 message; returns None for notifications."""
        if not isinstance(msg, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid JSON-RPC request"},
            }

        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") or {}
        is_notification = "id" not in msg

        if is_notification or method.startswith("notifications/"):
            return None

        try:
            if method == "initialize":
                req_ver = str(params.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSIONS[0])
                chosen = (
                    req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
                )
                result: dict[str, Any] = {
                    "protocolVersion": chosen,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "HXScope",
                        "version": __version__,
                    },
                    "instructions": (
                        "HXScope MCP server for HX-MS spectral quality control. "
                        "Report peptides by range and sequence (16–25 FSNPEEAKKF). Keep peptide IDs internal. "
                        "Use scan_peptide_qc once per peptide for detail, diagnostics and ranked windows. "
                        "It handles live row focus during qc_session. Use get_peptide_detail for extra XICs. "
                        "For row-by-row QC use optimize_rt_window once per row. Read baseline diagnostics "
                        "from the result and skip diagnose_interference for the same version. "
                        "Render images only on explicit user request. Never pause for display. "
                        "Use preview_window_override before commit_window_override, and avoid "
                        "marking peptides reviewed unless explicitly requested."
                    ),
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.list_tools()}
            elif method == "tools/call":
                tname = str(params.get("name") or "")
                targs = params.get("arguments") or {}
                result = self.call_tool(tname, targs)
            elif method == "resources/list":
                result = {"resources": self.list_resources()}
            elif method == "resources/read":
                uri = str(params.get("uri") or "")
                result = {"contents": self.read_resource(uri)}
            elif method == "prompts/list":
                result = {"prompts": self.list_prompts()}
            elif method == "prompts/get":
                pname = str(params.get("name") or "")
                pargs = params.get("arguments") or {}
                result = self.get_prompt(pname, pargs)
            else:
                if is_notification:
                    return None
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }

            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except Exception as exc:  # noqa: BLE001
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    def serve_stdio(self) -> int:
        """Run standard newline-delimited JSON-RPC 2.0 MCP server on stdin/stdout."""
        stdin = sys.stdin
        stdout = sys.stdout
        for raw_line in stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                stdout.write(json.dumps(err_resp, separators=(",", ":")) + "\n")
                stdout.flush()
                continue
            resp = self.handle_jsonrpc(msg)
            if resp is not None:
                stdout.write(json.dumps(resp, separators=(",", ":")) + "\n")
                stdout.flush()
        return 0
