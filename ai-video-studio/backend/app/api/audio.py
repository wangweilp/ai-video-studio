"""ACE-Step 音频生成、模型下载、候选列表与选用。"""

import threading
from pathlib import Path

from fastapi import APIRouter, HTTPException

from studio import jobs, store
from studio.tools import artifact_io, audio_ace

from ..deps import project_change, project_or_404, queued, submit_project
from ..schemas import AudioGenerateBody, AudioSelectBody
from ..uploads import AUDIO_SUFFIXES, validate_media_header
from .voice import AUDIO_FOLDERS

router = APIRouter(tags=["audio"])
_MODEL_DOWNLOAD_LOCK = threading.Lock()


@router.get("/api/audio/status")
def audio_status():
    return {"ok": True, **audio_ace.status()}


@router.get("/api/projects/{pid}/audio/candidates")
def audio_candidates(pid: str):
    project = project_or_404(pid)
    files = {}
    for kind in ("music", "sfx"):
        for row in store.list_files(project, AUDIO_FOLDERS[kind]):
            if Path(row["path"]).suffix.lower() not in AUDIO_SUFFIXES:
                continue
            files[row["path"]] = {"kind": kind, "path": row["path"], "engine": "用户上传",
                                  "bytes": row["size"], "created_at": row["mtime"]}
    for candidate in audio_ace.list_candidates(project):
        if candidate["path"] in files:
            files[candidate["path"]].update(candidate)
    return {"ok": True, "candidates": sorted(files.values(), key=lambda row: row.get("created_at", ""), reverse=True)}


@router.post("/api/projects/{pid}/audio/generate")
def audio_generate(pid: str, body: AudioGenerateBody):
    if not body.prompt.strip():
        raise ValueError("请填写音频提示词")
    with project_change(pid):
        status = audio_ace.status()
        if not status.get("available"):
            raise ValueError(status.get("message") or "ACE-Step 不可用")
        return queued(submit_project("ace_audio", pid, audio_ace.generate, pid,
                                     label="生成配乐或音效", **body.model_dump()))


@router.post("/api/projects/{pid}/audio/select")
def audio_select(pid: str, body: AudioSelectBody):
    with project_change(pid) as project:
        target = store.safe_path(project, body.path.replace("\\", "/").strip())
        relative = store.rel_of(project, target)
        folder = AUDIO_FOLDERS[body.kind]
        if not relative.startswith(folder + "/") or target.suffix.lower() not in AUDIO_SUFFIXES:
            raise ValueError(f"只能选择 {folder} 目录里的音频")
        if not target.is_file():
            raise HTTPException(404, "音频不存在")
        validate_media_header(target)
        artifact_io.validate_audio(target)
        project = store.patch(pid, **{body.kind: relative})
        store.append_chat(project, "system", f"已选择{'音效' if body.kind == 'sfx' else '配乐'}：{relative}", "artifact")
        return {"ok": True, "project": project}


@router.post("/api/audio/models/download")
def download_models():
    with _MODEL_DOWNLOAD_LOCK:
        running = store.conn().execute(
            "SELECT id FROM jobs WHERE kind='ace_models' AND status IN ('queued','running')"
        ).fetchone()
        if running:
            return queued(jobs.get(running["id"]))
        status = audio_ace.status()
        if not status["missing"]:
            raise ValueError("ACE-Step 模型文件已齐全")
        if not status["downloadable"]:
            raise ValueError("请先配置缺失的 ACE-Step 模型下载地址")
        return queued(jobs.submit("ace_models", None, audio_ace.download_models, label="下载 ACE-Step 模型"))

