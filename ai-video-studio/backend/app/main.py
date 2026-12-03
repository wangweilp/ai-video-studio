"""启动工作台、托管同源前端和 API。"""

import html
import threading
from contextlib import asynccontextmanager, nullcontext

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from studio import billing, cleanup, config, jobs, logs, store
from studio.tools import comfyui_video
from studio.workspace_lock import WorkspaceLock, workspace_id

from .api import audio, files, images, jobs as job_routes, projects, settings, system, voice
from .deps import register_error_handlers
from .security import LocalSecurity, create_token

log = logs.get("startup")


@asynccontextmanager
async def lifespan(app: FastAPI):
    borrowed = getattr(app.state, "workspace_lock", None)
    if borrowed is not None and (borrowed.handle is None or borrowed.root != config.WORKSPACE.resolve()):
        raise RuntimeError("启动器没有持有当前工作区的锁")
    with nullcontext() if borrowed else WorkspaceLock(config.WORKSPACE):
        app.state.workspace_id = workspace_id(config.WORKSPACE)
        logs.setup(config.LOG_DIR)
        app.state.studio_token = create_token(config.RUNTIME_DIR)
        store.migrate_legacy()
        jobs.mark_interrupted()
        billing.recover_published()
        cleanup.run(startup=True)
        legacy_secrets = config.legacy_secrets_in_env()
        if legacy_secrets:
            log.warning("项目 .env 中仍有明文密钥：%s", "、".join(legacy_secrets))
        health_cache = system.HealthCache(legacy_secrets)
        app.state.health_cache = health_cache
        health_cache.start()
        if config.comfyui_settings()["autostart"]:
            threading.Thread(target=comfyui_video.ensure_started, name="comfyui-startup", daemon=True).start()
        try:
            yield
        finally:
            try:
                await run_in_threadpool(jobs.shutdown, 10)
                await run_in_threadpool(comfyui_video.stop)
            finally:
                await run_in_threadpool(health_cache.stop)


def create_app() -> FastAPI:
    app = FastAPI(title="AI 视频制作工作台 API", version="0.4.0", lifespan=lifespan)
    app.add_middleware(LocalSecurity)
    register_error_handlers(app)
    for module in (system, projects, job_routes, images, audio, voice, files, settings):
        app.include_router(module.router)

    dist = config.FRONTEND_DIST.resolve()
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def serve_frontend(request: Request, path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "接口不存在")
        index = dist / "index.html"
        if not index.is_file():
            return HTMLResponse(
                '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                '<title>AI 视频制作工作台</title><h1>前端尚未构建</h1>'
                '<p>请在 frontend 目录执行 <code>npm ci</code> 和 <code>npm run build</code>。</p></html>',
                headers={"Cache-Control": "no-store"},
            )
        target = (dist / path).resolve()
        if dist in target.parents and target.is_file() and target != index:
            return FileResponse(target)
        page = index.read_text(encoding="utf-8")
        token = html.escape(request.app.state.studio_token, quote=True)
        tag = f'<meta name="studio-token" content="{token}">'
        if "</head>" not in page:
            page = tag + page
        else:
            page = page.replace("</head>", tag + "</head>", 1)
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    return app


app = create_app()

