"""全局配置：默认值（defaults.py）← .env ← local_settings.json（设置页）。

- 路径类配置支持相对 BASE_DIR 的写法（例如 BLENDER_PROJECT=../bland），换机器或移动目录不需要改。
- API Key 不在这里读 .env 明文，统一走 secrets.get()（凭据管理器优先）。
"""

import glob
import json
import os
import shutil
import threading
from pathlib import Path

from dotenv import load_dotenv

from . import defaults, secrets

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def resolve_path(value: str, base: Path | None = None) -> str:
    """把相对路径解析为相对 BASE_DIR 的绝对路径；空值原样返回。"""
    value = str(value or "").strip().strip('"')
    if not value:
        return ""
    p = Path(os.path.expandvars(os.path.expanduser(value)))
    if not p.is_absolute():
        p = (base or BASE_DIR) / p
    return str(p.resolve())


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)) or default)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name, "")
    if not raw:
        return default
    return raw.lower() in ("1", "true", "yes", "on")


WORKSPACE = Path(resolve_path(_env("WORKSPACE", "workspace"))).resolve()
FRONTEND_DIST = BASE_DIR / "frontend" / "dist"
RUNTIME_DIR = BASE_DIR / ".runtime"
LOG_DIR = BASE_DIR / "logs"

HOST = _env("HOST", "127.0.0.1")
PORT = _env_int("PORT", 8789)

CLAUDE_TIMEOUT = _env_int("CLAUDE_TIMEOUT", 300)
CODEX_TIMEOUT = _env_int("CODEX_TIMEOUT", 240)

KEDAYA_BASE = _env("KEDAYA_BASE", "https://kedaya.ai").rstrip("/")
KEDAYA_CHAT_MODEL = _env("KEDAYA_CHAT_MODEL", "gpt-6-sol")
DIRECTOR_PROVIDER = _env("DIRECTOR_PROVIDER", "auto").lower()


def video_key() -> str:
    return secrets.get("KEDAYA_VIDEO_KEY")


def chat_key() -> str:
    """聊天与视频使用各自的 key，不再互相回退。"""
    return secrets.get("KEDAYA_CHAT_KEY")


def ark_key() -> str:
    return secrets.get("ARK_API_KEY")


def minimax_key() -> str:
    return secrets.get("MINIMAX_API_KEY")


SEEDANCE_MODEL = _env("SEEDANCE_MODEL", "doubao-seedance-2-5-260628")
SEEDANCE_RESOLUTION = _env("SEEDANCE_RESOLUTION", "720p")
SEEDANCE_PRICE = float(_env("SEEDANCE_PRICE", "1.5") or 1.5)
SEEDANCE_MINI_MODEL = _env("SEEDANCE_MINI_MODEL", "doubao-seedance-2-0-mini-260615")
SEEDANCE_MINI_PRICE = float(_env("SEEDANCE_MINI_PRICE", "0.5") or 0.5)

MINIMAX_BASE_URL = _env("MINIMAX_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
MINIMAX_MODEL = _env("MINIMAX_MODEL", "MiniMax-H3")
MINIMAX_PROTOCOL = _env("MINIMAX_PROTOCOL", "auto").lower()

WHISPER_MODEL = _env("WHISPER_MODEL", "small")
WHISPER_DEVICE = _env("WHISPER_DEVICE", "auto")
WHISPER_COMPUTE = _env("WHISPER_COMPUTE", "auto")
HF_ENDPOINT = _env("HF_ENDPOINT", "")

IMAGE_PROVIDER = _env("IMAGE_PROVIDER", "codex").lower()
CODEX_BIN_ENV = _env("CODEX_BIN", "")
CLAUDE_BIN_ENV = _env("CLAUDE_BIN", "")
REVIEW_MULTIMODAL = _env_bool("REVIEW_MULTIMODAL", True)


def executable_exists(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def find_claude() -> str:
    if CLAUDE_BIN_ENV and executable_exists(Path(CLAUDE_BIN_ENV)):
        return CLAUDE_BIN_ENV
    appdata = os.environ.get("APPDATA", "")
    native = Path(appdata) / "npm" / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
    if appdata and executable_exists(native):
        return str(native)
    found = shutil.which("claude")
    if found:
        return found
    for c in (Path(appdata) / "npm" / "claude.cmd", Path(appdata) / "npm" / "claude.ps1",
              Path.home() / "AppData" / "Roaming" / "npm" / "claude.cmd"):
        if executable_exists(c):
            return str(c)
    return "claude"


def find_codex() -> str:
    if CODEX_BIN_ENV and executable_exists(Path(CODEX_BIN_ENV)):
        return CODEX_BIN_ENV
    found = shutil.which("codex")
    if found:
        return found
    matches = sorted(glob.glob(r"C:\Program Files\WindowsApps\OpenAI.Codex_*\app\resources\codex.exe"), reverse=True)
    return matches[0] if matches else "codex"


def find_blender() -> str:
    """常见安装位置探测（环境变量/设置未给出或给出的路径不存在时使用）。"""
    found = shutil.which("blender")
    if found:
        return found
    patterns = [
        r"C:\Program Files\Blender Foundation\Blender*\blender.exe",
        r"D:\SteamLibrary\steamapps\common\Blender\blender.exe",
        r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe",
    ]
    for pattern in patterns:
        matches = sorted(glob.glob(pattern), reverse=True)
        if matches:
            return matches[0]
    return ""


def find_comfyui_home() -> str:
    for pattern in (r"D:\Comfy-Desktop\ComfyUI-Installs\*\ComfyUI", r"C:\ComfyUI*\ComfyUI",
                    str(Path.home() / "ComfyUI")):
        for m in sorted(glob.glob(pattern), reverse=True):
            if (Path(m) / "main.py").exists():
                return m
    return ""


CLAUDE_BIN = find_claude()
CODEX_BIN = find_codex()

# ---------------------------------------------------------------- local_settings.json

LOCAL_SETTINGS_FILE = BASE_DIR / "local_settings.json"
_SETTINGS_LOCK = threading.Lock()


class SettingsError(Exception):
    pass


def load_local_settings() -> dict:
    if not LOCAL_SETTINGS_FILE.exists():
        return {}
    try:
        data = json.loads(LOCAL_SETTINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError as exc:
        raise SettingsError(f"local_settings.json 损坏：{exc}") from exc


def settings_rev() -> int:
    return int(load_local_settings().get("_rev") or 0)


def save_local_settings(data: dict, expected_rev: int | None = None) -> int:
    with _SETTINGS_LOCK:
        current = load_local_settings()
        rev = int(current.get("_rev") or 0)
        if expected_rev is not None and int(expected_rev) != rev:
            raise SettingsError(f"设置已在别处被修改（版本 {rev}），请刷新后再保存")
        current.update({k: v for k, v in (data or {}).items() if k != "_rev"})
        current["_rev"] = rev + 1
        tmp = LOCAL_SETTINGS_FILE.with_suffix(".json.part")
        tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, LOCAL_SETTINGS_FILE)
        return current["_rev"]


def _pick(local: dict, key: str, env_name: str, default):
    if key in local and local[key] not in (None, ""):
        return local[key]
    raw = os.getenv(env_name, "").strip()
    if raw:
        return raw
    return default


def _as_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _as_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def minimax_base_url() -> str:
    return str(_pick(load_local_settings(), "minimax_base_url", "MINIMAX_BASE_URL", MINIMAX_BASE_URL)).strip().rstrip("/")


def minimax_model() -> str:
    return str(_pick(load_local_settings(), "minimax_model", "MINIMAX_MODEL", MINIMAX_MODEL)).strip()


def comfyui_settings() -> dict:
    local = load_local_settings()
    home = resolve_path(_pick(local, "comfyui_home", "COMFYUI_HOME", "")) or find_comfyui_home()
    py_default = str(Path(home) / ".venv" / "Scripts" / "python.exe") if home else ""
    return {
        "base_url": str(_pick(local, "comfyui_base_url", "COMFYUI_BASE_URL", "http://127.0.0.1:8188")).strip().rstrip("/"),
        "autostart": _as_bool(_pick(local, "comfyui_autostart", "COMFYUI_AUTOSTART", True)),
        "home": home,
        "python": resolve_path(_pick(local, "comfyui_python", "COMFYUI_PYTHON", py_default)),
        "models_dir": resolve_path(_pick(local, "comfyui_models_dir", "COMFYUI_MODELS_DIR", "")),
        "width": _as_int(_pick(local, "comfyui_width", "COMFYUI_WIDTH", defaults.COMFYUI_WIDTH), defaults.COMFYUI_WIDTH),
        "height": _as_int(_pick(local, "comfyui_height", "COMFYUI_HEIGHT", defaults.COMFYUI_HEIGHT), defaults.COMFYUI_HEIGHT),
        "fps": _as_int(_pick(local, "comfyui_fps", "COMFYUI_FPS", defaults.COMFYUI_FPS), defaults.COMFYUI_FPS),
        "length_step": _as_int(_pick(local, "comfyui_length_step", "COMFYUI_LENGTH_STEP", defaults.COMFYUI_LENGTH_STEP), defaults.COMFYUI_LENGTH_STEP),
        "length_offset": _as_int(_pick(local, "comfyui_length_offset", "COMFYUI_LENGTH_OFFSET", defaults.COMFYUI_LENGTH_OFFSET), defaults.COMFYUI_LENGTH_OFFSET),
        "min_length": _as_int(_pick(local, "comfyui_min_length", "COMFYUI_MIN_LENGTH", defaults.COMFYUI_MIN_LENGTH), defaults.COMFYUI_MIN_LENGTH),
        "max_length": _as_int(_pick(local, "comfyui_max_length", "COMFYUI_MAX_LENGTH", defaults.COMFYUI_MAX_LENGTH), defaults.COMFYUI_MAX_LENGTH),
        "timeout": _as_int(_pick(local, "comfyui_timeout", "COMFYUI_TIMEOUT", defaults.COMFYUI_TIMEOUT), 1800),
        "log": resolve_path(_pick(local, "comfyui_log", "COMFYUI_LOG", "logs/comfyui.log")),
    }


def blender_settings() -> dict:
    local = load_local_settings()
    exe = resolve_path(_pick(local, "blender_exe", "BLENDER_EXE", ""))
    if not exe or not Path(exe).exists():
        exe = find_blender() or exe
    return {
        "exe": exe,
        "project": resolve_path(_pick(local, "blender_project", "BLENDER_PROJECT", "../bland")),
        "blend": str(_pick(local, "blender_blend", "BLENDER_BLEND", "assets/demo_scene.blend")).strip(),
        "engine": str(_pick(local, "blender_engine", "BLENDER_ENGINE", "cycles")).strip().lower(),
        "samples": _as_int(_pick(local, "blender_samples", "BLENDER_SAMPLES", 64), 64),
        "res": str(_pick(local, "blender_res", "BLENDER_RES", "1920x1080")).strip(),
        "fps": _as_int(_pick(local, "blender_fps", "BLENDER_FPS", 24), 24),
        "start": _as_int(_pick(local, "blender_start", "BLENDER_START", 1), 1),
        "mode": str(_pick(local, "blender_mode", "BLENDER_MODE", "render")).strip().lower(),
        "frames_dir": str(_pick(local, "blender_frames_dir", "BLENDER_FRAMES_DIR", "output/anim_test")).strip(),
        "camera": str(_pick(local, "blender_camera", "BLENDER_CAMERA", "")).strip(),
    }


def hybrid_settings() -> dict:
    local = load_local_settings()
    return {
        "route": str(local.get("hybrid_route") or "auto").strip().lower(),
        "upscale": _as_bool(local.get("hybrid_upscale", True)),
        "use_depth": _as_bool(local.get("hybrid_use_depth", True)),
    }


def app_settings() -> dict:
    local = load_local_settings()
    return {
        "expert_mode": _as_bool(local.get("expert_mode", False)),
        "tts_provider": str(local.get("tts_provider") or _env("TTS_PROVIDER", "sapi")).lower(),
        "codex_isolated": _as_bool(local.get("codex_isolated", True)),
    }


def ace_models() -> dict:
    local = load_local_settings().get("ace_models") or {}
    models = json.loads(json.dumps(defaults.ACE_MODELS))
    for key, override in (local.items() if isinstance(local, dict) else []):
        if key in models and isinstance(override, dict):
            models[key].update({k: v for k, v in override.items() if k in ("url", "sha256", "name", "bytes", "folder")})
    return models


def claude_model() -> str:
    try:
        data = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8"))
        env = data.get("env") or {}
        return env.get("ANTHROPIC_MODEL") or data.get("model") or "unknown"
    except Exception:
        return os.getenv("CLAUDE_MODEL", "unknown")


CLAUDE_MODEL = claude_model()


def legacy_secrets_in_env() -> list[str]:
    """项目目录 .env 中仍存有明文 key 的名字（用于启动时提醒）。"""
    path = BASE_DIR / ".env"
    if not path.exists():
        return []
    found = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        s = line.strip()
        if "=" in s and not s.startswith("#"):
            k, v = s.split("=", 1)
            if k.strip() in secrets.NAMES and v.strip():
                found.append(k.strip())
    return found


