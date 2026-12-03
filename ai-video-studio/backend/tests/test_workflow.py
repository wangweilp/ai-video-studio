import io
import wave

import pytest


def test_nine_stages_vertical_and_rerun_marks_downstream_stale(api):
    from studio import pipeline, store
    from studio.tools import artifact_io

    pid = api.create(aspect="9:16", fps=24)
    api.advance(pid, "done")
    summary = api.summary(pid)
    project = store.get(pid)
    assert project["stage"] == "done"
    assert all(summary["checks"][stage]["ok"] for stage in pipeline.STAGE_IDS)
    assert {shot["duration"] for shot in store.get_artifact(project, "shots")} == {1.0}
    assert pipeline.shot_folder(store.get_artifact(project, "shots")[0]) == "S01_星空"
    final = artifact_io.probe(store.safe_path(project, summary["final_path"]))
    assert (final["width"], final["height"], final["fps"]) == (1080, 1920, 24)
    report = store.read_text(project, pipeline.REVIEW_PATH)
    assert all(value in report for value in ("技术检测", "复核抽帧.jpg", "未看画面", "节奏平稳"))
    assert "星空观测" in store.read_text(project, summary["copy_path"])

    api.wait(api.post(pid, "stages/storyboard/rerun", {"confirm": True}))
    assert {"keyframes", "videos", "post"} <= set(api.summary(pid)["stale"])
    assert len(store.artifact_versions(project, "storyboard")) == 2


def test_next_lists_nine_missing_shots_after_partial_generation(api, models):
    models.update(count=10, fail_after=1)
    pid = api.create(duration=10)
    api.advance(pid, "videos")
    api.wait(api.post(pid, "run", {}))
    api.wait(api.post(pid, "approve", {}), expected="failed")
    assert models["generated"] == ["S01"]

    response = api.post(pid, "next", {})
    assert response.status_code == 409
    assert response.json()["missing"] == [f"S{i:02d}" for i in range(2, 11)]


def test_approval_rejects_total_plus_spent_over_budget(api, models):
    from studio import store

    models["provider"].caps.cost_per_sec = 2
    pid = api.create(budget=5)
    store.increment(pid, "video_spent", 2)
    api.advance(pid, "videos")
    api.wait(api.post(pid, "run", {}))
    pending = api.summary(pid)["project"]["pending"]
    assert pending["type"] == "over_budget"
    assert pending["quote"]["total"] == 4
    response = api.post(pid, "approve", {})
    assert response.status_code == 409, response.text
    assert models["generated"] == []


@pytest.mark.parametrize(("choice", "seconds"), [("truncate", 2), ("extend", 4)])
def test_long_voice_blocks_post_until_user_decides(api, choice, seconds):
    from studio import pipeline, store
    from studio.tools import artifact_io

    pid = api.create()
    api.advance(pid, "post")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * (16000 * 4))
    response = api.post(pid, "upload", files={"file": ("voice.wav", buf.getvalue(), "audio/wav")})
    assert response.status_code == 200, response.text
    api.wait(api.post(pid, "run", {}))
    state = api.summary(pid)
    assert state["project"]["pending"]["type"] == "av_mismatch"
    assert state["project"]["pending"]["diff"] == 2
    assert state["final_path"] is None
    assert api.post(pid, "next", {}).status_code == 409

    assert api.post(pid, "pending", {"choice": choice}).status_code == 200
    api.wait(api.post(pid, "run", {}))
    path = store.safe_path(store.get(pid), pipeline.FINAL_PATH)
    assert abs(artifact_io.duration(path) - seconds) <= 0.1


def test_duration_outside_model_range_requires_explicit_split(api, models):
    from studio import store

    models.update(count=1, seconds=7)
    models["provider"].caps.duration_range = (1, 4)
    pid = api.create(duration=7)
    api.advance(pid, "storyboard")
    api.wait(api.post(pid, "run", {}))
    pending = api.summary(pid)["project"]["pending"]
    assert pending["type"] == "duration"
    assert pending["shots"][0]["id"] == "S01"
    assert api.post(pid, "next", {}).status_code == 409
    response = api.post(pid, "pending", {"choice": "split"})
    assert response.status_code == 200, response.text
    shots = store.get_artifact(store.get(pid), "shots")
    assert len(shots) == 2 and sum(s["duration"] for s in shots) == 7
    assert all(s["duration"] <= 4 for s in shots)


def test_h3_duration_card_uses_the_frame_cap_and_split_keeps_centiseconds(api, models):
    from studio import store
    from studio.tools import video_providers

    models.update(count=1, seconds=9.43)
    pid = api.create(duration=9, video_provider="comfyui_local")
    api.advance(pid, "storyboard")
    api.wait(api.post(pid, "run", {}))
    pending = api.summary(pid)["project"]["pending"]
    assert pending["type"] == "duration"
    assert pending["shots"] == [{"id": "S01", "duration": 9.43, "min": 1, "max": 9.41}]
    assert api.post(pid, "pending", {"choice": "split"}).status_code == 200
    shots = store.get_artifact(store.get(pid), "shots")
    assert [shot["duration"] for shot in shots] == [4.72, 4.71]
    assert sum(shot["duration"] for shot in shots) == pytest.approx(9.43)

    hybrid = video_providers.get("hybrid_c")
    static = {"id": "S01", "movement_type": "static"}
    assert video_providers.duration_range(hybrid, {}, static) == (1.0, 9.41)
    assert video_providers.duration_range(hybrid, {"route_overrides": {"S01": "blender25d"}}, static) == (1.0, 60.0)


def test_voiceover_planning_previews_impact_then_keeps_old_media(api, monkeypatch):
    from studio import llm, pipeline, store

    pid = api.create()
    api.advance(pid, "post")
    project = store.patch(pid, transcript="远望星空", transcript_segments=[{"start": 0, "end": 2, "text": "远望星空"}])
    old_paths = [store.safe_path(project, row["path"]) for row in pipeline.preview_videos(project)]

    estimate = api.post(pid, "voiceover-plan", {}).json()
    assert estimate["impact"] == {"images": 0, "videos": 2}
    assert api.summary(pid)["project"]["stage"] == "post"

    def plan(_project, _prompt, stage):
        assert stage == "voiceover_plan"
        return {"ok": True, "data": {"narration": "远望星空", "shots": [
            {"id": "S01", "scene": "星空", "duration": "2 秒"},
        ]}}

    monkeypatch.setattr(llm, "call_json", plan)
    api.wait(api.post(pid, "voiceover-plan", {"confirm": True}))
    current = api.summary(pid)
    assert current["project"]["stage"] == "style"
    assert {"style", "keyframes", "video_prompts", "videos"} <= set(current["stale"])
    assert all(path.is_file() for path in old_paths)
    assert len(store.artifact_versions(store.get(pid), "storyboard")) == 2


def test_storyboard_markdown_roundtrip_and_revision_conflict(client, api):
    from studio import pipeline, store

    pid = api.create()
    api.advance(pid, "style")
    shots_path = f"/api/projects/{pid}/shots"
    before = client.get(shots_path).json()
    editable = before["shots"]
    editable[0]["prompt"] = "运镜 A | B\n远景"
    saved = client.put(shots_path, json={"shots": editable, "rev": before["rev"]})
    assert saved.status_code == 200, saved.text
    conflict = client.put(shots_path, json={"shots": editable, "rev": before["rev"]})
    assert conflict.status_code == 409
    assert conflict.json()["rev"] > before["rev"]

    project = store.get(pid)
    document = store.read_text(project, pipeline.BOARD_PATH)
    assert document.startswith("<!-- 自动生成") and r"运镜 A \| B\n远景" in document
    store.write_text(project, pipeline.BOARD_PATH, document.replace("| S01 | 星空 | 1.0 |", "| S01 | 星空 | 1.5 秒 |"))
    assert client.get(shots_path).json()["md_changed"] is True
    preview = api.get(pid, "import-md/preview").json()
    assert {"id": "S01", "field": "duration", "before": 1.0, "after": 1.5} in preview["diff"]
    approval = {"rev": preview["rev"], "file_hash": preview["file_hash"]}
    assert api.post(pid, "import-md", {**approval, "file_hash": "changed"}).status_code == 409
    imported = api.post(pid, "import-md", approval)
    assert imported.status_code == 200, imported.text
    current = client.get(shots_path).json()
    assert current["md_changed"] is False
    assert current["shots"][0]["duration"] == 1.5
    assert current["shots"][0]["prompt"] == editable[0]["prompt"]


def test_forbidden_writes_and_internal_reads(client, api):
    pid = api.create()
    token = client.headers.pop("X-Studio-Token")
    assert api.post(pid, "run", {}).status_code == 403
    client.headers["X-Studio-Token"] = token
    assert api.get(pid, "file", params={"path": ".studio/studio.db"}).status_code == 403
    assert api.get(pid, "files", params={"dir": ".studio"}).status_code == 403
    assert client.get("/api/projects", headers={"Host": "outside.invalid"}).status_code == 403
    assert api.post(pid, "run", {}, headers={"Origin": "https://outside.invalid"}).status_code == 403
    assert client.get("/").status_code == 200


def test_traversal_task_id_rejected_without_writing(api, png_bytes):
    from studio import store

    pid = api.create()
    root = store.project_dir(store.get(pid))

    def files():
        return set(root.rglob("*"))

    before = files()
    response = api.post(pid, "image-tasks/%2E%2E/upload", files={"file": ("首帧.png", png_bytes, "image/png")})
    assert response.status_code == 404, response.text
    assert before == files()


def test_upload_rejects_png_with_only_a_signature(api, png_bytes):
    from studio import store
    from studio.tools import image_codex

    pid = api.create()
    project = store.get(pid)
    task = image_codex.create_task(project, "02_图片/首帧.png", "星空")
    response = api.post(pid, f"image-tasks/{task['id']}/upload",
                        files={"file": ("首帧.png", png_bytes[:8], "image/png")})
    assert response.status_code == 400, response.text
    assert not image_codex.task_ready(project, store.get_image_task(project, task["id"]))
    assert not store.safe_path(project, task["target"]).exists()


def test_same_image_filename_in_distinct_task_directories(api, png_bytes):
    from studio import store
    from studio.tools import image_codex, media

    pid = api.create()
    project = store.get(pid)
    tasks = [image_codex.create_task(project, f"03_视频/S0{i}/参考图/首帧.png", f"镜头 {i}") for i in (1, 2)]
    pending = [store.safe_path(project, f"{image_codex.PENDING_DIR}/{task['id']}/首帧.png") for task in tasks]
    for path in pending:
        path.parent.mkdir(parents=True, exist_ok=True)
    pending[0].write_bytes(png_bytes)
    result = media.run(["-f", "lavfi", "-i", "color=c=red:s=32x32", "-frames:v", "1", str(pending[1])])
    assert result["ok"], result
    contents = [path.read_bytes() for path in pending]
    response = api.post(pid, "scan-images", {})
    assert response.status_code == 200, response.text
    assert len(response.json()["completed"]) == 2
    for task, expected in zip(tasks, contents):
        assert image_codex.task_ready(project, store.get_image_task(project, task["id"]))
        assert store.safe_path(project, task["target"]).read_bytes() == expected
