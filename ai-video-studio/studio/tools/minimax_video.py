"""本地 MiniMax H3 服务适配器（OpenAI 兼容 /v1/videos 或原生 /v1/video_generation）。

- 在线判断只认健康端点（/health 或 /v1/models）且返回 JSON，不再“任意路径 <500 就算连上”。
- 轮询超时直接判失败，不去盲下 /content；下载走 .part + 校验（拒收 HTML/JSON 错误体）。
"""

import base64
import json
import mimetypes
import time
from pathlib import Path
from urllib.parse import urljoin

import httpx

from .. import config, defaults, jobs, store
from . import artifact_io

_CACHE = {"ts": 0.0, "data": None}


def _headers() -> dict:
    headers = {"Content-Type": "application/json"}
    if config.minimax_key():
        headers["Authorization"] = "Bearer " + config.minimax_key()
    return headers


def status(force: bool = False) -> dict:
    now = time.time()
    if not force and _CACHE["data"] and now - _CACHE["ts"] < 30:
        return dict(_CACHE["data"])
    base = config.minimax_base_url()
    data = {"enabled": bool(base), "reachable": False, "base": base, "model": config.minimax_model(),
            "protocol": config.MINIMAX_PROTOCOL, "message": "未配置本地地址", "models": []}
    if base:
        errors = []
        with httpx.Client(timeout=2, trust_env=False) as client:
            for path in ("/v1/models", "/health"):
                try:
                    r = client.get(base + path, headers=_headers())
                except Exception as exc:
                    errors.append(f"{path}: {exc.__class__.__name__}")
                    continue
                if r.status_code != 200:
                    errors.append(f"{path}: HTTP {r.status_code}")
                    continue
                try:
                    payload = r.json()
                except Exception:
                    errors.append(f"{path}: 返回的不是 JSON")
                    continue
                if path == "/v1/models":
                    models = payload.get("data") if isinstance(payload, dict) else None
                    if not isinstance(models, list):
                        errors.append("/v1/models: 格式不对")
                        continue
                    data["models"] = [m.get("id") for m in models if isinstance(m, dict) and m.get("id")]
                elif not (isinstance(payload, dict) and str(payload.get("status", "ok")).lower() in ("ok", "healthy", "ready")):
                    errors.append("/health: 状态不是 ok")
                    continue
                data["reachable"] = True
                data["message"] = f"已连接（{path}）"
                if data["models"] and data["model"] not in data["models"]:
                    data["message"] += f"，但没有找到模型 {data['model']}（可用：{', '.join(data['models'][:5])}）"
                    data["reachable"] = False
                break
        if not data["reachable"] and not data["message"].startswith("已连接"):
            data["message"] = "本地服务未连接或不是 MiniMax 服务：" + ("；".join(errors) or "连接失败")
    _CACHE.update({"ts": now, "data": data})
    return dict(data)


def _image_data_url(project: dict, rel: str) -> str | None:
    try:
        path = store.safe_path(project, rel)
        if not path.exists():
            return None
        mime = mimetypes.guess_type(path.name)[0] or "image/png"
        return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    except Exception:
        return None


def _poll(client: httpx.Client, url: str, params: dict | None, done_states: tuple, timeout: int) -> dict:
    ctx = jobs.current()
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        pause = min(5.0, remaining)
        if ctx:
            ctx.sleep(pause)
        else:
            time.sleep(pause)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            r = client.get(url, headers=_headers(), params=params, timeout=min(10.0, remaining))
            if r.status_code != 200 or time.monotonic() >= deadline:
                continue
            st = r.json()
        except Exception:
            continue
        if not isinstance(st, dict):
            continue
        state = str(st.get("status") or st.get("state") or "").lower()
        if state in done_states:
            return {"ok": True, "data": st}
        if state in ("failed", "error", "cancelled", "canceled", "expired"):
            return {"ok": False, "error": f"MiniMax 任务失败：{json.dumps(st, ensure_ascii=False)[:400]}"}
    return {"ok": False, "error": f"MiniMax 任务超时（{timeout} 秒），未下载任何文件"}


def _download(client: httpx.Client, base: str, url: str, out_path: Path, task_id: str) -> dict:
    full = httpx.URL(urljoin(base.rstrip("/") + "/", url if url.startswith("//") else url.lstrip("/")))
    endpoint = httpx.URL(base)
    headers = _headers() if (full.scheme, full.host, full.port) == (endpoint.scheme, endpoint.host, endpoint.port) else {}
    try:
        artifact_io.download(client, str(full), out_path, "video", headers=headers, task_id=task_id)
    except artifact_io.InvalidArtifact as exc:
        return {"ok": False, "error": f"MiniMax 视频无效：{exc}"}
    return {"ok": True, "path": str(out_path), "task_id": task_id}


def _finish(client: httpx.Client, base: str, protocol: str, task_id: str, out_path: Path) -> dict:
    if protocol == "openai":
        query_path, params = f"/v1/videos/{task_id}", None
    else:
        query_path, params = "/v1/query/video_generation", {"task_id": task_id}
    polled = _poll(client, query_path, params, ("completed", "succeeded", "success", "done"), defaults.MINIMAX_TIMEOUT)
    if not polled.get("ok"):
        return polled
    state = polled["data"]
    if protocol == "openai":
        content = state.get("content")
        content_url = content.get("video_url") if isinstance(content, dict) else None
        url = state.get("video_url") or state.get("url") or content_url or f"/v1/videos/{task_id}/content"
    else:
        url = state.get("download_url") or state.get("video_url")
        if state.get("file_id"):
            try:
                response = client.get("/v1/files/retrieve", headers=_headers(), params={"file_id": state["file_id"]})
                if response.status_code == 200:
                    data = response.json()
                    url = (data.get("file") or data).get("download_url") or url
            except (ValueError, AttributeError, httpx.HTTPError):
                pass
    if not isinstance(url, str) or not url:
        return {"ok": False, "error": "MiniMax 任务完成但没有下载地址"}
    return _download(client, base, url, out_path, task_id)


def _finish_new(client: httpx.Client, base: str, protocol: str, task_id: str, out_path: Path) -> dict:
    ctx = jobs.current()
    if ctx:
        ctx.set_ref(type="minimax_video", protocol=protocol, task_id=task_id, base=base)
    return _finish(client, base, protocol, task_id, out_path)


def resume_download(ref: dict, out_path: Path) -> dict:
    base = ref["base"]
    if base != config.minimax_base_url():
        return {"ok": False, "error": "MiniMax 服务地址已变化"}
    with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
        return _finish(client, base, ref["protocol"], ref["task_id"], out_path)


def _openai_protocol(base: str, prompt: str, duration: float, out_path: Path, image_url: str | None) -> dict | None:
    payload = {"model": config.minimax_model(), "prompt": prompt, "duration": int(round(duration)), "resolution": "720p"}
    if image_url:
        payload["first_frame_image"] = image_url
    with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
        try:
            r = client.post("/v1/videos", headers=_headers(), json=payload)
        except Exception as exc:
            return {"ok": False, "error": f"MiniMax 连接失败：{exc}"}
        if r.status_code in (404, 405):
            return None
        if r.status_code not in (200, 201):
            return {"ok": False, "error": f"MiniMax /v1/videos 返回 {r.status_code}：{r.text[:300]}"}
        data = r.json()
        task_id = data.get("id") or data.get("task_id")
        if not task_id:
            return {"ok": False, "error": "MiniMax 没有返回任务 ID"}
        return _finish_new(client, base, "openai", task_id, out_path)


def _native_protocol(base: str, prompt: str, duration: float, out_path: Path, image_url: str | None) -> dict | None:
    payload = {"model": config.minimax_model(), "prompt": prompt, "duration": int(round(duration)), "resolution": "720p"}
    if image_url:
        payload["first_frame_image"] = image_url
    with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
        try:
            r = client.post("/v1/video_generation", headers=_headers(), json=payload)
        except Exception as exc:
            return {"ok": False, "error": f"MiniMax 连接失败：{exc}"}
        if r.status_code in (404, 405):
            return None
        if r.status_code not in (200, 201):
            return {"ok": False, "error": f"MiniMax /v1/video_generation 返回 {r.status_code}：{r.text[:300]}"}
        task_id = r.json().get("task_id") or r.json().get("id")
        if not task_id:
            return {"ok": False, "error": "MiniMax 没有返回 task_id"}
        return _finish_new(client, base, "native", task_id, out_path)


def generate(project: dict, item: dict, out_path: Path, work: Path) -> dict:
    st = status(force=True)
    if not st.get("reachable"):
        return {"ok": False, "error": st.get("message") or "MiniMax 本地服务未连接"}
    base = st["base"]
    image_url = _image_data_url(project, item["first"]) if item.get("first") else None
    prompt = item.get("prompt", "")
    duration = float(item.get("duration") or 4)
    protocol = config.MINIMAX_PROTOCOL
    if protocol in ("auto", "openai"):
        result = _openai_protocol(base, prompt, duration, out_path, image_url)
        if result is not None:
            result["mode"] = "MiniMax 本地"
            return result
    if protocol in ("auto", "native", "minimax"):
        result = _native_protocol(base, prompt, duration, out_path, image_url)
        if result is not None:
            result["mode"] = "MiniMax 本地"
            return result
    return {"ok": False, "error": "MiniMax 接口协议不匹配。请在 .env 设置 MINIMAX_PROTOCOL=openai 或 native。"}
