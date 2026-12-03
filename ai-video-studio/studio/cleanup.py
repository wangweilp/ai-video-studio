"""回收工作台的临时文件、过期候选和可再生缓存。"""

import logging
import os
import stat
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import defaults, jobs, store
from .tools import artifact_io, media

log = logging.getLogger(__name__)
_LOCK = threading.Lock()
_DAY = 86400
_CANDIDATE_DIRS = {"tts": "04_声音/声音样本", "music": "04_声音/配乐", "sfx": "04_声音/音效"}


def _reparse(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _remove(path: Path, result: dict, key: str) -> None:
    size = path.stat().st_size
    path.unlink()
    result[key] += 1
    result["reclaimed_bytes"] += size


def _stamp(item: dict, path: Path) -> float:
    try:
        return datetime.fromisoformat(item["created_at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return path.stat().st_mtime if path.is_file() else 0.0


def _archive_candidates(project: dict, now: float, result: dict) -> None:
    root = store.project_dir(project).resolve()
    trash_root = root / ".studio" / "trash"
    if trash_root.resolve() != trash_root:
        return
    items = store.list_candidates(project, list(_CANDIDATE_DIRS))
    selected = {str(project.get(field) or "").replace("\\", "/") for field in ("voiceover", "music", "sfx")}
    selected_paths = set()
    for rel in selected - {""}:
        try:
            selected_paths.add(store.safe_path(project, rel))
        except ValueError:
            continue
    counts = dict.fromkeys(_CANDIDATE_DIRS, 0)
    kept = set()
    archives = []
    for item in items:
        rel = str(item.get("path") or "").replace("\\", "/")
        kind = item["kind"]
        try:
            path = store.safe_path(project, rel)
            folder = store.safe_path(project, _CANDIDATE_DIRS[kind])
        except ValueError:
            continue
        # Follow neither a redirected candidate file nor a redirected candidate directory.
        if path != root / rel or folder != root / _CANDIDATE_DIRS[kind]:
            continue
        if not rel or folder not in path.parents or path in selected_paths or not store.is_owned_file(path, "audio_candidate"):
            continue
        if item.get("sha256") and item["sha256"] != artifact_io.digest(path):
            continue
        counts[kind] += 1
        if counts[kind] <= max(0, defaults.CANDIDATE_KEEP) and _stamp(item, path) >= now - defaults.CANDIDATE_MAX_AGE_DAYS * _DAY:
            kept.add(path)
            continue
        archives.append((item, path))
    for item, path in archives:
        if path not in kept and path.is_file():
            trash = trash_root / f"{uuid.uuid4().hex}_{path.name}"
            trash_root.mkdir(parents=True, exist_ok=True)
            os.replace(path, trash)
            os.utime(trash, (now, now))
            store.register_owned_file(trash, "trash")
            store.forget_owned_file(project, store.rel_of(project, path))
            sidecar = artifact_io.meta_path(path)
            if store.is_owned_file(sidecar, "audio_candidate"):
                trash_meta = artifact_io.meta_path(trash)
                os.replace(sidecar, trash_meta)
                os.utime(trash_meta, (now, now))
                store.register_owned_file(trash_meta, "trash")
                store.forget_owned_file(project, store.rel_of(project, sidecar))
        store.delete_candidate(project, item["candidate_id"])
        result["candidates"] += 1


def _project_cleanup(project: dict, now: float, result: dict, startup: bool) -> None:
    pid = project["id"]
    with store.project_lock(pid):
        if jobs.active_for_project(pid):
            return
        root = store.project_dir(project)
        if not root.is_dir() or _reparse(root):
            return
        if (root / store.STUDIO_DIR).exists() and _reparse(root / store.STUDIO_DIR):
            return
        for entry in store.owned_entries(project):
            path = root / entry["path"]
            kind = entry["kind"]
            if not store.is_owned_file(path, kind):
                store.forget_owned_file(project, entry["path"])
                continue
            if kind == "part" and (startup or path.stat().st_mtime < now - 3600):
                _remove(path, result, "parts")
            elif kind == "trash" and path.stat().st_mtime < now - defaults.TRASH_MAX_AGE_DAYS * _DAY:
                _remove(path, result, "trash_files")
            elif kind == "work" and path.is_dir() and not any(path.iterdir()):
                path.rmdir()
                result["work_dirs"] += 1
            else:
                continue
            store.forget_owned_file(project, entry["path"])
        _archive_candidates(store.get(pid), now, result)
        for cache in (root / ".studio" / "cache" / "norm", root / ".studio" / "norm"):
            if not cache.is_dir() or _reparse(cache) or cache.resolve() != cache:
                continue
            files = [p for p in cache.iterdir() if store.is_owned_file(p, "normalized")]
            before = sum(path.stat().st_size for path in files)
            result["cache_files"] += media.prune_cache(cache)
            result["reclaimed_bytes"] += before - sum(path.stat().st_size for path in files if path.is_file())


def run(*, startup: bool = False) -> dict:
    """执行一次回收，分别统计移动到废纸篓的条目和真正释放的字节。"""
    result = dict(ok=True, reclaimed_bytes=0, parts=0, work_dirs=0, candidates=0,
                  trash_files=0, codex_files=0, cache_files=0, warnings=[])
    with _LOCK:
        now = time.time()
        for project in store.list_projects():
            try:
                _project_cleanup(project, now, result, startup)
            except OSError as exc:
                log.warning("could not clean project %s: %s", project["id"], exc)
                result["warnings"].append(f"项目 {project['title']} 有文件未能回收")
    return result
