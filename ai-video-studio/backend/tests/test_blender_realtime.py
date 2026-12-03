import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest


def _wait_for(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(.04)
    pytest.fail("Expected Blender execution state was not observed")


def _finished(jobs, job_id):
    current = jobs.get(job_id)
    return current if current and not current["active"] and current["status"] not in ("queued", "running") else None


def test_cancelled_blender_keeps_real_partial_frame_evidence(client, api, isolated, png_bytes):
    from studio import jobs, store
    from studio.tools import blender_video

    # A subprocess writes before every notification, then stays active for an actual cancellation.
    tool_dir = isolated / "renderer" / "tools"
    tool_dir.mkdir(parents=True)
    (tool_dir / "render_blend.py").write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "assert '--progress-json' in sys.argv\n"
        "out = Path(sys.argv[sys.argv.index('--out') + 1])\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "print(json.dumps({'event': 'scene_loaded'}), flush=True)\n"
        "print(json.dumps({'event': 'frame_written', 'frame': 101, 'total': 3, 'path': str(out / 'missing.png')}), flush=True)\n"
        f"frame = out / 'frame_0101.png'; frame.write_bytes({png_bytes!r})\n"
        "print(json.dumps({'event': 'frame_written', 'frame': 101, 'total': 3, 'path': str(frame)}), flush=True)\n"
        "time.sleep(20)\n",
        encoding="utf-8",
    )
    pid = api.create()
    project = store.get(pid)
    loc = {}

    def render(ctx):
        work = store.work_dir(project, ctx.id)
        loc["work"] = work
        try:
            return blender_video.run_render_tool(work / "scene.blend", work / "frames", "", "workbench", 0,
                                                 "96x54", 101, 103, {"exe": sys.executable, "project": str(tool_dir.parent)},
                                                 shot_id="S01", fps=2)
        finally:
            shutil.rmtree(work)

    job = jobs.submit("render_test", pid, render, exclusive=True)
    job_id = job["id"]

    def live_evidence():
        info = client.get(f"/api/jobs/{job_id}/execution").json()
        return [event for event in info["events"] if event["step"] == "frame"]

    try:
        frame = _wait_for(live_evidence, timeout=10)[0]
        assert jobs.get(job_id)["status"] == "running"
        assert (frame["frame"], frame["first_frame"], frame["total"], frame["completed"], frame["frame_time"]) == (101, 101, 3, 1, 0)
        assert frame["shot_id"] == "S01"
    finally:
        if jobs.get(job_id)["status"] in ("running", "queued"):
            client.post(f"/api/jobs/{job_id}/cancel")

    final_job = _wait_for(lambda: _finished(jobs, job_id))
    assert final_job["status"] == "cancelled"
    assert not loc["work"].exists()
    frames = live_evidence()
    assert len(frames) == 1
    retained = client.get(frames[0]["url"])
    assert retained.status_code == 200 and retained.content.startswith(b"\xff\xd8\xff")


def test_real_blender_renderer_emits_existing_frames_at_non_default_start(isolated):
    from studio import config, proc

    project = config.BASE_DIR.parent / "bland"
    renderer = project / "tools" / "render_blend.py"
    source = project / "assets" / "demo_scene.blend"
    blender = config.find_blender()
    if not blender or not source.is_file() or not renderer.is_file():
        pytest.skip("Headless Blender and the local demo scene are required")

    outputs = isolated / "blender-frames"
    records = []

    def check(line):
        record = json.loads(line)
        records.append(record)
        if record.get("event") == "frame_written":
            frame = Path(record["path"])
            assert frame.parent == outputs and frame.is_file() and frame.stat().st_size > 0

    cmd = [sys.executable, str(renderer), "--blend", str(source), "--out", str(outputs), "--engine", "workbench",
           "--res", "96x54", "--animation", "--start", "101", "--end", "102", "--timeout", "50"]
    result = proc.run_stream(cmd + ["--progress-json"], timeout=60, on_line=check, env=dict(os.environ, BLENDER_EXE=blender))
    assert result.returncode == 0, result.stderr
    assert records[0]["event"] == "scene_loaded"
    assert [(r["frame"], r["total"]) for r in records if r.get("event") == "frame_written"] == [(101, 2), (102, 2)]
    assert records[-1]["ok"] and records[-1]["frames"] == 2


def test_real_hybrid_keeps_the_saved_scene_with_packed_reference_and_frame_previews(client, api, isolated, png_bytes):
    from studio import config, jobs, proc, store
    from studio.tools import hybrid_video

    blender_root = config.BASE_DIR.parent / "bland"
    builder = blender_root / "tools" / "make_25d_scene.py"
    blender = config.find_blender()
    if not blender or not builder.is_file() or not (blender_root / "tools" / "render_blend.py").is_file():
        pytest.skip("Headless Blender and the local 2.5D tools are required")
    pid = api.create()
    project = store.get(pid)
    reference = "02_图片/首帧.png"
    store.safe_path(project, reference).write_bytes(png_bytes)

    def render(ctx):
        work = store.work_dir(project, ctx.id)
        try:
            return hybrid_video._generate_blender(project, {"id": "S01", "first": reference}, work / "video.mp4", work, {
                "project": str(blender_root), "exe": blender, "builder": {"path": str(builder)},
                "output": {"fps": 2, "width": 96, "height": 54}, "start": 1, "end": 2,
                "actual_move": "push_in", "render_engine": "workbench", "samples": 0,
            })
        finally:
            shutil.rmtree(work)

    active = jobs.submit("hybrid_test", pid, render, exclusive=True)
    job_id = active["id"]
    finished = _wait_for(lambda: _finished(jobs, job_id), timeout=60)
    assert finished["status"] == "done", finished["error"]
    details = client.get(f"/api/jobs/{job_id}/execution").json()
    assert [event["step"] for event in details["events"] if event["step"] in {
        "blender.reference_loaded", "blender.surface_built", "blender.scene_saved", "blender.scene_loaded",
        "blender.encoding", "blender.validating",
    }] == ["blender.reference_loaded", "blender.surface_built", "blender.scene_saved", "blender.scene_loaded",
           "blender.encoding", "blender.validating"]
    samples = [item for item in details["artifacts"] if item["kind"] == "frame"]
    assert [(item["frame"], item["frame_time"]) for item in samples] == [(1, 0), (2, .5)]
    scene, = [item for item in details["artifacts"] if item["kind"] == "scene"]
    retained = client.get(scene["url"])
    assert retained.status_code == 200 and retained.content
    exported = isolated / "retained.blend"
    exported.write_bytes(retained.content)
    store.safe_path(project, reference).unlink()
    digest = hashlib.sha256(png_bytes).hexdigest()
    expression = ("import bpy, hashlib; assert any(i.packed_file and "
                  f"hashlib.sha256(i.packed_file.data).hexdigest() == '{digest}' for i in bpy.data.images)")
    reopened = proc.run([blender, "-b", str(exported), "--python-exit-code", "1", "--python-expr", expression], timeout=30)
    assert reopened.returncode == 0, reopened.stderr or reopened.stdout


def test_real_ordinary_blender_preserves_a_scene_copy_but_renders_original(client, api, monkeypatch):
    from studio import config, jobs, store
    from studio.tools import artifact_io, blender_video

    blender_root = config.BASE_DIR.parent / "bland"
    source = blender_root / "assets" / "demo_scene.blend"
    blender = config.find_blender()
    if not blender or not source.is_file() or not (blender_root / "tools" / "render_blend.py").is_file():
        pytest.skip("Headless Blender and the local demo scene are required")
    source_hash = artifact_io.sha256_file(source)
    project = store.get(api.create())
    plan = {"start": 101, "end": 102, "fps": 2, "mode": "Blender 渲染", "project": str(blender_root),
            "exe": blender, "camera": "", "render_engine": "workbench", "samples": 0, "resolution": "96x54",
            "scene": {"path": str(source), "sha256": source_hash}}
    originals = []
    render_tool = blender_video.run_render_tool

    def report_scene(original, *args, **kwargs):
        originals.append(original)
        return render_tool(original, *args, **kwargs)

    monkeypatch.setattr(blender_video, "run_render_tool", report_scene)

    def render(ctx):
        work = store.work_dir(project, ctx.id)
        clip = work / "video.mp4"
        try:
            result = blender_video.generate(project, {"id": "S01", "execution": plan}, clip, work)
            if result["ok"]:
                info = artifact_io.probe(clip)
                result["clip"] = [info["width"], info["height"], info["duration"]]
            return result
        finally:
            shutil.rmtree(work)

    job_id = jobs.submit("render_test", project["id"], render, exclusive=True)["id"]
    finished = _wait_for(lambda: _finished(jobs, job_id), timeout=60)
    assert finished["status"] == "done", finished["error"]
    assert finished["result"]["clip"] == [96, 54, 1.0] and originals == [source]
    details = client.get(f"/api/jobs/{job_id}/execution").json()
    scene, = [item for item in details["artifacts"] if item["kind"] == "scene"]
    assert finished["result"]["render_actual"]["scene_evidence"] == scene["id"]
    saved = client.get(scene["url"])
    assert saved.status_code == 200
    assert hashlib.sha256(saved.content).hexdigest() == artifact_io.sha256_file(source) == source_hash
