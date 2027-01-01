"""Command-line interface for HXScope."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path

from hxscope import __version__
from hxscope.updates import check


def _cmd_install_baf2sql(args: argparse.Namespace) -> int:
    from hxscope.io.vendor_readers import (
        BAF2SQL_SOURCE,
        get_baf2sql_status,
        install_baf2sql_library,
    )

    status = get_baf2sql_status()
    if status["available"]:
        print(json.dumps(status, indent=2))
        return 0
    if not status["installable"]:
        print(status["reason"], file=sys.stderr)
        return 1
    print(f"Bruker's baf2sql library (~{status['size_mb']} MB) comes from gtluu/pyBaf2Sql: {BAF2SQL_SOURCE}")
    print(f"Subject to Bruker's license terms. Install on {status['platform']} at {status['target_path']}.")
    accepted = args.accept_terms
    if not accepted and sys.stdin.isatty():
        try:
            accepted = input("Acknowledge the source and accept Bruker's license terms? [y/N] ").strip().lower() in {"y", "yes"}
        except (EOFError, KeyboardInterrupt):
            accepted = False
    if not accepted:
        print("Not installed. Explicit consent is required; use --accept-terms for headless installation.", file=sys.stderr)
        return 1
    try:
        print(json.dumps(install_baf2sql_library(accepted_terms=True), indent=2))
        return 0
    except (ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _cmd_inspect_peptides(args: argparse.Namespace) -> int:
    from hxscope.io.peptide_list import preview_peptide_list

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
    from hxscope.io.fasta import project_protein
    from hxscope.io.peptide_list import PeptideColumnMapping
    from hxscope.models import AnalysisConfig
    from hxscope.pipeline import InputFileEntry, build_project

    with open(args.manifest, "r", encoding="utf-8") as fh:
        spec = json.load(fh)

    try:
        protein = project_protein(spec.get("fasta"), spec.get("protein_sequence"))
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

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
        protein=protein,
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


def _cmd_demo(args: argparse.Namespace) -> int:
    from hxscope.demo import create_demo_project

    summary = create_demo_project(args.output)
    print(
        json.dumps(
            {
                "project_dir": summary.project_dir,
                "peptides_count": summary.peptides_count,
                "files_count": summary.files_count,
                "confidence_counts": summary.confidence_counts,
            },
            indent=2,
        )
    )
    return 0


def _cmd_export_csv(args: argparse.Namespace) -> int:
    from hxscope.storage.project_db import ProjectDB

    with ProjectDB(args.project) as db:
        out = db.export_uptake_csv(args.output)
    print(f"Exported CSV to {out}")
    return 0


def _cmd_export_hxms(args: argparse.Namespace) -> int:
    from hxscope.io.hxms_export import HxmsExportOptions, export_hxms_file
    from hxscope.storage.project_db import ProjectDB
    from hxscope.storage.slice_store import SliceStore

    confs = tuple(
        c.strip().lower()
        for c in args.include_confidences.split(",")
        if c.strip().lower() in {"high", "medium", "low"}
    ) or ("high", "medium", "low")
    opts = HxmsExportOptions(
        protein_name=args.protein_name,
        protein_state=args.protein_state,
        temperature_k=args.temperature,
        ph_read=args.ph,
        d2o_saturation=args.d2o,
        include_confidences=confs,  # type: ignore[arg-type]
        respect_peptide_qc=not args.ignore_peptide_qc,
        envelope_source=args.envelope_source,
        match_mode=args.match_mode,
    )
    store = SliceStore(args.project)
    with ProjectDB(args.project) as db:
        out, stats = export_hxms_file(db, store, args.output, options=opts)
    print(f"Exported HXMS to {out} ({json.dumps(stats)})")
    return 0


def _cmd_import_hxms(args: argparse.Namespace) -> int:
    from hxscope.io.hxms_import import load_hxms_to_project

    summary = load_hxms_to_project(
        args.hxms,
        output_project_dir=args.output,
        project_name=args.name,
    )
    print(json.dumps(summary, indent=2))
    return 0


def _resolve_demo_dir(explicit_project: str | None = None) -> Path:
    if explicit_project:
        return Path(explicit_project).resolve()
    preferred = Path.home() / ".hxscope" / "demo_protein.hdxproj"
    try:
        preferred.parent.mkdir(parents=True, exist_ok=True)
        return preferred
    except OSError:
        return Path(tempfile.gettempdir()) / "hxscope_demo.hdxproj"


def _open_browser_when_ready(host: str, port: int, url: str, timeout_sec: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.25):
                try:
                    webbrowser.open(url)
                except Exception:
                    pass
                return
        except OSError:
            time.sleep(0.15)


def _serve_stdio_http_bridge(base_url: str | None) -> int:
    """Bridge stdio MCP JSON-RPC directly to a running HXScope server's /mcp endpoint."""
    import secrets
    import urllib.error
    import urllib.request

    from hxscope.mcp.local import (
        discover_server,
        local_opener,
        local_token,
        loopback_url,
    )

    opener = local_opener()
    session_id = None
    bridge_id = secrets.token_hex(16)
    endpoint = ""

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err, separators=(",", ":")) + "\n")
            sys.stdout.flush()
            continue

        req_id = msg.get("id") if isinstance(msg, dict) else None
        is_notif = isinstance(msg, dict) and "id" not in msg
        try:
            url = loopback_url(base_url) if base_url else discover_server(opener, endpoint.removesuffix("/mcp"))
            if endpoint != url + "/mcp":
                endpoint = url + "/mcp"
                session_id = None
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Authorization": "Bearer " + local_token(),
                "X-HXScope-Bridge": bridge_id,
            }
            if session_id:
                headers["Mcp-Session-Id"] = session_id
            req = urllib.request.Request(endpoint, data=line.encode("utf-8"), headers=headers)
            with opener.open(req, timeout=120.0) as resp:
                session_id = resp.headers.get("Mcp-Session-Id", session_id)
                body = resp.read().decode("utf-8", errors="replace").strip()
                if body and not is_notif:
                    sys.stdout.write(body + "\n")
                    sys.stdout.flush()
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace").strip()
            if not is_notif:
                if body.startswith("{"):
                    try:
                        parsed = json.loads(body)
                        if isinstance(parsed, dict) and "jsonrpc" in parsed:
                            parsed["id"] = req_id
                            sys.stdout.write(json.dumps(parsed, separators=(",", ":")) + "\n")
                            sys.stdout.flush()
                            continue
                    except json.JSONDecodeError:
                        pass
                err = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": body or f"HTTP {exc.code}"},
                }
                sys.stdout.write(json.dumps(err, separators=(",", ":")) + "\n")
                sys.stdout.flush()
        except (OSError, ValueError) as exc:
            if not is_notif:
                err = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32001,
                        "message": (
                            f"Cannot reach HXScope ({exc}). "
                            "Start HXScope or pass --project for standalone mode."
                        ),
                    },
                }
                sys.stdout.write(json.dumps(err, separators=(",", ":")) + "\n")
                sys.stdout.flush()
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    if args.url or args.auto:
        return _serve_stdio_http_bridge(args.url)

    from hxscope.api.app import create_app
    from hxscope.demo import create_demo_project
    from hxscope.mcp.client import AsgiBackendClient
    from hxscope.mcp.server import HxscopeMCPServer

    proj_dir: str | None = None
    if args.demo:
        demo_dir = _resolve_demo_dir(args.project)
        if not (demo_dir / "project.sqlite").exists():
            create_demo_project(demo_dir)
        proj_dir = str(demo_dir)
    elif args.project:
        proj_dir = str(Path(args.project).resolve())

    app = create_app(project_dir=proj_dir)
    server = HxscopeMCPServer(AsgiBackendClient(app))
    try:
        return server.serve_stdio()
    finally:
        server.close()


def _cmd_install_skill(args: argparse.Namespace) -> int:
    from hxscope.mcp.installer import install_skill

    try:
        res = install_skill(args.target)
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(res, indent=2))
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from hxscope.demo import create_demo_project

    if args.demo:
        demo_dir = _resolve_demo_dir(args.project)
        if (demo_dir / "project.sqlite").exists():
            print(f"Opening demo project: {demo_dir}", flush=True)
        else:
            print(f"Generating synthetic demo project: {demo_dir}", flush=True)
            create_demo_project(demo_dir)
        os.environ["HXSCOPE_PROJECT"] = str(demo_dir)
    elif args.project:
        os.environ["HXSCOPE_PROJECT"] = str(Path(args.project).resolve())

    browser_host = {"0.0.0.0": "127.0.0.1", "": "127.0.0.1", "::": "::1"}.get(args.host, args.host)
    os.environ["HXSCOPE_BIND_HOST"] = args.host
    listener = None
    if args.port == 0:
        listener = uvicorn.Config("hxscope.api.app:app", host=args.host, port=0).bind_socket()
        args.port = listener.getsockname()[1]
    authority = f"[{browser_host}]" if ":" in browser_host else browser_host
    url = f"http://{authority}:{args.port}"
    if browser_host in {"localhost", "127.0.0.1", "::1"}:
        os.environ["HXSCOPE_SERVE_URL"] = url
    print(f"HXScope v{__version__} running at {url}", flush=True)

    if args.open:
        threading.Thread(
            target=_open_browser_when_ready,
            args=(browser_host, args.port, url),
            daemon=True,
        ).start()

    if listener is not None and not args.reload:
        config = uvicorn.Config("hxscope.api.app:app", host=args.host, port=args.port, proxy_headers=False)
        with listener:
            uvicorn.Server(config).run(sockets=[listener])
        return 0

    uvicorn.run(
        "hxscope.api.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        fd=listener.fileno() if listener else None,
        proxy_headers=False,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hxscope", description="HXScope CLI")
    parser.add_argument("--version", action="version", version=f"HXScope {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    update = sub.add_parser("update", help="Check PyPI and offer to update HXScope")
    update.add_argument("--check", action="store_true", help="Check without installing")

    baf = sub.add_parser("install-baf2sql", help="Install optional Bruker BAF support on this host")
    baf.add_argument("--accept-terms", action="store_true", help="Acknowledge gtluu/pyBaf2Sql as the source and accept Bruker's baf2sql license terms")
    baf.set_defaults(func=_cmd_install_baf2sql)

    p_insp = sub.add_parser(
        "inspect-peptides",
        help="Preview an arbitrary peptide list and suggested column mapping",
    )
    p_insp.add_argument("path", help="Path to CSV/TSV/TXT/XLSX peptide list")
    p_insp.add_argument("--rows", type=int, default=10)
    p_insp.set_defaults(func=_cmd_inspect_peptides)

    p_build = sub.add_parser("build", help="Build a .hdxproj archive from a JSON manifest")
    p_build.add_argument("manifest", help="JSON manifest with a required fasta path or protein_sequence")
    p_build.add_argument("-o", "--output", required=True, help="Output .hdxproj directory")
    p_build.set_defaults(func=_cmd_build)

    p_demo = sub.add_parser(
        "demo", help="Generate a realistic synthetic demo .hdxproj for immediate UI exploration"
    )
    p_demo.add_argument("-o", "--output", default="demo_protein.hdxproj", help="Output .hdxproj directory")
    p_demo.set_defaults(func=_cmd_demo)

    p_exp = sub.add_parser("export-csv", help="Export measurements from a .hdxproj to CSV")
    p_exp.add_argument("project", help="Path to .hdxproj directory")
    p_exp.add_argument("-o", "--output", required=True, help="Output CSV path")
    p_exp.set_defaults(func=_cmd_export_csv)

    p_hxms = sub.add_parser("export-hxms", help="Export curated envelopes from a .hdxproj to HXMS v1.0")
    p_hxms.add_argument("project", help="Path to .hdxproj directory")
    p_hxms.add_argument("-o", "--output", required=True, help="Output .hxms path")
    p_hxms.add_argument("--protein-name", default=None)
    p_hxms.add_argument("--protein-state", default="APO")
    p_hxms.add_argument("--temperature", type=float, default=293.15)
    p_hxms.add_argument("--ph", type=float, default=6.17)
    p_hxms.add_argument("--d2o", type=float, default=None)
    p_hxms.add_argument("--include-confidences", default="high,medium,low")
    p_hxms.add_argument("--envelope-source", choices=["observed", "fitted"], default="observed")
    p_hxms.add_argument("--match-mode", choices=["fine", "centroid", "none"], default="fine")
    p_hxms.add_argument("--ignore-peptide-qc", action="store_true")
    p_hxms.set_defaults(func=_cmd_export_hxms)

    p_imphx = sub.add_parser("import-hxms", help="Import an existing .hxms file into a .hdxproj archive")
    p_imphx.add_argument("hxms", help="Path to input .hxms file")
    p_imphx.add_argument("-o", "--output", required=True, help="Output .hdxproj directory")
    p_imphx.add_argument("--name", default=None, help="Optional project display name")
    p_imphx.set_defaults(func=_cmd_import_hxms)

    p_srv = sub.add_parser("serve", help="Run the FastAPI backend (and built UI if available)")
    p_srv.add_argument("--project", default=None, help="Optional .hdxproj directory to open on startup")
    p_srv.add_argument(
        "--demo",
        action="store_true",
        help="Generate (if needed) and open the built-in 6-peptide synthetic demo project",
    )
    p_srv.add_argument(
        "--open",
        action="store_true",
        help="Automatically open HXScope in your default web browser once the server is ready",
    )
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8765)
    p_srv.add_argument("--reload", action="store_true")
    p_srv.set_defaults(func=_cmd_serve)

    p_mcp = sub.add_parser(
        "mcp",
        help="Run the HXScope Model Context Protocol (MCP) server over stdio for AI agents",
    )
    bridge = p_mcp.add_mutually_exclusive_group()
    bridge.add_argument("--auto", action="store_true", help="Discover the active local HXScope instance")
    bridge.add_argument(
        "--url",
        default=None,
        help="Bridge to a live running `hxscope serve` URL (e.g. http://127.0.0.1:8765)",
    )
    p_mcp.add_argument(
        "--project",
        default=None,
        help="Open a .hdxproj directory directly in standalone offline MCP mode",
    )
    p_mcp.add_argument(
        "--demo",
        action="store_true",
        help="Generate (if needed) and open the built-in demo project in standalone MCP mode",
    )
    p_mcp.set_defaults(func=_cmd_mcp)

    p_skill = sub.add_parser(
        "install-skill",
        help="Install the bundled hxscope-auto-qc Agent Skill for Claude Code, Codex, Cursor, or universal .agents/skills",
    )
    p_skill.add_argument(
        "--target",
        choices=["all", "claude_code", "codex", "cursor", "agents"],
        default="all",
        help="Target agent skill directory (default: all)",
    )
    p_skill.set_defaults(func=_cmd_install_skill)

    args = parser.parse_args(argv)
    if args.command == "update":
        return check(manual=True, check_only=args.check)
    if args.command != "mcp" and argv is None and check():
        return 1
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
