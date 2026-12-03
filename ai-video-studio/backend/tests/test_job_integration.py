"""Offline regression checks for queued work and model downloads."""

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest


def test_only_one_request_can_resume_an_interrupted_job(isolated, monkeypatch):
    from studio import jobs, store

    project = store.create_project("Resume race")
    pid = project["id"]
    store.patch(pid, stage_status="running")
    ref = {"type": "test_resume", "task_id": "upstream-1"}
    with store.tx() as conn:
        conn.execute(
            "INSERT INTO jobs(id,project_id,kind,status,created_at,provider_ref) VALUES (?,?,?,?,?,?)",
            ("job_paused", pid, "video", "running", store.now_iso(), json.dumps(ref)),
        )
    assert jobs.mark_interrupted() == 1
    assert store.get(pid)["stage_status"] == "ready"

    started = threading.Event()
    callback = threading.Event()

    def worker(ctx, stored_ref):
        assert stored_ref == ref
        ctx.on_cancel(callback.set)
        started.set()
        ctx.sleep(30)

    def request_resume(_):
        try:
            return jobs.resume("job_paused")
        except jobs.Busy:
            return None

    monkeypatch.setitem(jobs.RESUMERS, "test_resume", worker)
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            resumed = [row for row in pool.map(request_resume, range(8)) if row]
        assert len(resumed) == 1
        assert resumed[0]["provider_ref"] == ref
        assert started.wait(2)
        assert jobs.get("job_paused")["status"] == "resumed"
        assert jobs.has_exclusive(pid)
        assert jobs.cancel(resumed[0]["id"])
        assert callback.wait(2)
    finally:
        jobs.shutdown(wait_seconds=2)
    assert jobs.get(resumed[0]["id"])["status"] == "cancelled"
    assert not jobs.has_exclusive(pid)


@pytest.mark.parametrize("result", ["success", "truncated", "wrong_hash", "cancelled"])
def test_ace_model_download_only_replaces_verified_files(isolated, monkeypatch, result):
    from studio import config, jobs
    from studio.tools import audio_ace

    model_root = isolated / "comfy" / "models"
    monkeypatch.setattr(config, "comfyui_settings", lambda: {"home": str(model_root.parent)})
    original = b"verified model weights"
    entry = {
        "folder": "diffusion_models", "name": "test_model.safetensors", "bytes": len(original),
        "sha256": "" if result == "truncated" else hashlib.sha256(original).hexdigest(),
        "url": "https://test.invalid/model",
    }
    monkeypatch.setattr(config, "ace_models", lambda: {"test": entry})

    class Context:
        checks = 0

        def progress(self, *_):
            pass

        def check_cancel(self):
            self.checks += 1
            if result == "cancelled" and self.checks >= 2:
                raise jobs.Cancelled()

    contents = {"truncated": original[:8], "wrong_hash": b"x" * len(original)}.get(result, original)
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(200, headers={"content-type": "application/octet-stream"}, content=contents)
    )
    client_class = httpx.Client
    monkeypatch.setattr(audio_ace.httpx, "Client", lambda **kw: client_class(transport=transport, **kw))
    target = model_root / entry["folder"] / entry["name"]
    if result == "cancelled":
        with pytest.raises(jobs.Cancelled):
            audio_ace.download_models(Context())
    else:
        outcome = audio_ace.download_models(Context())
        assert outcome["ok"] == (result == "success"), outcome
    assert not list(model_root.rglob("*.part"))
    if result == "success":
        assert target.read_bytes() == original
    else:
        assert not target.exists()


def test_local_security_rejects_foreign_hosts_and_origins(client, monkeypatch):
    monkeypatch.setenv("STUDIO_DEV", "0")
    assert client.get("/api/health", headers={"Host": "foreign.invalid:8789"}).status_code == 403
    assert client.get("/api/health", headers={"Origin": "http://foreign.invalid:8789"}).status_code == 403
    assert client.get("/api/health", headers={"Origin": "null"}).status_code == 403
    assert client.get("/api/health", headers={"Origin": "http://localhost:5173"}).status_code == 403
    monkeypatch.setenv("STUDIO_DEV", "1")
    assert client.get("/api/health", headers={"Host": "localhost:5173",
                                              "Origin": "http://localhost:5173"}).status_code == 200


def test_seedance_connection_test_requires_confirmation_before_submission(client, api, monkeypatch):
    from studio.tools import video_seedance

    submitted = []

    def create(_prompt, duration, **kwargs):
        submitted.append((duration, kwargs["model"]))
        return {"ok": True, "task_id": "mock-seedance", "seconds": video_seedance.submit_seconds(duration)}

    monkeypatch.setattr(video_seedance, "enabled", lambda: True)
    monkeypatch.setattr(video_seedance, "create_job", create)
    monkeypatch.setattr(video_seedance, "wait_job", lambda _task, **_kw: {"ok": False, "error": "offline stub"})
    url = "/api/test/seedance"

    quoted = client.post(url, json={"duration": 4.6})
    assert quoted.status_code == 200
    assert quoted.json()["quote"]["duration"] == 5
    assert not submitted

    assert client.post(url, json={"duration": 4.6, "confirm": True}).status_code == 409
    response = client.post(url, json={"duration": 4.6, "confirm": True, "quote_id": quoted.json()["quote"]["quote_id"]})
    api.wait(response, expected="failed")
    assert submitted == [(4.6, quoted.json()["quote"]["model"])]
    finished = client.get(f"/api/jobs/{response.json()['job']['id']}").json()["job"]
    assert finished["provider_ref"]["type"] == "seedance_test"
    assert finished["provider_ref"]["seconds"] == quoted.json()["quote"]["duration"]

