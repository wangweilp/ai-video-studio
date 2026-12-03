"""同源 loopback 校验与写请求凭证。"""

import hmac
import os
import re
import secrets
import subprocess
from pathlib import Path
from uuid import uuid4

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from studio import config, proc


def _windows_sid() -> str:
    whoami = subprocess.run(
        ["whoami.exe", "/user", "/fo", "csv", "/nh"],
        capture_output=True, check=True, creationflags=proc.CREATE_NO_WINDOW, timeout=10,
    )
    sid = re.search(rb"S-\d+-\d+(?:-\d+)+", whoami.stdout)
    if sid is None:
        raise RuntimeError("无法识别当前 Windows 用户")
    return sid[0].decode("ascii")


def _restrict_windows(path: Path, sid: str, access: str) -> None:
    subprocess.run(
        ["icacls.exe", str(path), "/inheritance:r", "/grant:r", f"*{sid}:({access})"],
        capture_output=True, check=True, creationflags=proc.CREATE_NO_WINDOW, timeout=10,
    )


def create_token(runtime_dir: Path) -> str:
    runtime_dir.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    path = runtime_dir / "token"
    temporary = runtime_dir / f".token_{uuid4().hex}.part"
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if os.name == "nt":
            # 先把空文件收紧到当前用户，再写入凭证。
            sid = _windows_sid()
            fd = os.open(temporary, flags, 0o600)
            try:
                _restrict_windows(temporary, sid, "M")
                os.write(fd, token.encode("ascii"))
            finally:
                os.close(fd)
            if path.exists():
                _restrict_windows(path, sid, "M")
            os.replace(temporary, path)
            _restrict_windows(path, sid, "R")
        else:
            with os.fdopen(os.open(temporary, flags, 0o600), "w", encoding="ascii") as handle:
                handle.write(token)
            os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return token


def _development() -> bool:
    return os.getenv("STUDIO_DEV", "").strip().lower() in {"1", "true", "yes", "on"}


class LocalSecurity:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        ports = {config.PORT}
        if _development():
            ports.add(5173)
        hosts = {f"{host}:{port}" for host in ("127.0.0.1", "localhost") for port in ports}
        origins = {f"http://{host}" for host in hosts}
        origin = headers.get("origin")
        if headers.get("host", "").lower() not in hosts or (origin is not None and origin.lower() not in origins):
            response = JSONResponse({"ok": False, "detail": "只允许本机工作台访问"}, status_code=403)
            await response(scope, receive, send)
            return
        if scope["method"] != "GET":
            expected = getattr(scope["app"].state, "studio_token", "")
            supplied = headers.get("x-studio-token", "")
            if not expected or not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("ascii")):
                response = JSONResponse({"ok": False, "detail": "工作台凭证无效，请刷新页面"}, status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

