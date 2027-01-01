"""Tests for HXScope MCP server (JSON-RPC, vision PNG rendering, HTTP /mcp, and 1-click installer)."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from hxscope.api.app import create_app
from hxscope.demo import create_demo_project
from hxscope.mcp.installer import (
    connect_ai_client,
    disconnect_ai_client,
    list_ai_clients_status,
)
from hxscope.mcp.local import local_token


@pytest.fixture(autouse=True)
def private_home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)


def _rpc(client: TestClient, method: str, params: dict | None = None, req_id: int = 1):
    payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return client.post("/mcp", json=payload, headers={"Authorization": "Bearer " + local_token()})


def test_mcp_http_full_qc_workflow_and_vision_render(tmp_path: Path) -> None:
    proj_dir = tmp_path / "mcp_demo.hdxproj"
    create_demo_project(proj_dir)

    app = create_app(project_dir=proj_dir)
    client = TestClient(app)

    # 1. Initialize & list tools/resources/prompts
    r_init = _rpc(client, "initialize", {"protocolVersion": "2025-06-18"})
    assert r_init.status_code == 200
    init_res = r_init.json()["result"]
    assert init_res["serverInfo"]["name"] == "HXScope"
    assert init_res["protocolVersion"] == "2025-06-18"

    r_tools = _rpc(client, "tools/list", req_id=2)
    tool_names = {t["name"] for t in r_tools.json()["result"]["tools"]}
    assert {
        "get_project_summary",
        "list_peptides",
        "get_peptide_detail",
        "render_peptide_spectra",
        "preview_window_override",
        "commit_window_override",
        "set_row_confidence",
        "undo_or_reset",
    }.issubset(tool_names)

    r_prompt = _rpc(client, "prompts/get", {"name": "hxms_auto_qc_workflow"}, req_id=3)
    assert "HX-MS" in r_prompt.json()["result"]["messages"][0]["content"]["text"]

    # 2. Project summary & peptide triage
    r_sum = _rpc(client, "tools/call", {"name": "get_project_summary"}, req_id=4)
    sum_obj = json.loads(r_sum.json()["result"]["content"][0]["text"])
    assert sum_obj["loaded"] is True
    assert sum_obj["peptides_count"] == 6

    r_list = _rpc(
        client, "tools/call", {"name": "list_peptides", "arguments": {"filter": "all"}}, req_id=5
    )
    peps = json.loads(r_list.json()["result"]["content"][0]["text"])["peptides"]
    assert len(peps) == 6
    pid = peps[0]["peptide_id"]

    # 3. Inspect peptide detail + render crisp PNG spectra for vision model
    r_det = _rpc(
        client,
        "tools/call",
        {"name": "get_peptide_detail", "arguments": {"peptide_id": pid}},
        req_id=6,
    )
    det = json.loads(r_det.json()["result"]["content"][0]["text"])
    assert len(det["rows"]) >= 2
    deut_row = next(r for r in det["rows"] if r["role"] == "deuterated")
    fid = deut_row["file_id"]

    assert all("xic" not in r for r in det["rows"])
    traced = _value(client, "get_peptide_detail", peptide_id=pid, xic_file_ids=[fid])
    assert [r["file_id"] for r in traced["rows"] if "xic" in r] == [fid]
    xic = next(r["xic"] for r in traced["rows"] if "xic" in r)
    assert len(xic["rts"]) == len(xic["intensities"]) > 0

    r_img = _rpc(
        client,
        "tools/call",
        {
            "name": "render_peptide_spectra",
            "arguments": {"peptide_id": pid, "file_ids": [fid], "max_rows": 2},
        },
        req_id=7,
    )
    blocks = r_img.json()["result"]["content"]
    assert blocks[0]["type"] == "image"
    assert blocks[0]["mimeType"] == "image/png"
    png_bytes = base64.b64decode(blocks[0]["data"])
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(png_bytes) > 1000

    # 4. Dry-run preview returns BEFORE vs PREVIEW PNG without bumping mutation revision
    rev_before = client.get("/api/mcp/status").json()["revision"]
    r_prev = _rpc(
        client,
        "tools/call",
        {
            "name": "preview_window_override",
            "arguments": {
                "peptide_id": pid,
                "file_id": fid,
                "rt_start_min": deut_row["rt_start_min"],
                "rt_end_min": deut_row["rt_end_min"],
                "fit_mode": "unimodal",
                "masked_channels": [0],
                "render_comparison": True,
            },
        },
        req_id=8,
    )
    prev_blocks = r_prev.json()["result"]["content"]
    assert prev_blocks[0]["type"] == "image"
    assert base64.b64decode(prev_blocks[0]["data"])[:8] == b"\x89PNG\r\n\x1a\n"
    assert client.get("/api/mcp/status").json()["revision"] == rev_before

    # Background trials are silent. Only the selected final trial reaches the UI.
    assert client.get("/api/mcp/live").json()["focus"] is None
    from unittest.mock import patch

    with patch("hxscope.mcp.server.render_preview_comparison_png") as render:
        numeric = _tool(client, "preview_window_override", peptide_id=pid, file_id=fid,
                        rt_start_min=deut_row["rt_start_min"], rt_end_min=deut_row["rt_end_min"],
                        masked_channels=[0])
        render.assert_not_called()
    assert [b["type"] for b in numeric["content"]] == ["text"]
    trial = json.loads(numeric["content"][0]["text"])
    assert trial["preview"]["residuals"]
    assert trial["preview"] == json.loads(prev_blocks[-1]["text"])["preview"]
    target = {"peptide_id": pid, "file_id": fid, "preview_id": trial["preview_id"]}
    assert _tool(client, "focus_ui", **{**target, "preview_id": "expired"})["isError"]
    event = _value(client, "focus_ui", **target)
    live = client.get("/api/mcp/live").json()
    assert live["revision"] == rev_before and live["focus"]["id"] == event["id"]
    assert "_trial" not in live["focus"]
    path = "/api/mcp/preview/" + event["id"]
    assert client.get(path).json()["measurement"]["masked_channels"] == [0]
    assert _value(client, "get_peptide_detail", peptide_id=pid) == det

    # 5. Commit override bumps revision and records undo history
    r_com = _rpc(
        client,
        "tools/call",
        {
            "name": "commit_window_override",
            "arguments": {
                "preview_id": trial["preview_id"],
                "peptide_id": pid,
                "file_id": fid,
                "rt_start_min": deut_row["rt_start_min"],
                "rt_end_min": deut_row["rt_end_min"],
                "fit_mode": "unimodal",
                "masked_channels": [0],
            },
        },
        req_id=9,
    )
    com_obj = json.loads(r_com.json()["result"]["content"][0]["text"])
    assert com_obj["committed"] is True
    assert com_obj["measurement"]["masked_channels"] == [0]
    assert client.get("/api/mcp/status").json()["revision"] == rev_before + 1

    assert client.get(path).status_code == 404
    focus = client.get("/api/mcp/live").json()["focus"]
    assert focus["file_id"] == fid and "preview_id" not in focus

    pep = det["peptide"]
    seq = pep["sequence"]
    if len(seq) > 15:
        seq = seq[:6] + "..." + seq[-6:]
    prefix = f"{pep['start']}–{pep['end']} {seq} (+{pep['charge']})"
    entries = client.get("/api/mcp/status").json()["activity"]
    assert entries[0]["summary"] == f"{prefix} · F{fid} · Saved override"
    assert all(e["summary"].startswith(prefix) for e in entries if e["ok"] and
               e["tool"] in {"get_peptide_detail", "focus_ui", "preview_window_override"})
    assert all("peptide #" not in e["summary"] for e in entries)

    # 6. Undo reverts override cleanly
    r_undo = _rpc(
        client,
        "tools/call",
        {
            "name": "undo_or_reset",
            "arguments": {"peptide_id": pid, "action": "undo_last_override"},
        },
        req_id=10,
    )
    assert json.loads(r_undo.json()["result"]["content"][0]["text"])["ok"] is True

    # 7. Pause MCP server blocks /mcp with 403; re-enable restores 200
    r_off = client.post("/api/mcp/toggle", json={"enabled": False})
    assert r_off.status_code == 200
    assert r_off.json()["enabled"] is False
    assert _rpc(client, "ping", req_id=11).status_code == 403

    r_on = client.post("/api/mcp/toggle", json={"enabled": True})
    assert r_on.status_code == 200
    assert _rpc(client, "ping", req_id=12).status_code == 200


def test_mcp_one_click_installer_preserves_existing_configs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hxscope.mcp.installer._home", lambda: tmp_path)

    # Seed existing Claude Code & Codex configs with unrelated entries
    claude_cfg = tmp_path / ".claude.json"
    claude_cfg.write_text(
        json.dumps({"mcpServers": {"other_tool": {"command": "echo", "args": ["hi"]}}}),
        encoding="utf-8",
    )
    codex_cfg = tmp_path / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text(
        'model = "gpt-5"\n\n[mcp_servers.other]\ncommand = "echo"\nargs = ["ok"]\n',
        encoding="utf-8",
    )

    connect_ai_client("claude_code", "http://127.0.0.1:8765", include_skill=True)
    connect_ai_client("codex", "http://127.0.0.1:8765", include_skill=True)

    statuses = {c["id"]: c for c in list_ai_clients_status("http://127.0.0.1:8765")}
    assert statuses["claude_code"]["connected"] is True
    assert statuses["claude_code"]["skill_installed"] is True
    assert statuses["codex"]["connected"] is True
    assert statuses["codex"]["skill_installed"] is True
    assert statuses["cursor"]["connected"] is False
    assert (tmp_path / ".claude" / "skills" / "hxscope-auto-qc" / "SKILL.md").is_file()
    assert (tmp_path / ".codex" / "skills" / "hxscope-auto-qc" / "SKILL.md").is_file()
    assert (
        tmp_path / ".agents" / "skills" / "hxscope-auto-qc" / "references" / "qc_decision_rules.md"
    ).is_file()

    # Unrelated MCP server preserved in both JSON and TOML
    claude_data = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert "other_tool" in claude_data["mcpServers"]
    assert "hxscope" in claude_data["mcpServers"]

    codex_text = codex_cfg.read_text(encoding="utf-8")
    assert "[mcp_servers.other]" in codex_text
    assert "[mcp_servers.hxscope]" in codex_text

    # Disconnect removes ONLY hxscope (and removes skill when remove_skill=True)
    disconnect_ai_client("claude_code", remove_skill=True)
    disconnect_ai_client("codex", remove_skill=True)
    claude_after = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert "other_tool" in claude_after["mcpServers"]
    assert "hxscope" not in claude_after["mcpServers"]
    assert not (tmp_path / ".claude" / "skills" / "hxscope-auto-qc").exists()
    codex_after = codex_cfg.read_text(encoding="utf-8")
    assert "[mcp_servers.other]" in codex_after
    assert "[mcp_servers.hxscope]" not in codex_after
    assert not (tmp_path / ".codex" / "skills" / "hxscope-auto-qc").exists()


def _tool(client, name, **arguments):
    response = _rpc(client, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200
    return response.json()["result"]


def _value(client, name, **arguments):
    result = _tool(client, name, **arguments)
    assert not result["isError"], result
    return json.loads(result["content"][-1]["text"])


def test_http_security_sessions_and_annotations(tmp_path):
    app = create_app()
    client = TestClient(app)
    msg = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert client.post("/mcp", json=msg).status_code == 401
    assert client.post("/mcp", json=msg, headers={"Authorization": "Bearer wrong"}).status_code == 401
    auth = {"Authorization": "Bearer " + local_token()}
    for origin in ("null", "https://external.example", "http://testserver:3333"):
        headers = {**auth, "Origin": origin}
        assert client.post("/mcp", json=msg, headers=headers).status_code == 403
        assert (
            client.post("/api/mcp/toggle", json={"enabled": False}, headers=headers).status_code == 403
        )
        assert client.get("/api/project", headers=headers).status_code == 403
    assert client.get("/api/mcp/status", headers={"Host": "bad.example"}).status_code == 403
    assert client.get("/api/mcp/live").json()["active_sessions"] == 0
    session = _rpc(client, "initialize").headers["mcp-session-id"]
    headers = {**auth, "Mcp-Session-Id": session, "Origin": "http://testserver"}
    assert client.post("/mcp", json=msg, headers=headers).status_code == 200
    status = client.get("/api/mcp/status").json()
    assert status["active_sessions"] == 1
    assert local_token() not in json.dumps(status)
    assert "--auto" in status["config_snippet"]["mcpServers"]["hxscope"]["args"]
    assert Path(status["token_path"]).stat().st_mode & 0o077 == 0
    assert client.delete("/mcp", headers=headers).status_code == 204
    assert client.get("/api/mcp/live").json()["active_sessions"] == 0
    tools = _rpc(client, "tools/list").json()["result"]["tools"]
    hints = {t["name"]: t["annotations"] for t in tools}
    assert len(hints) == 24
    assert {n for n, h in hints.items() if h["readOnlyHint"]} == {
        "list_peptides",
        "get_project_summary",
        "get_peptide_detail",
        "scan_peptide_qc",
        "preview_window_override",
        "render_peptide_spectra",
        "find_qc_outliers",
        "render_uptake_curve",
        "get_pfnet_job", "diagnose_interference", "optimize_rt_window", "batch_evaluate_windows",
    }
    assert hints["undo_or_reset"]["destructiveHint"]
    assert not hints["focus_ui"]["destructiveHint"]
    app.state.mcp_server.session_ttl = 0
    assert client.get("/api/mcp/live").json()["active_sessions"] == 0


def test_outlier_groups():
    from hxscope.mcp.workflow import Outliers, rank_rows

    def row(fid, time, value, rep=1, state="a", group="x", **kwargs):
        return dict(
            file_id=fid,
            role="deuterated",
            timepoint_sec=time,
            uptake_da=value,
            state=state,
            replicate=rep,
            reference_group=group,
            r2=kwargs.get("r2", 1),
            pfnet_ae=kwargs.get("ae"),
        )

    rows = [
        row(1, 10, 2),
        row(2, 20, 1, r2=0.7, ae=0.6),
        row(3, 20, 2, rep=2),
        row(4, 20, 2, rep=3),
        row(5, 20, 0, state="b"),
        row(6, 30, 0, group="y"),
    ]
    hits = rank_rows(rows, Outliers())
    assert [hit["file_id"] for hit in hits] == [2]
    assert {r["rule"] for r in hits[0]["reasons"]} == {
        "low_r2",
        "uptake_drop_da",
        "high_pfnet_ae",
        "replicate_delta_da",
    }


def test_workflow_focus_kinetics_export_and_pfnet(tmp_path, monkeypatch):
    import sys
    import time

    from hxscope.storage.project_db import ProjectDB

    project = tmp_path / "workflow.hdxproj"
    create_demo_project(project)
    with ProjectDB(project) as db:
        seq = db.get_meta("protein_sequence") or "GSHMTQVHVDGVTYTFSNPEEAKKFADEMAKRKGGTWEIKDGHIHVE"
        db.set_meta("protein_sequence", seq)
        pf = {
            "protein_sequence": seq,
            "log_kex": [-2.2] * len(seq),
            "ae_mean": 0.4,
            "seq_mask": [False] * len(seq),
            "options": {"ph_read": 6.4},
        }
        db.set_meta("pfnet_result", pf)
    client = TestClient(create_app(project))
    results = _value(client, "find_qc_outliers", top_n=3, max_ae=0.0001)
    assert results["has_pfnet"] and len(results["outliers"]) == 3
    assert any(r["pfnet_ae"] for r in results["outliers"])
    assert results["outliers"] == sorted(results["outliers"], key=lambda r: -r["score"])
    row = results["outliers"][0]
    target = {key: row[key] for key in ("peptide_id", "file_id")}
    for tab in ("detail", "grid", "structure"):
        focus = _value(client, "focus_ui", **target, tab=tab)
        live = client.get("/api/mcp/live").json()
        assert live["focus"]["id"] == focus["id"] and live["focus"]["tab"] == tab
        assert live["revision"] == 0
    assert _tool(client, "focus_ui", peptide_id=1, file_id=999)["isError"]
    for unit in ("pct", "da"):
        result = _tool(client, "render_uptake_curve", peptide_id=1, unit=unit)
        image, text = result["content"]
        assert base64.b64decode(image["data"]).startswith(b"\x89PNG")
        summary = json.loads(text["text"])
        assert summary["pfnet_drawn"] and len(summary["points"]) == 4
        assert summary["fd_line"] == 100 if unit == "pct" else 0 < summary["fd_line"] < 100
    export = _value(client, "export_hxms", filename="curated.hxms")
    path = Path(export["path"])
    assert path == project / "exports" / "curated.hxms"
    assert export["total_rows"] == export["match_rows"] > 0
    content = path.read_bytes()
    for filename in ("curated.hxms", "../bad.hxms", "/bad.hxms", "bad.txt"):
        assert _tool(client, "export_hxms", filename=filename)["isError"]
    assert path.read_bytes() == content
    assert _tool(client, "run_pfnet", pfnet_root="/invalid")["isError"]

    def fake_pfnet(proj_dir, options, progress_callback):
        assert options.ph_read == 6.4
        return {**pf, "ae_mean": 0.25}

    monkeypatch.setattr(
        "hxscope.api.pfnet.resolve_pfnet_environment", lambda *args: (None, Path(sys.executable))
    )
    monkeypatch.setattr("hxscope.api.pfnet.run_pfnet_for_project", fake_pfnet)
    job = _value(client, "run_pfnet")
    assert job["previous_ae_mean"] == 0.4
    for _ in range(50):
        result = _value(client, "get_pfnet_job", job_id=job["job_id"])
        if result["status"] == "completed":
            break
        time.sleep(0.01)
    assert result["result"]["delta_ae_mean"] == pytest.approx(-0.15)
    assert client.get("/api/mcp/live").json()["revision"] >= 2


def test_discovery_and_private_desktop_transport(tmp_path, monkeypatch):
    import io
    import sys
    import time
    import urllib.error

    from hxscope.cli import main
    from hxscope.mcp.local import (
        desktop_mcp,
        discover_server,
        local_opener,
        loopback_url,
    )

    opener = local_opener()
    for bad in ("https://example.org", "http://127.0.0.1:88@remote:1", "http://localhost:1/path"):
        with pytest.raises(ValueError):
            loopback_url(bad)
    app = create_app()
    with desktop_mcp(app):
        for _ in range(100):
            try:
                url = discover_server(opener)
                break
            except ValueError:
                time.sleep(0.02)
        assert url == app.state.mcp_url
        with pytest.raises(urllib.error.HTTPError) as denied:
            opener.open(url + "/api/project")
        assert denied.value.code == 404
        for args in (["--auto"], ["--url", url]):
            stdin = io.StringIO('{"id":1,"jsonrpc":"2.0","method":"ping"}\n')
            stdout = io.StringIO()
            monkeypatch.setattr(sys, "stdin", stdin)
            monkeypatch.setattr(sys, "stdout", stdout)
            assert main(["mcp", *args]) == 0
            assert json.loads(stdout.getvalue())["result"] == {}
    with pytest.raises(ValueError):
        discover_server(opener)


def test_peptide_label() -> None:
    from hxscope.mcp.render import peptide_label

    assert peptide_label(dict(start=16, end=25, sequence="FSNPEEAKKF")) == "16–25 FSNPEEAKKF"
    assert peptide_label(dict(sequence="ABCDEFGHIJKLMNOP")) == "ABCDEF...KLMNOP"


def test_bound_trial_concurrency_and_atomic_fd_undo(tmp_path):
    root = tmp_path / "guard.hdxproj"
    create_demo_project(root)
    app = create_app(project_dir=root)
    client = TestClient(app)
    def detail():
        return _value(client, "get_peptide_detail", peptide_id=1)
    original = detail()
    r = next(x for x in original["rows"] if x["role"] == "deuterated")
    fd = next(x for x in original["rows"] if x["role"] == "fully_deuterated")
    row = dict(peptide_id=1, file_id=r["file_id"])
    window = dict(row, rt_start_min=r["rt_start_min"], rt_end_min=r["rt_end_min"])
    trial = _value(client, "preview_window_override", **window, fit_mode="bimodal", masked_channels=[0])
    assert _tool(client, "commit_window_override", **window)["isError"]
    assert _tool(client, "commit_window_override", **row, preview_id=trial["preview_id"], masked_channels=[])["isError"]
    _value(client, "commit_window_override", **row, preview_id=trial["preview_id"], reason="test")
    trial = _value(client, "preview_window_override", **window)
    assert trial["preview"]["fit_mode"] == "bimodal" and trial["preview"]["masked_channels"] == [0]
    assert _tool(client, "commit_window_override", **row, preview_id=trial["preview_id"])["isError"]
    m = _value(client, "commit_window_override", **row, preview_id=trial["preview_id"], allow_manual=True)["measurement"]
    assert m["fit_mode"] == "bimodal" and m["masked_channels"] == [0]
    before = detail()["rows"]
    _value(client, "set_row_confidence", peptide_id=1, file_id=fd["file_id"], confidence="excluded")
    assert before != detail()["rows"]
    edits = client.get("/api/mcp/status").json()["edits"]
    assert len(edits[0]["details"]) > 1 and edits[-1]["reason"] == "test"
    _value(client, "undo_or_reset", peptide_id=1, action="undo_last_override")
    assert detail()["rows"] == before
    assert client.get("/api/mcp/status").json()["edits"][0]["applied"] == 0
    _value(client, "undo_or_reset", peptide_id=1, action="undo_last_override")
    assert next(r for r in detail()["rows"] if r["file_id"] == fd["file_id"]) == fd
    trial = _value(client, "preview_window_override", **window)
    assert client.post(f"/api/peptides/1/files/{r['file_id']}/confidence", json={"confidence":"low"}).is_success
    assert _tool(client, "commit_window_override", **row, preview_id=trial["preview_id"], allow_manual=True)["isError"]
    assert _tool(client, "undo_or_reset", peptide_id=1, action="undo_last_override", created=edits[1]["created"])["isError"]
    assert TestClient(create_app(project_dir=root)).get("/api/mcp/status").json()["edits"]


def test_numeric_batch_and_progress(tmp_path):
    root = tmp_path / "batch.hdxproj"
    create_demo_project(root)
    client = TestClient(create_app(project_dir=root))
    r = next(x for x in _value(client, "get_peptide_detail", peptide_id=1)["rows"] if x["role"] == "deuterated")
    row = dict(peptide_id=1, file_id=r["file_id"])
    window = dict(rt_start_min=r["rt_start_min"], rt_end_min=r["rt_end_min"])
    _value(client, "qc_session", action="start", total=1)
    _value(client, "focus_ui", **row)
    batch = _value(client, "batch_evaluate_windows", **row, windows=[window, dict(window, masked_channels=[1])])
    assert len(batch["candidates"]) == 2
    for w, c in zip([window, dict(window, masked_channels=[1])], batch["candidates"]):
        v = _value(client, "preview_window_override", **row, **w, version=batch["version"])["preview"]
        assert c["r2"] == pytest.approx(v["r2"], abs=.0001)
        assert c["uptake_da"] == pytest.approx(v["uptake_da"])
    before_search = client.get("/api/mcp/live").json()["qc"]["evaluated"]
    search = _value(client, "optimize_rt_window", **row)
    assert search["candidates"]
    assert "isolated_channels" in search["baseline"]
    assert dict(search, candidates=[]) == dict(batch, candidates=[])
    live = client.get("/api/mcp/live").json()
    assert live["qc"]["current"] == 1
    assert live["qc"]["evaluated"] - before_search == 1 + len(search["candidates"])
    assert live["revision"] == 0
    for action in ("pause", "resume", "stop"):
        assert client.post("/api/mcp/qc/" + action).is_success
    assert _tool(client, "optimize_rt_window", **row)["isError"]
    _value(client, "qc_session", action="start")
    assert _value(client, "qc_session", action="finish")["state"] == "finished"


def test_fd_mean_and_fallback():
    from types import SimpleNamespace as Obj
    from hxscope.api.analysis import _find_linked_fd_centroid, _normalize_display
    files = {i: Obj(file_id=i, reference_group="B" if i == 4 else "A",
                    role="deuterated" if i == 1 else "fully_deuterated") for i in range(1, 5)}
    rows = {i: Obj(file_id=i, fit_mode="unimodal", uptake_da=float(i), uptake_pct=None, fitted_centroid_mz=100+i,
                   confidence="low" if i == 2 else "high") for i in files}
    assert _find_linked_fd_centroid(files[1], list(files.values()), rows) == 102.5
    def normalize():
        return _normalize_display(rows.values(), files, Obj(max_exchangeable=5), Obj(d2o_fraction=.8))
    summary = normalize()
    assert summary["fd_by_group"] == {"A": 2.5, "B": 4.0}
    assert summary["fd_uptake_da"] == 3.0
    assert rows[1].uptake_pct == 100 / 3
    rows[2].confidence = rows[3].confidence = "excluded"
    rows[4].uptake_da = 5.0
    assert normalize()["fd_uptake_da"] == 5.0 and rows[1].uptake_pct == 20
    rows[4].uptake_da = 0.0
    assert normalize()["fd_uptake_da"] is None and rows[1].uptake_pct == 25


def test_unified_history_human_and_agent_and_content_type(tmp_path: Path) -> None:
    root = tmp_path / "unified_hist.hdxproj"
    create_demo_project(root)
    client = TestClient(create_app(project_dir=root))

    # Content-Type matching should be case- and whitespace-insensitive
    r_ct = client.post(
        "/mcp",
        content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
        headers={
            "Authorization": "Bearer " + local_token(),
            "Content-Type": " Application/JSON ; charset=utf-8",
        },
    )
    assert r_ct.status_code == 200 and r_ct.json()["result"] == {}

    det = _value(client, "get_peptide_detail", peptide_id=1)
    deut_rows = [r for r in det["rows"] if r["role"] == "deuterated"]
    fid_human = deut_rows[0]["file_id"]
    fid_agent = deut_rows[1]["file_id"]

    # 1. Human edit via regular REST endpoint
    r_h = client.post(f"/api/peptides/1/files/{fid_human}/confidence", json={"confidence": "low"})
    assert r_h.status_code == 200

    # 2. Agent edit via MCP preview + commit on a different row
    r2 = deut_rows[1]
    trial = _value(
        client,
        "preview_window_override",
        peptide_id=1,
        file_id=fid_agent,
        rt_start_min=r2["rt_start_min"],
        rt_end_min=r2["rt_end_min"],
        masked_channels=[0],
    )
    _value(
        client,
        "commit_window_override",
        peptide_id=1,
        file_id=fid_agent,
        preview_id=trial["preview_id"],
        reason="Mask isolated spike",
    )

    # 3. Unified /api/project/history exposes both actors with deltas and readable peptide labels
    hist = client.get("/api/project/history").json()
    assert hist["project_dir"] == str(root)
    entries = hist["entries"]
    assert len(entries) == 2
    agent_entry, human_entry = entries[0], entries[1]
    assert agent_entry["actor"] == "agent"
    assert agent_entry["reason"] == "Mask isolated spike"
    assert agent_entry["can_revert"] is True
    assert not agent_entry["label"].startswith("AI · ")
    assert agent_entry["details"]
    assert human_entry["actor"] == "human"
    assert human_entry["reason"] is None
    assert human_entry["can_revert"] is True
    assert "peptide 1" not in human_entry["label"]
    assert human_entry["details"]
    for actor, entry in (("agent", agent_entry), ("human", human_entry)):
        page = client.get(f"/api/project/history?limit=1&actor={actor}").json()
        assert page["entries"] == [entry]
        assert page["counts"] == {"all": 2, "agent": 1, "human": 1}
        assert page["undo"] and not page["redo"]

    # 4. Revert the human edit specifically while leaving the agent edit intact
    r_rev = client.post(
        "/api/project/history/revert",
        json={"peptide_id": 1, "created": human_entry["created"], "project_dir": str(root)},
    )
    assert r_rev.status_code == 200
    after = {r["file_id"]: r for r in _value(client, "get_peptide_detail", peptide_id=1)["rows"]}
    assert after[fid_human]["confidence"] == deut_rows[0]["confidence"]
    assert after[fid_agent]["masked_channels"] == [0]

    hist_after = client.get("/api/project/history").json()["entries"]
    reverted_human = next(e for e in hist_after if e["created"] == human_entry["created"])
    assert reverted_human["reverted"] is True
    assert reverted_human["can_revert"] is False
    older = client.get("/api/project/history?limit=1&actor=human&offset=1").json()
    assert older["entries"] == [reverted_human]
    # Double revert rejected with 409
    r_dup = client.post(
        "/api/project/history/revert",
        json={"peptide_id": 1, "created": human_entry["created"], "project_dir": str(root)},
    )
    assert r_dup.status_code == 409


def test_peptide_scan_matches_individual_tools_and_live_progress(tmp_path):
    project = tmp_path / "batch.hdxproj"
    create_demo_project(project)
    app = create_app(project_dir=project)
    with TestClient(app) as client:
        detail = _value(client, "get_peptide_detail", peptide_id=1)
        ids = [r["file_id"] for r in detail["rows"]]
        expected = [_value(client, "optimize_rt_window", peptide_id=1, file_id=f) for f in ids]
        for row in expected:
            diagnosis = _value(client, "diagnose_interference", peptide_id=1, file_id=row["file_id"])
            assert diagnosis == dict(row, candidates=[])
        _value(client, "qc_session", action="start", total=len(ids))
        scan = _value(client, "scan_peptide_qc", peptide_id=1)
        assert scan["detail"] == detail
        assert scan["results"] == expected
        assert all(r["version"] == scan["version"] for r in expected)
        live = client.get("/api/mcp/live").json()
        assert live["revision"] == 0
        assert live["qc"]["current"] == len(ids)
        assert live["qc"]["evaluated"] == sum(1 + len(r["candidates"]) for r in expected)
        assert live["focus"]["file_id"] == ids[-1]
        assert live["focus"]["tab"] == "detail"
        assert _value(client, "get_peptide_detail", peptide_id=1) == detail
        short = _value(client, "scan_peptide_qc", peptide_id=1, file_ids=ids[:2][::-1],
                       top_n=1, follow=False, include_detail=False)
        assert short["detail"] is None
        assert short["results"] == [
            dict(r, candidate_count=len(r["candidates"]), candidates=r["candidates"][:1])
            for r in expected[:2][::-1]
        ]
        assert client.get("/api/mcp/live").json()["focus"] == live["focus"]
        _value(client, "qc_session", action="finish")
        assert app.state.mcp_server.scan_pool._pool is None


def test_peptide_scan_rejects_invalid_or_stale_inputs(tmp_path, monkeypatch):
    project = tmp_path / "snapshot.hdxproj"
    create_demo_project(project)
    app = create_app(project_dir=project)
    with TestClient(app) as client:
        detail = _value(client, "get_peptide_detail", peptide_id=1)
        row = next(r for r in detail["rows"] if r["role"] == "deuterated")
        fid = row["file_id"]
        for args in (dict(file_ids=[]), dict(file_ids=[fid, fid]), dict(file_ids=[-99]),
                     dict(max_candidates=1), dict(top_n=-1), dict(commit=True)):
            assert _tool(client, "scan_peptide_qc", peptide_id=1, **args)["isError"]

        args = dict(peptide_id=1, file_ids=[fid], include_detail=False)
        scan = _value(client, "scan_peptide_qc", **args)
        assert client.get("/api/mcp/live").json()["focus"] is None
        params = dict(peptide_id=1, file_id=fid, rt_start_min=row["rt_start_min"],
                      rt_end_min=row["rt_end_min"], version=scan["version"])
        trial = _value(client, "preview_window_override", **params)
        pool = app.state.mcp_server.scan_pool
        run = pool.run

        def change_during_scan(*a):
            results = run(*a)
            assert client.post(f"/api/peptides/1/files/{fid}/confidence",
                               json={"confidence": "excluded"}).is_success
            return results

        monkeypatch.setattr(pool, "run", change_during_scan)
        rejected = _tool(client, "scan_peptide_qc", max_candidates=8, **args)
        assert rejected["isError"] and "changed" in rejected["content"][0]["text"]
        assert _tool(client, "preview_window_override", **params)["isError"]
        assert _tool(client, "commit_window_override", peptide_id=1, file_id=fid,
                     preview_id=trial["preview_id"])["isError"]
        monkeypatch.setattr(pool, "run", run)
        _value(client, "qc_session", action="start", total=1)
        assert client.post("/api/mcp/qc/stop").is_success
        assert _tool(client, "scan_peptide_qc", **args)["isError"]


def test_peptide_scan_detects_replaced_archive(tmp_path, monkeypatch):
    project = tmp_path / "replaced.hdxproj"
    create_demo_project(project)
    app = create_app(project_dir=project)
    with TestClient(app) as client:
        row = _value(client, "get_peptide_detail", peptide_id=1)["rows"][0]
        fid = row["file_id"]
        archive = app.state.session.slice_store._file_path(fid)
        pool = app.state.mcp_server.scan_pool
        run = pool.run

        def replace_during_scan(*args):
            results = run(*args)
            replacement = tmp_path / "replacement.slices"
            replacement.write_bytes(archive.read_bytes())
            replacement.replace(archive)
            return results

        monkeypatch.setattr(pool, "run", replace_during_scan)
        result = _tool(client, "scan_peptide_qc", peptide_id=1, file_ids=[fid], include_detail=False)
        assert result["isError"] and "changed" in result["content"][0]["text"]


def test_qc_worker_setting_and_score_reuse(tmp_path, monkeypatch):
    project = tmp_path / "reuse.hdxproj"
    create_demo_project(project)
    app = create_app(project_dir=project)
    with TestClient(app) as client:
        pool = app.state.mcp_server.scan_pool
        monkeypatch.setattr(pool, "capacity", 2)
        url = "/api/mcp/scan-workers"
        assert client.get("/api/mcp/live").json()["qc_workers"] == 4
        for invalid in (0, -1, 33, 1.5, True, "2"):
            assert client.post(url, json={"workers": invalid}).status_code == 422
        assert client.post(url, json={"workers": 8}).json() == {"workers": 8, "effective": 2}
        assert client.get("/api/mcp/live").json()["qc_workers"] == 8
        args = dict(peptide_id=1, max_candidates=5)
        tool = "scan_peptide_qc"
        first = _value(client, tool, **args)
        assert pool._workers == 2 and pool._pool is not None
        _value(client, "qc_session", action="start", total=len(first["results"]))
        assert client.post("/api/mcp/qc/pause").is_success
        assert client.post(url, json={"workers": 1}).json()["effective"] == 1
        assert client.post("/api/mcp/qc/resume").is_success
        with monkeypatch.context() as hit:
            hit.setattr(pool, "run", lambda *args: pytest.fail("Unexpected recomputation"))
            short = _value(client, tool, top_n=0, include_detail=False, follow=False, **args)
            assert short["detail"] is None and not any(r["candidates"] for r in short["results"])
            assert _value(client, tool, **args) == first
        live = client.get("/api/mcp/live").json()
        assert live["qc"]["evaluated"] == 0
        assert live["qc"]["current"] == len(first["results"])
        assert live["qc"]["reused"] == 2 * sum(len(r["candidates"]) + 1 for r in first["results"])
        assert live["focus"]["file_id"] == first["results"][-1]["file_id"]
        smaller = _value(client, tool, peptide_id=1, max_candidates=2)
        assert all(len(r["candidates"]) <= 1 for r in smaller["results"])
        assert pool._pool is None and pool._workers == 1
        _value(client, "qc_session", action="finish")
        session = app.state.session
        with session.open_db() as db:
            m = db.get_peptide_measurements(1)[0]
            m.masked_channels = [0]
            db.apply_manual_override(m)
        updated = _value(client, tool, **args)
        assert first["version"] != updated["version"]
        assert updated["results"] == [
            _value(client, "optimize_rt_window", file_id=r["file_id"], **args)
            for r in first["results"]
        ]


def test_scan_hit_checks_archive_and_project_identity(tmp_path, monkeypatch):
    project = tmp_path / "archive.hdxproj"
    create_demo_project(project)
    app = create_app(project_dir=project)
    with TestClient(app) as client:
        client.post("/api/mcp/scan-workers", json={"workers": 1})
        server = app.state.mcp_server
        session = app.state.session
        args = dict(peptide_id=1)
        first = _value(client, "scan_peptide_qc", **args)
        store = session.slice_store
        file = store._file_path(first["results"][0]["file_id"])
        detail = server._tool_get_peptide_detail

        def replace_on_hit(params):
            result = detail(params)
            replacement = tmp_path / "new.slices"
            replacement.write_bytes(file.read_bytes())
            replacement.replace(file)
            return result

        with monkeypatch.context() as hit:
            hit.setattr(server, "_tool_get_peptide_detail", replace_on_hit)
            hit.setattr(server.scan_pool, "run", lambda *args: pytest.fail("Expected hit"))
            rejected = _tool(client, "scan_peptide_qc", **args)
            assert rejected["isError"] and "changed" in rejected["content"][0]["text"]
        from unittest.mock import Mock
        compute = Mock(wraps=server.scan_pool.run)
        monkeypatch.setattr(server.scan_pool, "run", compute)
        assert _value(client, "scan_peptide_qc", **args) == first
        assert compute.call_count == 1
        session.open(project)
        assert _value(client, "scan_peptide_qc", **args) == first
        assert compute.call_count == 2
