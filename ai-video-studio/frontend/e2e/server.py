"""Serve the built frontend and the real API against an isolated test workspace."""

import gc
import logging
import os
import sys
import tempfile
from pathlib import Path

import dotenv
import uvicorn

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root))
port = 8788

with tempfile.TemporaryDirectory(prefix="studio-browser-test-") as temporary:
    data = Path(temporary)
    os.environ.update(
        WORKSPACE=str(data / "workspace"),
        APPDATA=str(data / "appdata"),
        STUDIO_DISABLE_KEYRING="1",
        COMFYUI_AUTOSTART="0",
        STUDIO_DEV="0",
        PORT=str(port),
    )
    dotenv.load_dotenv = lambda *args, **kwargs: False

    from studio import config, llm, store
    from studio.tools import image_codex

    config.LOG_DIR = data / "logs"
    config.RUNTIME_DIR = data / ".runtime"
    config.LOCAL_SETTINGS_FILE = data / "local_settings.json"
    config.legacy_secrets_in_env = lambda: []
    config.REVIEW_MULTIMODAL = False
    image_codex._generated_root = lambda: data / "codex-images"
    image_codex.codex_status = lambda: {"exists": False, "quota_blocked": False}

    def call_json(_project, _request, stage, **_kwargs):
        shot = {"id": "S03", "scene": "星空", "duration": 4, "summary": "固定镜头观察银河", "movement": "固定"}
        data = {
            "story": {"one_line": "观测星空", "story": "天文台观察银河。", "shots": [shot]},
            "storyboard": {"shots": [shot]},
            "style": {"style_prompt": "深蓝色星空", "characters": [], "props": []},
            "keyframes": {"shots": [{"id": "S03", "first_prompt": "深蓝色银河"}]},
            "review": {"one_line": "构图平稳，镜头时长符合分镜。", "verdict": "可发布", "issues": []},
        }[stage]
        return {"ok": True, "data": data}

    llm.call_json = call_json

    from backend.app.api import system
    from backend.app.main import create_app

    system._probes = lambda: {
        "provider:still_motion": lambda: {"available": True, "message": "ffmpeg 静帧动效可用"},
    }
    app = create_app()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, timeout_graceful_shutdown=2))

    @app.post("/api/__e2e_shutdown")
    def stop_test_server():
        server.should_exit = True
        return {"ok": True}

    # Register before the frontend fallback.
    app.router.routes.insert(0, app.router.routes.pop())
    try:
        server.run()
    finally:
        connection = getattr(store._LOCAL, "conn", None)
        if connection is not None:
            connection.close()
        logging.shutdown()
        gc.collect()
