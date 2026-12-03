"""Blender 渲染（逐镜头）。

每个镜头必须在项目的「Blender 镜头映射」里指定场景：
    project["blender_shots"] = {"S01": {"blend": "assets/a.blend", "camera": "Cam_A", "start": 1}, ...}
或使用已渲染帧：{"S02": {"frames_dir": "output/s02"}}
帧范围由镜头时长 × fps 计算；每个镜头渲染到项目内独立的工作目录，互不覆盖。
没有映射的镜头在检查阶段就会被标成“该模型不支持此镜头”，不会渲染出重复片段。

实时（MCP）模式只用于人工在 Blender 里协作，工作台的自动生成一律走无头渲染。
"""

import hashlib
import json
import os
import re
import socket
import sys
import time
from pathlib import Path

from .. import config, defaults, execution, jobs, proc, store
from . import artifact_io, media

_CACHE = {"ts": 0.0, "data": None, "exe_mtime": 0.0, "version": ""}
_SCENE_COPY_LIMIT = 12 * 1024 * 1024  # Bound the read before the evidence writer applies its own limit.


def _settings() -> dict:
    return config.blender_settings()


def mcp_status() -> dict:
    data = {"host": "127.0.0.1", "port": 9876, "reachable": False,
            "message": "Blender MCP 未连接（仅用于人工在 Blender 里协作，不影响自动渲染）"}
    try:
        with socket.create_connection(("127.0.0.1", 9876), timeout=0.5):
            data["reachable"] = True
            data["message"] = "Blender MCP 已连接（人工协作可用；自动渲染仍走无头模式）"
    except Exception:
        pass
    return data


def _safe_project_path(rel_or_abs: str) -> Path:
    root = Path(_settings()["project"]).resolve()
    p = Path(rel_or_abs)
    target = p.resolve() if p.is_absolute() else (root / p).resolve()
    if target != root and root not in target.parents:
        raise ValueError("路径不在 Blender 项目根目录内")
    return target


def _blender_version(exe: str) -> str:
    try:
        mtime = Path(exe).stat().st_mtime
    except OSError:
        return ""
    if _CACHE["exe_mtime"] == mtime and _CACHE["version"]:
        return _CACHE["version"]
    try:
        r = proc.run([exe, "--version"], timeout=20)
        lines = (r.stdout or "").strip().splitlines()
        _CACHE.update({"exe_mtime": mtime, "version": lines[0] if lines else ""})
    except Exception:
        return ""
    return _CACHE["version"]


def list_blends() -> list[str]:
    root = Path(_settings()["project"])
    if not root.exists():
        return []
    rows = []
    for p in root.rglob("*.blend"):
        if "_hybrid" in p.parts or "_workbench" in p.parts:
            continue
        rows.append(p.relative_to(root).as_posix())
    return sorted(rows)


def status(force: bool = False) -> dict:
    now = time.time()
    if not force and _CACHE.get("data") and now - _CACHE["ts"] < 30:
        return dict(_CACHE["data"])
    s = _settings()
    exe, project = Path(s["exe"] or "."), Path(s["project"] or ".")
    exe_ok = bool(s["exe"]) and exe.exists()
    project_ok = bool(s["project"]) and project.exists()
    tool_ok = (project / "tools" / "render_blend.py").exists()
    messages = []
    if not exe_ok:
        messages.append("Blender 可执行文件不存在")
    if not project_ok:
        messages.append("Blender 项目根目录不存在")
    elif not tool_ok:
        messages.append("缺少 tools/render_blend.py")
    data = {
        "available": exe_ok and project_ok and tool_ok,
        "settings": s,
        "exe_exists": exe_ok,
        "project_exists": project_ok,
        "blender_version": _blender_version(str(exe)) if exe_ok else "",
        "message": "；".join(messages) if messages else "Blender 链路可用（每个镜头需要在项目里指定场景）",
        "blends": list_blends() if project_ok else [],
    }
    _CACHE.update({"ts": now, "data": data})
    return dict(data)


def shot_mapping(project: dict, shot_id: str) -> dict | None:
    mapping = (project.get("blender_shots") or {}).get(shot_id)
    if not isinstance(mapping, dict):
        return None
    if not (mapping.get("blend") or mapping.get("frames_dir")):
        return None
    return mapping


def frame_interval(directory, start=None, count=None):
    frames = {}
    for path in directory.glob("frame_*.png"):
        match = re.fullmatch(r"frame_(\d+)\.png", path.name)
        if match and path.is_file():
            n = int(match[1])
            if n in frames:
                raise ValueError(f"帧号重复：{n}")
            frames[n] = path
    if not frames:
        raise ValueError(f"没有找到 frame_*.png：{directory}")
    first = min(frames) if start is None else int(start)
    last = max(frames) if count is None else first + int(count) - 1
    missing = next((n for n in range(first, last + 1) if n not in frames), None)
    if missing is not None or first > last:
        raise ValueError(f"帧区间 {first}–{last} 不完整，缺少帧 {missing if missing is not None else first}")
    digits = len(frames[first].stem[6:])
    selected = [frames[n] for n in range(first, last + 1)]
    if any(p.name != f"frame_{i:0{digits}d}.png" for i, p in enumerate(selected, first)):
        raise ValueError("区间内帧文件的数字位数不一致")
    return first, digits, selected


def frames_to_video(frames_dir: Path, out_path: Path, fps: int, limit: int | None = None, start=None,
                    *, shot_id="", provider="blender") -> dict:
    try:
        first, digits, selected = frame_interval(frames_dir, start, limit)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fields = {"shot_id": shot_id, "provider": provider, "fps": fps, "total": len(selected), "first_frame": first}
    execution.emit("blender.encoding", "正在编码已完成的 Blender 帧序列", **fields)
    args = ["-framerate", str(int(fps)), "-start_number", str(first), "-start_number_range", "1",
            "-i", str(frames_dir / f"frame_%0{digits}d.png"), "-frames:v", str(len(selected)),
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", "-f", "mp4", str(out_path)]
    result = media.run(args, timeout=1800)
    if not result.get("ok"):
        return {"ok": False, "error": "帧序列合成失败：" + str(result.get("error", ""))[:1000]}
    execution.emit("blender.validating", "正在校验 Blender 编码片段", **fields)
    try:
        artifact_io.validate_video(out_path, len(selected) / fps)
    except artifact_io.InvalidArtifact as exc:
        return {"ok": False, "error": f"Blender 编码片段校验失败：{exc}"}
    return {"ok": True, "path": str(out_path), "frames": len(selected), "fps": fps}


def execution_plan(project, item):
    m = shot_mapping(project, item["id"])
    if not m:
        raise ValueError("未指定 Blender 场景或预渲染帧目录")
    settings = _settings()
    fps = int(settings.get("fps") or 24)
    start = int(m["start"] if m.get("start") is not None else settings.get("start", 1))
    count = max(1, round(float(item["duration"]) * fps))
    plan = {"start": start, "end": start + count - 1, "fps": fps}
    if m.get("frames_dir"):
        directory = _safe_project_path(m["frames_dir"])
        _, _, files = frame_interval(directory, start, count)
        return {**plan, "engine": "frames", "mode": "已渲染帧合成", "frames_dir": str(directory),
                "sequence_hash": store.content_hash([(p.name, artifact_io.digest(p)) for p in files])}
    scene = _safe_project_path(m["blend"])
    if not scene.is_file():
        raise ValueError(f".blend 不存在：{m['blend']}")
    root = Path(settings["project"])
    return {**plan, "engine": "blender", "mode": "Blender 渲染", "project": str(root), "exe": settings["exe"],
            "render_engine": m.get("engine") or settings["engine"], "samples": int(m.get("samples") or settings["samples"]),
            "resolution": m.get("res") or settings["res"], "camera": m.get("camera") or settings["camera"],
            "scene": {"path": str(scene), "sha256": artifact_io.digest(scene)},
            "renderer_hash": artifact_io.digest(root / "tools" / "render_blend.py")}


def run_render_tool(blend: Path, out_dir: Path, camera: str, engine: str, samples: int, res: str,
                    start: int, end: int, settings=None, *, shot_id="", fps=None, provider="blender") -> dict:
    s = settings or _settings()
    root = Path(s["project"])
    tool = root / "tools" / "render_blend.py"
    if not tool.exists():
        return {"ok": False, "error": f"找不到渲染入口：{tool}"}
    cmd = [sys.executable, "-u", str(tool), "--blend", str(blend), "--out", str(out_dir), "--animation",
           "--start", str(start), "--end", str(end), "--step", "1", "--engine", engine,
           "--samples", str(samples), "--res", res, "--denoise", "on", "--timeout", str(defaults.BLENDER_TIMEOUT)]
    if camera:
        cmd += ["--camera", camera]
    reports_frames = "--progress-json" in tool.read_text(encoding="utf-8", errors="replace")
    if reports_frames:
        cmd.append("--progress-json")
    env = dict(os.environ, BLENDER_EXE=s["exe"])
    fields = {"shot_id": shot_id, "provider": provider, "first_frame": start}
    if fps:
        fields["fps"] = fps
    total = end - start + 1
    expected_dir = out_dir.resolve()
    seen = set()
    result = {}

    def report_frame(raw_number, raw_path):
        if type(raw_number) is not int or not start <= raw_number <= end or raw_number in seen:
            return
        if not isinstance(raw_path, str):
            return
        expected = expected_dir / f"frame_{raw_number:04d}.png"
        try:
            if Path(raw_path).resolve() != expected or expected.resolve() != expected or not expected.is_file() or not expected.stat().st_size:
                return
        except (ValueError, OSError):
            return
        seen.add(raw_number)
        completed = len(seen)
        details = {**fields, "completed": completed}
        if fps:
            details["frame_time"] = (raw_number - start) / fps
        # The evidence writer samples thumbnails and caps bytes. Report actual frame counts in between.
        if execution.frame(expected, raw_number, total, **details) is None:
            execution.emit("blender.frame_written", "已写入 Blender 渲染帧", frame=raw_number, total=total, **details)

    def process_line(line):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(record, dict):
            return
        if record.get("event") == "scene_loaded":
            execution.emit("blender.scene_loaded", "Blender 场景已加载", **fields)
        elif record.get("event") == "frame_written" and record.get("total") == total:
            report_frame(record.get("frame"), record.get("path"))
        elif isinstance(record.get("ok"), bool):
            result.update(record)

    execution.emit("blender.loading_scene", "Blender 正在读取映射场景", **fields)
    try:
        r = proc.run_stream(cmd, cwd=str(root), timeout=defaults.BLENDER_TIMEOUT + 60, env=env, on_line=process_line)
    except jobs.Cancelled:
        raise
    except Exception as exc:
        return {"ok": False, "error": f"Blender 渲染失败：{exc}"}
    if result and (not result.get("ok") or r.returncode == 0):
        if result.get("ok") and not reports_frames:
            # Older independent renderers still produce assets, but cannot attest live completion.
            execution.emit("blender.scene_loaded", "Blender 渲染器已返回完整帧序列", **fields)
            for number in range(start, end + 1):
                report_frame(number, str(expected_dir / f"frame_{number:04d}.png"))
        return result
    return {"ok": False, "error": "Blender 渲染失败", "stderr_tail": (r.stderr or "").strip().splitlines()[-6:]}


def generate(project: dict, item: dict, out_path: Path, work: Path) -> dict:
    try:
        plan = item.get("execution") or execution_plan(project, item)
        if plan.get("blocker"):
            return {"ok": False, "error": plan["blocker"]}
        start, end, fps = plan["start"], plan["end"], plan["fps"]
        directory = Path(plan["frames_dir"]) if plan.get("frames_dir") else work / "frames"
        actual = {}
        if not plan.get("frames_dir"):
            directory.mkdir(parents=True, exist_ok=True)
            original = Path(plan["scene"]["path"])
            evidence = _copy_scene_for_inspection(original, plan, work, item["id"])
            result = run_render_tool(original, directory, plan["camera"],
                                     plan["render_engine"], plan["samples"], plan["resolution"], start, end, plan,
                                     shot_id=item["id"], fps=fps)
            if not result.get("ok"):
                return result
            actual = {key: result.get(key) for key in ("blender", "engine", "device", "samples")}
            if evidence:
                actual["scene_evidence"] = evidence
        else:
            execution.emit("blender.reusing_frames", "读取已渲染的 Blender 帧序列", shot_id=item["id"],
                           provider="blender", first_frame=start, total=end - start + 1, fps=fps)
        result = frames_to_video(directory, out_path, fps, limit=end - start + 1, start=start, shot_id=item["id"])
        return {**result, "mode": plan["mode"], "render_actual": actual}
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": str(exc)}


def _copy_scene_for_inspection(original: Path, plan: dict, work: Path, shot_id: str) -> str | None:
    if not jobs.current():
        return None
    fields = {"provider": "blender", "shot_id": shot_id}
    try:
        root = Path(plan["project"]).resolve()
        if original.resolve() != original or original.suffix.lower() != ".blend" or not original.is_relative_to(root):
            execution.emit("blender.scene_copy_skipped", "映射场景路径校验未通过，跳过诊断副本", **fields)
            return None
        if original.stat().st_size > _SCENE_COPY_LIMIT:
            execution.emit("blender.scene_copy_skipped", "映射场景超过 12 MiB，跳过诊断副本", **fields)
            return None
        with original.open("rb") as source:
            content = source.read(_SCENE_COPY_LIMIT + 1)
        if len(content) > _SCENE_COPY_LIMIT:
            execution.emit("blender.scene_copy_skipped", "映射场景超过 12 MiB，跳过诊断副本", **fields)
            return None
        expected = plan["scene"].get("sha256")
        if not content.startswith((b"BLENDER", b"\x1f\x8b", b"\x28\xb5\x2f\xfd")):
            execution.emit("blender.scene_copy_skipped", "映射文件不是可识别的 Blender 场景，跳过诊断副本", **fields)
            return None
        if expected and hashlib.sha256(content).hexdigest() != expected:
            execution.emit("blender.scene_copy_skipped", "映射场景版本已变化，跳过诊断副本", **fields)
            return None
        copy_path = work / "inspection" / original.name
        copy_path.parent.mkdir(parents=True, exist_ok=True)
        with copy_path.open("xb") as copy:
            copy.write(content)
        evidence = execution.scene(copy_path, **fields)
        if evidence is not None:
            execution.emit("blender.scene_copy_saved", "已保留场景检查副本，外链素材仍使用原工程资源", **fields)
            return evidence
        execution.emit("blender.scene_copy_skipped", "当前任务无法留存场景副本", **fields)
    except (OSError, ValueError):
        execution.emit("blender.scene_copy_skipped", "无法读取或写入场景检查副本，渲染继续使用原场景", **fields)
    return None


def test_render() -> dict:
    s = _settings()
    root = Path(s["project"])
    try:
        blend = _safe_project_path(s["blend"])
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    out = root / "output" / "pipeline_check.png"
    cmd = [sys.executable, str(root / "tools" / "render_blend.py"), "--blend", str(blend), "--out", str(out),
           "--engine", "eevee", "--res", "960x540", "--frame", "1"]
    try:
        r = proc.run(cmd, cwd=str(root), timeout=600, env=dict(os.environ, BLENDER_EXE=s["exe"]))
    except Exception as exc:
        return {"ok": False, "error": f"测试渲染失败：{exc}"}
    for line in (r.stdout or "").splitlines():
        if line.strip().startswith("{"):
            try:
                data = json.loads(line.strip())
                data["image"] = str(out)
                return data
            except Exception:
                continue
    return {"ok": False, "error": "测试渲染失败", "stderr_tail": (r.stderr or "").strip().splitlines()[-6:]}


def shot_task_markdown(item: dict, project: dict) -> str:
    s = _settings()
    m = shot_mapping(project, item.get("id", "")) or {}
    fps = int(s.get("fps") or 24)
    frames = max(1, round(float(item.get("duration") or 4) * fps))
    return f"""# {item.get('id')} · Blender 任务（人工协作用）

> 工作台会用下面的映射自动无头渲染；这份说明用于你在 Blender 里（或通过 MCP）手动搭建/调整这个镜头。

- 场景：{m.get('blend') or '（未指定，请在设置页的 Blender 镜头映射里选择）'}
- 相机：{m.get('camera') or s.get('camera') or '场景默认相机'}
- 帧范围：{int(m.get('start') or 1)} – {int(m.get('start') or 1) + frames - 1}（{item.get('duration')} 秒 × {fps}fps）
- 分辨率：{s.get('res')}，引擎：{s.get('engine')}（{s.get('samples')} samples）

## 镜头内容

{item.get('prompt', '')}
"""
