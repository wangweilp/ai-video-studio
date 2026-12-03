"""Whisper 转写（faster-whisper）。语言由项目设置决定（auto/zh/en/...）；模型单例串行使用。"""

import os
import threading
from pathlib import Path

from .. import config, jobs
from . import media

_MODEL = None
_MODEL_KEY = None
_LOAD_LOCK = threading.Lock()
_RUN_LOCK = threading.Lock()   # 同一个模型实例不并发调用

LANGUAGES = {"auto": "自动识别", "zh": "中文", "en": "English", "ja": "日本語", "ko": "한국어",
             "yue": "粤语", "fr": "Français", "de": "Deutsch", "es": "Español"}


def installed() -> bool:
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        return False


def _load_model(force_cpu: bool = False):
    global _MODEL, _MODEL_KEY
    key = (config.WHISPER_MODEL, config.WHISPER_DEVICE, config.WHISPER_COMPUTE, force_cpu)
    with _LOAD_LOCK:
        if _MODEL is not None and _MODEL_KEY == key:
            return _MODEL
        from faster_whisper import WhisperModel
        if config.HF_ENDPOINT:
            os.environ["HF_ENDPOINT"] = config.HF_ENDPOINT
        device, compute = config.WHISPER_DEVICE, config.WHISPER_COMPUTE
        if force_cpu or device == "cpu":
            attempts = [("cpu", compute if compute not in ("auto", "float16") else "int8")]
        elif device == "auto":
            attempts = [("cuda", "float16"), ("cpu", "int8")]
        elif device == "cuda":
            attempts = [("cuda", compute if compute != "auto" else "float16")]
        else:
            attempts = [("cpu", "int8")]
        last_error = None
        for dev, comp in attempts:
            try:
                _MODEL, _MODEL_KEY = WhisperModel(config.WHISPER_MODEL, device=dev, compute_type=comp), key
                return _MODEL
            except Exception as exc:
                last_error = exc
        raise RuntimeError(f"Whisper 模型加载失败：{last_error}")


def to_wav16k(src: Path, dst: Path) -> dict:
    dst.parent.mkdir(parents=True, exist_ok=True)
    return media.run(["-i", str(src), "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(dst)], timeout=600)


def transcribe(audio_path: Path, language: str = "auto", work: Path | None = None) -> dict:
    audio_path = Path(audio_path)
    if not audio_path.exists():
        return {"ok": False, "error": "音频文件不存在"}
    wav = (work or audio_path.parent) / (audio_path.stem + ".16k.wav")
    conv = to_wav16k(audio_path, wav)
    if not conv.get("ok"):
        return {"ok": False, "error": "音频转码失败：" + str(conv.get("error", ""))[-500:]}
    lang = None if language in (None, "", "auto") else language

    def _do(model):
        segments_iter, info = model.transcribe(str(wav), language=lang, beam_size=5, vad_filter=True,
                                               vad_parameters={"min_silence_duration_ms": 350})
        segments, texts = [], []
        for seg in segments_iter:
            jobs.check_cancel()
            text = (seg.text or "").strip()
            if text:
                segments.append({"start": round(float(seg.start), 2), "end": round(float(seg.end), 2), "text": text})
                texts.append(text)
        joiner = "" if (getattr(info, "language", "") or lang or "") in ("zh", "ja", "yue") else " "
        return {"ok": True, "text": joiner.join(texts), "segments": segments,
                "language": getattr(info, "language", lang or ""),
                "duration": round(float(getattr(info, "duration", 0) or 0), 2), "wav": str(wav)}

    global _MODEL, _MODEL_KEY
    with _RUN_LOCK:
        try:
            jobs.check_cancel()
            try:
                return _do(_load_model())
            except jobs.Cancelled:
                raise
            except Exception as exc:
                msg = str(exc).lower()
                if "cublas" in msg or "cuda" in msg or "gpu" in msg:
                    _MODEL, _MODEL_KEY = None, None
                    return _do(_load_model(force_cpu=True))
                raise
        except jobs.Cancelled:
            raise
        except Exception as exc:
            return {"ok": False, "error": f"转写失败：{exc}"}


def srt_from_segments(segments: list[dict]) -> str:
    def fmt(seconds: float) -> str:
        ms = int(round(seconds * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    lines = []
    for i, seg in enumerate(segments, 1):
        lines += [str(i), f"{fmt(seg['start'])} --> {fmt(seg['end'])}", seg["text"], ""]
    return "\n".join(lines)
