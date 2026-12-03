import json

import pytest


@pytest.mark.parametrize("kind", ["seedance", "comfyui_video", "minimax_video"])
def test_video_resume_downloads_existing_task_and_publishes_once(client, api, models, monkeypatch, kind):
    from studio import pipeline, store
    from studio.tools import comfyui_video, minimax_video, video_seedance

    pid = api.create()
    api.advance(pid, "videos")
    project = store.get(pid)
    item = pipeline._video_items(project)[0]
    calls = []

    def generate_existing(out):
        calls.append(out)
        return models["provider"].generate(project, item, out, out.parent)

    monkeypatch.setattr(video_seedance, "wait_job", lambda task_id: {"ok": True, "url": "https://mock.invalid/file"})
    monkeypatch.setattr(video_seedance, "fetch", lambda task_id, url, out: generate_existing(out))
    monkeypatch.setattr(comfyui_video, "wait_and_download", lambda base, prompt_id, out, timeout: generate_existing(out))
    monkeypatch.setattr(minimax_video, "resume_download", lambda ref, out: generate_existing(out))

    ref = {
        "type": kind, "task_id": "existing-remote-task", "prompt_id": "existing-remote-task",
        "base": "http://127.0.0.1:8000", "protocol": "openai",
        "project_id": pid, "shot_id": item["id"], "source_hash": pipeline._video_source(project, item),
        "charge_id": "first-job:S01", "cost": 2 if kind == "seedance" else 0,
    }

    def interrupted(job_id):
        with store.tx() as db:
            db.execute(
                "INSERT INTO jobs(id, project_id, kind, label, status, created_at, provider_ref) VALUES(?,?,?,?,?,?,?)",
                (job_id, pid, "video", "视频", "interrupted", store.now_iso(), json.dumps(ref)),
            )
        return f"/api/jobs/{job_id}/resume"

    first = interrupted("job_resume_first")
    job = api.wait(client.post(first))
    assert client.post(first).status_code == 409
    assert len(calls) == 1
    assert store.safe_path(project, job["result"]["path"]).is_file()
    assert pipeline.preview_videos(store.get(pid))[0] == {
        "id": item["id"], "path": job["result"]["path"], "stale": False, "missing": False,
    }

    api.wait(client.post(interrupted("job_resume_copy")))
    assert len(calls) == 1
    assert store.get(pid)["video_spent"] == ref["cost"]
