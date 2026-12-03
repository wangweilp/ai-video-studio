"""ComfyUI 本地 MiniMax H3 适配器。

- 工作台启动时可以自动拉起 ComfyUI；只停止由本进程启动的实例（pidfile + 进程创建时间核对）。
- 生成时把首帧/尾帧上传到 ComfyUI（文件名带任务前缀，结束后删除），按节点映射填写工作流，
  帧数 = 镜头时长 × fps（按模型约束取整，超过上限时由后期重采样对齐）。
- 支持取消（/interrupt + 删除队列项）与服务重启后的恢复（按 prompt_id 继续轮询并下载）。
"""

import hashlib
import json
import mimetypes
import os
import random
import subprocess
import threading
import time
import uuid
from math import floor
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .. import config, execution, jobs, logs, store
from . import artifact_io, media

log = logs.get("comfyui")

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if os.name == "nt" else 0
WORKFLOW_FILE = Path(__file__).with_name("comfy_h3_workflow.json")
NODE_MAP_FILE = Path(__file__).with_name("comfy_h3_workflow.map.json")

_LOCK = threading.RLock()
_PROC: subprocess.Popen | None = None
_STARTING = False
_RUNTIME_BASE = ""
_LAST_ERROR = ""
_CACHE = {"ts": 0.0, "data": None}
_JOB = None
_LOG_CLOSE = None


class WorkflowError(Exception):
    pass


# ---------------------------------------------------------------- Windows Job 对象：工作台退出时子进程跟着退出

def _create_kill_job():
    global _JOB
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("R", "W", "O", "RT", "WT", "OT")]

        class EXT(ctypes.Structure):
            _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = EXT()
        info.Basic.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(wintypes.HANDLE(job))
            return None
        _JOB = job
        return job
    except Exception:
        log.exception("create job object failed")
        return None


def _assign_job(job, pid: int) -> None:
    if os.name != "nt" or not job:
        return
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        handle = k32.OpenProcess(0x001F0FFF, False, int(pid))
        if handle:
            try:
                k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(handle))
            finally:
                k32.CloseHandle(wintypes.HANDLE(handle))
    except Exception:
        log.exception("assign job object failed")


def _close_job() -> None:
    global _JOB
    job, _JOB = _JOB, None
    if os.name != "nt" or not job:
        return
    try:
        import ctypes
        from ctypes import wintypes
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(wintypes.HANDLE(job))
    except Exception:
        log.exception("close job object failed")


# ---------------------------------------------------------------- 状态

def _settings() -> dict:
    return config.comfyui_settings()


def _pidfile() -> Path:
    return config.RUNTIME_DIR / "comfyui.pid"


def _base() -> str:
    return (_RUNTIME_BASE or _settings()["base_url"]).rstrip("/")


def _port_for(base: str) -> int:
    parsed = urlparse(base)
    return parsed.port or 8188


def _ping(base: str, timeout: float = 0.8) -> bool:
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            r = client.get(base.rstrip("/") + "/system_stats")
            return r.status_code == 200 and "system" in r.text
    except Exception:
        return False


def _detect_base() -> str:
    seen = []
    for base in (_settings()["base_url"], "http://127.0.0.1:8188", "http://127.0.0.1:8000"):
        base = base.rstrip("/")
        if base in seen:
            continue
        seen.append(base)
        if _ping(base):
            return base
    return ""


def _invalidate() -> None:
    _CACHE.update({"ts": 0.0, "data": None})


def started_by_us() -> bool:
    return _PROC is not None and _PROC.poll() is None


def status(force: bool = False) -> dict:
    global _RUNTIME_BASE
    now = time.time()
    if not force and _CACHE["data"] and now - _CACHE["ts"] < 5:
        return dict(_CACHE["data"])
    settings = _settings()
    detected = _detect_base()
    if detected:
        _RUNTIME_BASE = detected
    base = detected or settings["base_url"]
    if detected:
        message = f"已连接 ComfyUI（{base}）"
    elif _STARTING:
        message = "ComfyUI 启动中…"
    elif _LAST_ERROR:
        message = _LAST_ERROR
    elif settings["autostart"]:
        message = "ComfyUI 未启动，工作台启动时会自动开启"
    else:
        message = "ComfyUI 未启动，自动启动已关闭"
    node_error = ""
    try:
        _node_map()
    except WorkflowError as exc:
        node_error = str(exc)
    data = {
        "available": bool(detected) and not node_error,
        "running": bool(detected),
        "starting": _STARTING,
        "message": node_error or message,
        "base": base,
        "autostart": settings["autostart"],
        "started_by_us": started_by_us(),
        "home": settings["home"],
        "python": settings["python"],
        "models_dir": settings["models_dir"],
        "log": settings["log"],
        "width": settings["width"],
        "height": settings["height"],
        "fps": settings["fps"],
        "max_length": settings["max_length"],
    }
    _CACHE.update({"ts": now, "data": data})
    return dict(data)


def _pump_output(stream, write, close):
    try:
        for line in iter(stream.readline, b""):
            write(line)
    except Exception:
        pass
    finally:
        close()


def ensure_started() -> dict:
    global _PROC, _STARTING, _RUNTIME_BASE, _LAST_ERROR, _LOG_CLOSE
    with _LOCK:
        detected = _detect_base()
        if detected:
            _RUNTIME_BASE, _STARTING, _LAST_ERROR = detected, False, ""
            _invalidate()
            return status(force=True)
        settings = _settings()
        if not settings["autostart"]:
            _STARTING = False
            _invalidate()
            return status(force=True)
        if _PROC is not None and _PROC.poll() is None:
            _STARTING = True
            return status(force=True)
        home = Path(settings["home"] or ".")
        python = Path(settings["python"] or ".")
        main = home / "main.py"
        if not settings["home"] or not main.exists() or not python.exists():
            _STARTING = False
            _LAST_ERROR = f"ComfyUI 路径不存在：{main} 或 {python}（在设置页或 .env 的 COMFYUI_HOME / COMFYUI_PYTHON 里修改）"
            _invalidate()
            return status(force=True)
        port = _port_for(settings["base_url"])
        try:
            write, close = logs.rotating_writer(Path(settings["log"]))
            _PROC = subprocess.Popen(
                [str(python), str(main), "--listen", "127.0.0.1", "--port", str(port)],
                cwd=str(home), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            )
            threading.Thread(target=_pump_output, args=(_PROC.stdout, write, close), daemon=True).start()
            _close_job()
            _assign_job(_create_kill_job(), _PROC.pid)
            config.RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
            _pidfile().write_text(json.dumps({"pid": _PROC.pid, "port": port, "started": time.time()}), encoding="utf-8")
            _STARTING, _LAST_ERROR = True, ""
            _invalidate()
        except Exception as exc:
            _STARTING = False
            _LAST_ERROR = f"ComfyUI 启动失败：{exc}"
            _invalidate()
            return status(force=True)

        launched = _PROC

    # wait for the HTTP listener without blocking stop() or other callers
    target = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        listening = _ping(target)
        with _LOCK:
            if _PROC is not launched:
                return status()
            if listening:
                _RUNTIME_BASE, _STARTING, _LAST_ERROR = target, False, ""
                _invalidate()
                return status(force=True)
            if launched.poll() is not None:
                _STARTING = False
                _LAST_ERROR = f"ComfyUI 进程退出（{launched.returncode}），查看日志：{settings['log']}"
                _invalidate()
                return status(force=True)
        time.sleep(1)
    with _LOCK:
        if _PROC is not launched:
            return status()
        _STARTING = False
        _LAST_ERROR = f"ComfyUI 启动超时，查看日志：{settings['log']}"
        _invalidate()
        return status(force=True)


def stop() -> None:
    """只停止本进程启动的 ComfyUI；别人启动的实例不碰。"""
    global _PROC, _STARTING, _RUNTIME_BASE
    with _LOCK:
        proc_obj, _PROC = _PROC, None
        _STARTING, _RUNTIME_BASE = False, ""
        _invalidate()
        try:
            pid_ok = False
            if _pidfile().exists():
                info = json.loads(_pidfile().read_text(encoding="utf-8"))
                pid_ok = proc_obj is not None and int(info.get("pid", -1)) == proc_obj.pid
            if proc_obj is not None and pid_ok and proc_obj.poll() is None:
                from .. import proc as procmod
                procmod.kill_tree(proc_obj)
        except Exception:
            log.exception("stop comfyui failed")
        finally:
            _pidfile().unlink(missing_ok=True)
            _close_job()


# ---------------------------------------------------------------- 工作流

def _node_map() -> dict:
    try:
        return json.loads(NODE_MAP_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        raise WorkflowError(f"ComfyUI 节点映射文件无效：{exc}")


def _find_nodes(workflow: dict, spec: dict) -> list[str]:
    hits = []
    for node_id, node in workflow.items():
        if not isinstance(node, dict) or node.get("class_type") != spec.get("class_type"):
            continue
        title = str((node.get("_meta") or {}).get("title") or "")
        if spec.get("title_contains") and spec["title_contains"] not in title:
            continue
        hits.append(node_id)
    return hits


def resolve_nodes(workflow: dict, mapping: dict | None = None) -> dict:
    if mapping is None:
        mapping = _node_map()
    out = {}
    for key, spec in mapping.items():
        if key.startswith("_"):
            continue
        hits = _find_nodes(workflow, spec)
        if not hits and spec.get("required"):
            raise WorkflowError(
                f"工作流缺少节点「{key}」（class_type={spec.get('class_type')}"
                + (f"，标题含「{spec['title_contains']}」" if spec.get("title_contains") else "")
                + "）。请检查 comfy_h3_workflow.json 或 comfy_h3_workflow.map.json")
        out[key] = hits if spec.get("all") else (hits[0] if hits else None)
    return out


def frame_length(duration: float, settings: dict) -> int:
    fps = int(settings["fps"])
    step = max(1, int(settings.get("length_step") or 1))
    offset = int(settings.get("length_offset") or 0)
    minimum = max(1, int(settings["min_length"]))
    maximum = int(settings["max_length"])
    first = minimum + (offset - minimum) % step
    last = maximum - (maximum - offset) % step
    if first > last:
        raise WorkflowError("ComfyUI 帧数区间内没有满足步长和偏移的帧数，请调整设置")
    raw = max(1, round(float(duration) * fps))
    aligned = raw + (offset - raw) % step
    return min(last, max(first, aligned))


def max_duration(settings: dict) -> float:
    fps = max(1, int(settings["fps"]))
    limit = settings["max_length"] / fps
    try:
        frames = frame_length(limit, settings)
    except WorkflowError:
        # Invalid hand-edited settings are surfaced when the adapter is used.
        return max(1.0, floor(limit * 100) / 100)
    return max(1.0, floor(frames * 100 / fps) / 100)


def build_workflow(item: dict, first_name: str, last_name: str, settings: dict) -> dict:
    plan = item.get("execution") or {}
    def verified_json(path, key):
        raw = path.read_bytes()
        version = (plan.get(key) or {}).get("sha256")
        if version and version != hashlib.sha256(raw).hexdigest():
            raise WorkflowError("H3 工作流或节点映射已修改，请重新获取报价")
        return json.loads(raw)
    workflow = verified_json(WORKFLOW_FILE, "workflow")
    for node in workflow.values():
        if isinstance(node, dict):
            node.pop("is_changed", None)
    nodes = resolve_nodes(workflow, verified_json(NODE_MAP_FILE, "node_map"))
    length = frame_length(float(item.get("duration") or 4), settings)
    workflow[nodes["first_image"]]["inputs"]["image"] = first_name
    if last_name and nodes.get("last_image"):
        workflow[nodes["last_image"]]["inputs"]["image"] = last_name
    else:
        for nid in nodes["i2v_nodes"]:
            workflow[nid]["inputs"].pop("last_frame", None)
        if nodes.get("last_image"):
            workflow.pop(nodes["last_image"], None)
    for nid in nodes["i2v_nodes"]:
        inputs = workflow[nid]["inputs"]
        inputs["width"] = int(settings["width"])
        inputs["height"] = int(settings["height"])
        inputs["length"] = length
    workflow[nodes["positive"]]["inputs"]["prompt"] = str(item.get("prompt") or "").strip()
    workflow[nodes["noise"]]["inputs"]["noise_seed"] = random.randint(1, 2_147_483_647)
    workflow[nodes["create_video"]]["inputs"]["fps"] = float(settings["fps"])
    workflow[nodes["save_video"]]["inputs"]["filename_prefix"] = f"workbench/{item.get('id', 'shot')}_{uuid.uuid4().hex[:8]}"
    return workflow


# ---------------------------------------------------------------- 生成

def _prepare_image(path: Path, width: int, height: int, work: Path) -> Path:
    tmp = work / f"comfy_input_{uuid.uuid4().hex[:8]}.png"
    vf = f"scale={int(width)}:{int(height)}:force_original_aspect_ratio=increase,crop={int(width)}:{int(height)}"
    r = media.run(["-i", str(path), "-vf", vf, "-frames:v", "1", str(tmp)], timeout=120)
    if not r.get("ok") or not tmp.exists():
        raise RuntimeError("缩放首尾帧失败：" + str(r.get("error", ""))[-300:])
    return tmp


def _upload_image(client: httpx.Client, base: str, path: Path, prefix: str) -> tuple[str, str]:
    name = f"{prefix}_{uuid.uuid4().hex[:8]}{path.suffix.lower() or '.png'}"
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    r = client.post(base + "/upload/image", files={"image": (name, path.read_bytes(), mime)},
                    data={"type": "input", "overwrite": "true"})
    if r.status_code != 200:
        raise RuntimeError(f"上传参考图失败 {r.status_code}：{r.text[:200]}")
    data = r.json()
    uploaded = data.get("name") or name
    subfolder = (data.get("subfolder") or "").strip("/")
    if uploaded != name:
        raise RuntimeError("ComfyUI 返回的上传文件名与任务文件不匹配")
    return (f"{subfolder}/{uploaded}" if subfolder else uploaded), uploaded


def _delete_uploaded(names: list[str]) -> None:
    home = _settings().get("home")
    if not home:
        return
    for name in names:
        if not isinstance(name, str) or not name.startswith("wb_") or Path(name).name != name:
            continue
        try:
            folder = (Path(home) / "input").resolve()
            path = folder / name
            if path.resolve() == path:
                path.unlink(missing_ok=True)
        except OSError:
            pass


def _find_video(outputs: dict) -> dict | None:
    for node_out in (outputs or {}).values():
        if not isinstance(node_out, dict):
            continue
        for key in ("videos", "images", "gifs"):
            for item in node_out.get(key) or []:
                if isinstance(item, dict) and str(item.get("filename") or "").lower().endswith((".mp4", ".webm", ".mov")):
                    return item
    return None


def history_error(data: dict) -> str:
    status_data = data.get("status") or {}
    parts = []
    for msg in status_data.get("messages") or []:
        if isinstance(msg, (list, tuple)) and len(msg) >= 2:
            payload = msg[1]
            parts.append(str(payload.get("exception_message") or payload.get("message") or "") if isinstance(payload, dict) else str(payload))
    return "；".join(p for p in parts if p) or str(status_data.get("status_str") or "ComfyUI 执行失败")


def interrupt(base: str, prompt_id: str) -> bool:
    try:
        with httpx.Client(timeout=5, trust_env=False) as client:
            client.post(base + "/queue", json={"delete": [prompt_id]})
            q = client.get(base + "/queue").json()
            running = [row[1] for row in q.get("queue_running") or [] if isinstance(row, list) and len(row) > 1]
            if prompt_id in running:
                client.post(base + "/interrupt", json={"prompt_id": prompt_id})
            reply = client.get(base + f"/history/{prompt_id}")
            if reply.status_code == 200:
                history = reply.json().get(prompt_id) or {}
                messages = (history.get("status") or {}).get("messages") or []
                return any(isinstance(row, list) and row and row[0] == "execution_interrupted" for row in messages)
    except Exception:
        log.exception("interrupt failed")
    return False


def wait_and_download(base: str, prompt_id: str, out_path: Path, timeout: int, find=_find_video,
                      kind: str = "video") -> dict:
    """轮询 /history，完成后下载输出到 out_path（.part → 校验 → 原子替换）。"""
    ctx = jobs.current()
    fields = {"tool": "comfyui", "external_id": prompt_id}
    def request_stop():
        if interrupt(base, prompt_id):
            execution.emit_for(ctx.id, "remote_stopped", "ComfyUI 确认作业已中断", remote_state="confirmed", **fields)
        else:
            execution.emit_for(ctx.id, "remote_unknown", "已尝试停止 ComfyUI，远端状态待确认", remote_state="unknown", **fields)
    remove = ctx.on_cancel(request_stop) if ctx else (lambda: None)
    try:
        execution.emit("remote_wait", "等待 ComfyUI 返回作业状态", **fields)
        deadline = time.monotonic() + int(timeout)
        next_queue_check = 0.0
        last_status = ""
        with httpx.Client(timeout=120, trust_env=False) as client:
            while (remaining := deadline - time.monotonic()) > 0:
                delay = min(2.0, remaining)
                if ctx:
                    ctx.sleep(delay)
                else:
                    time.sleep(delay)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    h = client.get(base + f"/history/{prompt_id}", timeout=min(10.0, remaining))
                    data = (h.json() or {}).get(prompt_id) if h.status_code == 200 else None
                except (ValueError, AttributeError, httpx.HTTPError):
                    continue
                if time.monotonic() >= deadline:
                    break
                if not data:
                    if time.monotonic() >= next_queue_check:
                        next_queue_check = time.monotonic() + 5
                        try:
                            response = client.get(base + "/queue", timeout=min(3.0, max(.1, deadline - time.monotonic())))
                            queues = response.json() if response.status_code == 200 else {}
                            for key, status in (("queue_running", "运行中"), ("queue_pending", "已排队")):
                                if any(isinstance(row, list) and len(row) > 1 and row[1] == prompt_id
                                       for row in queues.get(key, [])):
                                    if last_status != status:
                                        execution.emit("remote_status", f"ComfyUI 确认{status}", remote_status=status, **fields)
                                        last_status = status
                                    break
                        except (ValueError, TypeError, AttributeError, httpx.HTTPError):
                            pass
                    continue
                st = data.get("status") or {}
                if str(st.get("status_str") or "").lower() == "error":
                    execution.emit("remote_failed", "ComfyUI 确认作业失败", **fields)
                    return {"ok": False, "error": history_error(data)}
                output = find(data.get("outputs") or {})
                if not output:
                    if st.get("completed"):
                        return {"ok": False, "error": "ComfyUI 执行完成但没有找到输出"}
                    continue
                params = {"filename": output.get("filename", ""), "subfolder": output.get("subfolder", ""),
                          "type": output.get("type", "output")}
                url = str(httpx.URL(base + "/view", params=params))
                try:
                    execution.emit("download", "ComfyUI 已完成生成，开始下载并验证", **fields)
                    artifact_io.download(client, url, out_path, kind, prompt_id=prompt_id)
                except artifact_io.InvalidArtifact as exc:
                    return {"ok": False, "error": f"ComfyUI 输出无效：{exc}"}
                return {"ok": True, "path": str(out_path), "prompt_id": prompt_id}
        execution.emit("remote_unknown", "等待 ComfyUI 超时，远端最终状态待确认", **fields)
        return {"ok": False, "error": f"ComfyUI 生成超时（{timeout} 秒），prompt_id={prompt_id}"}
    finally:
        remove()


def generate(project: dict, item: dict, out_path: Path, work: Path) -> dict:
    settings = {**_settings(), **(item.get("execution") or {}).get("h3", {})}
    high = max_duration(settings)
    if float(item["duration"]) > high:
        return {"ok": False, "error": f"镜头时长超过 H3 的 {high:g} 秒上限，请先拆分或缩短镜头"}
    st = status(force=True)
    if not st.get("running"):
        st = ensure_started()
    if not st.get("available"):
        return {"ok": False, "error": st.get("message") or "ComfyUI 未启动"}
    base = _base()
    images = [p for p in (item.get("first"), item.get("last")) if p]
    if not item.get("first"):
        return {"ok": False, "error": "ComfyUI H3 需要首帧；请先在首尾帧阶段生成或上传。"}
    uploaded_names = []
    ctx = jobs.current()
    prefix = f"wb_{ctx.id if ctx else uuid.uuid4().hex[:8]}"
    try:
        local_images = [store.safe_path(project, rel) for rel in images]
        missing = [str(p) for p in local_images if not p.exists()]
        if missing:
            return {"ok": False, "error": "参考图不存在：" + "，".join(missing)}
        prepared = [_prepare_image(p, settings["width"], settings["height"], work) for p in local_images]
        with httpx.Client(timeout=120, trust_env=False) as client:
            first_name, n1 = _upload_image(client, base, prepared[0], prefix)
            uploaded_names.append(n1)
            last_name = ""
            if len(prepared) > 1:
                last_name, n2 = _upload_image(client, base, prepared[1], prefix)
                uploaded_names.append(n2)
            workflow = build_workflow(item, first_name, last_name, settings)
            r = client.post(base + "/prompt", json={"prompt": workflow, "client_id": uuid.uuid4().hex})
            if r.status_code != 200:
                return {"ok": False, "error": f"ComfyUI /prompt 返回 {r.status_code}：{r.text[:500]}"}
            prompt_id = (r.json() or {}).get("prompt_id")
            if not prompt_id:
                return {"ok": False, "error": "ComfyUI 没有返回 prompt_id"}
        if ctx:
            ctx.set_ref(type="comfyui_video", prompt_id=prompt_id, base=base, project_id=project["id"],
                        shot_id=item.get("id"), uploaded=uploaded_names)
        execution.emit("remote_accepted", "ComfyUI 已返回队列任务 ID", tool="comfyui", external_id=prompt_id,
                       shot_id=item.get("id"))
        result = wait_and_download(base, prompt_id, out_path, int(settings["timeout"]))
        result["mode"] = "ComfyUI H3"
        result["frames"] = frame_length(float(item.get("duration") or 4), settings)
        return result
    except WorkflowError as exc:
        return {"ok": False, "error": str(exc)}
    except jobs.Cancelled:
        raise
    except Exception as exc:
        return {"ok": False, "error": f"ComfyUI 生成失败：{exc}"}
    finally:
        _delete_uploaded(uploaded_names)
