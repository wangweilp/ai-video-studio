"""Offline API fixtures backed by a temporary SQLite workspace and real ffmpeg."""

import base64
import copy
import os
import time

import pytest


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    import dotenv

    monkeypatch.setenv("WORKSPACE", str(tmp_path / "workspace"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("STUDIO_DISABLE_KEYRING", "1")
    monkeypatch.setenv("COMFYUI_AUTOSTART", "0")
    monkeypatch.setenv("STUDIO_DEV", "0")
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *_args, **_kwargs: False)
    from studio import config
    from studio.tools import image_codex

    monkeypatch.setattr(config, "WORKSPACE", tmp_path / "workspace")
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(config, "RUNTIME_DIR", tmp_path / ".runtime")
    monkeypatch.setattr(config, "LOCAL_SETTINGS_FILE", tmp_path / "local_settings.json")
    monkeypatch.setattr(config, "FRONTEND_DIST", tmp_path / "frontend")
    monkeypatch.setattr(config, "PORT", 8789)
    monkeypatch.setattr(config, "REVIEW_MULTIMODAL", False)
    monkeypatch.setattr(config, "legacy_secrets_in_env", lambda: [])
    monkeypatch.setattr(image_codex, "_generated_root", lambda: tmp_path / "codex-images")
    return tmp_path


@pytest.fixture
def models(isolated, monkeypatch):
    from studio import llm
    from studio.tools import media, video_providers

    state = {"count": 2, "seconds": 1, "fail_after": None, "generated": [], "calls": []}

    def generate(project, item, out, work):
        if state["fail_after"] is not None and len(state["generated"]) >= state["fail_after"]:
            return {"ok": False, "error": "测试模拟第二个镜头失败"}
        result = media.run(["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24",
                            "-t", str(item["duration"]), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-movflags", "+faststart", "-f", "mp4", str(out)])
        if result["ok"]:
            state["generated"].append(item["id"])
        return result

    caps = video_providers.Capabilities(False, False, True, (0.5, 15))
    provider = video_providers.Provider("fake_video", "Fake Video", "Fake", "仅用于测试", "local", caps, generate)
    registry = video_providers._registry
    status = video_providers.status
    monkeypatch.setattr(video_providers, "_registry", lambda: {**registry(), provider.id: provider})
    monkeypatch.setattr(video_providers, "status", lambda pid: {"available": True, "message": "offline fake"}
                        if pid == provider.id else status(pid))

    def call(_project, _prompt, stage, **_kwargs):
        state["calls"].append(stage)
        shots = [{"id": f"S{i:02d}", "scene": "星空", "duration": f"{state['seconds']} 秒",
                  "summary": f"镜头 {i}", "movement": "不要推近", "prompt": "星空固定构图"}
                 for i in range(1, state["count"] + 1)]
        data = {
            "story": {"one_line": "观测星空", "story": "观测员记录满天星。", "shots": shots},
            "storyboard": {"color_palette": "蓝黑", "shots": shots},
            "style": {"style_prompt": "自然光", "characters": [], "props": []},
            "video_prompts": {"shots": shots},
            "review": {"one_line": "节奏平稳", "verdict": "可发布", "issues": []},
            "copy": {"titles": ["星空观测"], "description": "感受夜空", "hashtags": ["#星空"]},
        }[stage]
        return {"ok": True, "data": copy.deepcopy(data)}

    monkeypatch.setattr(llm, "call_json", call)
    state["provider"] = provider
    return state


@pytest.fixture
def client(models, isolated, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.app.api import system
    from backend.app.main import create_app
    from backend.app.security import _restrict_windows, _windows_sid

    monkeypatch.setattr(system, "_probes", lambda: {})
    app = create_app()
    try:
        with TestClient(app, base_url="http://127.0.0.1:8789") as http:
            http.headers["X-Studio-Token"] = app.state.studio_token
            yield http
    finally:
        token_path = isolated / ".runtime" / "token"
        if os.name == "nt" and token_path.is_file():
            _restrict_windows(token_path, _windows_sid(), "M")
        token_path.unlink(missing_ok=True)


@pytest.fixture
def api(client):
    class API:
        def create(self, **fields):
            response = client.post("/api/projects", json={"title": "测试项目", "idea": "观测星空",
                                                           "video_provider": "fake_video", "duration": 2,
                                                           **fields})
            assert response.status_code == 200, response.text
            return response.json()["project"]["id"]

        def summary(self, pid):
            return self.get(pid, "summary").json()

        def get(self, pid, path, **kwargs):
            return client.get(f"/api/projects/{pid}/{path}", **kwargs)

        def post(self, pid, path, body=None, **kwargs):
            if body is not None:
                kwargs["json"] = body
            return client.post(f"/api/projects/{pid}/{path}", **kwargs)

        def wait(self, response, expected="done"):
            assert response.status_code == 202, response.text
            job_id = response.json()["job"]["id"]
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                response = client.get(f"/api/jobs/{job_id}")
                assert response.status_code == 200, response.text
                job = response.json()["job"]
                if job["status"] not in {"queued", "running"} and not job["active"]:
                    assert job["status"] == expected, job
                    return job
                time.sleep(0.04)
            pytest.fail(f"Job {job_id} did not finish in time")

        def advance(self, pid, stop_at):
            stages = ("story", "storyboard", "style", "keyframes", "video_prompts", "videos", "post", "review", "copy", "done")
            for stage in stages[stages.index(self.summary(pid)["project"]["stage"]):]:
                if stage == stop_at:
                    return
                assert self.summary(pid)["project"]["stage"] == stage
                self.wait(self.post(pid, "run", {}))
                if stage == "videos":
                    self.wait(self.post(pid, "approve", {}))
                if stage == "review":
                    state = self.get(pid, "delivery").json()
                    codes = [issue["code"] for issue in state["issues"] if issue["severity"] == "manual"]
                    if codes:
                        decision = self.post(pid, "delivery/confirm", {"reason": "测试员核对模拟素材",
                                             "codes": codes, "version": state["version"]})
                        assert decision.status_code == 200, decision.text
                response = self.post(pid, "next", {})
                assert response.status_code == 200, response.text
            pytest.fail(f"Could not advance to {stop_at}")

    return API()


@pytest.fixture
def png_bytes():
    return base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j1ioAAAAASUVORK5CYII=")
