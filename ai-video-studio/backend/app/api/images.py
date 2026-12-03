"""图片任务列表、上传回填、扫描与重试。"""

from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import Field

from studio import store
from studio.tools import artifact_io, image_codex

from ..deps import project_change, project_or_404, queued, submit_project
from ..schemas import RequestBody, TaskRunBody
from ..uploads import temporary_upload

router = APIRouter(tags=["images"])


class BindImageBody(RequestBody):
    candidate_id: int = Field(ge=1)


def _task_or_404(project: dict, task_id: str) -> dict:
    task = store.get_image_task(project, task_id) if store.ID_RE.fullmatch(task_id) else None
    if task is None:
        raise HTTPException(404, "图片任务不存在")
    return task


@router.get("/api/projects/{pid}/image-tasks")
def list_image_tasks(pid: str):
    project = project_or_404(pid)
    candidates = store.list_candidates(project, ["image"])
    tasks = [{**task, "ready": image_codex.task_ready(project, task),
              "candidates": image_codex.task_candidates(project, task, candidates),
              "pending_dir": f"{image_codex.PENDING_DIR}/{task['id']}/"}
             for task in store.load_image_tasks(project)]
    return {"ok": True, "tasks": tasks, "codex": image_codex.codex_status()}


@router.post("/api/projects/{pid}/image-tasks/{task_id}/bind")
def bind_candidate(pid: str, task_id: str, body: BindImageBody):
    with project_change(pid) as project:
        _task_or_404(project, task_id)
        return image_codex.bind_candidate(project, task_id, body.candidate_id)


@router.post("/api/projects/{pid}/image-tasks/{task_id:path}/upload")
def upload_task_image(pid: str, task_id: str, file: UploadFile = File(...)):
    with project_change(pid) as project:
        _task_or_404(project, task_id)
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValueError("只支持 PNG、JPEG 和 WebP 图片")
        with temporary_upload(project, file, "image", suffix) as tmp:
            artifact_io.validate_image(tmp)
            result = image_codex.upload_task_image(project, task_id, tmp)
        if not result.get("ok"):
            raise ValueError(result.get("error", "上传失败"))
        return result


def _run_image(ctx, pid: str, task_id: str) -> dict:
    ctx.progress(0.1, "生成图片")
    return image_codex.generate_task(project_or_404(pid), task_id)


@router.post("/api/projects/{pid}/image-tasks/run")
def run_image_task(pid: str, body: TaskRunBody):
    with project_change(pid) as project:
        _task_or_404(project, body.task_id)
        return queued(submit_project("image", pid, _run_image, pid, body.task_id, label="生成图片"))


@router.post("/api/projects/{pid}/scan-images")
def scan_images(pid: str):
    with project_change(pid) as project:
        return image_codex.scan_manual(project)

