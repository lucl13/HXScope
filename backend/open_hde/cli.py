"""Command-line interface for OpenHDE."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from open_hde.io.peptide_list import PeptideColumnMapping, preview_peptide_list
from open_hde.models import AnalysisConfig
from open_hde.pipeline import InputFileEntry, build_project
from open_hde.storage.project_db import ProjectDB


def _cmd_inspect_peptides(args: argparse.Namespace) -> int:
    prev = preview_peptide_list(args.path, max_rows=args.rows)
    print(
        json.dumps(
            {
                "columns": prev.columns,
                "total_rows": prev.total_rows,
                "detected_delimiter": prev.detected_delimiter,
                "sheet_names": prev.sheet_names,
                "suggested_mapping": prev.suggested_mapping,
                "suggested_rt_unit": prev.suggested_rt_unit,
                "sample_rows": prev.sample_rows[:5],
            },
            indent=2,
        )
    )
    return 0


def _cmd_build(args: argparse.Namespace) -> int:
    with open(args.manifest, "r", encoding="utf-8") as fh:
        spec = json.load(fh)

    col_map = PeptideColumnMapping(**spec["column_mapping"])
    cfg = AnalysisConfig(**spec.get("config", {}))
    files = [InputFileEntry(**entry) for entry in spec["files"]]

    def on_progress(stage: str, cur: int, tot: int, msg: str) -> None:
        print(f"[{stage} {cur}/{tot}] {msg}", flush=True)

    summary = build_project(
        project_dir=args.output,
        project_name=spec.get("project_name", Path(args.output).stem),
        peptide_list_path=spec["peptide_list"],
        column_mapping=col_map,
        input_files=files,
        fasta_path=spec.get("fasta"),
        config=cfg,
        progress_callback=on_progress,
    )
    print(
        json.dumps(
            {
                "project_dir": summary.project_dir,
                "peptides_count": summary.peptides_count,
                "files_count": summary.files_count,
                "confidence_counts": summary.confidence_counts,
                "resolved_rt_unit": summary.import_report.resolved_rt_unit,
                "warnings": summary.import_report.warnings,
            },
            indent=2,
        )
    )
    return 0


def _cmd_export_csv(args: argparse.Namespace) -> int:
    with ProjectDB(args.project) as db:
        out = db.export_uptake_csv(args.output)
    print(f"Exported CSV to {out}")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run("open_hde.api.app:app", host=args.host, port=args.port, reload=args.reload)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="open-hde", description="OpenHDE CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_insp = sub.add_parser("inspect-peptides", help="Preview an arbitrary peptide list and suggested column mapping")
    p_insp.add_argument("path", help="Path to CSV/TSV/TXT/XLSX peptide list")
    p_insp.add_argument("--rows", type=int, default=10)
    p_insp.set_defaults(func=_cmd_inspect_peptides)

    p_build = sub.add_parser("build", help="Build a .hdxproj archive from a JSON manifest")
    p_build.add_argument("manifest", help="Path to build manifest JSON")
    p_build.add_argument("-o", "--output", required=True, help="Output .hdxproj directory")
    p_build.set_defaults(func=_cmd_build)

    p_exp = sub.add_parser("export-csv", help="Export measurements from a .hdxproj to CSV")
    p_exp.add_argument("project", help="Path to .hdxproj directory")
    p_exp.add_argument("-o", "--output", required=True, help="Output CSV path")
    p_exp.set_defaults(func=_cmd_export_csv)

    p_srv = sub.add_parser("serve", help="Run the FastAPI backend server")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8765)
    p_srv.add_argument("--reload", action="store_true")
    p_srv.set_defaults(func=_cmd_serve)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
