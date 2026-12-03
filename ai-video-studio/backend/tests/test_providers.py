import httpx
import pytest


def test_comfy_node_resolution_and_frame_alignment(isolated):
    from studio.tools import comfyui_video

    settings = {"fps": 24, "width": 672, "height": 384, "length_step": 17, "length_offset": 5,
                "min_length": 124, "max_length": 241}
    assert comfyui_video.frame_length(0.1, settings) == 124
    assert comfyui_video.frame_length(5.2, settings) == 141
    assert comfyui_video.frame_length(100, settings) == 226
    with pytest.raises(comfyui_video.WorkflowError, match="帧数区间"):
        comfyui_video.frame_length(1, {**settings, "min_length": 29, "max_length": 35})
    workflow = comfyui_video.build_workflow({"id": "S01", "duration": 5.0, "prompt": "slow pan"},
                                           "first.png", "last.png", settings)
    nodes = comfyui_video.resolve_nodes(workflow)
    assert workflow[nodes["first_image"]]["inputs"]["image"] == "first.png"
    assert workflow[nodes["last_image"]]["inputs"]["image"] == "last.png"
    assert workflow[nodes["positive"]]["inputs"]["prompt"] == "slow pan"
    assert all(workflow[node]["inputs"]["length"] == 124 for node in nodes["i2v_nodes"])
    assert all(workflow[node]["inputs"]["width"] == 672 for node in nodes["i2v_nodes"])


def test_seedance_quote_and_submission_agree_on_billable_seconds(isolated, monkeypatch):
    from studio.tools import video_seedance

    captured = {}

    def handle(request):
        import json

        captured.update(json.loads(request.content))
        return httpx.Response(201, json={"id": "test-job"})

    client = httpx.Client
    monkeypatch.setattr(video_seedance, "enabled", lambda: True)
    monkeypatch.setattr(video_seedance, "_key", lambda: "synthetic-key")
    monkeypatch.setattr(video_seedance.httpx, "Client",
                        lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs))
    quoted = video_seedance.quote(4.6)
    submitted = video_seedance.create_job("mock", 4.6)
    assert submitted["ok"], submitted
    assert captured["duration"] == submitted["seconds"] == quoted["duration"] == 5


def test_minimax_timeout_does_not_download(isolated, monkeypatch):
    from studio import defaults
    from studio.tools import minimax_video

    requested = []

    def handle(request):
        requested.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(201, json={"id": "test-job"})
        return httpx.Response(200, json={"status": "processing"})

    abs_time = [0.0]
    monkeypatch.setattr(minimax_video.time, "monotonic", lambda: abs_time[0])
    monkeypatch.setattr(minimax_video.time, "sleep", lambda delay: abs_time.__setitem__(0, abs_time[0] + delay))
    monkeypatch.setattr(defaults, "MINIMAX_TIMEOUT", 6)
    monkeypatch.setattr(minimax_video, "_headers", lambda: {})
    client = httpx.Client
    monkeypatch.setattr(minimax_video.httpx, "Client",
                        lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs))
    out = isolated / "timed-out.mp4"
    result = minimax_video._openai_protocol("http://127.0.0.1:8000", "mock", 2, out, None)
    assert result["ok"] is False and "超时" in result["error"]
    assert requested == [("POST", "/v1/videos"), ("GET", "/v1/videos/test-job")]
    assert not out.exists()
