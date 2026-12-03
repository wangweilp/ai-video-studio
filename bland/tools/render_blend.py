#!/usr/bin/env python3
"""Headless Blender renderer for pipeline integration.

Renders a .blend to a still image or a frame sequence with Cycles/EEVEE/Workbench.
Host-side only (no bpy): launches Blender in background mode and returns JSON.

Usage:
  python tools/render_blend.py --blend assets/demo_scene.blend --out output/still.png \
      [--engine cycles|eevee|workbench] [--device auto|gpu|cpu] [--samples N] \
      [--res 1920x1080] [--percent 100] [--frame 1] [--camera NAME] \
      [--format png|jpeg|exr] [--denoise on|off] [--timeout SEC]
  python tools/render_blend.py --blend scene.blend --out output/frames \
      --animation [--start 1] [--end 250] [--step 1]
  python tools/render_blend.py --which
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import deque

MARK = "@@JSON@@"

INNER = r'''
import bpy, json, sys, time, os

def log(d):
    print("@@JSON@@" + json.dumps(d), flush=True)

argv = sys.argv[sys.argv.index("--") + 1:]
with open(argv[0], "r", encoding="utf-8") as f:
    cfg = json.load(f)

t0 = time.time()
scene = bpy.context.scene
log({"event": "scene_loaded"})

engine = None
last_err = None
for cand in cfg["engine_candidates"]:
    try:
        scene.render.engine = cand
        engine = scene.render.engine
        break
    except Exception as e:
        last_err = str(e)
if engine is None:
    log({"ok": False, "error": "no usable engine", "detail": last_err})
    sys.exit(1)

device = None
if engine == "CYCLES":
    want = cfg["device"]
    dev = "CPU"
    if want in ("auto", "gpu"):
        try:
            prefs = bpy.context.preferences.addons["cycles"].preferences
            for dtype in ("OPTIX", "CUDA", "HIP", "ONEAPI"):
                try:
                    prefs.compute_device_type = dtype
                    prefs.get_devices()
                    if any(d.type == dtype for d in prefs.devices):
                        for d in prefs.devices:
                            d.use = d.type == dtype
                        dev = "GPU"
                        device = dtype
                        break
                except Exception:
                    continue
        except Exception as e:
            last_err = str(e)
        if want == "gpu" and dev == "CPU":
            log({"ok": False, "error": "GPU requested but no compute device", "detail": last_err})
            sys.exit(1)
    scene.cycles.device = dev
    scene.cycles.samples = cfg["samples"]
    scene.cycles.use_denoising = cfg["denoise"]
else:
    if cfg["samples"] and hasattr(scene, "eevee") and hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = cfg["samples"]
    if hasattr(scene, "eevee") and hasattr(scene.eevee, "use_raytracing"):
        scene.eevee.use_raytracing = True

if cfg["camera"]:
    cam = bpy.data.objects.get(cfg["camera"])
    if cam is None or cam.type != "CAMERA":
        log({"ok": False, "error": "camera not found", "name": cfg["camera"]})
        sys.exit(1)
    scene.camera = cam

if cfg["res"]:
    scene.render.resolution_x, scene.render.resolution_y = cfg["res"]
scene.render.resolution_percentage = cfg["percent"]

fmt = cfg["format"]
scene.render.image_settings.file_format = {"png": "PNG", "jpeg": "JPEG", "exr": "OPEN_EXR"}[fmt]
if fmt == "jpeg":
    scene.render.image_settings.quality = 90

out = cfg["out"]
os.makedirs(os.path.dirname(os.path.abspath(out)) if not cfg["animation"] else out, exist_ok=True)

if cfg["animation"]:
    scene.frame_start = cfg["start"]
    scene.frame_end = cfg["end"]
    scene.frame_step = cfg["step"]
    scene.render.filepath = os.path.join(out, "frame_")
    frames = len(range(cfg["start"], cfg["end"] + 1, cfg["step"]))

    def frame_written(rendered_scene, *_args):
        frame = rendered_scene.frame_current
        path = bpy.path.abspath(rendered_scene.render.frame_path(frame=frame))
        log({"event": "frame_written", "frame": frame, "total": frames, "path": path})

    bpy.app.handlers.render_write.append(frame_written)
    try:
        outcome = bpy.ops.render.render(animation=True)
    finally:
        bpy.app.handlers.render_write.remove(frame_written)
else:
    scene.frame_set(cfg["frame"])
    scene.render.filepath = out
    outcome = bpy.ops.render.render(write_still=True)
    frames = 1

if "FINISHED" not in outcome:
    log({"ok": False, "error": "render cancelled", "out": out})
    sys.exit(1)

log({
    "ok": True,
    "blender": bpy.app.version_string,
    "engine": engine,
    "device": device or ("GPU" if engine != "CYCLES" else "CPU"),
    "samples": cfg["samples"],
    "frames": frames,
    "out": out,
    "duration_sec": round(time.time() - t0, 2),
})
'''


def find_blender():
    env = os.environ.get("BLENDER_EXE")
    if env and os.path.isfile(env):
        return env
    exe = shutil.which("blender")
    if exe:
        return exe
    patterns = [
        r"C:\Program Files\Blender Foundation\Blender *\blender.exe",
        r"D:\SteamLibrary\steamapps\common\Blender\blender.exe",
        r"D:\Program Files\Blender Foundation\Blender *\blender.exe",
    ]
    found = []
    for p in patterns:
        found.extend(glob.glob(p))
    if not found:
        return None
    found.sort()
    return found[-1]


def parse_args():
    ap = argparse.ArgumentParser(description="Headless Blender renderer")
    ap.add_argument("--blend")
    ap.add_argument("--out", help="still: image path; animation: output directory")
    ap.add_argument("--engine", default="cycles", choices=["cycles", "eevee", "workbench"])
    ap.add_argument("--device", default="auto", choices=["auto", "gpu", "cpu"])
    ap.add_argument("--samples", type=int, default=0)
    ap.add_argument("--res", help="WxH, e.g. 1920x1080")
    ap.add_argument("--percent", type=int, default=100)
    ap.add_argument("--frame", type=int, default=1)
    ap.add_argument("--animation", action="store_true")
    ap.add_argument("--start", type=int, default=1)
    ap.add_argument("--end", type=int, default=250)
    ap.add_argument("--step", type=int, default=1)
    ap.add_argument("--camera")
    ap.add_argument("--format", default="png", choices=["png", "jpeg", "exr"])
    ap.add_argument("--denoise", default="on", choices=["on", "off"])
    ap.add_argument("--timeout", type=int, default=3600)
    ap.add_argument("--progress-json", action="store_true", help="also stream scene and written-frame events as JSON lines")
    ap.add_argument("--which", action="store_true")
    return ap.parse_args()


def render_process(cmd, timeout, progress):
    """Forward only structured progress, while leaving the plain CLI's one-record contract intact."""
    stdout_tail, stderr_tail = deque(maxlen=5), deque(maxlen=5)
    timed_out = threading.Event()
    result = None
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8", errors="replace") as child:
        def stop():
            if child.poll() is None:
                timed_out.set()
                child.kill()

        def collect_errors():
            for line in child.stderr:
                stderr_tail.append(line.strip())

        stderr_reader = threading.Thread(target=collect_errors, daemon=True)
        stderr_reader.start()
        timer = threading.Timer(timeout, stop)
        timer.daemon = True
        timer.start()
        try:
            for line in child.stdout:
                if not line.startswith(MARK):
                    stdout_tail.append(line.strip())
                    continue
                try:
                    record = json.loads(line[len(MARK):])
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue
                if "ok" in record:
                    result = record
                elif progress and record.get("event") in ("scene_loaded", "frame_written"):
                    print(json.dumps(record, ensure_ascii=True), flush=True)
            child.wait()
        finally:
            timer.cancel()
            if child.poll() is None:
                child.kill()
        stderr_reader.join(timeout=2)
    if timed_out.is_set():
        return {"ok": False, "error": "render timed out", "timeout": timeout}
    if result is not None and (child.returncode == 0 or not result.get("ok")):
        return result
    return {"ok": False, "error": "render failed", "exit": child.returncode,
            "stderr_tail": list(stderr_tail), "stdout_tail": list(stdout_tail)}


def main():
    args = parse_args()
    blender = find_blender()
    if args.which:
        print(blender or "NOT_FOUND")
        return 0 if blender else 2
    if not blender:
        print(json.dumps({"ok": False, "error": "Blender not found; set BLENDER_EXE"}))
        return 2
    if not args.blend or not os.path.isfile(args.blend):
        print(json.dumps({"ok": False, "error": "blend file not found", "path": args.blend}))
        return 2
    if not args.out:
        print(json.dumps({"ok": False, "error": "--out is required"}))
        return 2

    engine_map = {
        "cycles": ["CYCLES"],
        "eevee": ["BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"],
        "workbench": ["BLENDER_WORKBENCH"],
    }
    samples = args.samples or (64 if args.engine == "cycles" else 0)
    res = None
    if args.res:
        w, h = args.res.lower().split("x")
        res = [int(w), int(h)]

    cfg = {
        "engine_candidates": engine_map[args.engine],
        "device": args.device,
        "samples": samples,
        "denoise": args.denoise == "on",
        "camera": args.camera,
        "res": res,
        "percent": args.percent,
        "frame": args.frame,
        "animation": args.animation,
        "start": args.start,
        "end": args.end,
        "step": args.step,
        "format": args.format,
        "out": os.path.abspath(args.out),
    }

    temp_parent = os.path.dirname(cfg["out"]) if args.progress_json else None
    if temp_parent:
        os.makedirs(temp_parent, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="blender_render_", dir=temp_parent)
    try:
        cfg_path = os.path.join(tmpdir, "cfg.json")
        py_path = os.path.join(tmpdir, "inner.py")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        with open(py_path, "w", encoding="utf-8") as f:
            f.write(INNER)
        result = render_process(
            [blender, "-b", os.path.abspath(args.blend), "--python-exit-code", "1", "-P", py_path, "--", cfg_path],
            args.timeout, args.progress_json,
        )
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    print(json.dumps(result, ensure_ascii=True), flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
