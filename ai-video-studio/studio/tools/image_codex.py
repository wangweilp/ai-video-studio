"""绑定明确归属的图片，保留其他会话和手动提交的原文件。"""

import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

from .. import config, execution, jobs, proc, store
from . import artifact_io

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
QUOTA_BLOCK_SECONDS = 6 * 3600
PENDING_DIR = "02_图片/待生成"
CANDIDATE_DIR = "02_图片/候选"
_CODEX_LOCK = threading.Lock()


def _quota_file() -> Path:
    return config.WORKSPACE / ".codex_quota.json"


def _quota_blocked() -> dict | None:
    try:
        data = json.loads(_quota_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except Exception:
        return None
    if time.time() - float(data.get("ts", 0)) > QUOTA_BLOCK_SECONDS:
        return None
    return data


def _mark_quota(message: str) -> None:
    _quota_file().write_text(json.dumps({"ts": time.time(), "message": message}, ensure_ascii=False), encoding="utf-8")


def clear_quota() -> None:
    _quota_file().unlink(missing_ok=True)


def codex_status() -> dict:
    blocked = _quota_blocked()
    bin_path = config.CODEX_BIN
    return {
        "bin": bin_path,
        "exists": Path(bin_path).exists() if Path(bin_path).is_absolute() else bool(shutil.which(bin_path)),
        "quota_blocked": bool(blocked),
        "quota_message": (blocked or {}).get("message", ""),
        "busy": _CODEX_LOCK.locked(),
    }


# ---------------------------------------------------------------- 任务

load_tasks = store.load_image_tasks
get_task = store.get_image_task


def task_ready(project: dict, task: dict) -> bool:
    if task.get("status") != "done":
        return False
    try:
        target = store.safe_path(project, task["target"])
    except ValueError:
        return False
    sha = task.get("sha256")
    try:
        valid = target.is_file() and target.stat().st_size > 0
    except OSError:
        return False
    return valid and (not sha or artifact_io.digest(target) == sha)


def task_ready_strict(project: dict, task: dict) -> bool:
    return task_ready(project, task)


def _pending_images(project: dict, task_id: str) -> list[Path]:
    root = store.project_dir(project).resolve() / PENDING_DIR
    folder = root / task_id
    if not root.is_dir() or root.resolve() != root:
        return []
    inputs = [p for p in root.iterdir() if p.stem == task_id or
              (p.name.startswith(task_id) and p.name[len(task_id):len(task_id) + 1] in ("_", "-", ".", " "))]
    if folder.is_dir() and folder.resolve() == folder:
        inputs += list(folder.iterdir())
    return sorted(p for p in inputs if p.suffix.lower() in IMAGE_SUFFIXES and p.is_file() and p.resolve() == p)


def _input_key(task: dict) -> str:
    return task.get("input_key") or store.content_hash([task.get("prompt"), task.get("refs") or []])


def create_task(project: dict, target_rel: str, prompt: str, refs: list[str] | None = None,
                kind: str = "image", shot_id: str = "", *, rerun: bool = False) -> dict:
    target_rel = target_rel.replace("\\", "/")
    refs = refs or []
    for task in load_tasks(project):
        if task.get("target") == target_rel:
            changed = rerun or task.get("prompt") != prompt or task.get("refs") != refs
            fields = {"prompt": prompt, "refs": refs, "kind": kind, "shot_id": shot_id}
            if changed or not task_ready(project, task):
                if changed and task.get("status") == "done":
                    store.move_to_history(project, target_rel)
                if changed:
                    fields["pending_exclusions"] = [artifact_io.digest(p) for p in _pending_images(project, task["id"])]
                    fields["input_key"] = uuid.uuid4().hex
                fields.update(status="pending", error="", sha256="", bytes=0)
            updated = store.update_image_task(project, task["id"], **fields)
            if not task_ready(project, updated):
                write_manual_hint(project, updated)
            return updated
    task = {
        "id": "img_" + uuid.uuid4().hex[:10],
        "kind": kind, "shot_id": shot_id, "target": target_rel, "prompt": prompt, "refs": refs,
        "input_key": uuid.uuid4().hex,
        "status": "pending", "error": "", "created_at": store.now_iso(), "updated_at": store.now_iso(),
    }
    store.put_image_task(project, task)
    write_manual_hint(project, task)
    return task


def _complete(project: dict, task: dict, src: Path, source: str, *, provenance=None) -> dict:
    """把一张图校验后原子放到任务目标位置，记录 sha256。"""
    target = store.safe_path(project, task["target"])
    fmt = artifact_io.validate_image(src)
    if fmt not in ("png", "jpeg", "webp"):
        raise artifact_io.InvalidArtifact(f"不支持的图片格式：{fmt}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = artifact_io.part_path(target)
    if fmt != "png" and target.suffix.lower() == ".png":
        from . import media
        r = media.run(["-i", str(src), "-frames:v", "1", "-f", "image2", "-c:v", "png", str(tmp)], timeout=120)
        if not r.get("ok"):
            raise artifact_io.InvalidArtifact("图片转 PNG 失败")
    else:
        shutil.copy2(src, tmp)
    origin = {name: (provenance or {}).get(name) for name in ("job_id", "execution_id", "codex_thread_id")}
    meta = artifact_io.finalize(tmp, target, "image", source=source, task_id=task["id"], **origin,
                                before_replace=lambda: store.move_to_history(project, task["target"]))
    updated = store.update_image_task(project, task["id"], status="done", error="", sha256=meta["sha256"],
                                      bytes=meta["bytes"], source=source, **origin)
    store.log_event(project, "image_done", f"图片已就位：{task['target']}", task_id=task["id"], source=source)
    sync_pending(project["id"])
    return updated


def sync_pending(project_id: str) -> bool:
    """图片就位后更新「等待图片」状态：逐张减少，全部就位后恢复阶段。"""
    changed = {"value": False, "all_ready": False}

    def apply(project: dict):
        pending = project.get("pending") or {}
        if pending.get("type") != "images":
            return
        task_ids = list(pending.get("task_ids") or [])
        tasks = {t["id"]: t for t in load_tasks(project)}
        remaining = [i for i in task_ids if not (tasks.get(i) and task_ready(project, tasks[i]))]
        if remaining == task_ids:
            return
        changed["value"] = True
        if remaining:
            project["pending"] = {**pending, "task_ids": remaining}
        else:
            project["pending"] = None
            project["stage_status"] = "ready"
            changed["all_ready"] = True

    project = store.mutate(project_id, apply)
    if changed["all_ready"]:
        store.append_chat(project, "system", "图片已全部就位，点「运行当前阶段」或「下一步」继续。", "images")
        store.log_event(project, "images_ready", "全部图片已就位")
    return changed["value"]


# ---------------------------------------------------------------- Codex 出图

def _generated_root() -> Path:
    return Path.home() / ".codex" / "generated_images"


def _snapshot() -> set[str]:
    root = _generated_root()
    if not root.is_dir() or root.resolve() != root:
        return set()
    result = set()
    for directory, subdirs, files in os.walk(root, followlinks=False):
        parent = Path(directory)
        subdirs[:] = [name for name in subdirs if (parent / name).resolve() == parent / name]
        for name in files:
            path = parent / name
            if path.suffix.lower() in IMAGE_SUFFIXES and path.resolve() == path and path.is_file():
                result.add(str(path))
    return result


def _is_image_tool(item):
    return isinstance(item, dict) and (
        item.get("type") in ("image_generation", "image_gen") or
        (item.get("type") == "mcp_tool_call" and item.get("tool") in ("imagegen", "image_gen", "generate_image"))
    )


def _tool_output_paths(item):
    """Read explicit tool results. Ordinary assistant text can mention unrelated files."""
    if item.get("status") in ("failed", "error") or item.get("error"):
        return set()
    result = item.get("result") if isinstance(item.get("result"), dict) else {"path": item.get("result")}
    entries = [item, result, result.get("structured_content") or result.get("structuredContent")]
    if isinstance(result.get("content"), list):
        for block in result["content"]:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                try:
                    entries.append(json.loads(block["text"]))
                except json.JSONDecodeError:
                    continue
    return {data[name] for data in entries if isinstance(data, dict)
            for name in ("path", "image_path", "saved_path", "output_path")
            if isinstance(data.get(name), str) and data[name] and "\0" not in data[name]}


def _reported_images(values, work: Path, new_files: set[Path]) -> set[Path]:
    paths = set()
    for value in values:
        candidate = work / value
        if (candidate.suffix.lower() not in IMAGE_SUFFIXES or ".." in candidate.parts or
                (candidate not in new_files and not candidate.is_relative_to(work))):
            continue
        try:
            if candidate.is_file() and candidate.resolve() == candidate.absolute():
                paths.add(candidate.resolve())
        except OSError:
            continue
    return paths


def _thread_uuid(value):
    if not isinstance(value, str) or len(value) != 36:
        return None
    try:
        return value if str(uuid.UUID(value)) == value.lower() else None
    except ValueError:
        return None


def _run_codex(project: dict, prompt: str, refs: list[str], timeout: int, work: Path, *, task: dict):
    cmd = [config.CODEX_BIN, "exec", "--skip-git-repo-check", "-s", "read-only", "-C", str(work), "--json", "-"]
    for ref in refs:
        try:
            ref_path = store.safe_path(project, ref)
        except ValueError:
            continue
        if ref_path.exists():
            cmd += ["-i", str(ref_path)]
    full_prompt = ("Use your image generation tool to create exactly ONE image. Do not run shell commands. "
                   "Do not create files other than the generated image.\n\n" + prompt)
    fields = {"provider": "codex", "shot_id": task.get("shot_id"), "task_id": task["id"],
              "attempt_id": task.get("execution_id")}
    reported = set()
    thread_id = None

    def process_line(line):
        nonlocal thread_id
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(event, dict):
            return
        event_type = event.get("type")
        if event_type == "thread.started" and thread_id is None:
            thread_id = _thread_uuid(event.get("thread_id"))
            if thread_id:
                task["codex_thread_id"] = thread_id
                store.update_image_task(project, task["id"], codex_thread_id=thread_id)
                execution.emit("codex.thread_started", "Codex 已开启本次出图会话", thread_id=thread_id, **fields)
        elif event_type == "turn.started":
            execution.emit("codex.turn_started", "Codex 已接收出图请求", **fields)
        elif event_type == "item.started" and _is_image_tool(event.get("item")):
            execution.emit("codex.image_started", "Codex 已开始运行图像工具", **fields)
        elif event_type == "item.completed" and _is_image_tool(event.get("item")):
            item = event["item"]
            reported.update(_tool_output_paths(item))
            if item.get("status") not in ("failed", "error") and not item.get("error"):
                execution.emit("codex.image_reported", "收到图像工具结果，开始核验归属", **fields)
        elif event_type == "turn.completed":
            execution.emit("codex.turn_completed", "Codex 本次出图请求已结束", **fields)

    # A shared-directory diff can offer candidates, never prove ownership.
    execution.emit("codex.waiting", "等待 Codex 可用的出图槽位", **fields)
    while not _CODEX_LOCK.acquire(timeout=.15):
        jobs.check_cancel()
    try:
        jobs.check_cancel()
        before = _snapshot()
        try:
            r = proc.run_stream(cmd, timeout=timeout, cwd=str(work), input=full_prompt, on_line=process_line)
        except Exception as exc:
            if isinstance(exc, jobs.Cancelled):
                raise
            return None, [], f"Codex 出图失败：{exc}"
        new_files = {Path(p) for p in _snapshot() - before}
        direct_outputs = _reported_images(reported, work, new_files)
        combined = (r.stdout or "") + "\n" + (r.stderr or "")
        if not direct_outputs and not new_files:
            lower = combined.lower()
            if "usage limit" in lower or "quota" in lower or " 429" in lower:
                msg = next((ln for ln in combined.splitlines() if "limit" in ln.lower() or "try again" in ln.lower()), "")
                try:
                    obj = json.loads(msg)
                    msg = (obj.get("error") or {}).get("message") or obj.get("message") or msg
                except Exception:
                    pass
                msg = (msg or "Codex 额度已用完")[:500]
                _mark_quota(msg)
                return None, [], msg
            return None, [], "Codex 没有返回可用图片。"
        if r.returncode == 0 and len(direct_outputs) == 1:
            original = next(iter(direct_outputs))
            picked = work / f"verified_{uuid.uuid4().hex}{original.suffix.lower()}"
            shutil.copyfile(original, picked)
            return picked, [], ""
        return None, sorted(new_files | direct_outputs), "无法确认图片归属，请选择一张候选图绑定。"
    finally:
        _CODEX_LOCK.release()


def write_manual_hint(project: dict, task: dict) -> None:
    folder = f"{PENDING_DIR}/{task['id']}"
    target = store.safe_path(project, folder)
    if target != store.project_dir(project).resolve() / folder:
        raise ValueError("图片任务目录不能指向其他目录")
    target.mkdir(parents=True, exist_ok=True)
    refs = task.get("refs") or []
    store.write_text(project, f"{folder}/说明.md",
                     f"# 图片任务 {task['id']}\n\n"
                     f"- 目标文件：`{task['target']}`\n"
                     f"- 参考图：{', '.join(refs) if refs else '无'}\n\n"
                     f"## 提示词\n\n{task['prompt']}\n\n"
                     f"生成后把图片放进这个文件夹（{folder}/），然后在工作台点「扫描待生成目录」；"
                     f"或直接在「图片队列」里上传。\n")


def task_candidates(project: dict, task: dict, entries: list[dict] | None = None) -> list[dict]:
    rows = store.list_candidates(project, ["image"]) if entries is None else entries
    return [row for row in rows if row.get("task_id") == task["id"] and row.get("input_key") == _input_key(task)]


def _save_candidates(project: dict, task: dict, paths: list[Path], source: str) -> list[dict]:
    hashes = {item.get("sha256") for item in task_candidates(project, task)}
    for original in paths:
        try:
            fmt = artifact_io.validate_image(original)
            if fmt not in ("png", "jpeg", "webp"):
                continue
            sha = artifact_io.sha256_file(original)
            if sha in hashes:
                continue
            suffix = ".jpg" if fmt == "jpeg" else f".{fmt}"
            rel = f"{CANDIDATE_DIR}/{task['id']}/{uuid.uuid4().hex}{suffix}"
            target = store.safe_path(project, rel)
            if target != store.project_dir(project).resolve() / rel:
                raise ValueError("候选图目录不能指向其他目录")
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = artifact_io.part_path(target)
            shutil.copyfile(original, tmp)
            meta = artifact_io.finalize(tmp, target, "image", source=source, task_id=task["id"])
            store.add_candidate(project, "image", {
                "name": original.name, "task_id": task["id"], "input_key": _input_key(task),
                "source": source, "path": rel,
                **{name: task.get(name) if source == "codex" else None
                   for name in ("job_id", "execution_id", "codex_thread_id")},
                "bytes": meta["bytes"], "sha256": meta["sha256"],
            }, owned=True)
            hashes.add(meta["sha256"])
        except (OSError, artifact_io.InvalidArtifact):
            continue
    return task_candidates(project, task)


def bind_candidate(project: dict, task_id: str, candidate_id: int) -> dict:
    task = get_task(project, task_id)
    if task is None:
        raise store.NotFound(task_id)
    candidate = next((c for c in task_candidates(project, task) if c["candidate_id"] == candidate_id), None)
    if candidate is None:
        raise store.NotFound("此图片任务没有该候选图")
    rel = candidate["path"]
    if not rel.startswith(f"{CANDIDATE_DIR}/{task_id}/"):
        raise store.NotFound("此图片任务没有该候选图")
    src = store.safe_path(project, rel)
    if src != store.project_dir(project).resolve() / rel or artifact_io.digest(src) != candidate["sha256"]:
        raise ValueError("候选图片已被修改，请重新扫描或上传")
    done = _complete(project, task, src, "candidate", provenance=candidate)
    done = store.update_image_task(project, task_id, bound_candidate_id=candidate_id)
    store.log_event(project, "image_bound", "用户已绑定候选图片", task_id=task_id, candidate_id=candidate_id,
                    execution_id=candidate.get("execution_id"))
    if candidate.get("job_id"):
        execution.emit_for(candidate["job_id"], "codex.candidate_bound", "用户已绑定本次出图的候选图片",
                           provider="codex", shot_id=task.get("shot_id"), task_id=task_id, candidate_id=candidate_id,
                           attempt_id=candidate.get("execution_id"))
    return {"ok": True, "task": done}


def generate_task(project: dict, task_id: str) -> dict:
    task = get_task(project, task_id)
    if not task:
        return {"ok": False, "error": "任务不存在"}
    if task_ready(project, task):
        return {"ok": True, "task": task, "already_done": True}
    use_codex = config.IMAGE_PROVIDER == "codex"
    blocked = _quota_blocked()
    if use_codex and blocked:
        use_codex = False
        task = store.update_image_task(project, task_id, status="manual", error=f"Codex 额度受限：{blocked.get('message', '')}")
    if use_codex:
        job = jobs.current()
        execution_id = uuid.uuid4().hex
        task = store.update_image_task(project, task_id, status="running", error="", execution_id=execution_id,
                                      job_id=job.id if job else None, codex_thread_id=None)
        store.log_event(project, "image_generation_started", "登记图片生成执行", task_id=task_id,
                        shot_id=task.get("shot_id"), project_id=project["id"], execution_id=execution_id,
                        job_id=job.id if job else None)
        work = store.work_dir(project, f"codex_{task_id}_{execution_id}")
        try:
            image, alternatives, error = _run_codex(project, task["prompt"], task.get("refs") or [],
                                                    config.CODEX_TIMEOUT, work, task=task)
            if alternatives:
                candidates = _save_candidates(project, task, alternatives, "codex")
                if candidates:
                    task = store.update_image_task(project, task_id, status="manual", error=error)
                    store.log_event(project, "image_candidates", "图片等待人工绑定", task_id=task_id,
                                    shot_id=task.get("shot_id"), execution_id=execution_id, count=len(candidates))
                    execution.emit("codex.candidates", "无法确认图片归属，候选图等待人工绑定", provider="codex",
                                   shot_id=task.get("shot_id"), task_id=task_id, attempt_id=execution_id,
                                   image_count=len(candidates))
                    return {"ok": True, "task": task, "candidates": candidates, "pending": True}
            if image:
                try:
                    execution.emit("codex.validating", "校验并回填已确认归属的图片", provider="codex",
                                   shot_id=task.get("shot_id"), task_id=task_id, attempt_id=execution_id)
                    done = _complete(project, task, image, "codex", provenance=task)
                    execution.emit("codex.image_committed", "图片已校验并回填", provider="codex",
                                   shot_id=task.get("shot_id"), task_id=task_id, attempt_id=execution_id)
                    return {"ok": True, "task": done}
                except artifact_io.InvalidArtifact as exc:
                    error = f"Codex 返回的图片无效：{exc}"
        except jobs.Cancelled:
            store.update_image_task(project, task_id, status="pending", error="已取消")
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)
        task = store.update_image_task(project, task_id, status="manual", error=error)
        store.log_event(project, "image_manual", f"转入手动队列：{task['target']}", error=error)
    else:
        task = store.update_image_task(project, task_id, status="manual")
    write_manual_hint(project, task)
    return {"ok": False, "task": task, "error": task.get("error", "") or "等待手动上传"}


def upload_task_image(project: dict, task_id: str, uploaded_path: Path) -> dict:
    task = get_task(project, task_id)
    if not task:
        return {"ok": False, "error": "任务不存在"}
    try:
        done = _complete(project, task, uploaded_path, "upload")
    except artifact_io.InvalidArtifact as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "task": done}


def scan_manual(project: dict) -> dict:
    """回填唯一且明确归属的图片，保留多个候选供用户绑定。"""
    root = store.safe_path(project, PENDING_DIR)
    if root != store.project_dir(project).resolve() / PENDING_DIR:
        raise ValueError("待生成目录不能指向其他目录")
    root.mkdir(parents=True, exist_ok=True)
    completed, warnings = [], []
    tasks = load_tasks(project)
    inputs = {task["id"]: _pending_images(project, task["id"]) for task in tasks}
    owners = {path: max((tid for tid, paths in inputs.items() if path in paths), key=len)
              for paths in inputs.values() for path in paths if path.parent == root}
    for task in tasks:
        if task_ready(project, task):
            continue
        excluded = set(task.get("pending_exclusions") or [])
        candidates = [path for path in inputs[task["id"]] if owners.get(path, task["id"]) == task["id"]
                      and artifact_io.digest(path) not in excluded]
        if not candidates:
            continue
        if len(candidates) > 1:
            valid = _save_candidates(project, task, candidates, "scan")
            warnings.append(f"{task['id']} 有 {len(valid)} 张有效候选图，请在图片队列选择并绑定。")
            continue
        try:
            done = _complete(project, task, candidates[0], "scan")
        except artifact_io.InvalidArtifact as exc:
            warnings.append(f"{task['id']}：{exc}")
            continue
        completed.append(done)
    if completed:
        store.log_event(project, "image_scan", f"回填了 {len(completed)} 张图片")
    unmatched = [p.name for p in root.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES and p not in owners]
    if unmatched:
        warnings.append("这些图片没有对应任务（文件名需以任务 ID 开头，或放进任务文件夹）：" + "、".join(unmatched[:6]))
    return {"ok": True, "completed": completed, "warnings": warnings}
