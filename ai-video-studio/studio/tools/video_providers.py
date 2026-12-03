"""视频模型注册表 + 能力声明（Capabilities）。

检查、首尾帧阶段、提示词阶段、报价、批准文案都只读这里的声明，不再写死 Seedance。
"""

from dataclasses import asdict, dataclass, field
from pathlib import Path

from .. import config, defaults
from . import blender_video, code_render, comfyui_video, hybrid_video, minimax_video, video_seedance


@dataclass
class Capabilities:
    needs_first_frame: bool
    needs_last_frame: bool
    uses_prompt: bool
    duration_range: tuple = (0.5, 600.0)
    exact_duration: bool = True          # False：生成时长不受控，后期按分镜时长重采样
    cost_per_sec: float = 0.0
    needs_shot_mapping: bool = False     # Blender：每个镜头需要指定场景
    resolution_note: str = ""


@dataclass
class Provider:
    id: str
    name: str
    short: str
    desc: str
    kind: str
    caps: Capabilities
    generate: object = field(repr=False, default=None)

    def meta(self) -> dict:
        cost = self.caps.cost_per_sec
        return {
            "id": self.id, "name": self.name, "short": self.short, "desc": self.desc, "kind": self.kind,
            "cost_label": f"¥{cost:g}/秒" if cost else "¥0",
            "caps": {**asdict(self.caps), "duration_range": list(self.caps.duration_range)},
        }


def _seedance_caps() -> Capabilities:
    return Capabilities(True, False, True, (defaults.SEEDANCE_MIN_SECONDS, defaults.SEEDANCE_MAX_SECONDS), False,
                        video_seedance.price_for(config.SEEDANCE_MODEL), resolution_note=config.SEEDANCE_RESOLUTION)


def _comfy_note() -> str:
    s = config.comfyui_settings()
    return f"{s['width']}x{s['height']} @ {s['fps']}fps"


def _registry() -> dict[str, Provider]:
    comfy = config.comfyui_settings()
    comfy_max = comfyui_video.max_duration(comfy)
    return {
        "hybrid_c": Provider(
            "hybrid_c", "方案 C · 混合（H3 + Blender 2.5D）", "混合 C",
            "按分镜运镜自动路由：推近/拉远/俯仰镜头走 Blender 2.5D 推拉，其余走 H3 首尾帧。本地免费。",
            "local", Capabilities(True, False, True, (1.0, 60.0), False, resolution_note=_comfy_note()),
            hybrid_video.generate),
        "comfyui_local": Provider(
            "comfyui_local", "ComfyUI 本地（MiniMax H3）", "ComfyUI H3",
            f"本地 ComfyUI + MiniMax H3，免费；单镜头最长 {comfy_max:g} 秒，先按模型帧数生成再对齐时长。",
            "local", Capabilities(True, False, True, (1.0, comfy_max), False, resolution_note=_comfy_note()),
            comfyui_video.generate),
        "minimax_local": Provider(
            "minimax_local", "MiniMax H3 本地服务", "MiniMax 本地",
            "本机部署的 MiniMax H3 HTTP 服务。免费，需要本地服务在线。",
            "local", Capabilities(False, False, True, (1.0, 10.0), False, resolution_note="720p"),
            minimax_video.generate),
        "blender": Provider(
            "blender", "Blender 渲染（逐镜头场景）", "Blender",
            "每个镜头渲染你指定的 .blend 场景/相机，帧数 = 镜头时长 × fps。不读提示词；适合已建好模型的镜头。",
            "local", Capabilities(False, False, False, (0.5, 600.0), True, needs_shot_mapping=True,
                                  resolution_note=config.blender_settings().get("res", "")),
            blender_video.generate),
        "still_motion": Provider(
            "still_motion", "静帧动效（ffmpeg）", "静帧动效",
            "不调用 AI：首帧推拉/平移，有尾帧时交叉淡化。几秒出片，适合验证分镜节奏。",
            "code", Capabilities(True, False, False, (0.5, 600.0), True), code_render.generate),
        "seedance": Provider(
            "seedance", "Seedance 2.5 云端", "Seedance 2.5",
            f"云端生成，按秒计费（{config.SEEDANCE_RESOLUTION} 约 ¥{video_seedance.price_for():g}/秒），单镜头 1–15 秒；提交前报价并等你批准。",
            "cloud", _seedance_caps(), video_seedance.generate),
    }


ALIASES = {"codex_code": "still_motion"}


def normalize_id(provider_id: str | None) -> str | None:
    if not provider_id:
        return None
    return ALIASES.get(provider_id, provider_id)


def get(provider_id: str | None) -> Provider | None:
    return _registry().get(normalize_id(provider_id) or "")


def ids() -> list[str]:
    return list(_registry().keys())


def caps(provider_id: str | None) -> Capabilities | None:
    p = get(provider_id)
    return p.caps if p else None


def duration_range(provider: Provider, project: dict, shot: dict) -> tuple[float, float]:
    low, high = provider.caps.duration_range
    if provider.id == "hybrid_c" and hybrid_video.route_for(project, shot) == "h3":
        high = min(high, comfyui_video.max_duration(config.comfyui_settings()))
    return low, high


def status(provider_id: str) -> dict:
    pid = normalize_id(provider_id)
    if pid == "comfyui_local":
        st = comfyui_video.status()
        return {"available": bool(st.get("available")), "message": st.get("message", ""), "detail": st}
    if pid == "minimax_local":
        st = minimax_video.status()
        return {"available": bool(st.get("reachable")), "message": st.get("message", ""), "detail": st}
    if pid == "hybrid_c":
        st = hybrid_video.status()
        return {"available": bool(st.get("available")), "message": st.get("message", ""), "detail": st}
    if pid == "blender":
        st = blender_video.status()
        return {"available": bool(st.get("available")), "message": st.get("message", ""), "detail": st}
    if pid == "still_motion":
        st = code_render.status()
        return {"available": bool(st.get("available")), "message": st.get("message", ""), "detail": st}
    if pid == "seedance":
        st = video_seedance.status()
        return {"available": bool(st.get("enabled")), "message": "已配置" if st.get("enabled") else "未配置 Seedance Key",
                "detail": st}
    return {"available": False, "message": "未知视频模型"}


def status_all() -> list[dict]:
    rows = []
    for pid, p in _registry().items():
        st = status(pid)
        rows.append({**p.meta(), "available": st["available"], "status_message": st["message"], "detail": st.get("detail", {})})
    return rows


def quote(provider_id: str, items: list[dict]) -> dict:
    p = get(provider_id)
    rows, total = [], 0.0
    for item in items:
        if p and p.id == "seedance":
            q = video_seedance.quote(item["duration"])
            cost = q["estimated_cost"]
        else:
            cost = round((p.caps.cost_per_sec if p else 0) * float(item["duration"]), 2)
            q = {"model": p.name if p else provider_id, "duration": item["duration"], "estimated_cost": cost}
        total += cost
        rows.append({"id": item["id"], "duration": item["duration"], "cost": cost, "quote": q})
    return {
        "provider": p.id if p else provider_id,
        "provider_name": p.name if p else provider_id,
        "paid": bool(p and p.caps.cost_per_sec > 0),
        "total": round(total, 2),
        "currency": "CNY",
        "note": p.caps.resolution_note if p else "",
        "items": rows,
    }


def generate(provider_id: str, project: dict, item: dict, out_path: Path, work: Path) -> dict:
    p = get(provider_id)
    if not p:
        return {"ok": False, "error": f"未知视频模型：{provider_id}"}
    from .. import render_plan
    plan = item.get("execution")
    if plan:
        render_plan.verify_materials(project, plan)
    result = p.generate(project, item, out_path, work)
    if result.get("ok") and plan and provider_id in {"blender", "comfyui_local", "hybrid_c", "still_motion"}:
        render_plan.verify_materials(project, plan)
    result["provider"] = p.id
    return result
