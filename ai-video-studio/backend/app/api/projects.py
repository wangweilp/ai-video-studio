"""项目、阶段、分镜与导演会话。"""

import asyncio
import json
import time

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel

from starlette.concurrency import run_in_threadpool

from studio import billing, config, delivery, execution, jobs, llm, pipeline, store
from studio.tools import artifact_io, video_providers

from ..deps import project_change, project_or_404, queued, submit_project
from ..schemas import (
    AnswerBody, ApprovalBody, ConfirmBody, MessageBody, NextBody, PendingBody,
    ProjectCreate, ProjectPatch, ProviderBody, ReconcileBody, RegenerateBody, RunBody, ShotsBody,
)

router = APIRouter(tags=["projects"])


@router.get("/api/projects")
def list_projects():
    fields = ("id", "title", "stage", "stage_status", "folder", "cost", "updated_at", "duration", "aspect")
    return {"ok": True, "projects": [{k: p.get(k) for k in fields} for p in store.list_projects()],
            "migration_warnings": store.migration_problems()}


@router.post("/api/projects")
def create_project(body: ProjectCreate):
    values = body.model_dump(exclude_none=True)
    if body.video_provider and not video_providers.get(body.video_provider):
        raise ValueError("未知的视频模型")
    values["video_provider"] = video_providers.normalize_id(body.video_provider)
    if body.budget_mode == "limited" and not billing.cents(body.budget):
        raise ValueError("限额模式请填写大于零的预算")
    return {"ok": True, "project": store.create_project(**values)}


def _snapshot(project: dict) -> dict:
    return {
        "rev": project["rev"],
        "last_ids": store.last_ids(project),
        "active_jobs": jobs.active_for_project(project["id"]),
    }


def _output(project: dict, path: str) -> str | None:
    return path if store.safe_path(project, path).is_file() else None


@router.get("/api/projects/{pid}")
@router.get("/api/projects/{pid}/summary")
def summary(pid: str):
    project = project_or_404(pid)
    stage = project.get("stage")
    checks = pipeline.stage_checks(project)
    return {
        "ok": True,
        "project": project,
        **_snapshot(project),
        "checks": checks,
        "delivery": pipeline.delivery_state(project),
        "stale": [key for key, value in checks.items() if value["stale"]],
        "stages": pipeline.STAGES,
        "stage_index": pipeline.STAGE_IDS.index(stage) if stage in pipeline.STAGE_IDS else -1,
        "shot_count": len(pipeline._shots(project)),
        "expert_mode": config.app_settings()["expert_mode"],
        "billing": billing.balance(project),
        "final_path": _output(project, pipeline.FINAL_PATH),
        "copy_path": _output(project, pipeline.COPY_PATH),
    }


@router.get("/api/projects/{pid}/chat")
def get_chat(pid: str, since: int = Query(0, ge=0)):
    return {"ok": True, "chat": store.read_chat(project_or_404(pid), since)}


@router.get("/api/projects/{pid}/events")
def get_events(pid: str, since: int = Query(0, ge=0)):
    return {"ok": True, "events": store.read_events(project_or_404(pid), since)}


def _read_snapshot(pid: str) -> dict | None:
    current = store.get(pid)
    return _snapshot(current) if current else None


@router.get("/api/projects/{pid}/stream")
def stream(pid: str, request: Request):
    project_or_404(pid)

    async def events():
        previous = None
        heartbeat = time.monotonic()
        while not await request.is_disconnected():
            current = await run_in_threadpool(_read_snapshot, pid)
            if current is None:
                break
            if current != previous:
                yield f"data: {json.dumps(current, ensure_ascii=False)}\n\n"
                previous = current
                heartbeat = time.monotonic()
            elif time.monotonic() - heartbeat >= 15:
                yield ": heartbeat\n\n"
                heartbeat = time.monotonic()
            await asyncio.sleep(1)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _director_message(ctx, pid: str, message: str, answer: bool):
    project = project_or_404(pid)
    store.append_chat(project, "user", message, "text")
    if answer:
        return pipeline.answer_question(ctx, pid, message)
    result = llm.chat(project, message)
    if result.get("ok"):
        message = store.append_chat(
            project, "director", result.get("text", ""), "chat",
            provider=result.get("provider"), cost=result.get("cost", 0),
        )
        execution.emit("artifact_committed", "导演回复已提交到对话", artifact_kind="chat",
                       message_id=message.get("id"), tool=result.get("provider"))
    return result


def _submit_message(project: dict, message: str, require_question: bool = False):
    message = message.strip()
    if not message:
        raise ValueError("消息不能为空")
    waiting = (project.get("pending") or {}).get("type") == "question"
    if require_question and not waiting:
        raise HTTPException(409, "当前没有等待回答的问题")
    label = "继续当前阶段" if waiting else "导演会话"
    return queued(submit_project("answer" if waiting else "message", project["id"], _director_message,
                                 project["id"], message, waiting, label=label))


@router.post("/api/projects/{pid}/message")
def send_message(pid: str, body: MessageBody):
    with project_change(pid) as project:
        return _submit_message(project, body.message)


@router.post("/api/projects/{pid}/answer")
def answer(pid: str, body: AnswerBody):
    with project_change(pid) as project:
        return _submit_message(project, body.answer, require_question=True)


@router.post("/api/projects/{pid}/run")
def run_project(pid: str, body: RunBody = RunBody()):
    with project_change(pid) as project:
        if body.approve:
            return _submit_approval(project, body)
        stage = body.stage or project.get("stage")
        pipeline.check_run(project, stage)
        return queued(submit_project("stage", pid, pipeline.run_stage, pid, stage,
                                     skip_images=body.skip_images, label="运行当前阶段"))


def _submit_approval(project: dict, body: ApprovalBody):
    pipeline.check_approval(project, body.quote_id, body.accept_unresolved)
    pid = project["id"]
    rerun = bool((project.get("pending") or {}).get("rerun"))
    return queued(submit_project("video", pid, pipeline.run_stage, pid, project["stage"],
                                 approve=True, rerun=rerun, quote_id=body.quote_id,
                                 accept_unresolved=body.accept_unresolved, label="生成视频"))


@router.post("/api/projects/{pid}/approve")
def approve(pid: str, body: ApprovalBody = ApprovalBody()):
    with project_change(pid) as project:
        return _submit_approval(project, body)


@router.post("/api/projects/{pid}/next")
def next_stage(pid: str, body: NextBody = NextBody()):
    with project_change(pid):
        return pipeline.advance_stage(pid, body.force, body.reason)


@router.post("/api/projects/{pid}/stages/{stage}/rerun")
def rerun_stage(pid: str, stage: str, body: ConfirmBody = ConfirmBody()):
    if not body.confirm:
        raise ValueError("请确认重新生成")
    with project_change(pid) as project:
        pipeline.check_run(project, stage, rerun=True)
        return queued(submit_project("rerun", pid, pipeline.rerun_stage, pid, stage,
                                     confirm=True, label="重新生成阶段产物"))


@router.post("/api/projects/{pid}/pending")
def pending(pid: str, body: PendingBody):
    with project_change(pid):
        return pipeline.resolve_pending(pid, body.choice)


@router.get("/api/projects/{pid}/delivery")
def get_delivery(pid: str):
    return pipeline.delivery_state(project_or_404(pid), detail=True)


class ReviewDecision(BaseModel):
    reason: str
    codes: list[str]
    version: str


@router.post("/api/projects/{pid}/delivery/confirm")
def confirm_delivery(pid: str, body: ReviewDecision):
    with project_change(pid) as project:
        record = pipeline.delivery_state(project, detail=True)
        # Keep immutable assessment data separate from live presentation fields.
        if record.get("version") != body.version:
            raise store.Conflict("成片或输入已更新，请重新复核")
        saved = store.get_artifact(project, "delivery_review") or {}
        return delivery.confirm(project, saved, body.version, body.codes, body.reason)


@router.get("/api/projects/{pid}/delivery/history/{stamp}/video")
def history_video(pid: str, stamp: str):
    project = project_or_404(pid)
    row = next((r for r in delivery.history(project) if r["id"] == stamp), None)
    if row is None:
        raise HTTPException(404, "找不到历史成片")
    return FileResponse(store.safe_path(project, row["path"]), media_type="video/mp4")


@router.get("/api/projects/{pid}/delivery/shots/{sid}/frame")
def preview_frame(pid: str, sid: str, fraction: float, sha256: str):
    if fraction not in delivery.SAMPLE_FRACTIONS:
        raise ValueError("抽帧位置必须是 10%、50% 或 90%")
    project = project_or_404(pid)
    shot = next((s for s in pipeline._shots(project) if s["id"] == sid), None)
    if shot is None:
        raise HTTPException(404, "镜头不存在")
    path = pipeline._clip_path(project, {"id": sid, "folder": pipeline.shot_folder(shot), "legacy_folder": bool(shot.get("folder"))})
    if not path.is_file():
        raise HTTPException(404, "镜头片段不存在")
    if sha256 != artifact_io.digest(path):
        raise store.Conflict("镜头版本已更新")
    return Response(delivery.preview_frame(path, sha256, fraction), media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400, immutable"})


def _shot_snapshot(project):
    return {"ok": True, "shots": pipeline._shots(project), "rev": project["rev"],
            "route_overrides": project.get("route_overrides") or {}, "blender_shots": project.get("blender_shots") or {},
            "md_changed": pipeline.md_changed(project)}


@router.get("/api/projects/{pid}/shots")
def get_shots(pid: str):
    with store.project_lock(pid):
        return _shot_snapshot(project_or_404(pid))


@router.put("/api/projects/{pid}/shots")
def put_shots(pid: str, body: ShotsBody):
    with project_change(pid):
        settings = body.model_dump(exclude_none=True, exclude={"shots", "rev"})
        project = pipeline.update_shots(pid, body.shots, expected_rev=body.rev, **settings)
        return {**project, **_shot_snapshot(project)}


class ImportBoard(BaseModel):
    rev: int
    file_hash: str


@router.get("/api/projects/{pid}/import-md/preview")
def preview_md(pid: str):
    with store.project_lock(pid):
        project_or_404(pid)
        return pipeline.preview_storyboard_md(pid)


@router.post("/api/projects/{pid}/import-md")
def import_md(pid: str, body: ImportBoard):
    with project_change(pid):
        return pipeline.import_storyboard_md(pid, body.rev, body.file_hash)


@router.post("/api/projects/{pid}/shots/{sid}/regenerate")
def regenerate_shot(pid: str, sid: str, body: RegenerateBody = RegenerateBody()):
    if not body.confirm:
        quote, _ = pipeline.quote_shot(project_or_404(pid), sid)
        return {"ok": True, "quote": quote}
    with project_change(pid) as project:
        pipeline.check_shot_approval(project, sid, body.quote_id, body.accept_unresolved)
        return queued(submit_project("shot_regenerate", pid, pipeline.regenerate_shot, pid, sid,
                                     body.quote_id, body.accept_unresolved, label=f"重新生成 {sid}"))


def _order_or_404(pid: str, order_id: str) -> dict:
    order = billing.get(order_id)
    if not order or order["project_id"] != pid:
        raise HTTPException(404, "订单不存在")
    return order


@router.get("/api/projects/{pid}/billing")
def project_billing(pid: str):
    project = project_or_404(pid)
    orders = billing.list_orders(pid)
    for order in orders:
        job = jobs.get(order["job_id"])
        order["can_resume"] = bool(job and jobs.resumable(job)
                                   and (order["delivery_state"] in ("accepted", "remote_completed")
                                        or billing.can_retry_same_key(order)))
        order["can_reconcile"] = (order["settlement_state"] == "pending_reconciliation"
                                  or order["delivery_state"] in ("accepted", "remote_completed"))
    return {"ok": True, **billing.balance(project), "orders": orders}


@router.post("/api/projects/{pid}/billing/{order_id}/resume")
def resume_order(pid: str, order_id: str):
    with project_change(pid):
        order = _order_or_404(pid, order_id)
        return queued(jobs.resume(order["job_id"], order_id=order_id))


@router.post("/api/projects/{pid}/billing/{order_id}/reconcile")
def reconcile_order(pid: str, order_id: str, body: ReconcileBody):
    if not body.confirm:
        raise ValueError("请先在供应商账单中核对并确认")
    with project_change(pid) as project:
        _order_or_404(pid, order_id)
        order = billing.reconcile(order_id, body.disposition, body.remote_id)
        store.log_event(project, "video_order_reconciled", "已核对视频订单", order_id=order_id,
                        disposition=body.disposition)
        return {"ok": True, "order": order, **billing.balance(store.get(pid))}


@router.patch("/api/projects/{pid}")
def patch_project(pid: str, body: ProjectPatch):
    with project_change(pid) as project:
        fields = body.model_dump(exclude_none=True, exclude_unset=True, exclude={"rev"})
        if ("budget" in fields and "budget_mode" not in fields
                and billing.cents(fields["budget"]) != billing.cents(project.get("budget"))):
            fields["budget_mode"] = "limited" if billing.cents(fields["budget"]) else "free_only"
        if (fields.get("budget_mode", billing.mode(project)) == "limited"
                and not billing.cents(fields.get("budget", project.get("budget")))):
            raise ValueError("限额模式请填写大于零的预算")
        if "mix" in fields:
            fields["mix"] = {**(project.get("mix") or {}), **fields["mix"]}
        return {"ok": True, "project": store.patch(pid, expected_rev=body.rev, **fields)}


@router.get("/api/projects/{pid}/videos")
def get_videos(pid: str):
    project = project_or_404(pid)
    return {"ok": True, "videos": pipeline.preview_videos(project), "final_path": _output(project, pipeline.FINAL_PATH)}


@router.post("/api/projects/{pid}/provider")
def set_provider(pid: str, body: ProviderBody):
    with project_change(pid):
        return {"ok": True, "project": llm.set_provider(pid, body.provider)}


@router.post("/api/projects/{pid}/video-provider")
def set_video_provider(pid: str, body: ProviderBody):
    with project_change(pid):
        result = pipeline.set_video_provider(pid, body.provider)
        if result.get("ok") is False:
            raise ValueError(result.get("error", "设置视频模型失败"))
        return result


@router.post("/api/projects/{pid}/reset-session")
def reset_session(pid: str):
    with project_change(pid):
        return {"ok": True, "project": llm.reset_session(pid)}

