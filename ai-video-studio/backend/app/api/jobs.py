"""任务查询、取消、恢复与执行记录。"""

import asyncio
import json
import time

from fastapi import APIRouter, HTTPException, Path as PathParameter, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from studio import execution, jobs, store

from ..deps import project_or_404, queued
from .files import INLINE_CONTENT

router = APIRouter(tags=["jobs"])
_CURSOR_MAX = 2**63 - 1


def _job_or_404(job_id: str) -> dict:
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "任务不存在")
    return {**job, "resumable": jobs.resumable(job)}


@router.get("/api/projects/{pid}/jobs")
def list_jobs(pid: str):
    project_or_404(pid)
    return {"ok": True, "jobs": [{**job, "resumable": jobs.resumable(job)} for job in jobs.list_for_project(pid)]}


@router.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    return {"ok": True, "job": _job_or_404(job_id)}


@router.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    _job_or_404(job_id)
    if not jobs.cancel(job_id):
        raise HTTPException(409, "任务已停止")
    return {"ok": True, "job": _job_or_404(job_id)}


@router.post("/api/jobs/{job_id}/resume")
def resume_job(job_id: str):
    if not _job_or_404(job_id)["resumable"]:
        raise HTTPException(409, "这个任务不能恢复")
    return queued(jobs.resume(job_id))


def _execution_snapshot(job_id: str, since: int, limit: int = 256) -> dict:
    raw = _job_or_404(job_id)
    job = execution.snapshot(raw, raw["resumable"])
    events, more = execution.history_events(job_id=job_id, since=since, limit=limit)
    return {"ok": True, "job": job, "events": events, "last_id": events[-1]["id"] if events else since,
            "has_more": more, "attempts": execution.attempts(job), "artifacts": execution.artifacts(job)}


@router.get("/api/jobs/{job_id}/execution")
def execution_detail(job_id: str, since: int = Query(0, ge=0, le=_CURSOR_MAX),
                     limit: int = Query(256, ge=1, le=512)):
    return _execution_snapshot(job_id, since, limit)


@router.get("/api/jobs/{job_id}/execution/export")
def export_execution(job_id: str, since: int = Query(0, ge=0, le=_CURSOR_MAX)):
    """显式导出窗口内的脱敏 JSON，可从 last_id 继续导出。"""
    data = _execution_snapshot(job_id, since, 2500)
    return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="execution_{job_id}.json"',
                                       "Cache-Control": "no-store"})


@router.get("/api/jobs/{job_id}/execution/stream")
def execution_stream(job_id: str, request: Request, since: int = Query(0, ge=0, le=_CURSOR_MAX)):
    _job_or_404(job_id)
    last_event_id = request.headers.get("last-event-id", "")
    if len(last_event_id) <= 19 and last_event_id.isascii() and last_event_id.isdecimal():
        since = max(since, min(_CURSOR_MAX, int(last_event_id)))

    async def stream():
        cursor = since
        previous = None
        heartbeat = time.monotonic()
        while not await request.is_disconnected():
            data = await run_in_threadpool(_execution_snapshot, job_id, cursor)
            snapshot = (data["job"], data["attempts"], data["artifacts"])
            if data["events"] or snapshot != previous:
                cursor = data["last_id"]
                yield f"id: {cursor}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                previous = snapshot
                heartbeat = time.monotonic()
            elif time.monotonic() - heartbeat >= 15:
                yield ": heartbeat\n\n"
                heartbeat = time.monotonic()
            await asyncio.sleep(0.05 if data["has_more"] else 0.5)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/api/jobs/{job_id}/execution/frames/{frame_id}")
def execution_frame(job_id: str, frame_id: str):
    path = execution.evidence_path(job_id, frame_id, "frame")
    if path is None:
        raise HTTPException(404, "找不到此诊断帧")
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})


@router.get("/api/jobs/{job_id}/execution/artifacts/{artifact_id}")
def execution_artifact(job_id: str, artifact_id: str):
    path = execution.evidence_path(job_id, artifact_id, "scene")
    if path is None:
        raise HTTPException(404, "找不到此诊断文件")
    return FileResponse(path, filename=f"{job_id}_diagnostic.blend", media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/api/jobs/{job_id}/execution/outputs/{event_id}")
def execution_output(job_id: str, event_id: int = PathParameter(ge=1, le=_CURSOR_MAX)):
    path = execution.output_path(job_id, event_id)
    if path is None:
        raise HTTPException(404, "该版本产物已移动或已被其他版本取代")
    mime = INLINE_CONTENT.get(path.suffix.lower())
    return FileResponse(path, filename=path.name if not mime else None, media_type=mime or "application/octet-stream",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "sandbox"})


@router.get("/api/projects/{pid}/execution")
def execution_history(pid: str, since: int = Query(0, ge=0, le=_CURSOR_MAX),
                      before: int | None = Query(None, ge=1, le=_CURSOR_MAX),
                      limit: int = Query(40, ge=1, le=100), kind: str | None = None, status: str | None = None,
                      stage: str | None = None, shot_id: str | None = None, task_id: str | None = None):
    project_or_404(pid)
    filters, args = ["j.project_id=?"], [pid]
    for field, value in (("kind", kind), ("status", status)):
        if value:
            filters.append(f"j.{field}=?")
            args.append(value)
    if before is not None:
        filters.append("j.rowid<?")
        args.append(before)
    for field, value in (("stage", stage), ("shot_id", shot_id), ("task_id", task_id)):
        if not value:
            continue
        keys = [f"$.{field}"] if field != "task_id" else ["$.task_id", "$.upstream_task_id", "$.external_id"]
        parts = ["j.id=?"] if field == "task_id" else []
        if parts:
            args.append(value)
        for key in keys:
            parts.extend(("json_extract(r.summary,?)=?",
                          "EXISTS (SELECT 1 FROM execution_events e WHERE e.job_id=j.id AND json_extract(e.data,?)=?)"))
            args.extend((key, value, key, value))
        filters.append("(" + " OR ".join(parts) + ")")
    where = " AND ".join(filters)
    rows = store.conn().execute(
        f"""SELECT j.*, j.rowid AS sequence FROM jobs j LEFT JOIN execution_runs r ON r.job_id=j.id
            WHERE {where} ORDER BY j.rowid DESC LIMIT ?""", (*args, limit + 1),
    ).fetchall()
    batch = rows[:limit]
    known = [jobs._to_dict(row) for row in batch]
    if kind or status or stage or shot_id or task_id:
        event_rows = store.conn().execute(
            f"""SELECT e.* FROM execution_events e JOIN jobs j ON e.job_id=j.id
                LEFT JOIN execution_runs r ON r.job_id=j.id WHERE {where} AND e.id>? ORDER BY e.id LIMIT 257""",
            (*args, since),
        ).fetchall()
        events, more = [execution.decode_event(row) for row in event_rows[:256]], len(event_rows) > 256
    else:
        events, more = execution.history_events(project_id=pid, since=since)
    return {"ok": True, "jobs": [execution.snapshot(job, jobs.resumable(job)) for job in known],
            "events": events, "last_id": events[-1]["id"] if events else since, "has_more": more,
            "next_before": batch[-1]["sequence"] if len(rows) > limit else None}

