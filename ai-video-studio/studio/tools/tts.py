"""AI 语音（TTS）。

默认使用 Windows SAPI（完全本地）。设置里选择 edge-tts 时，文本会发送到微软在线服务，
界面会明确标注；在线失败不会静默回退成另一个引擎，而是报错让用户决定。
"""

import asyncio
import importlib.util
import re
import time
import uuid
from pathlib import Path

from .. import config, proc, store
from . import artifact_io

VOICE_OPTIONS = [
    {"id": "zh-CN-XiaoxiaoNeural", "name": "晓晓", "desc": "温柔女声 · 适合旁白", "gender": "女", "engine": "edge"},
    {"id": "zh-CN-YunxiNeural", "name": "云希", "desc": "年轻男声 · 轻松自然", "gender": "男", "engine": "edge"},
    {"id": "zh-CN-YunjianNeural", "name": "云健", "desc": "沉稳男声 · 纪录片感", "gender": "男", "engine": "edge"},
    {"id": "zh-CN-XiaoyiNeural", "name": "晓伊", "desc": "清亮女声 · 活泼", "gender": "女", "engine": "edge"},
    {"id": "zh-CN-YunyangNeural", "name": "云扬", "desc": "清晰男声 · 新闻感", "gender": "男", "engine": "edge"},
]
SAPI_VOICE = {"id": "sapi-default", "name": "系统语音", "desc": "Windows 本地语音（离线）", "gender": "—", "engine": "sapi"}


def _edge_installed() -> bool:
    return importlib.util.find_spec("edge_tts") is not None


def provider() -> str:
    p = config.app_settings()["tts_provider"]
    return "edge" if p == "edge" and _edge_installed() else "sapi"


def status() -> dict:
    p = provider()
    return {
        "available": True,
        "provider": p,
        "engine": "edge-tts（在线）" if p == "edge" else "Windows SAPI（本地）",
        "online": p == "edge",
        "privacy": "文本会发送到微软在线语音服务" if p == "edge" else "完全在本机生成，不出网",
        "edge_installed": _edge_installed(),
        "voices": VOICE_OPTIONS if p == "edge" else [SAPI_VOICE],
    }


async def _edge_save(text: str, voice: str, out: Path, rate: str) -> None:
    import edge_tts
    await edge_tts.Communicate(text, voice, rate=rate or "+0%").save(str(out))


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _sapi_save(text: str, out: Path, rate: str) -> None:
    tmp = out.parent / f".sapi_{uuid.uuid4().hex[:8]}.txt"
    tmp.write_text(text, encoding="utf-8")
    try:
        sapi_rate = max(-10, min(10, int(int(re.sub(r"[^\-0-9]", "", rate or "0") or 0) / 10)))
    except ValueError:
        sapi_rate = 0
    script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              f"$s.Rate = {sapi_rate}; $s.SetOutputToWaveFile({_ps_quote(str(out))}); "
              f"$s.Speak([IO.File]::ReadAllText({_ps_quote(str(tmp))}, [Text.Encoding]::UTF8)); $s.Dispose()")
    try:
        r = proc.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], timeout=300)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout or "系统语音生成失败").strip()[-500:])
    finally:
        tmp.unlink(missing_ok=True)


def list_candidates(project: dict) -> list[dict]:
    return store.list_candidates(project, ["tts"])


def generate(project: dict, text: str, voice_id: str, rate: str = "+0%") -> dict:
    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "要读的文字为空"}
    p = provider()
    voice = next((v for v in VOICE_OPTIONS if v["id"] == voice_id), VOICE_OPTIONS[0]) if p == "edge" else SAPI_VOICE
    folder = store.project_dir(project) / "04_声音" / "声音样本"
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"AI_{re.sub(r'[^A-Za-z0-9_-]', '', voice['id'])[:40]}_{time.strftime('%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"
    out = folder / (stem + (".mp3" if p == "edge" else ".wav"))
    tmp = artifact_io.part_path(out)
    try:
        if p == "edge":
            asyncio.run(_edge_save(text, voice["id"], tmp, rate))
        else:
            _sapi_save(text, tmp, rate)
        artifact_io.finalize(tmp, out, "audio", engine=p)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        if exc.__class__.__name__ == "Cancelled":
            raise
        hint = "（edge-tts 是在线服务，可在设置里改用本地 Windows 语音）" if p == "edge" else ""
        return {"ok": False, "error": f"AI 语音生成失败：{exc}{hint}"}
    item = {"voice_id": voice["id"], "voice_name": voice["name"], "voice_desc": voice["desc"],
            "engine": "edge-tts（在线）" if p == "edge" else "Windows SAPI（本地）",
            "path": store.rel_of(project, out), "bytes": out.stat().st_size,
            "created_at": store.now_iso(), "text_preview": text[:60]}
    store.add_candidate(project, "tts", item, owned=True)
    return {"ok": True, **item}
