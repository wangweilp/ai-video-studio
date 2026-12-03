"""Seedance 云端视频（按秒计费）。

- 时长不在这里静默截断：超出 1–15 秒的镜头在分镜阶段就被检查拦下，由用户拆分或缩短。
- 参考图提交前压缩到长边 ≤ 1920 的 JPEG，避免请求体超限。
- 提交后记录 task_id（可恢复），下载走 .part + 校验。
"""

import base64
import json
import math
import os
import shutil
import time
from pathlib import Path
from urllib.parse import quote as quote_path

import httpx

from .. import billing, config, defaults, execution, jobs, store
from . import artifact_io, media


def _base() -> str:
    if config.ark_key():
        return "https://ark.cn-beijing.volces.com/api/v3"
    return config.KEDAYA_BASE + "/api/v3"


def _key() -> str:
    return config.ark_key() or config.video_key()


def enabled() -> bool:
    return bool(_key())


def price_for(model: str | None = None) -> float:
    use_model = model or config.SEEDANCE_MODEL
    return config.SEEDANCE_MINI_PRICE if "mini" in use_model.lower() else config.SEEDANCE_PRICE


def status() -> dict:
    return {
        "enabled": enabled(),
        "base": _base(),
        "model": config.SEEDANCE_MODEL,
        "mini_model": config.SEEDANCE_MINI_MODEL,
        "resolution": config.SEEDANCE_RESOLUTION,
        "price_per_second": config.SEEDANCE_PRICE,
        "mini_price_per_second": config.SEEDANCE_MINI_PRICE,
        "using_ark": bool(config.ark_key()),
    }


def quote(duration: float, model: str | None = None) -> dict:
    """报价按实际提交的整数秒计算（与 create_job 一致）。"""
    use_model = model or config.SEEDANCE_MODEL
    seconds = submit_seconds(duration)
    price = price_for(use_model)
    if not math.isfinite(price) or round(price * seconds, 2) <= 0:
        raise ValueError("Seedance 需使用有效的付费报价，请检查模型价格配置")
    return {
        "model": use_model,
        "duration": seconds,
        "resolution": config.SEEDANCE_RESOLUTION,
        "price_per_second": price,
        "estimated_cost": round(price * seconds, 2),
        "currency": "CNY",
    }


def submit_seconds(duration: float) -> int:
    """Seedance 只接受整数秒；向上取整，交给后期裁到分镜时长。"""
    return int(math.ceil(float(duration) - 1e-6))


def binding() -> dict:
    header = os.getenv("SEEDANCE_IDEMPOTENCY_HEADER", "").strip()
    return {"base": _base(), "credential": "ark" if config.ark_key() else "kedaya",
            "idempotency_header": header if header.lower() in ("idempotency-key", "x-idempotency-key") else ""}


def _credential(connection: dict | None) -> str:
    if not connection:
        return _key()
    return config.ark_key() if connection["credential"] == "ark" else config.video_key()


def _headers(connection: dict | None = None) -> dict:
    return {"Authorization": "Bearer " + _credential(connection), "Content-Type": "application/json"}


def _image_part(path: Path, work: Path) -> dict | None:
    if not path.exists():
        return None
    small = work / f"ref_{path.stem}.jpg"
    r = media.scale_image(path, small, defaults.SEEDANCE_REF_MAX_SIDE, defaults.SEEDANCE_REF_JPEG_QUALITY)
    src = small if r.get("ok") and small.exists() else path
    mime = "image/jpeg" if src == small else ("image/png" if path.suffix.lower() == ".png" else "image/jpeg")
    data = base64.b64encode(src.read_bytes()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}


def create_job(prompt: str, duration: float, resolution: str | None = None, images: list[str] | None = None,
               model: str | None = None, project: dict | None = None, work: Path | None = None,
               order_id: str | None = None, connection: dict | None = None,
               reference_hashes: dict[str, str] | None = None) -> dict:
    if not (_credential(connection) if connection else enabled()):
        return {"ok": False, "error": "没有配置 Seedance 的 Key（在设置页填写 KEDAYA_VIDEO_KEY 或 ARK_API_KEY）"}
    seconds = submit_seconds(duration)
    if not defaults.SEEDANCE_MIN_SECONDS <= seconds <= defaults.SEEDANCE_MAX_SECONDS:
        return {"ok": False, "error": f"Seedance 只支持 {defaults.SEEDANCE_MIN_SECONDS}–{defaults.SEEDANCE_MAX_SECONDS} 秒，"
                                      f"这个镜头是 {duration} 秒，请在分镜里拆分或缩短"}
    content = [{"type": "text", "text": prompt}]
    used = []
    if images and project and work:
        for index, rel in enumerate(images):
            try:
                path = store.safe_path(project, rel)
                expected_hash = (reference_hashes or {}).get(rel)
                if expected_hash:
                    snapshot = work / f"seedance_ref_{index}{path.suffix}"
                    shutil.copyfile(path, snapshot)
                    if artifact_io.sha256_file(snapshot) != expected_hash:
                        return {"ok": False, "error": "参考图已更改，请重新报价后确认"}
                    path = snapshot
                part = _image_part(path, work)
            except (ValueError, OSError):
                part = None
            if not part:
                return {"ok": False, "error": "参考图已更改或不可读取，未提交付费请求"}
            content.append(part)
            used.append(rel)
    payload = {
        "model": model or config.SEEDANCE_MODEL,
        "content": content,
        "duration": seconds,
        "resolution": resolution or config.SEEDANCE_RESOLUTION,
    }
    base = connection["base"] if connection else _base()
    headers = _headers(connection)
    # 仅对明确支持此请求头的网关配置。每个订单的键在恢复时保持不变。
    idem_header = (connection or {}).get("idempotency_header") or ""
    if order_id and idem_header.lower() in ("idempotency-key", "x-idempotency-key"):
        headers[idem_header] = order_id
    jobs.check_cancel()
    retrying = bool(order_id and billing.can_retry_same_key(billing.get(order_id)))
    if order_id:
        billing.sending(order_id, retry_same_key=bool(idem_header and retrying))
    execution.emit("remote_submit", "向 Seedance 提交已批准订单", tool="seedance", order_id=order_id, seconds=seconds)
    try:
        with httpx.Client(timeout=90) as client:
            jobs.check_cancel()
            r = client.post(base + "/contents/generations/tasks", headers=headers, json=payload)
        if r.status_code not in (200, 201):
            try:
                msg = (r.json().get("error") or {}).get("message") or r.text[:500]
            except Exception:
                msg = r.text[:500]
            message = f"Seedance 提交失败 {r.status_code}：{msg}"
            if order_id:
                if not retrying and r.status_code in (400, 401, 403, 404, 422):
                    billing.rejected(order_id, message)
                else:
                    billing.uncertain(order_id, message)
            return {"ok": False, "error": message}
        data = r.json()
        task_id = data.get("id") or data.get("request_id") or data.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("Seedance 没有返回任务号")
    except jobs.Cancelled:
        if order_id:
            if retrying:
                billing.uncertain(order_id, "复用幂等键前任务已取消，原提交结果仍待核对")
            else:
                billing.rejected(order_id, "提交前已取消")
        raise
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
        message = f"Seedance 未确认提交回执：{exc}"
        if order_id:
            billing.uncertain(order_id, message)
        execution.emit("remote_unknown", "未收到可核对的提交回执，保留预算预占", tool="seedance", order_id=order_id)
        return {"ok": False, "error": message}
    if order_id:
        billing.accepted(order_id, task_id)
    execution.emit("remote_accepted", "Seedance 已接单", tool="seedance", order_id=order_id, external_id=task_id)
    return {"ok": True, "task_id": task_id, "images_used": used, "seconds": seconds}


def get_job(task_id: str, connection: dict | None = None) -> dict:
    try:
        with httpx.Client(timeout=60) as client:
            base = connection["base"] if connection else _base()
            r = client.get(base + f"/contents/generations/tasks/{quote_path(task_id, safe='')}", headers=_headers(connection))
        if r.status_code == 410:
            return {"ok": False, "status": "failed", "error": "任务已过期或源账号被移除"}
        if r.status_code != 200:
            return {"ok": False, "status": "error", "error": f"查询失败 {r.status_code}：{r.text[:300]}"}
        return {"ok": True, "data": r.json()}
    except Exception as exc:
        return {"ok": False, "status": "error", "error": f"查询连接失败：{exc}"}


def cancel_job(task_id: str, connection: dict | None = None) -> bool:
    try:
        with httpx.Client(timeout=20) as client:
            base = connection["base"] if connection else _base()
            response = client.delete(base + f"/contents/generations/tasks/{quote_path(task_id, safe='')}", headers=_headers(connection))
            return 200 <= response.status_code < 300
    except httpx.HTTPError:
        return False


def _status_of(data: dict) -> str:
    raw = str(data.get("status") or data.get("task_status") or data.get("state") or "").lower()
    if raw in {"succeeded", "success", "completed", "done"}:
        return "completed"
    if raw in {"cancelled", "canceled"}:
        return "cancelled"
    if raw in {"failed", "failure", "error", "expired"}:
        return "failed"
    return "running"


def _video_url(data: dict) -> str:
    content = data.get("content") or {}
    if isinstance(content, dict):
        for key in ("video_url", "url"):
            if content.get(key):
                return content[key]
    for key in ("video_url", "url", "output"):
        val = data.get(key)
        if isinstance(val, str) and val:
            return val
        if isinstance(val, dict) and val.get("url"):
            return val["url"]
    return ""


def wait_job(task_id: str, timeout: int = defaults.SEEDANCE_TIMEOUT, connection: dict | None = None) -> dict:
    ctx = jobs.current()
    start, interval, last = time.time(), 5.0, {}
    while time.time() - start < timeout:
        res = get_job(task_id, connection) if connection else get_job(task_id)
        if not res.get("ok"):
            if res.get("status") == "failed":
                return res
        else:
            last = res["data"]
            st = _status_of(last)
            if st == "completed":
                url = _video_url(last)
                if not url:
                    return {"ok": False, "remote_completed": True, "error": "任务完成但没有视频地址"}
                return {"ok": True, "url": url, "data": last}
            if st in {"failed", "cancelled"}:
                return {"ok": False, "status": st, "error": "供应商确认任务已取消" if st == "cancelled" else "供应商报告任务失败"}
        if ctx:
            ctx.sleep(interval)
        else:
            time.sleep(interval)
        interval = min(interval + 1.0, 15.0)
    return {"ok": False, "error": f"等待视频超时（{timeout} 秒），task_id={task_id}"}


def fetch(task_id: str, url: str, out_path: Path, connection: dict | None = None) -> dict:
    try:
        base = httpx.URL(connection["base"] if connection else _base())
        source = base.join(url)
        same_origin = (source.scheme, source.host, source.port) == (base.scheme, base.host, base.port)
        with httpx.Client(timeout=300, follow_redirects=True) as client:
            headers = {"Authorization": "Bearer " + _credential(connection)} if same_origin else {}
            artifact_io.download(client, str(source), out_path, "video", headers=headers, task_id=task_id)
        return {"ok": True, "path": str(out_path)}
    except jobs.Cancelled:
        raise
    except artifact_io.InvalidArtifact as exc:
        return {"ok": False, "error": f"Seedance 视频无效：{exc}"}
    except Exception as exc:
        return {"ok": False, "error": f"下载视频失败：{exc}"}


def generate(project: dict, item: dict, out_path: Path, work: Path, model: str | None = None,
             resolution: str | None = None) -> dict:
    images = [p for p in (item.get("first"), item.get("last")) if p]
    order_id = item.get("order_id")
    order = billing.get(order_id) if order_id else None
    connection = order["ref"].get("connection") if order else None
    execution = item.get("execution") or {}
    model = model or execution.get("model")
    resolution = resolution or execution.get("resolution")
    created = create_job(item.get("prompt", ""), float(item.get("duration") or 4), resolution=resolution,
                         images=images, model=model, project=project, work=work,
                         order_id=order_id, connection=connection,
                         reference_hashes={value["path"]: value["sha256"]
                                           for value in (execution.get("references") or {}).values()})
    if not created.get("ok"):
        return created
    task_id = created["task_id"]
    ctx = jobs.current()
    ref = billing.accepted(order_id, task_id) if order_id else {
        "type": "seedance", "task_id": task_id, "project_id": project["id"], "shot_id": item.get("id"),
    }
    if ctx:
        ctx.set_ref(**ref)
    got = continue_order(ctx, ref, out_path)
    got.update({"task_id": task_id, "mode": "Seedance", "seconds": created.get("seconds"),
                "cost": quote(item.get("duration") or 4, model)["estimated_cost"]})
    return got


def continue_order(ctx, ref: dict, out_path: Path) -> dict:
    task_id = ref["task_id"]
    order_id = ref.get("order_id")
    connection = ref.get("connection")
    options = {"connection": connection} if connection else {}
    remove = lambda: None  # noqa: E731
    fields = {"tool": "seedance", "order_id": order_id, "external_id": task_id}
    if ctx:
        def request_remote_cancel():
            acknowledged = cancel_job(task_id, **options)
            if acknowledged:
                observed = get_job(task_id, **options)
                if observed.get("ok") and _status_of(observed["data"]) == "cancelled":
                    execution.emit_for(ctx.id, "remote_stopped", "Seedance 确认作业已取消", remote_state="confirmed", **fields)
                    return
            execution.emit_for(ctx.id, "remote_unknown", "取消请求已发送，待供应商确认" if acknowledged
                               else "取消请求未收到确认，远端状态未知", remote_state="unknown", **fields)
        remove = ctx.on_cancel(request_remote_cancel)
    try:
        execution.emit("remote_wait", "等待 Seedance 确认订单状态", **fields)
        waited = wait_job(task_id, **options)
        if order_id and (waited.get("ok") or waited.get("remote_completed")):
            billing.remote_completed(order_id)
        elif order_id and waited.get("status") in {"failed", "cancelled"}:
            billing.uncertain(order_id, waited.get("error", "供应商任务失败，费用待核对"))
        if not waited.get("ok"):
            if waited.get("status") == "cancelled":
                execution.emit("remote_stopped", "Seedance 确认作业已取消", remote_state="confirmed", **fields)
            elif waited.get("status") == "failed":
                execution.emit("remote_failed", "Seedance 报告作业失败", **fields)
            elif not waited.get("remote_completed"):
                execution.emit("remote_unknown", "远端状态待确认，可沿原单号恢复", **fields)
            return waited
        execution.emit("download", "Seedance 已完成生成，开始下载并验证", **fields)
        return fetch(task_id, waited["url"], out_path, **options)
    finally:
        remove()
