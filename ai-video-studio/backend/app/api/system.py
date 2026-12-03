"""后台缓存的系统探测、手动 Claude 测试与回收。"""

from concurrent.futures import ThreadPoolExecutor, wait
from importlib.util import find_spec
from pathlib import Path
from threading import Event, Thread

from fastapi import APIRouter, Request

from studio import cleanup, config, defaults, logs, llm
from studio.tools import image_codex, media, video_providers

router = APIRouter(tags=["system"])
log = logs.get("health")
_WAITING = {"available": False, "message": "正在检测"}
_TIMEOUT = {"available": False, "message": "状态检测超时"}


def _ffmpeg() -> dict:
    path = media.ffmpeg_exe()
    return {"available": Path(path).is_file(), "path": path}


def _provider_meta() -> list[dict]:
    return [video_providers.get(pid).meta() for pid in video_providers.ids()]


def _probes() -> dict:
    result = {
        "ffmpeg": _ffmpeg,
        "whisper": lambda: {"installed": find_spec("faster_whisper") is not None, "model": config.WHISPER_MODEL},
        "codex": image_codex.codex_status,
        "has_claude_key": llm.has_claude_key,
        "has_video_key": lambda: bool(config.video_key() or config.ark_key()),
        "has_chat_key": lambda: bool(config.chat_key()),
    }
    result.update({f"provider:{pid}": lambda pid=pid: video_providers.status(pid) for pid in video_providers.ids()})
    return result


class HealthCache:
    def __init__(self, legacy_secrets: list[str]):
        self._legacy_secrets = legacy_secrets
        self._values: dict = {}
        self._provider_meta = _provider_meta()
        self._stop = Event()
        self._changed = Event()
        self._thread = Thread(target=self._refresh, name="health", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def refresh(self) -> None:
        self._changed.set()

    def stop(self) -> None:
        self._stop.set()
        self._changed.set()
        self._thread.join(defaults.HEALTH_PROBE_TIMEOUT + 0.5)

    def _refresh(self) -> None:
        pool = ThreadPoolExecutor(max_workers=12, thread_name_prefix="health")
        running = {}
        try:
            while not self._stop.is_set():
                self._provider_meta = _provider_meta()
                work = _probes()
                for key, probe in work.items():
                    if key not in running:
                        running[key] = pool.submit(probe)
                wait(running.values(), timeout=defaults.HEALTH_PROBE_TIMEOUT)
                snapshot = {}
                for key, future in tuple(running.items()):
                    if not future.done():
                        snapshot[key] = False if key.startswith("has_") else _TIMEOUT
                        continue
                    running.pop(key)
                    try:
                        snapshot[key] = future.result()
                    except Exception:
                        log.exception("健康检查失败：%s", key)
                        snapshot[key] = False if key.startswith("has_") else {
                            "available": False, "message": "状态检测失败",
                        }
                self._values = snapshot
                self._changed.wait(defaults.HEALTH_CACHE_SECONDS)
                self._changed.clear()
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def providers(self) -> list[dict]:
        values = self._values
        result = []
        for meta in self._provider_meta:
            st = values.get(f"provider:{meta['id']}", _WAITING)
            result.append({**meta, "available": st["available"], "status_message": st["message"],
                           "detail": st.get("detail", {})})
        return result

    def health(self) -> dict:
        values = self._values
        providers = self.providers()
        details = {p["id"]: p.get("detail") or {"available": p["available"], "message": p["status_message"]}
                   for p in providers}
        claude = llm.claude_cached()
        return {
            "ok": True,
            "claude": {"available": claude.get("ok"), "message": claude.get("message"),
                       "model": claude.get("model", config.CLAUDE_MODEL), "bin": config.CLAUDE_BIN},
            "director_provider": config.DIRECTOR_PROVIDER,
            "chat_model": config.KEDAYA_CHAT_MODEL,
            "codex": values.get("codex", _WAITING),
            "seedance": details.get("seedance", _WAITING),
            "comfyui": details.get("comfyui_local", _WAITING),
            "minimax": details.get("minimax_local", _WAITING),
            "video_providers": providers,
            "whisper": values.get("whisper", {"installed": False, "model": config.WHISPER_MODEL}),
            "ffmpeg": values.get("ffmpeg", _WAITING),
            "has_claude_key": values.get("has_claude_key", False),
            "has_video_key": values.get("has_video_key", False),
            "has_chat_key": values.get("has_chat_key", False),
            "legacy_secrets": self._legacy_secrets,
            "warnings": ["项目 .env 中仍有明文密钥，请迁移凭据"] if self._legacy_secrets else [],
        }


@router.get("/api/health")
def health(request: Request):
    return {**request.app.state.health_cache.health(), "workspace_id": request.app.state.workspace_id}


@router.get("/api/video-providers")
def video_provider_list(request: Request):
    return {"ok": True, "providers": request.app.state.health_cache.providers()}


@router.post("/api/health/claude-test")
def claude_test():
    result = llm.claude_preflight(force=True)
    return {"ok": True, "claude": {"available": result.get("ok"), "message": result.get("message"),
                                    "model": result.get("model", config.CLAUDE_MODEL), "bin": config.CLAUDE_BIN}}


@router.post("/api/cleanup")
def cleanup_now():
    return cleanup.run()

