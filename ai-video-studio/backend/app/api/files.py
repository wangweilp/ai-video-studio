"""项目文件浏览与媒体读取。"""

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from studio import store

from ..deps import project_or_404

router = APIRouter(tags=["files"])
INLINE_CONTENT = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".gif": "image/gif", ".bmp": "image/bmp", ".avif": "image/avif",
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".flac": "audio/flac",
    ".aac": "audio/aac", ".ogg": "audio/ogg", ".opus": "audio/ogg",
    ".md": "text/plain", ".txt": "text/plain", ".json": "text/plain", ".csv": "text/plain",
}


def _target(project: dict, path: str):
    parts = path.replace("\\", "/").split("/")
    if any(p.split(":", 1)[0].rstrip(". ").casefold() == ".studio" for p in parts):
        raise HTTPException(403, "内部目录不可读取")
    if ":" in path:
        raise ValueError("只能读取项目内的相对文件路径")
    target = store.safe_path(project, path)
    if any(p.casefold() == ".studio" for p in target.relative_to(store.project_dir(project).resolve()).parts):
        raise HTTPException(403, "内部目录不可读取")
    return target


@router.get("/api/projects/{pid}/files")
def list_files(pid: str, dir: str = ""):
    project = project_or_404(pid)
    if not _target(project, dir).is_dir():
        raise HTTPException(404, "目录不存在")
    return {"ok": True, **store.list_dir(project, dir)}


@router.get("/api/projects/{pid}/file")
def get_file(pid: str, path: str = Query(...), download: int = 0):
    project = project_or_404(pid)
    target = _target(project, path)
    if not target.is_file():
        raise HTTPException(404, "文件不存在")
    if target.name.lower().endswith((".part", ".meta.json")):
        raise HTTPException(403, "内部文件不可读取")
    media_type = INLINE_CONTENT.get(target.suffix.lower())
    return FileResponse(
        target, media_type=media_type or "application/octet-stream",
        filename=target.name if download or not media_type else None,
        headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"},
    )

