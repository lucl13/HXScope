"""Install and lease the private HXScope backend for an SSH session."""

import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

os.umask(0o077)
root = Path.home() / ".hxscope-server"
root.mkdir(exist_ok=True)
manifest = json.loads(sys.stdin.readline())
app_dir = root / "bin" / manifest["version"]
runtime = Path(sys.executable).parent.parent


def source(path, name):
    if name.startswith("hxscope/_native/"):
        return base64.b64encode((path / name).read_bytes()).decode("ascii")
    return (path / name).read_text(encoding="utf-8")


def valid(path):
    try:
        sources = {name: source(path, name) for name in manifest["names"]}
        data = json.dumps(sources, ensure_ascii=False, separators=(",", ":")).encode()
        return hashlib.sha256(data).hexdigest()[:24] == manifest["version"]
    except (OSError, UnicodeError):
        return False


def lease(path):
    handle = (path / ".hxscope-use").open("a")
    fcntl.flock(handle, fcntl.LOCK_SH)
    os.utime(handle.fileno(), None)
    os.set_inheritable(handle.fileno(), True)
    return handle


def prune(current):
    for path in current.parent.iterdir():
        if path == current or path.is_symlink() or not re.fullmatch("[0-9a-f]{24}", path.name):
            continue
        try:
            with (path / ".hxscope-use").open() as marker:
                if time.time() - os.fstat(marker.fileno()).st_mtime < 30 * 86400:
                    continue
                fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.rmtree(path)
                shutil.rmtree(root / "bytecode" / path.relative_to("/"), ignore_errors=True)
        except OSError:
            continue


app_dir.parent.mkdir(exist_ok=True)
with (root / ".install-lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    runtime_lease = lease(runtime)
    if not valid(app_dir):
        print("HXSCOPE_SOURCE")
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            app = Path(tmp) / "app"
            for name, text in json.loads(sys.stdin.readline()).items():
                path = app / name
                path.parent.mkdir(parents=True, exist_ok=True)
                if name.startswith("hxscope/_native/"):
                    path.write_bytes(base64.b64decode(text, validate=True))
                else:
                    path.write_text(text, encoding="utf-8")
            if not valid(app):
                raise RuntimeError("HXScope source verification failed.")
            if app_dir.exists():
                with (app_dir / ".hxscope-use").open("a") as active:
                    fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    app_dir.rename(Path(tmp) / "damaged")
                shutil.rmtree(root / "bytecode" / app_dir.relative_to("/"), ignore_errors=True)
            app.rename(app_dir)
    app_lease = lease(app_dir)
    prune(app_dir)
    prune(runtime)

print("HXSCOPE_READY")
os.execv(sys.executable, [
    sys.executable, "-I", "-X", f"pycache_prefix={root / 'bytecode'}", "-u", "-c",
    "import runpy,sys;sys.path.insert(0,sys.argv[1]);runpy.run_path(sys.argv[1]+'/server.py',run_name='__main__')",
    str(app_dir),
])
