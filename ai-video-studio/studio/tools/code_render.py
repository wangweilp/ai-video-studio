"""静帧动效（ffmpeg）：用首帧做推拉/平移，有尾帧时首尾帧交叉淡化。

不调用任何 AI 模型，适合快速验证分镜节奏。没有首帧时直接报错，不再输出“文字卡”冒充镜头。
运动方式读取分镜的结构化字段 movement_type。
"""

from pathlib import Path

from .. import defaults, store
from . import media



def status() -> dict:
    try:
        ok = bool(media.ffmpeg_exe())
    except Exception:
        ok = False
    return {"available": ok, "message": "ffmpeg 可用" if ok else "ffmpeg 不可用"}


def _motion_filter(movement: str, frames: int, W: int, H: int, FPS: int) -> str:
    z = defaults.STILL_MOTION_ZOOM
    step = (z - 1.0) / max(1, frames)
    if movement == "pull_out":
        zoom = f"max({z}-{step:.6f}*on,1.0)"
        x, y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif movement in ("pan_left", "pan_right"):
        zoom = f"{z}"
        travel = f"(iw-iw/zoom)*on/{frames}"
        x = travel if movement == "pan_right" else f"(iw-iw/zoom)-{travel}"
        y = "ih/2-(ih/zoom/2)"
    elif movement in ("pan_up", "pan_down", "top_down"):
        zoom = f"{z}"
        travel = f"(ih-ih/zoom)*on/{frames}"
        x = "iw/2-(iw/zoom/2)"
        y = travel if movement in ("pan_down", "top_down") else f"(ih-ih/zoom)-{travel}"
    elif movement == "static":
        zoom, x, y = "1.0", "0", "0"
    else:
        zoom = f"min(1.0+{step:.6f}*on,{z})"
        x, y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    return f"zoompan=z='{zoom}':x='{x}':y='{y}':d={frames}:s={W}x{H}:fps={FPS}"


def _image_clip(image: Path, out: Path, seconds: float, movement: str, spec: dict) -> dict:
    W, H, FPS = spec["width"], spec["height"], spec["fps"]
    frames = max(1, int(round(seconds * FPS)))
    vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,"
          f"scale={W * 2}:-2,{_motion_filter(movement, frames, W, H, FPS)},format=yuv420p")
    return media.run(["-loop", "1", "-i", str(image), "-t", f"{seconds:.3f}", "-vf", vf, "-an",
                      "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-f", "mp4", str(out)], timeout=600)


def generate(project: dict, item: dict, out_path: Path, work: Path) -> dict:
    if not item.get("first"):
        return {"ok": False, "error": "静帧动效需要首帧，请先在首尾帧阶段生成或上传"}
    duration = float(item.get("duration") or 4)
    movement = str(item.get("movement_type") or "push_in")
    spec = media.output_spec(project)
    first = store.safe_path(project, item["first"])
    last = store.safe_path(project, item["last"]) if item.get("last") else None
    if not first.exists():
        return {"ok": False, "error": f"首帧不存在：{item['first']}"}
    if last is not None and last.exists():
        half = max(1.2, duration / 2.0)
        overlap = min(1.0, half * 0.4)
        a, b = work / "a.mp4", work / "b.mp4"
        for img, out in ((first, a), (last, b)):
            r = _image_clip(img, out, half + overlap / 2, movement, spec)
            if not r.get("ok"):
                return {"ok": False, "error": "静帧动效渲染失败：" + str(r.get("error", ""))[:800]}
        r = media.run(["-i", str(a), "-i", str(b), "-filter_complex",
                       f"[0:v][1:v]xfade=transition=fade:duration={overlap:.2f}:offset={half - overlap / 2:.2f},format=yuv420p[v]",
                       "-map", "[v]", "-t", f"{duration:.3f}", "-an", "-c:v", "libx264", "-preset", "veryfast",
                       "-crf", "20", "-f", "mp4", str(out_path)], timeout=600)
        mode = "首尾帧交叉淡化"
    else:
        r = _image_clip(first, out_path, duration, movement, spec)
        mode = "首帧推拉"
    if not r.get("ok"):
        return {"ok": False, "error": "静帧动效渲染失败：" + str(r.get("error", ""))[:800]}
    return {"ok": True, "path": str(out_path), "mode": f"静帧动效 · {mode}"}
