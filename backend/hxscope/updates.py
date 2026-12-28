"""Check the HXScope wheel on PyPI before running an interactive command."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from importlib import metadata, util
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

from hxscope import __version__

PYPI = "https://pypi.org/pypi/hxscope/json"


def _installed() -> bool:
    try:
        dist = metadata.distribution("HXScope")
        origin = json.loads(dist.read_text("direct_url.json") or "{}")
        return (
            not origin.get("dir_info", {}).get("editable")
            and Path(dist.locate_file("hxscope/updates.py")).samefile(__file__)
        )
    except (metadata.PackageNotFoundError, ValueError, OSError):
        return False


def _version(value: str) -> tuple[int, ...]:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise ValueError("Unsupported release version")
    return tuple(map(int, value.split(".")))


def _latest() -> tuple[str, str] | None:
    with urlopen(PYPI, timeout=4) as response:
        data = json.load(response)
    version = data["info"]["version"]
    if _version(version) <= _version(__version__):
        return None
    name = f"hxscope-{version}-py3-none-any.whl"
    for file in data["urls"]:
        if file["filename"] != name or file.get("yanked"):
            continue
        url = urlsplit(file["url"])
        digest = file["digests"]["sha256"]
        if (url.scheme == "https" and url.netloc == "files.pythonhosted.org"
                and url.path.endswith("/" + name) and not url.query and not url.fragment
                and re.fullmatch("[0-9a-f]{64}", digest)):
            return version, f"{url.geturl()}#sha256={digest}"
    raise ValueError("No verified wheel")


def _install(wheel: str) -> bool:
    if util.find_spec("pip"):
        cmd = [sys.executable, "-I", "-m", "pip", "--isolated", "install",
               "--quiet", "--disable-pip-version-check", "--no-input", "--only-binary=:all:"]
    elif uv := shutil.which("uv"):
        cmd = [uv, "pip", "install", "--quiet", "--python", sys.executable, "--only-binary=:all:"]
    else:
        print("Install pip or uv in this environment to update HXScope.", file=sys.stderr)
        return False
    try:
        return subprocess.run([*cmd, wheel], stdout=sys.stderr).returncode == 0
    except OSError:
        return False


def check(*, manual: bool = False, check_only: bool = False) -> int:
    interactive = all(stream and stream.isatty() for stream in (sys.stdin, sys.stderr, sys.stdout))
    if not manual and (not interactive or os.getenv("HXSCOPE_NO_UPDATE_CHECK") == "1"
                       or not _installed()):
        return 0

    result = []

    def lookup():
        try:
            result.append(_latest())
        except Exception:
            # Network failures must never prevent local analysis.
            pass

    thread = threading.Thread(target=lookup, daemon=True)
    thread.start()
    thread.join(8 if manual else 1.5)
    if not result:
        if manual:
            print("Could not check PyPI for updates.", file=sys.stderr)
            return 1
        return 0
    if not result[0]:
        if manual:
            print(f"HXScope {__version__} is up to date.", file=sys.stderr)
        return 0
    version, wheel = result[0]
    print(f"HXScope {version} is available (installed: {__version__}).", file=sys.stderr)
    if check_only or not interactive:
        return 0
    if not _installed():
        print("Update this source checkout with Git.", file=sys.stderr)
        return 1
    print("Update now? [y/N] ", file=sys.stderr, flush=True, end="")
    if sys.stdin.readline().strip().lower() not in {"y", "yes"}:
        return 0
    if not _install(wheel):
        print("Update failed. Check the Python environment and retry.", file=sys.stderr)
        return 1
    print(f"Updated HXScope to {version}.", file=sys.stderr)
    if not manual:
        os.execv(sys.executable, [sys.executable, "-P", "-m", "hxscope.cli", *sys.argv[1:]])
    return 0
