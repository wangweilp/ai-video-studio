"""方案 C：混合视频（H3 首尾帧 + Blender 2.5D 推拉）。

- 路由只读结构化字段 shot.movement_type（推近/拉远/俯拍/仰拍 → Blender 2.5D，其余 → H3），
  也可以在项目里按镜头覆盖：project["route_overrides"] = {"S03": "blender25d"}。
- 所有中间产物（.blend、帧序列）放在当前项目的 .studio/work/<任务>/ 下，不同项目、并发任务互不覆盖。
- 深度图：参考图目录下有「深度.png」时使用（视差效果），否则就是平面 2.5D 推拉。
- 统一规格（分辨率/帧率/画幅）在后期按项目设置处理，这里不再写死 16:9 / 1080p。
"""

import json
from pathlib import Path

from .. import config, execution, jobs, proc, store
from . import blender_video, comfyui_video

BLENDER_MOVES = {"push_in": "push_in", "pull_out": "pull_out", "top_down": "pan_down",
                 "pan_down": "pan_down", "pan_up": "pan_up", "low_angle": "pan_up"}


def _settings() -> dict:
    return config.hybrid_settings()


def route_for(project: dict, item: dict, settings: dict | None = None) -> str:
    s = settings or _settings()
    override = str((project.get("route_overrides") or {}).get(item.get("id")) or "").lower()
    if override in ("h3", "blender25d"):
        return override
    mode = str(s.get("route") or "auto").lower()
    if mode in ("h3", "blender25d"):
        return mode
    return "blender25d" if str(item.get("movement_type") or "") in BLENDER_MOVES else "h3"


def status(force: bool = False) -> dict:
    cs = comfyui_video.status(force)
    bs = blender_video.status(force)
    h3_ok, blender_ok = bool(cs.get("available")), bool(bs.get("available"))
    builder_ok = (Path(bs["settings"]["project"] or ".") / "tools" / "make_25d_scene.py").exists()
    settings = _settings()
    route_label = {"auto": "按运镜自动路由", "h3": "全部 H3", "blender25d": "全部 Blender 2.5D"}.get(settings["route"], settings["route"])
    return {
        "available": h3_ok or (blender_ok and builder_ok),
        "message": f"H3 {'可用' if h3_ok else '未连接'}；Blender 2.5D {'可用' if blender_ok and builder_ok else '不可用'}；{route_label}",
        "settings": settings,
        "h3_available": h3_ok,
        "blender_available": blender_ok and builder_ok,
    }


def _generate_blender(project: dict, item: dict, out_path: Path, work: Path, settings: dict) -> dict:
    bs = settings
    root = Path(bs["project"])
    builder = Path(bs["builder"]["path"])
    first_abs = store.safe_path(project, item["first"])
    depth_abs = store.safe_path(project, bs["depth"]["path"]) if bs.get("depth") else None
    spec = bs["output"]
    fps = spec["fps"]
    frames = bs["end"] - bs["start"] + 1
    res = f"{spec['width']}x{spec['height']}"
    move = bs["actual_move"]
    blend_path = work / "scene_25d.blend"
    cmd = [str(bs.get("exe")), "-b", "--python-exit-code", "1", "-P", str(builder), "--", "--image", str(first_abs), "--out", str(blend_path),
           "--frames", str(frames), "--fps", str(fps), "--res", res, "--move", move]
    if depth_abs:
        cmd += ["--depth", str(depth_abs)]
    builder_source = builder.read_text(encoding="utf-8", errors="replace")
    if "--progress-json" in builder_source:
        cmd.append("--progress-json")
    if "--pack-resources" in builder_source:
        cmd.append("--pack-resources")
    fields = {"shot_id": item["id"], "provider": "hybrid_c", "tool": "blender25d"}
    result = {}

    def process_line(line):
        if not line.startswith("@@JSON@@"):
            return
        try:
            record = json.loads(line[8:])
        except json.JSONDecodeError:
            return
        if not isinstance(record, dict):
            return
        if record.get("event") == "reference_loaded":
            execution.emit("blender.reference_loaded", "Blender 已读取首帧参考图", **fields)
        elif record.get("event") == "surface_built":
            message = "已完成深度位移场景" if record.get("depth") else "已完成贴图平面场景"
            execution.emit("blender.surface_built", message, **fields)
        elif isinstance(record.get("ok"), bool):
            result.update(record)

    execution.emit("blender.building_scene", "开始读取首帧并搭建 Blender 2.5D 场景", **fields)
    try:
        r = proc.run_stream(cmd, cwd=str(root), timeout=600, on_line=process_line)
    except jobs.Cancelled:
        raise
    except Exception as exc:
        return {"ok": False, "error": f"Blender 2.5D 场景搭建失败：{exc}"}
    if r.returncode != 0 or not result.get("ok") or not blend_path.is_file() or not blend_path.stat().st_size:
        tail = (r.stderr or r.stdout or "").strip().splitlines()[-6:]
        return {"ok": False, "error": "Blender 2.5D 场景搭建失败：" + " | ".join(tail)[:800]}
    if "--progress-json" not in builder_source:
        execution.emit("blender.reference_loaded", "Blender 已读取首帧参考图", **fields)
        message = "已完成深度位移场景" if result.get("depth") else "已完成贴图平面场景"
        execution.emit("blender.surface_built", message, **fields)
    execution.emit("blender.scene_saved", "Blender 2.5D 场景已保存", **fields)
    scene = execution.scene(blend_path, **fields)
    frames_dir = work / "frames"
    render = blender_video.run_render_tool(blend_path, frames_dir, "", bs["render_engine"],
                                           bs["samples"], res, bs["start"], bs["end"], bs,
                                           shot_id=item["id"], fps=fps, provider="hybrid_c")
    if not render.get("ok"):
        return {"ok": False, "error": "Blender 2.5D 渲染失败：" + str(render)[:1000]}
    result = blender_video.frames_to_video(frames_dir, out_path, fps, limit=frames, start=bs["start"],
                                           shot_id=item["id"], provider="hybrid_c")
    if result.get("ok"):
        result.update({"mode": "方案C · Blender 2.5D" + ("（深度视差）" if depth_abs else "（平面推拉）"),
                       "render_actual": {key: render.get(key) for key in ("blender", "engine", "device", "samples")}})
        if scene:
            result["render_actual"]["scene_evidence"] = scene
    return result


def generate(project: dict, item: dict, out_path: Path, work: Path) -> dict:
    from .. import render_plan
    plan = item.get("execution") or render_plan.build(project, item)
    if plan.get("blocker"):
        return {"ok": False, "error": plan["blocker"]}
    if not item.get("first"):
        return {"ok": False, "error": "方案 C 需要首帧"}
    if plan["engine"] == "h3":
        result = comfyui_video.generate(project, {**item, "execution": plan}, out_path, work)
    else:
        result = _generate_blender(project, item, out_path, work, plan)
    return {**result, "route": plan["engine"], "mode": plan["mode"]}
