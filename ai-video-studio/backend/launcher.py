"""Build and start a single local workbench instance (and Vite in development)."""

import argparse
import json
import os
import shutil
import socket
import subprocess
import time
import webbrowser
from threading import Event, Thread
from urllib.request import ProxyHandler, build_opener

import uvicorn

from studio.workspace_lock import WorkspaceBusy, WorkspaceLock, workspace_id

HOST = "127.0.0.1"
PORT = 8789
DEV_PORT = 5173
URL = f"http://{HOST}:{PORT}"


def _already_running(expected_workspace: str, url: str = URL, timeout: float = 60) -> bool:
    deadline = time.monotonic() + timeout
    opener = build_opener(ProxyHandler({}))
    while time.monotonic() < deadline:
        try:
            with opener.open(f"{url}/api/health", timeout=0.5) as response:
                data = json.load(response)
                if isinstance(data, dict) and data.get("ok"):
                    return data.get("workspace_id") == expected_workspace
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    return False


def _frontend(frontend, dev: bool):
    install = not (frontend / ("node_modules/vite" if dev else "dist/index.html")).exists()
    if install:
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if not npm:
            raise RuntimeError("请先安装 Node.js 和 npm")
        subprocess.run([npm, "ci"], cwd=frontend, check=True)
        if not dev:
            subprocess.run([npm, "run", "build"], cwd=frontend, check=True)
    if dev:
        return subprocess.Popen(
            ["node", str(frontend / "node_modules/vite/bin/vite.js"), "--host", HOST,
             "--port", str(DEV_PORT), "--strictPort"], cwd=frontend,
        )
    return None


def _run(lease: WorkspaceLock, dev: bool, browser: bool) -> int:
    from backend.app.main import create_app
    from studio import config

    # Reserve the port before lifespan changes the token or the workspace.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as local:
        if os.name == "nt":
            local.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        local.bind((HOST, PORT))
        local.listen()
        vite = _frontend(config.BASE_DIR / "frontend", dev)
        app = create_app()
        app.state.workspace_lock = lease
        server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=PORT, workers=1))
        finished = Event()

        def open_ready() -> None:
            while not finished.wait(0.15):
                if server.started:
                    webbrowser.open(f"http://{HOST}:{DEV_PORT}" if dev else URL)
                    return

        def stop_when_vite_exits() -> None:
            vite.wait()
            server.should_exit = True

        if browser:
            Thread(target=open_ready, name="browser-start", daemon=True).start()
        if vite:
            Thread(target=stop_when_vite_exits, name="vite-watch", daemon=True).start()
        try:
            server.run(sockets=[local])
            return ((vite.poll() if vite else None) or 0) if server.started else 1
        except KeyboardInterrupt:
            return 0
        finally:
            finished.set()
            if vite and vite.poll() is None:
                vite.terminate()
                try:
                    vite.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    vite.kill()
                    vite.wait()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    os.environ.update(PORT=str(PORT), STUDIO_DEV="1" if args.dev else "0")
    from studio import config

    try:
        with WorkspaceLock(config.WORKSPACE) as lease:
            return _run(lease, args.dev, not args.no_browser)
    except WorkspaceBusy as exc:
        if _already_running(workspace_id(config.WORKSPACE), URL):
            print("工作区已启动，使用现有窗口。")
            if not args.no_browser:
                webbrowser.open(URL)
            return 0
        print(exc)
        return 1
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"工作台未能启动：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
