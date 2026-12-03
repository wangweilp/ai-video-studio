"""The execution record used to quote, render and validate an individual shot."""
from pathlib import Path

from . import config, defaults, store
from .tools import artifact_io, blender_video, comfyui_video, hybrid_video, media, video_providers, video_seedance


def _file(path):
    return {"path": str(path), "sha256": artifact_io.digest(path)}


def build(project, item):
    provider = video_providers.normalize_id(project.get("video_provider"))
    plan = {"provider": provider, "engine": provider, "shot_id": item["id"],
            "duration": item["duration"], "movement_type": item.get("movement_type"),
            "references": {key: {"path": item[key], "sha256": artifact_io.digest(store.safe_path(project, item[key]))}
                           for key in ("first", "last") if item.get(key)}}
    if provider == "blender":
        try:
            plan.update(blender_video.execution_plan(project, item))
        except (ValueError, OSError) as exc:
            plan["blocker"] = str(exc)
    h3_settings = config.comfyui_settings() if provider in ("hybrid_c", "comfyui_local") else {}
    if provider == "hybrid_c":
        settings = config.hybrid_settings()
        preferred = hybrid_video.route_for(project, item, settings)
        explicit = (project.get("route_overrides") or {}).get(item["id"]) or settings.get("route", "auto")
        available = hybrid_video.status()
        engines = {"h3": available["h3_available"], "blender25d": available["blender_available"]}
        h3_limit = comfyui_video.max_duration(h3_settings)
        if item["duration"] > h3_limit:
            engines["h3"] = False
        other = "h3" if preferred == "blender25d" else "blender25d"
        route = preferred
        if not engines[preferred]:
            if explicit == "auto" and engines[other]:
                route = other
            elif preferred == "h3" and item["duration"] > h3_limit:
                plan["blocker"] = f"H3 目前最多 {h3_limit:g} 秒，请缩短镜头或修改路由"
            else:
                plan["blocker"] = f"{preferred} 不可用，请连接服务或修改镜头路由"
        plan.update(requested=explicit, preferred=preferred, engine=route,
                    fallback_order=[preferred, other] if explicit == "auto" else [preferred])
        if route == "blender25d":
            bs = config.blender_settings()
            depth = None
            if item.get("first") and settings.get("use_depth", True):
                candidate = store.safe_path(project, item["first"]).parent / "深度.png"
                if candidate.is_file():
                    depth = {"path": store.rel_of(project, candidate), "sha256": artifact_io.digest(candidate)}
            root = Path(bs["project"])
            spec = media.output_spec(project)
            plan.update(mode="深度视差" if depth else "平面推拉", depth=depth, output=spec,
                        actual_move=hybrid_video.BLENDER_MOVES.get(item.get("movement_type"), "push_in"),
                        project=bs["project"], exe=bs["exe"], builder=_file(root / "tools" / "make_25d_scene.py"),
                        renderer=_file(root / "tools" / "render_blend.py"), samples=defaults.BLENDER_25D_SAMPLES,
                        render_engine=defaults.BLENDER_25D_ENGINE, start=1, end=max(8, round(item["duration"] * spec["fps"])))
    if provider == "comfyui_local" or plan["engine"] == "h3":
        keys = ("base_url", "width", "height", "fps", "length_step", "length_offset", "min_length", "max_length")
        plan.update(mode="H3", h3={key: h3_settings[key] for key in keys}, workflow=_file(comfyui_video.WORKFLOW_FILE),
                    node_map=_file(comfyui_video.NODE_MAP_FILE))
        try:
            plan["frames"] = comfyui_video.frame_length(item["duration"], h3_settings)
        except comfyui_video.WorkflowError as exc:
            plan.setdefault("blocker", str(exc))
    if provider == "still_motion":
        plan.update(mode="静帧动效", output=media.output_spec(project))
    if provider == "seedance":
        plan.update(model=config.SEEDANCE_MODEL, resolution=config.SEEDANCE_RESOLUTION,
                    connection=video_seedance.binding(), submit_seconds=video_seedance.submit_seconds(item["duration"]))
    if provider == "minimax_local":
        plan.update(model=config.minimax_model(), base=config.minimax_base_url(), protocol=config.MINIMAX_PROTOCOL)
    return plan


def source(plan, prompt):
    return store.content_hash([prompt, {k: v for k, v in plan.items() if k != "blocker"}])


def verify_materials(project, plan):
    """Detect replacements while a quote was awaiting approval or a renderer was reading its files."""
    files = [(store.safe_path(project, ref["path"]), ref["sha256"]) for ref in plan["references"].values()]
    if plan.get("depth"):
        depth = plan["depth"]
        files.append((store.safe_path(project, depth["path"]), depth["sha256"]))
    for key in ("scene", "renderer", "builder", "node_map", "workflow"):
        if key in plan:
            ref = plan[key]
            files.append((Path(ref["path"]), ref["sha256"]))
    if "renderer_hash" in plan:
        files.append((Path(plan["project"]) / "tools" / "render_blend.py", plan["renderer_hash"]))
    for path, expected in files:
        if not expected or artifact_io.digest(path) != expected:
            raise ValueError(f"{plan['shot_id']} 使用的文件已变更或缺失：{path.name}，请重新报价")
    if plan.get("frames_dir"):
        count = plan["end"] - plan["start"] + 1
        _, _, frames = blender_video.frame_interval(Path(plan["frames_dir"]), plan["start"], count)
        digest = store.content_hash([(f.name, artifact_io.digest(f)) for f in frames])
        if digest != plan["sequence_hash"]:
            raise ValueError(f"{plan['shot_id']} 的帧序列已变更，请重新报价")
