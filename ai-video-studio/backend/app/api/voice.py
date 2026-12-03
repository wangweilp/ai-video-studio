"""口播上传、转写、AI 语音与配音选择。"""

from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from studio import pipeline, store
from studio.tools import artifact_io, media, tts

from ..deps import project_change, project_or_404, queued, submit_project
from ..schemas import ConfirmBody, TTSBody, VoiceSelectBody
from ..uploads import AUDIO_SUFFIXES, VIDEO_SUFFIXES, temporary_upload, validate_media_header

router = APIRouter(tags=["voiceover"])
AUDIO_FOLDERS = {"voiceover": "04_声音/声音样本", "music": "04_声音/配乐", "sfx": "04_声音/音效"}


@router.get("/api/tts/voices")
@router.get("/api/tts/status")
def tts_voices():
    return {"ok": True, **tts.status()}


@router.get("/api/projects/{pid}/tts/candidates")
def tts_candidates(pid: str):
    return {"ok": True, "candidates": tts.list_candidates(project_or_404(pid))}


def _generate_tts(ctx, pid: str, body: TTSBody, voices: list[str]) -> dict:
    project = project_or_404(pid)
    results, errors = [], []
    for i, voice in enumerate(voices):
        ctx.progress(i / len(voices), f"语音 {i + 1}/{len(voices)}")
        ctx.check_cancel()
        result = tts.generate(project, body.text.strip(), voice, body.rate)
        if result.get("ok"):
            results.append(result)
        else:
            errors.append(result.get("error", "生成失败"))
    if not results:
        return {"ok": False, "error": errors[0] if errors else "AI 语音生成失败"}
    return {"ok": True, "candidates": results, "errors": errors}


@router.post("/api/projects/{pid}/tts/generate")
def tts_generate(pid: str, body: TTSBody):
    if not body.text.strip():
        raise ValueError("先生成或输入要读的文字")
    with project_change(pid):
        available = [voice["id"] for voice in tts.status()["voices"]]
        voices = [v for v in dict.fromkeys(body.voices) if v in available] or available[:1]
        return queued(submit_project("tts", pid, _generate_tts, pid, body, voices, label="生成 AI 语音"))


def _set_voiceover(project: dict, relative: str) -> dict:
    for path in ("04_声音/口播转写.md", "04_声音/口播转写.txt", "04_声音/口播转写.srt",
                 "04_声音/音轨/口播.wav",
                 "04_声音/声音样本/口播转写.md", "04_声音/声音样本/口播.wav",
                 "04_声音/口播.wav"):
        if path == relative:
            continue
        stale = store.safe_path(project, path)
        stale.unlink(missing_ok=True)
        artifact_io.meta_path(stale).unlink(missing_ok=True)
    return store.patch(project["id"], voiceover=relative, transcript=None, transcript_segments=[],
                       segments=[], transcribe_error=None)


@router.post("/api/projects/{pid}/voiceover/select")
def select_voiceover(pid: str, body: VoiceSelectBody):
    with project_change(pid) as project:
        rel = body.path.replace("\\", "/").strip()
        target = store.safe_path(project, rel)
        selected = store.rel_of(project, target)
        if not selected.startswith(AUDIO_FOLDERS["voiceover"] + "/") or target.suffix.lower() not in AUDIO_SUFFIXES:
            raise ValueError("只能选择声音样本目录里的音频")
        if not target.is_file():
            raise HTTPException(404, "音频不存在")
        validate_media_header(target)
        artifact_io.validate_audio(target)
        project = _set_voiceover(project, selected)
        store.append_chat(project, "system", f"已选择口播：{selected}。可以转写或直接合成。", "artifact")
        return {"ok": True, "project": project}


@router.post("/api/projects/{pid}/upload")
def upload(pid: str, file: UploadFile = File(...), kind: str = Form("voiceover")):
    if kind not in AUDIO_FOLDERS:
        raise ValueError("上传类型必须是 voiceover、music 或 sfx")
    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    suffix = Path(filename).suffix.lower()
    video_allowed = kind == "voiceover" and suffix in VIDEO_SUFFIXES
    if not video_allowed and suffix not in AUDIO_SUFFIXES:
        raise ValueError("不支持的媒体文件扩展名")
    with project_change(pid) as project:
        with temporary_upload(project, file, "voiceover" if kind == "voiceover" else "audio", suffix) as tmp:
            validate_media_header(tmp)
            info = artifact_io.probe(tmp)
            if not info["ok"] or not info["has_audio"] or (info["has_video"] and not video_allowed):
                raise ValueError("文件无法解析为支持的音频，或没有音轨")
            stem = "口播_原始" if kind == "voiceover" else store.safe_folder_name(Path(filename).stem)[:80]
            extension = ".wav" if video_allowed else suffix
            relative = f"{AUDIO_FOLDERS[kind]}/{stem}_{uuid4().hex[:10]}{extension}"
            target = store.safe_path(project, relative)
            if video_allowed:
                extracted = tmp.with_name(tmp.name + ".wav.part")
                try:
                    result = media.run(["-i", str(tmp), "-map", "0:a:0", "-vn", "-c:a", "pcm_s16le",
                                        "-f", "wav", str(extracted)], timeout=600)
                    if not result.get("ok"):
                        raise ValueError("无法从上传视频提取音轨")
                    artifact_io.finalize(extracted, target, "audio", source="upload")
                finally:
                    extracted.unlink(missing_ok=True)
            else:
                artifact_io.finalize(tmp, target, "audio", source="upload")
        if kind == "voiceover":
            project = _set_voiceover(project, relative)
            store.append_chat(project, "system", f"口播音频已上传：{relative}", "artifact")
        else:
            store.add_candidate(project, kind, {"path": relative, "engine": "用户上传",
                                                "duration": info["duration"], "bytes": target.stat().st_size}, owned=True)
        return {"ok": True, "path": relative, "name": target.name, "project": project}


@router.post("/api/projects/{pid}/transcribe")
def transcribe(pid: str):
    with project_change(pid) as project:
        path = project.get("voiceover")
        if not path or not store.safe_path(project, path).is_file():
            raise ValueError("请先上传或选择一条口播")
        return queued(submit_project("transcribe", pid, pipeline.transcribe_voiceover, pid, label="口播转写"))


@router.post("/api/projects/{pid}/voiceover-plan")
def voiceover_plan(pid: str, body: ConfirmBody = ConfirmBody()):
    if not body.confirm:
        project_or_404(pid)
        return pipeline.voiceover_plan(None, pid, confirm=False)
    with project_change(pid) as project:
        if not (project.get("transcript_segments") or project.get("segments")):
            raise ValueError("请先完成口播转写")
        return queued(submit_project("voiceover_plan", pid, pipeline.voiceover_plan,
                                     pid, confirm=True, label="按口播生成分镜"))

