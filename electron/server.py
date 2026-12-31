"""Serve a private desktop session across brief SSH interruptions."""

import asyncio
import json
import os
from pathlib import Path
import shutil
import select
import signal
import sys
import tempfile
import threading
import time


def watch_client(fd):
    while os.read(fd, 4096):
        pass
    os.kill(os.getpid(), signal.SIGTERM)


def main():
    os.umask(0o077)
    os.environ.pop("HXSCOPE_PROJECT", None)
    os.environ["HXSCOPE_DESKTOP_SESSION"] = "1"
    local = "--local" in sys.argv
    config = {} if local else json.loads(sys.stdin.readline())
    if local and len(sys.argv) > 2:
        config["source"] = sys.argv[2]
    if not local:
        # Keep SSH as the transport only. The backend owns the project and job state.
        pid = os.fork()
        if pid:
            while not os.waitpid(pid, os.WNOHANG)[0]:
                if select.select([0], [], [], 1)[0] and not os.read(0, 4096):
                    break
            os._exit(0)
        os.setsid()
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        with open(os.devnull, "rb") as null:
            os.dup2(null.fileno(), 0)

    if config.get("source"):
        source = Path(config["source"]).expanduser().resolve()
        if not (source / "hxscope" / "api" / "app.py").is_file():
            raise SystemExit(f"No HXScope backend in {source}. Select the backend directory.")
        sys.path.insert(0, str(source))

    import uvicorn

    if not local:
        from psims.controlled_vocabulary import obo_cache

        obo_cache.use_remote = False

    from hxscope.api.app import app

    if local:
        # Load libraries while the launcher is visible. Do not open a project until selected.
        line = sys.stdin.readline()
        if not line:
            sys.exit(0)
        config = json.loads(line)
        client_fd = sys.stdin.fileno()
        if os.name == "nt":
            # Spawned workers must not share the pipe blocked in watch_client.
            client_fd = os.dup(client_fd)
            with open(os.devnull, "rb") as null:
                os.dup2(null.fileno(), sys.stdin.fileno())
        threading.Thread(target=watch_client, args=(client_fd,), daemon=True).start()

    if config.get("demo"):
        demo = Path(config["demo"])
        if not (demo / "project.sqlite").is_file():
            with tempfile.TemporaryDirectory(dir=demo.parent) as temp:
                staged = Path(temp) / demo.name
                template = Path(__file__).with_name("Demo.hdxproj")
                if (template / "project.sqlite").is_file():
                    shutil.copytree(template, staged)
                else:
                    from hxscope.demo import create_demo_project

                    create_demo_project(staged)
                staged.rename(demo)
        app.state.session.open(demo)

    token = config["token"].encode()
    last_seen = time.monotonic()

    def expire_session():
        nonlocal last_seen
        while True:
            time.sleep(10)
            if getattr(app.state.jobs, "busy", lambda: False)():
                last_seen = time.monotonic()
            elif time.monotonic() - last_seen >= 300:
                server.should_exit = True
                return

    writes_done = asyncio.Event()
    writes_done.set()
    writes = 0

    async def private_api(scope, receive, send):
        if scope["type"] == "http" and (b"x-hxscope-session", token) not in scope["headers"]:
            await send({"type": "http.response.start", "status": 403, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        nonlocal last_seen
        last_seen = time.monotonic()
        if scope["path"] == "/_disconnect" and scope["method"] == "POST":
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            server.should_exit = True
            return
        nonlocal writes
        # A database commit can finish after the tunnel drops.
        if scope["path"] == "/api/project" and scope["method"] == "GET":
            await writes_done.wait()
        if scope["method"] in {"POST", "PUT", "DELETE", "PATCH"}:
            writes += 1
            writes_done.clear()
            try:
                await app(scope, receive, send)
            finally:
                writes -= 1
                if not writes:
                    writes_done.set()
        else:
            await app(scope, receive, send)

    server = uvicorn.Server(uvicorn.Config(
        private_api,
        host="127.0.0.1",
        port=config["port"],
        uds=config.get("socket"),
        ws="none",
        access_log=False,
        log_level="warning",
    ))
    from hxscope.mcp.local import desktop_mcp

    with desktop_mcp(app):
        if local and not config.get("socket"):
            with server.config.bind_socket() as listener:
                print("HXSCOPE_LOCAL", listener.getsockname()[1], flush=True)
                server.run(sockets=[listener])
        elif local:
            server.run()
        else:
            with server.config.bind_socket() as listener:
                listener.listen()
                print("HXSCOPE_LISTENING", flush=True)
                with open(os.devnull, "wb") as null:
                    os.dup2(null.fileno(), 1)
                    os.dup2(null.fileno(), 2)
                threading.Thread(target=expire_session, daemon=True).start()
                server.run(sockets=[listener])


if __name__ == "__main__":
    main()
