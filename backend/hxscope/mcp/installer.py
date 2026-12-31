"""Safe one-click MCP client registration (Raymol-style Connect/Disconnect) for local AI apps."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Literal, Optional

from hxscope.mcp.local import atomic_text as _atomic_write_text

ClientId = Literal["claude_code", "claude_desktop", "codex", "cursor"]
SkillTarget = Literal["claude_code", "codex", "cursor", "agents", "all"]
SKILL_NAME = "hxscope-auto-qc"


def resolve_bundled_skill_dir(skill_name: str = SKILL_NAME) -> Optional[Path]:
    """Locate canonical skill directory in monorepo (.agents/skills) or wheel (hxscope/_skills)."""
    # 1. Editable / source checkout: <repo>/.agents/skills/<skill_name>
    repo_candidate = Path(__file__).resolve().parents[3] / ".agents" / "skills" / skill_name
    if (repo_candidate / "SKILL.md").is_file():
        return repo_candidate
    # 2. Packaged wheel: hxscope/_skills/<skill_name>
    wheel_candidate = Path(__file__).resolve().parent.parent / "_skills" / skill_name
    if (wheel_candidate / "SKILL.md").is_file():
        return wheel_candidate
    return None


def _skill_dest_dirs_for_client(client_id: ClientId) -> list[Path]:
    if client_id == "claude_code":
        return [
            _home() / ".claude" / "skills" / SKILL_NAME,
            _home() / ".agents" / "skills" / SKILL_NAME,
        ]
    if client_id == "codex":
        return [
            _home() / ".codex" / "skills" / SKILL_NAME,
            _home() / ".agents" / "skills" / SKILL_NAME,
        ]
    if client_id == "cursor":
        return [
            _home() / ".cursor" / "skills" / SKILL_NAME,
            _home() / ".agents" / "skills" / SKILL_NAME,
        ]
    # Claude Desktop does not use filesystem SKILL.md discovery, still keep universal ~/.agents/skills
    return [_home() / ".agents" / "skills" / SKILL_NAME]


def _copy_skill_tree(src: Path, dst: Path) -> None:
    """Copy a skill folder cleanly without clobbering the source if dst symlinks to src."""
    try:
        if dst.exists() and dst.resolve() == src.resolve():
            return
    except OSError:
        pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink():
        dst.unlink()
    elif dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)


def _remove_skill_tree(dst: Path) -> None:
    if dst.is_symlink():
        dst.unlink()
    elif dst.is_dir():
        shutil.rmtree(dst)


def is_skill_installed_for_client(client_id: ClientId) -> bool:
    primary = _skill_dest_dirs_for_client(client_id)[0]
    return (primary / "SKILL.md").is_file()


def install_skill(target: SkillTarget = "all") -> dict:
    """Install bundled hxscope-auto-qc skill into one or all local agent skill directories."""
    src = resolve_bundled_skill_dir(SKILL_NAME)
    if src is None:
        raise FileNotFoundError(f"Bundled skill '{SKILL_NAME}' was not found.")

    dests: list[Path] = []
    if target == "all":
        dests = [
            _home() / ".agents" / "skills" / SKILL_NAME,
            _home() / ".claude" / "skills" / SKILL_NAME,
            _home() / ".codex" / "skills" / SKILL_NAME,
            _home() / ".cursor" / "skills" / SKILL_NAME,
        ]
    elif target == "agents":
        dests = [_home() / ".agents" / "skills" / SKILL_NAME]
    else:
        dests = _skill_dest_dirs_for_client(target)

    installed: list[str] = []
    seen: set[str] = set()
    for d in dests:
        key = str(d)
        if key in seen:
            continue
        seen.add(key)
        _copy_skill_tree(src, d)
        installed.append(key)

    return {
        "skill": SKILL_NAME,
        "source": str(src),
        "installed_paths": installed,
    }


def _home() -> Path:
    return Path.home()


def _claude_desktop_config_path() -> Path:
    if sys.platform == "darwin":
        return _home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA") or str(_home() / "AppData" / "Roaming")
        return Path(appdata) / "Claude" / "claude_desktop_config.json"
    return _home() / ".config" / "Claude" / "claude_desktop_config.json"


def _client_config_path(client_id: ClientId) -> Path:
    if client_id == "claude_code":
        return _home() / ".claude.json"
    if client_id == "claude_desktop":
        return _claude_desktop_config_path()
    if client_id == "codex":
        return _home() / ".codex" / "config.toml"
    if client_id == "cursor":
        return _home() / ".cursor" / "mcp.json"
    raise ValueError(f"Unsupported AI client: {client_id}")


def build_stdio_entry(server_url: str) -> dict:
    """Build a reliable stdio MCP entry using the exact active Python interpreter."""
    args = ["-P", "-m", "hxscope.cli"]
    if os.environ.get("HXSCOPE_DESKTOP_SESSION") == "1":
        # Managed SSH runtimes load versioned source outside site-packages.
        root = Path(__file__).resolve().parents[2]
        args = [
            "-I",
            "-c",
            "import sys;sys.path.insert(0,sys.argv.pop(1));"
            "from hxscope.cli import main;sys.exit(main())",
            str(root),
        ]
    return {
        "command": sys.executable,
        "args": [*args, "mcp", "--auto"],
    }


def _read_json_file(path: Path) -> dict:
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return parsed


def _is_json_client_connected(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        data = _read_json_file(path)
        servers = data.get("mcpServers")
        return isinstance(servers, dict) and "hxscope" in servers
    except Exception:  # noqa: BLE001
        return False


def _connect_json_client(path: Path, server_url: str) -> None:
    data = _read_json_file(path)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers
    servers["hxscope"] = build_stdio_entry(server_url)
    _atomic_write_text(path, json.dumps(data, indent=2) + "\n")


def _disconnect_json_client(path: Path) -> None:
    if not path.is_file():
        return
    data = _read_json_file(path)
    servers = data.get("mcpServers")
    if isinstance(servers, dict) and "hxscope" in servers:
        del servers["hxscope"]
        _atomic_write_text(path, json.dumps(data, indent=2) + "\n")


_CODEX_SECTION_RE = re.compile(r"(?ms)^\[mcp_servers\.hxscope\]\n.*?(?=^\[|\Z)")


def _is_codex_connected(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        return bool(_CODEX_SECTION_RE.search(path.read_text(encoding="utf-8")))
    except OSError:
        return False


def _connect_codex(path: Path, server_url: str) -> None:
    entry = build_stdio_entry(server_url)
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    cleaned = _CODEX_SECTION_RE.sub("", existing).rstrip()
    args_toml = ", ".join(json.dumps(a) for a in entry["args"])
    block = f"[mcp_servers.hxscope]\ncommand = {json.dumps(entry['command'])}\nargs = [{args_toml}]\n"
    new_text = (cleaned + "\n\n" + block) if cleaned else block
    _atomic_write_text(path, new_text)


def _disconnect_codex(path: Path) -> None:
    if not path.is_file():
        return
    existing = path.read_text(encoding="utf-8")
    cleaned = _CODEX_SECTION_RE.sub("", existing).rstrip()
    _atomic_write_text(path, (cleaned + "\n") if cleaned else "")


def list_ai_clients_status(server_url: str) -> list[dict]:
    """Inspect supported local AI apps and report installation/connection status."""
    specs: list[tuple[ClientId, str, str]] = [
        ("claude_code", "Claude Code", "CLI & IDE coding agent (~/.claude.json)"),
        ("claude_desktop", "Claude Desktop", "Anthropic desktop app"),
        ("codex", "Codex", "OpenAI Codex CLI (~/.codex/config.toml)"),
        ("cursor", "Cursor", "Cursor AI editor (~/.cursor/mcp.json)"),
    ]
    out: list[dict] = []
    for cid, label, subtitle in specs:
        cfg_path = _client_config_path(cid)
        detected = cfg_path.is_file() or (cfg_path.parent != _home() and cfg_path.parent.is_dir())
        connected = (
            _is_codex_connected(cfg_path) if cid == "codex" else _is_json_client_connected(cfg_path)
        )
        out.append(
            {
                "id": cid,
                "label": label,
                "subtitle": subtitle,
                "config_path": str(cfg_path),
                "detected": detected,
                "connected": connected,
                "skill_installed": is_skill_installed_for_client(cid),
            }
        )
    return out


def connect_ai_client(client_id: ClientId, server_url: str, *, include_skill: bool = True) -> dict:
    """Register HXScope MCP server (and optionally hxscope-auto-qc skill) into local AI app."""
    cfg_path = _client_config_path(client_id)
    if client_id == "codex":
        _connect_codex(cfg_path, server_url)
    else:
        _connect_json_client(cfg_path, server_url)
    skill_paths: list[str] = []
    if include_skill and resolve_bundled_skill_dir(SKILL_NAME) is not None:
        skill_res = install_skill(client_id if client_id != "claude_desktop" else "agents")
        skill_paths = skill_res["installed_paths"]
    return {
        "client_id": client_id,
        "connected": True,
        "config_path": str(cfg_path),
        "entry": build_stdio_entry(server_url),
        "skill_installed": is_skill_installed_for_client(client_id),
        "skill_paths": skill_paths,
    }


def disconnect_ai_client(client_id: ClientId, *, remove_skill: bool = False) -> dict:
    """Remove HXScope MCP entry (and optionally skill) from the chosen local AI app config."""
    cfg_path = _client_config_path(client_id)
    if client_id == "codex":
        _disconnect_codex(cfg_path)
    else:
        _disconnect_json_client(cfg_path)
    if remove_skill and client_id != "claude_desktop":
        _remove_skill_tree(_skill_dest_dirs_for_client(client_id)[0])
    return {
        "client_id": client_id,
        "connected": False,
        "config_path": str(cfg_path),
        "skill_installed": is_skill_installed_for_client(client_id),
    }
