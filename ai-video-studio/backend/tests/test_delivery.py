"""Real archived projects are copied before migration. All generative services stay offline."""
import json
import shutil
from pathlib import Path

import pytest


@pytest.mark.parametrize("title,count,planned,actual", [("行星", 5, 30, 25), ("巨行星环带", 1, 5, 5)])
def test_archived_project_copy(isolated, title, count, planned, actual):
    from studio import config, pipeline, store
    from studio.tools import artifact_io

    original = Path(__file__).resolve().parents[2] / "workspace" / title
    if not original.is_dir():
        pytest.skip("历史素材未随源码分发")
    copy = config.WORKSPACE / title
    shutil.copytree(original, copy)
    for name in store.LEGACY_FILES:
        backup = copy / ".studio" / (name + ".bak")
        if backup.is_file() and not backup.with_name(name).exists():
            backup.rename(backup.with_name(name))
    report = copy / pipeline.REVIEW_PATH
    report_bytes = report.read_bytes() if report.is_file() else None
    assert store.migrate_legacy() == [title]
    project, = store.list_projects()
    audit = store.get_artifact(project, "migration_audit")
    assert [s["id"] for s in audit["shots"]] == [f"S{i:02d}" for i in range(1, count + 1)]
    assert all(s["readable"] and s["actual_duration"] == pytest.approx(5, abs=.05) for s in audit["shots"])
    assert all(s["expected_duration"] == planned / count for s in audit["shots"])
    assert audit["final"]["actual_duration"] == pytest.approx(actual, abs=.05)
    assert audit["final"]["expected_duration"] == planned
    checks = pipeline.stage_checks(project)
    assert audit["final"]["sha256"] == artifact_io.digest(original / pipeline.FINAL_PATH)
    if report_bytes:
        assert report.read_bytes() == report_bytes
    if title == "行星":
        assert {i["code"] for i in audit["issues"] if i["code"].startswith("duration.")} == {
            "duration.S01", "duration.S02", "duration.S03", "duration.S04", "duration.S05", "duration.final"}
        assert len([i for i in audit["issues"] if i["code"].startswith("similar.")]) == 10
        assert audit["status"] == "rework" and audit["director"]["verdict"] == "不通过"
        assert not checks["done"]["ok"] and not checks["videos"]["ok"] and project["stage"] == "videos"
    else:
        assert all(s["matches_plan"] for s in audit["shots"]) and checks["videos"]["ok"]
        assert not any(i["code"].startswith("duration.") for i in audit["issues"])
    assert store.migrate_legacy() == []
    assert len(store.artifact_versions(project, "migration_audit")) == 1


def test_migration_explains_broken_inputs_and_keeps_unidentified_files(isolated):
    from studio import config, store

    root = config.WORKSPACE / "partial"
    legacy = root / ".studio"
    legacy.mkdir(parents=True)
    (legacy / "project.json").write_text('{"id":"partial","stage":"done"}', encoding="utf8")
    (legacy / "shots.json").write_text(json.dumps([{"id": "S01", "duration": 1}, None]), encoding="utf8")
    (legacy / "artifacts.json").write_text("corrupt", encoding="utf8")
    (legacy / "image_tasks.json").write_text("42", encoding="utf8")
    (legacy / "events.jsonl").write_text('oops\n{"event":"ok"}', encoding="utf8")
    extra = root / "03_视频" / "unassigned.mp4"
    extra.parent.mkdir()
    extra.write_bytes(b"unidentified")
    bad = config.WORKSPACE / "bad" / ".studio" / "project.json"
    bad.parent.mkdir(parents=True)
    bad.write_text("{", encoding="utf8")
    assert store.migrate_legacy() == ["partial"]
    audit = store.get_artifact(store.get("partial"), "migration_audit")
    assert audit["status"] == "rework"
    assert {"row": 2, "path": "shots.json", "reason": "该项不是记录"} in audit["warnings"]
    assert {r["path"] for r in audit["warnings"]} >= {"artifacts.json", "events.jsonl", "image_tasks.json"}
    assert any("unassigned.mp4" in r["path"] for r in audit["warnings"])
    assert extra.read_bytes() == b"unidentified"
    assert store.migration_problems()[0]["path"] == str(bad)


def test_current_review_history_and_frames(api):
    from studio import pipeline, store

    pid = api.create()
    api.advance(pid, "done")
    state = api.get(pid, "delivery").json()
    assert state["status"] == "passed" and state["visual_review"] == "human" and state["collage_path"]
    shot = state["shots"][0]
    suffix = shot["samples"][0]["url"].split(f"/api/projects/{pid}/", 1)[1]
    thumb = api.get(pid, suffix)
    assert thumb.status_code == 200 and thumb.content.startswith(b"\xff\xd8")
    assert api.get(pid, suffix.replace(shot["sha256"], "different")).status_code == 409
    project = store.get(pid)
    store.patch(pid, transcript="new transcript")
    changed = api.get(pid, "delivery").json()
    assert changed["status"] == "pending" and changed["previous_review"]["status"] == "passed"
    decision = api.post(pid, "delivery/confirm", {"version": state["version"], "codes":["visual.review"], "reason":"旧窗口"})
    assert decision.status_code == 409
    archived = store.move_to_history(project, pipeline.FINAL_PATH, keep=None)
    history, = api.get(pid, "delivery").json()["history"]
    assert history["path"] == archived and history["status"] == "passed"
    assert history["input_version"] == state["input_version"]
    suffix = history["url"].split(f"/api/projects/{pid}/", 1)[1]
    assert api.get(pid, suffix, headers={"Range":"bytes=0-11"}).status_code == 206


def test_blender_interval_and_inputs(isolated, monkeypatch):
    from studio import render_plan, store
    from studio.tools import artifact_io, blender_video, media
    from studio import proc

    directory = isolated / "frames"
    directory.mkdir()
    settings = {"project": str(isolated), "fps": 2, "start": 1, "camera": "Main", "res": "64x64",
                "samples": 8, "exe": "blender", "engine": "cycles"}
    monkeypatch.setattr(blender_video, "_settings", lambda: settings)
    for n, color in [(100, "red"), (101, "lime"), (102, "blue")]:
        assert media.run(["-f","lavfi","-i",f"color={color}:size=64x64","-frames:v","1",
                          str(directory / f"frame_{n:04}.png")])["ok"]
    project = {"video_provider": "blender", "blender_shots": {"S01": {"frames_dir":"frames", "start":101}}}
    item = {"id":"S01", "duration":1, "movement_type":"static"}
    plan = render_plan.build(project, item)
    path = isolated / "clip.mp4"
    assert blender_video.generate(project, {**item, "execution":plan}, path, isolated)["ok"]
    first = proc.run([artifact_io.ffmpeg_exe(), "-v","error","-i",str(path),"-frames:v","1","-vf",
                      "scale=1:1,format=rgb24","-f","rawvideo","pipe:1"], text=False).stdout
    assert first[1] > 220 and first[0] < 30 and first[2] < 30
    (directory / "frame_0102.png").unlink()
    assert "102" in render_plan.build(project, item)["blocker"]
    scenes = {}
    for sid in ("S01", "S03"):
        scenes[sid] = {"blend": f"{sid}.blend"}
        (isolated / f"{sid}.blend").write_bytes(sid.encode())
    project["blender_shots"] = scenes
    def versions():
        return [render_plan.source(render_plan.build(project, {**item, "id":sid}), "") for sid in scenes]
    before = versions()
    (isolated / "S03.blend").write_bytes(b"edited scene")
    after = versions()
    assert before[0] == after[0] and before[1] != after[1]
    settings["samples"] += 1
    assert versions()[0] != after[0]


def test_no_silent_manual_hybrid_fallback(isolated, monkeypatch):
    from studio import config, render_plan, store
    from studio.tools import hybrid_video
    monkeypatch.setattr(hybrid_video, "status", lambda: {"h3_available": False, "blender_available": True})
    monkeypatch.setattr(config, "hybrid_settings", lambda: {"route":"auto", "use_depth":True})
    project = store.create_project("路由", video_provider="hybrid_c")
    item = {"id":"S01","duration":2,"movement_type":"static","first":"a.png"}
    plan = render_plan.build({**project,"route_overrides":{"S01":"h3"}}, item)
    assert plan["engine"] == "h3" and "不可用" in plan["blocker"]
    result = hybrid_video.generate(project, {**item,"execution":plan}, isolated/"x.mp4", isolated)
    assert not result["ok"]
    automatic = render_plan.build(project, item)
    assert automatic["engine"] == "blender25d" and automatic["mode"] == "平面推拉"
    store.safe_path(project,"深度.png").write_bytes(b"depth")
    updated = render_plan.build(project, item)
    assert updated["mode"] == "深度视差" and updated["depth"]["sha256"]
