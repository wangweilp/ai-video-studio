"""API Key 存取：Windows 凭据管理器（keyring）优先，其次 %APPDATA%/ai-video-studio/secrets.env，
最后才读环境变量 / 项目目录 .env（仅为兼容，启动时会提示迁移）。

迁移命令：python -m studio.secrets migrate
"""

import os
import re
import subprocess
import sys
import threading
from io import StringIO
from pathlib import Path
from uuid import uuid4

from dotenv.parser import parse_stream

SERVICE = "ai-video-studio"
NAMES = ("KEDAYA_VIDEO_KEY", "KEDAYA_CHAT_KEY", "ARK_API_KEY", "MINIMAX_API_KEY")
_LOCK = threading.RLock()


def _keyring():
    if os.getenv("STUDIO_DISABLE_KEYRING") == "1":
        return None
    try:
        import keyring  # type: ignore
        backend = keyring.get_keyring()
        if "fail" in type(backend).__module__.lower():
            return None
        return keyring
    except Exception:
        return None


def appdata_file() -> Path:
    base = os.getenv("APPDATA") or str(Path.home() / ".config")
    return Path(base) / "ai-video-studio" / "secrets.env"


def _read_appdata() -> dict:
    path = appdata_file()
    out = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.part")
    try:
        with os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8", newline="") as fp:
            if os.name == "nt":
                options = {"capture_output": True, "check": True, "creationflags": 0x08000000, "timeout": 10}
                identity = subprocess.run(["whoami.exe", "/user", "/fo", "csv", "/nh"], **options)
                sid = re.search(rb"S-\d+-\d+(?:-\d+)+", identity.stdout)
                if sid is None:
                    raise OSError("无法为临时凭据文件识别当前 Windows 用户")
                subprocess.run(["icacls.exe", str(temporary), "/inheritance:r", "/grant:r",
                                f"*{sid[0].decode('ascii')}:(M)"], **options)
            fp.write(text)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _write_appdata(data: dict) -> None:
    _write_private(appdata_file(), "".join(f"{k}={v}\n" for k, v in data.items() if v))


def _resolve(name: str, include_env=True) -> tuple[str, str]:
    kr = _keyring()
    if kr:
        try:
            if value := kr.get_password(SERVICE, name):
                return value.strip(), "keyring"
        except Exception:
            pass
    if value := _read_appdata().get(name):
        return value.strip(), "appdata"
    if include_env and (value := os.getenv(name, "").strip()):
        return value, "env"
    return "", ""


def source(name: str) -> str:
    return _resolve(name)[1]


def get(name: str) -> str:
    return _resolve(name)[0]


def set(name: str, value: str) -> str:
    if name not in NAMES:
        raise ValueError("不支持的密钥名")
    value = (value or "").strip()
    if re.search(r"[\r\n\0]", value):
        raise ValueError("凭据不能包含换行符")
    with _LOCK:
        return _set(name, value)


def _set(name: str, value: str) -> str:
    kr = _keyring()
    if kr:
        try:
            if value:
                kr.set_password(SERVICE, name, value)
            else:
                try:
                    kr.delete_password(SERVICE, name)
                except Exception:
                    pass
            return "keyring"
        except Exception:
            pass
    data = _read_appdata()
    data[name] = value
    _write_appdata(data)
    return "appdata"


def masked(name: str) -> str:
    value = get(name)
    if not value:
        return ""
    return value[:3] + "****" + value[-4:] if len(value) > 10 else "****"


def status() -> list[dict]:
    return [{"name": n, "set": bool(get(n)), "masked": masked(n), "source": source(n)} for n in NAMES]


def migrate_env_file(env_path: Path) -> list[str]:
    """清除项目明文凭据，优先保留已经设置的密钥与显式环境变量。"""
    with _LOCK:
        if not env_path.is_file():
            return []
        raw = env_path.read_bytes()
        text = raw.decode("utf-8-sig")
        newline = "\r\n" if "\r\n" in text else "\n"
        records = list(parse_stream(StringIO(text)))
        values = {record.key: record.value or "" for record in records if record.key in NAMES}
        migrated = list(dict.fromkeys(record.key for record in records if record.key in NAMES and record.value))
        if not migrated:
            return []
        for name in migrated:
            if not _resolve(name, include_env=False)[0]:
                current = os.getenv(name, "").strip() or values[name].strip()
                if current:
                    set(name, current)
        emitted = []
        out = []
        for record in records:
            name = record.key
            if name not in migrated:
                out.append(record.original.string)
            elif name not in emitted:
                out.append(f"# {name} 由工作台凭据设置管理{newline}{name}={newline}")
                emitted.append(name)
        if env_path.read_bytes() != raw:
            raise RuntimeError("迁移时 .env 被其他进程修改，请重新检查")
        _write_private(env_path, "".join(out))
        return migrated


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "migrate":
        base = Path(__file__).resolve().parent.parent
        moved = migrate_env_file(base / ".env")
        print("已迁移：" + (", ".join(moved) if moved else "（没有需要迁移的密钥）"))
        for row in status():
            print(f"  {row['name']}: {'已设置 ' + row['masked'] + ' @' + row['source'] if row['set'] else '未设置'}")
    else:
        print("用法：python -m studio.secrets migrate")
