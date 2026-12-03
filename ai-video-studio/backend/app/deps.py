"""路由依赖、错误格式和项目修改互斥。"""

from contextlib import contextmanager

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from studio import jobs, pipeline, schema, store
from studio.tools import artifact_io


def project_or_404(pid: str) -> dict:
    project = store.get(pid) if store.valid_id(pid) else None
    if project is None:
        raise HTTPException(404, "项目不存在")
    return project


@contextmanager
def project_change(pid: str):
    """让同步修改与阶段任务提交使用同一把项目锁。"""
    with store.project_lock(pid):
        project = project_or_404(pid)
        if jobs.has_exclusive(pid):
            raise jobs.Busy("这个项目正在运行另一个任务，请等它完成或先取消")
        yield project


def submit_project(kind: str, pid: str, fn, *args, label: str, **kwargs) -> dict:
    return jobs.submit(kind, pid, fn, *args, label=label, exclusive=True, **kwargs)


def queued(job: dict) -> JSONResponse:
    return JSONResponse(status_code=202, content={"ok": True, "job": job})


def error(status: int, detail: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"ok": False, "error": detail, "detail": detail, **extra})


def register_error_handlers(app) -> None:
    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, exc: RequestValidationError):
        issues = [{"loc": issue["loc"], "msg": issue["msg"]} for issue in exc.errors()]
        return error(400, "请求字段验证失败", issues=issues)

    @app.exception_handler(store.Conflict)
    async def conflict(request: Request, exc: store.Conflict):
        pid = request.path_params.get("pid")
        project = store.get(pid) if pid else None
        return error(409, str(exc), rev=project.get("rev") if project else None)

    @app.exception_handler(pipeline.NotReady)
    async def not_ready(_request: Request, exc: pipeline.NotReady):
        extras = {"quote": exc.quote} if hasattr(exc, "quote") else {}
        return error(409, str(exc), missing=exc.missing, requirements=exc.requirements, **extras)

    @app.exception_handler(pipeline.OverBudget)
    async def over_budget(_request: Request, exc: pipeline.OverBudget):
        return error(409, str(exc), missing=exc.missing, quote=exc.quote)

    @app.exception_handler(jobs.Busy)
    async def busy(_request: Request, exc: jobs.Busy):
        return error(409, str(exc))

    @app.exception_handler(store.NotFound)
    async def not_found(_request: Request, exc: store.NotFound):
        return error(404, str(exc) or "项目不存在")

    async def invalid(_request: Request, exc: Exception):
        return error(400, str(exc))

    for cls in (schema.SchemaError, ValueError, artifact_io.InvalidArtifact):
        app.add_exception_handler(cls, invalid)

