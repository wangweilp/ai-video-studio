"""附版本的本机设置、密钥更新和手动连接测试。"""

import shutil
import threading
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, model_validator

from studio import billing, config, jobs, pipeline, secrets, store
from studio.tools import artifact_io, blender_video, comfyui_video, image_codex, minimax_video, video_seedance

from ..deps import error, project_change, queued, submit_project
from ..schemas import RequestBody, Route, SecretBody, SeedanceTestBody

router = APIRouter(tags=["settings"])
_SETTINGS_LOCK = threading.RLock()
_SEEDANCE_LOCK = threading.Lock()
_SEEDANCE_TEST_SHOT = "seedance-test"
_SEEDANCE_TEST_OUTPUT = "05_成片/_seedance_test.mp4"
_SEEDANCE_TEST_PROMPT = "A slow drone shot over a misty lake at dawn, no text"


class SettingsPatch(RequestBody):
    expected_rev: int = Field(ge=0)
    minimax_base_url: str | None = None
    minimax_model: str | None = None
    comfyui_base_url: str | None = None
    comfyui_autostart: bool | None = None
    comfyui_home: str | None = None
    comfyui_python: str | None = None
    comfyui_models_dir: str | None = None
    comfyui_log: str | None = None
    comfyui_width: int | None = Field(default=None, ge=64, le=8192)
    comfyui_height: int | None = Field(default=None, ge=64, le=8192)
    comfyui_fps: int | None = Field(default=None, ge=1, le=120)
    comfyui_length_step: int | None = Field(default=None, ge=1, le=512)
    comfyui_length_offset: int | None = Field(default=None, ge=0, le=512)
    comfyui_min_length: int | None = Field(default=None, ge=1, le=3600)
    comfyui_max_length: int | None = Field(default=None, ge=1, le=3600)
    comfyui_timeout: int | None = Field(default=None, ge=1, le=14400)
    hybrid_route: Route | None = None
    hybrid_upscale: bool | None = None
    hybrid_use_depth: bool | None = None
    blender_exe: str | None = None
    blender_project: str | None = None
    blender_blend: str | None = None
    blender_engine: str | None = None
    blender_samples: int | None = Field(default=None, ge=1, le=4096)
    blender_res: str | None = Field(default=None, pattern=r"^\d{2,5}x\d{2,5}$")
    blender_fps: int | None = Field(default=None, ge=1, le=120)
    blender_start: int | None = Field(default=None, ge=-1048574, le=1048574)
    blender_mode: str | None = None
    blender_frames_dir: str | None = None
    blender_camera: str | None = None
    tts_provider: str | None = Field(default=None, pattern=r"^(edge|sapi)$")
    expert_mode: bool | None = None
    codex_isolated: bool | None = None

    @model_validator(mode="after")
    def valid_urls(self):
        for value in (self.comfyui_base_url, self.minimax_base_url):
            if value:
                url = urlsplit(value)
                if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
                    raise ValueError("服务地址必须是 HTTP(S) URL，且地址中不能嵌入账户凭据")
        return self


def _snapshot() -> dict:
    settings = {
        "_rev": config.settings_rev(),
        "minimax_base_url": config.minimax_base_url(),
        "minimax_model": config.minimax_model(),
        **config.app_settings(),
    }
    groups = (("comfyui", config.comfyui_settings()), ("blender", config.blender_settings()),
              ("hybrid", config.hybrid_settings()))
    for prefix, values in groups:
        settings.update({f"{prefix}_{key}": value for key, value in values.items()})
    return {"ok": True, **settings, "secrets": secrets.status()}


@router.get("/api/settings")
def get_settings():
    with _SETTINGS_LOCK:
        return _snapshot()


@router.patch("/api/settings")
def patch_settings(request: Request, body: SettingsPatch):
    fields = body.model_dump(exclude_none=True, exclude={"expected_rev"})
    with _SETTINGS_LOCK:
        rev = config.settings_rev()
        if rev != body.expected_rev:
            return error(409, "设置已在别处被修改，请刷新后再保存", rev=rev)
        if not fields:
            return _snapshot()
        comfy = config.comfyui_settings()
        min_length = fields.get("comfyui_min_length", comfy["min_length"])
        max_length = fields.get("comfyui_max_length", comfy["max_length"])
        step = fields.get("comfyui_length_step", comfy["length_step"])
        offset = fields.get("comfyui_length_offset", comfy["length_offset"])
        if any(key.startswith("comfyui_") for key in fields):
            if min_length > max_length or min_length + (offset - min_length) % max(1, step) > max_length:
                raise ValueError("ComfyUI 帧数约束下没有可用帧数")
        try:
            config.save_local_settings(fields, expected_rev=body.expected_rev)
        except config.SettingsError as exc:
            return error(409, str(exc), rev=config.settings_rev())
        if any(key.startswith("comfyui_") for key in fields):
            comfyui_video._invalidate()
        if "comfyui_autostart" in fields:
            target = comfyui_video.ensure_started if fields["comfyui_autostart"] else comfyui_video.stop
            threading.Thread(target=target, name="comfyui-settings", daemon=True).start()
        request.app.state.health_cache.refresh()
        return _snapshot()


@router.put("/api/secrets/{name}")
def update_secret(name: str, request: Request, body: SecretBody):
    normalized = name.upper()
    if normalized not in secrets.NAMES:
        raise HTTPException(404, "未知的密钥名")
    with _SETTINGS_LOCK:
        secrets.set(normalized, body.value)
        request.app.state.health_cache.refresh()
        return {"ok": True, "secrets": secrets.status()}


@router.post("/api/minimax/test")
def test_minimax():
    return {"ok": True, "status": minimax_video.status(force=True)}


@router.post("/api/comfyui/test")
def test_comfyui():
    return {"ok": True, "status": comfyui_video.status(force=True)}


@router.get("/api/blender/blends")
def blender_blends():
    return {"ok": True, "blends": blender_video.list_blends(), "status": blender_video.status(force=True)}


@router.post("/api/blender/test")
def blender_test():
    return {"ok": True, "result": blender_video.test_render()}


@router.post("/api/blender/mcp-test")
def blender_mcp_test():
    return {"ok": True, "mcp": blender_video.mcp_status()}


@router.post("/api/codex/clear-quota")
def clear_codex_quota():
    image_codex.clear_quota()
    return {"ok": True}


def _seedance_test(ctx, pid: str, quote: dict):
    order_id = billing.reserve(pid, ctx.id, [{
        "id": _SEEDANCE_TEST_SHOT, "provider": "seedance", "source": quote["source_hash"], "cost": quote["estimated_cost"],
        "ref": {"type": "seedance_test", "seconds": quote["duration"], "output": _SEEDANCE_TEST_OUTPUT,
                "prompt": _SEEDANCE_TEST_PROMPT, "requested_duration": quote["requested_duration"],
                "connection": quote["connection"], "model": quote["model"], "resolution": quote["resolution"]},
    }])[_SEEDANCE_TEST_SHOT]
    return _submit_seedance_test_order(ctx, billing.get(order_id)["ref"])


def _submit_seedance_test_order(ctx, ref: dict):
    ctx.progress(0.1, "提交 Seedance 测试视频")
    result = video_seedance.create_job(
        ref["prompt"], ref["requested_duration"], model=ref["model"], resolution=ref["resolution"],
        order_id=ref["order_id"], connection=ref["connection"],
    )
    if not result.get("ok"):
        return result
    ref = billing.accepted(ref["order_id"], result["task_id"])
    ctx.set_ref(**ref)
    return _finish_seedance_test(ctx, ref)


def _finish_seedance_test(ctx, ref: dict):
    pid = ref["project_id"]
    project = store.get(pid)
    if not project or project.get("system_role") != "seedance_test":
        return {"ok": False, "error": "找不到 Seedance 测试项目"}
    if ref.get("retry_create"):
        return _submit_seedance_test_order(ctx, ref)
    target = store.safe_path(project, _SEEDANCE_TEST_OUTPUT)
    order_id = ref.get("order_id")
    meta = artifact_io.read_meta(target) or {}
    if order_id and meta.get("order_id") == order_id and artifact_io.verify_sha(target):
        billing.delivered(order_id)
        ctx.clear_ref()
        return {"ok": True, "path": _SEEDANCE_TEST_OUTPUT, "seconds": ref["seconds"], "cost": ref["cost"],
                "sha256": meta["sha256"]}
    work = store.work_dir(project, ctx.id)
    try:
        ctx.progress(0.2, "等待 Seedance 测试视频")
        out = artifact_io.part_path(work / "seedance-test.mp4")
        result = video_seedance.continue_order(ctx, ref, out)
        if not result.get("ok"):
            return result
        ctx.check_cancel()
        meta = artifact_io.finalize(out, target, "video", expect_duration=ref["seconds"],
                                    source_hash=ref.get("source_hash"), order_id=order_id)
        if order_id:
            billing.delivered(order_id)
        ctx.clear_ref()
        store.log_event(project, "seedance_test", "Seedance 测试视频已生成", path=_SEEDANCE_TEST_OUTPUT)
        return {"ok": True, "path": _SEEDANCE_TEST_OUTPUT, "seconds": ref["seconds"], "cost": ref["cost"],
                "sha256": meta["sha256"]}
    finally:
        shutil.rmtree(work, ignore_errors=True)


jobs.RESUMERS["seedance_test"] = _finish_seedance_test


def _test_quote(duration: float, project: dict | None) -> dict:
    model = config.SEEDANCE_MINI_MODEL if video_seedance.submit_seconds(duration) <= 5 else config.SEEDANCE_MODEL
    quote = video_seedance.quote(duration, model)
    connection = video_seedance.binding()
    source = store.content_hash([quote["duration"], quote["model"], quote["resolution"], connection, _SEEDANCE_TEST_PROMPT])
    unknown, known = billing.outstanding(project["id"], {_SEEDANCE_TEST_SHOT}) if project else ([], [])
    orders = billing.list_orders(project["id"]) if project else []
    totals = billing.balance(project) if project else {"available": None}
    quote_id = store.content_hash([source, quote["estimated_cost"], unknown, known, orders[0]["id"] if orders else ""])
    return {**quote, **totals, "quote_id": quote_id, "source_hash": source, "connection": connection,
            "requested_duration": duration, "project_id": project["id"] if project else None,
            "unresolved_order_ids": unknown, "recovery_order_ids": known,
            "over_budget": not billing.can_afford(totals, quote["estimated_cost"])}


@router.post("/api/test/seedance")
def test_seedance(body: SeedanceTestBody):
    with _SEEDANCE_LOCK:
        project = next((p for p in store.list_projects() if p.get("system_role") == "seedance_test"), None)
        quote = _test_quote(body.duration, project)
        if not body.confirm:
            return {"ok": True, "quote": quote, "message": "确认后会提交一条测试视频，可能产生费用。"}
        pipeline._validate_approval(quote, body.quote_id, body.accept_unresolved)
        if not video_seedance.enabled():
            raise ValueError("请先配置 Seedance API Key")
        if project is None:
            project = store.create_project("_Seedance测试", "Seedance 连接测试", int(quote["duration"]), "16:9",
                                           video_provider="seedance", system_role="seedance_test", budget_mode="unlimited")
        pid = project["id"]
        with project_change(pid):
            return queued(submit_project("seedance_test", pid, _seedance_test, pid, quote,
                                         label="Seedance 连接测试"))

