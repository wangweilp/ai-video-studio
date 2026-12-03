import json
import os
import shutil
import threading
import traceback
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from studio import config, llm, pipeline, store
from studio.tools import blender_video, comfyui_video, hybrid_video, image_codex, media, minimax_video, transcribe, tts, video_providers, video_seedance

app = FastAPI(title="AI 视频制作工作台", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173", "http://localhost:5173",
        "http://127.0.0.1:8790", "http://localhost:8790",
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
if os.getenv("API_ONLY", "0") != "1":
    app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")


@app.on_event("startup")
def _startup_comfyui():
    if config.COMFYUI_AUTOSTART:
        threading.Thread(target=comfyui_video.ensure_started, daemon=True).start()


@app.on_event("shutdown")
def _shutdown_comfyui():
    comfyui_video.stop()


class ProjectCreate(BaseModel):
    title: str
    idea: str = ""
    duration: int = 30
    aspect: str = "16:9"
    budget: float = 0.0
    style: str = ""
    director_provider: str | None = None
    video_provider: str = ""


class MessageBody(BaseModel):
    message: str


class AnswerBody(BaseModel):
    answer: str


class RunBody(BaseModel):
    stage: str | None = None
    approve: bool = False
    skip_images: bool = False


class ProviderBody(BaseModel):
    provider: str


class MinimaxSettingsBody(BaseModel):
    base_url: str
    model: str = "MiniMax-H3"


class ComfyUISettingsBody(BaseModel):
    base_url: str = "http://127.0.0.1:8188"
    autostart: bool = True
    width: int = 672
    height: int = 384
    length: int = 124
    fps: int = 24


class BlenderSettingsBody(BaseModel):
    exe: str = ""
    project: str = ""
    blend: str = ""
    engine: str = "cycles"
    samples: int = 64
    res: str = "1920x1080"
    fps: int = 24
    start: int = 1
    end: int = 48
    mode: str = "render"
    exec_mode: str = "auto"
    frames_dir: str = ""
    camera: str = ""
    shots: dict | None = None


class TTSBody(BaseModel):
    text: str = ""
    voices: list[str] = []
    rate: str = "+0%"


class VoiceSelectBody(BaseModel):
    path: str


class HybridSettingsBody(BaseModel):
    route: str = "auto"
    upscale: bool = True
    use_depth: bool = True
    target_height: int = 1080
    fps: int = 30
    shots: dict | None = None


class TaskRunBody(BaseModel):
    task_id: str


class SeedanceTestBody(BaseModel):
    confirm: bool = False
    duration: int = 5


def _bg(label: str, fn, *args, **kwargs):
    def runner():
        try:
            result = fn(*args, **kwargs)
            if isinstance(result, dict) and not result.get("ok", True):
                print(f"[{label}] failed: {result.get('error')}", flush=True)
        except Exception:
            print(f"[{label}] crashed:\n{traceback.format_exc()}", flush=True)

    threading.Thread(target=runner, daemon=True).start()


def _project_or_404(pid: str) -> dict:
    project = store.load_project(pid)
    if not project:
        raise HTTPException(404, "项目不存在")
    return project


if os.getenv("API_ONLY", "0") != "1":
    @app.get("/")
    def index():
        return FileResponse(str(config.STATIC_DIR / "index.html"))


@app.get("/api/health")
def health():
    claude = llm.claude_preflight()
    codex = image_codex.codex_status()
    seed = video_seedance.status()
    try:
        import faster_whisper  # noqa: F401
        whisper_ok = True
    except Exception:
        whisper_ok = False
    try:
        ffmpeg_path = media.ffmpeg_exe()
        ffmpeg_ok = Path(ffmpeg_path).exists()
    except Exception:
        ffmpeg_path = ""
        ffmpeg_ok = False
    return {
        "ok": True,
        "claude": {
            "available": claude.get("ok"),
            "message": claude.get("message"),
            "model": claude.get("model", config.CLAUDE_MODEL),
            "bin": config.CLAUDE_BIN,
        },
        "director_provider": config.DIRECTOR_PROVIDER,
        "chat_model": config.KEDAYA_CHAT_MODEL,
        "codex": codex,
        "seedance": seed,
        "minimax": minimax_video.status(),
        "comfyui": comfyui_video.status(),
        "video_providers": video_providers.status_all(),
        "whisper": {"installed": whisper_ok, "model": config.WHISPER_MODEL},
        "ffmpeg": {"available": ffmpeg_ok, "path": ffmpeg_path},
        "has_claude_key": bool(llm._claude_env().get("ANTHROPIC_AUTH_TOKEN")),
        "has_video_key": bool(config.KEDAYA_VIDEO_KEY or config.ARK_API_KEY),
        "has_chat_key": bool(config.KEDAYA_CHAT_KEY),
    }


@app.get("/api/projects")
def projects():
    rows = []
    for p in store.list_projects():
        rows.append({
            "id": p.get("id"),
            "title": p.get("title"),
            "stage": p.get("stage"),
            "stage_status": p.get("stage_status"),
            "folder": p.get("folder"),
            "cost": p.get("cost", 0),
            "updated_at": p.get("updated_at"),
            "duration": p.get("duration"),
            "aspect": p.get("aspect"),
        })
    return {"ok": True, "projects": rows}


@app.post("/api/projects")
def create_project(body: ProjectCreate):
    if body.video_provider not in video_providers.PROVIDERS:
        raise HTTPException(400, "请先选择视频模型：ComfyUI 本地 / MiniMax H3 本地 / Blender / Codex 代码 / Seedance 2.5")
    project = store.create_project(
        title=body.title, idea=body.idea, duration=body.duration,
        aspect=body.aspect, budget=body.budget, style=body.style,
        video_provider=body.video_provider,
    )
    if body.director_provider in {"auto", "claude", "kedaya"}:
        project["director_provider"] = body.director_provider
        store.save_project(project)
    return {"ok": True, "project": project}


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    project = _project_or_404(pid)
    if image_codex.sync_pending(project):
        project = store.load_project(pid) or project
    state = store.project_state(project)
    state["stages"] = pipeline.STAGES
    state["stage_index"] = pipeline.STAGE_IDS.index(project.get("stage")) if project.get("stage") in pipeline.STAGE_IDS else -1
    state["shot_count"] = len(pipeline.read_shots(project))
    state["checks"] = pipeline.stage_checks(project)
    state["tts_candidates"] = tts.list_candidates(project)
    return {"ok": True, **state}


@app.get("/api/projects/{pid}/chat")
def get_chat(pid: str):
    project = _project_or_404(pid)
    return {"ok": True, "chat": store.read_chat(project)}


@app.post("/api/projects/{pid}/message")
def send_message(pid: str, body: MessageBody):
    project = _project_or_404(pid)
    message = (body.message or "").strip()
    if not message:
        raise HTTPException(400, "消息不能为空")
    store.append_chat(project, "user", message, "text")
    pending = project.get("pending") or {}
    if pending.get("type") == "question":
        result = pipeline.answer_question(pid, message)
        project = store.load_project(pid)
        return {"ok": True, "queued": True, "project": project, "result": result}
    result = llm.chat(project, message)
    if not result.get("ok"):
        store.append_chat(project, "system", f"导演回复失败：{result.get('error')}", "error")
        return JSONResponse(status_code=502, content={"ok": False, "error": result.get("error")})
    store.append_chat(project, "director", result.get("text", ""), "chat",
                      provider=result.get("provider"), cost=result.get("cost", 0))
    project = store.load_project(pid)
    return {"ok": True, "reply": result.get("text", ""), "provider": result.get("provider"), "project": project}


@app.post("/api/projects/{pid}/run")
def run_project(pid: str, body: RunBody):
    _project_or_404(pid)
    _bg("run", pipeline.run_stage, pid, body.stage, None, body.approve, body.skip_images)
    return {"ok": True, "started": True}


@app.post("/api/projects/{pid}/answer")
def answer(pid: str, body: AnswerBody):
    _project_or_404(pid)
    _bg("answer", pipeline.answer_question, pid, body.answer)
    return {"ok": True, "started": True}


@app.post("/api/projects/{pid}/approve")
def approve(pid: str):
    _project_or_404(pid)
    _bg("approve", pipeline.approve_videos, pid)
    return {"ok": True, "started": True}


@app.post("/api/projects/{pid}/next")
def next_stage(pid: str):
    _project_or_404(pid)
    _bg("next", pipeline.advance_stage, pid)
    return {"ok": True, "started": True}


@app.post("/api/projects/{pid}/provider")
def set_provider(pid: str, body: ProviderBody):
    project = _project_or_404(pid)
    try:
        llm.set_provider(project, body.provider)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "project": project}


@app.get("/api/video-providers")
def video_provider_list():
    return {"ok": True, "providers": video_providers.status_all()}


@app.post("/api/projects/{pid}/video-provider")
def set_video_provider(pid: str, body: ProviderBody):
    _project_or_404(pid)
    result = pipeline.set_video_provider(pid, body.provider)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "设置视频模型失败"))
    return result


@app.post("/api/settings/minimax")
def save_minimax_settings(body: MinimaxSettingsBody):
    config.save_local_settings({
        "minimax_base_url": body.base_url.strip(),
        "minimax_model": (body.model or "MiniMax-H3").strip(),
    })
    st = minimax_video.status(force=True)
    return {"ok": True, "status": st}


@app.post("/api/minimax/test")
def test_minimax():
    return {"ok": True, "status": minimax_video.status(force=True)}


@app.post("/api/settings/comfyui")
def save_comfyui_settings(body: ComfyUISettingsBody):
    config.save_local_settings({
        "comfyui_base_url": body.base_url.strip().rstrip("/"),
        "comfyui_autostart": bool(body.autostart),
        "comfyui_width": int(body.width or 672),
        "comfyui_height": int(body.height or 384),
        "comfyui_length": int(body.length or 124),
        "comfyui_fps": int(body.fps or 24),
    })
    comfyui_video._invalidate()
    if body.autostart:
        threading.Thread(target=comfyui_video.ensure_started, daemon=True).start()
    else:
        comfyui_video.stop()
    return {"ok": True, "status": comfyui_video.status(force=True)}


@app.post("/api/comfyui/test")
def test_comfyui():
    return {"ok": True, "status": comfyui_video.status(force=True)}


@app.post("/api/settings/hybrid")
def save_hybrid_settings(body: HybridSettingsBody):
    config.save_local_settings({
        "hybrid_route": (body.route or "auto").strip().lower(),
        "hybrid_upscale": bool(body.upscale),
        "hybrid_use_depth": bool(body.use_depth),
        "hybrid_target_height": int(body.target_height or 1080),
        "hybrid_fps": int(body.fps or 30),
        "hybrid_shots": body.shots or {},
    })
    return {"ok": True, "status": hybrid_video.status(force=True)}


@app.post("/api/settings/blender")
def save_blender_settings(body: BlenderSettingsBody):
    config.save_local_settings({
        "blender_exe": body.exe.strip(),
        "blender_project": body.project.strip(),
        "blender_blend": body.blend.strip(),
        "blender_engine": body.engine.strip().lower(),
        "blender_samples": int(body.samples or 64),
        "blender_res": body.res.strip(),
        "blender_fps": int(body.fps or 24),
        "blender_start": int(body.start or 1),
        "blender_end": int(body.end or 48),
        "blender_mode": body.mode.strip().lower(),
        "blender_exec_mode": body.exec_mode.strip().lower(),
        "blender_frames_dir": body.frames_dir.strip(),
        "blender_camera": body.camera.strip(),
        "blender_shots": body.shots or {},
    })
    return {"ok": True, "status": blender_video.status(force=True)}


@app.get("/api/blender/blends")
def blender_blends():
    return {"ok": True, "blends": blender_video.list_blends(), "status": blender_video.status(force=True)}


@app.post("/api/blender/test")
def blender_test():
    return {"ok": True, "result": blender_video.test_render()}


@app.post("/api/blender/mcp-test")
def blender_mcp_test():
    return {"ok": True, "mcp": blender_video.mcp_status(force=True),
            "effective_mode": blender_video.effective_mode()}


@app.post("/api/projects/{pid}/reset-session")
def reset_session(pid: str):
    project = _project_or_404(pid)
    llm.reset_session(project)
    return {"ok": True, "project": project}


@app.post("/api/projects/{pid}/upload")
async def upload(pid: str, file: UploadFile = File(...), kind: str = Form("voiceover")):
    project = _project_or_404(pid)
    suffix = Path(file.filename or "").suffix.lower() or ".bin"
    if kind == "voiceover":
        folder = "04_声音/声音样本"
        name = "口播_原始" + suffix
    elif kind == "music":
        folder = "04_声音/配乐"
        name = (file.filename or "配乐") .rsplit("/", 1)[-1]
    elif kind == "sfx":
        folder = "04_声音/音效"
        name = (file.filename or "音效").rsplit("/", 1)[-1]
    else:
        folder = "02_图片/待生成"
        name = (file.filename or f"上传_{uuid.uuid4().hex[:6]}{suffix}").rsplit("/", 1)[-1]
    target = store.safe_path(project, f"{folder}/{name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    rel = str(target.relative_to(store.project_dir(project))).replace("\\", "/")
    if kind == "voiceover":
        project["voiceover"] = rel
        store.save_project(project)
        store.append_chat(project, "system", f"口播音频已上传：{rel}", "artifact")
    return {"ok": True, "path": rel, "name": name}


@app.get("/api/tts/voices")
def tts_voices():
    return {"ok": True, **tts.status()}


@app.post("/api/projects/{pid}/tts/generate")
def tts_generate(pid: str, body: TTSBody):
    project = _project_or_404(pid)
    text = (body.text or "").strip()
    if not text:
        raise HTTPException(400, "先生成或输入要读的文字")
    valid_ids = {v["id"] for v in tts.VOICE_OPTIONS}
    voices = [v for v in (body.voices or [tts.VOICE_OPTIONS[0]["id"]]) if v in valid_ids][:4]
    if not voices:
        voices = [tts.VOICE_OPTIONS[0]["id"]]
    results = []
    errors = []
    for voice_id in voices:
        result = tts.generate(project, text[:4000], voice_id, body.rate or "+0%")
        if result.get("ok"):
            results.append(result)
        else:
            errors.append(result.get("error", "生成失败"))
    if not results:
        raise HTTPException(500, errors[0] if errors else "AI 语音生成失败")
    return {"ok": True, "candidates": results, "errors": errors, "status": tts.status()}


@app.post("/api/projects/{pid}/voiceover/select")
def select_voiceover(pid: str, body: VoiceSelectBody):
    project = _project_or_404(pid)
    rel = (body.path or "").replace("\\", "/").strip()
    if not rel.startswith("04_声音/"):
        raise HTTPException(400, "只能选择 04_声音 目录里的音频")
    try:
        target = store.safe_path(project, rel)
    except ValueError:
        raise HTTPException(400, "非法路径")
    if not target.exists() or not target.is_file():
        raise HTTPException(404, "音频不存在")
    project["voiceover"] = rel
    project["transcript"] = ""
    project["transcript_segments"] = []
    store.save_project(project)
    store.append_chat(project, "system", f"已选择 AI 口播：{rel}。可以转写或直接合成。", "artifact")
    return {"ok": True, "project": project}


@app.post("/api/projects/{pid}/transcribe")
def transcribe_audio(pid: str):
    project = _project_or_404(pid)
    _bg("transcribe", pipeline.transcribe_voiceover, project)
    return {"ok": True, "started": True, "message": "正在转写，首次会下载 Whisper 模型，请稍候"}


@app.post("/api/projects/{pid}/voiceover-plan")
def make_voiceover_plan(pid: str):
    project = _project_or_404(pid)
    _bg("voiceover_plan", pipeline.voiceover_plan, project)
    return {"ok": True, "started": True}


@app.get("/api/projects/{pid}/image-tasks")
def image_tasks(pid: str):
    project = _project_or_404(pid)
    return {"ok": True, "tasks": image_codex.load_tasks(project), "codex": image_codex.codex_status()}


@app.post("/api/projects/{pid}/image-tasks/{task_id}/upload")
async def upload_task_image(pid: str, task_id: str, file: UploadFile = File(...)):
    project = _project_or_404(pid)
    suffix = Path(file.filename or "").suffix.lower() or ".png"
    tmp = store.project_dir(project) / store.STUDIO_DIR / f"upload_{task_id}{suffix}"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    with tmp.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    result = image_codex.upload_task_image(project, task_id, tmp)
    try:
        tmp.unlink(missing_ok=True)
    except Exception:
        pass
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "上传失败"))
    return {"ok": True, "task": result.get("task")}


@app.post("/api/projects/{pid}/image-tasks/run")
def run_image_task(pid: str, body: TaskRunBody):
    _project_or_404(pid)
    _bg("image_task", image_codex.generate_task, _project_or_404(pid), body.task_id)
    return {"ok": True, "started": True}


@app.post("/api/projects/{pid}/scan-images")
def scan_images(pid: str):
    project = _project_or_404(pid)
    return image_codex.scan_manual(project)


@app.get("/api/projects/{pid}/files")
def files(pid: str):
    project = _project_or_404(pid)
    return {"ok": True, "files": store.list_files(project)}


@app.get("/api/projects/{pid}/file")
def file(pid: str, path: str = Query(...), download: int = 0):
    project = _project_or_404(pid)
    try:
        target = store.safe_path(project, path)
    except ValueError:
        raise HTTPException(400, "非法路径")
    if not target.exists() or not target.is_file():
        raise HTTPException(404, "文件不存在")
    if download:
        return FileResponse(str(target), filename=target.name, content_disposition_type="attachment")
    return FileResponse(str(target))


@app.get("/api/projects/{pid}/events")
def events(pid: str):
    project = _project_or_404(pid)
    return {"ok": True, "events": store.read_events(project)}


@app.post("/api/codex/clear-quota")
def clear_codex_quota():
    try:
        (config.WORKSPACE / ".codex_quota.json").unlink(missing_ok=True)
    except Exception as exc:
        raise HTTPException(500, f"清除失败：{exc}")
    return {"ok": True}


@app.post("/api/test/seedance")
def test_seedance(body: SeedanceTestBody):
    q = video_seedance.quote(body.duration, config.SEEDANCE_MINI_MODEL if body.duration <= 5 else config.SEEDANCE_MODEL)
    if not body.confirm:
        return {"ok": True, "quote": q, "message": "确认后会真实提交一条测试视频，可能产生费用。"}
    project = None
    for p in store.list_projects():
        if p.get("title") == "_Seedance测试":
            project = p
            break
    if project is None:
        project = store.create_project("_Seedance测试", "Seedance 连接测试", 5, "16:9", 10, "")
    out = store.project_dir(project) / "05_成片" / "_seedance_test.mp4"
    result = video_seedance.run_job(
        "A slow drone shot over a misty lake at dawn, cinematic, no text",
        5, out, project=project, model=config.SEEDANCE_MINI_MODEL, resolution="480p", timeout=900,
    )
    return {"ok": bool(result.get("ok")), "quote": q, "result": result}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host=config.HOST, port=config.PORT, reload=False)
