"""SQLite-backed director workflow and stage validation."""

import hashlib
import json
import math
import re
import shutil
import uuid
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import quote as urlquote

from . import billing, config, defaults, delivery, execution, jobs, llm, prompts, render_plan, schema, store
from .tools import (
    artifact_io, blender_video, comfyui_video, hybrid_video, image_codex, media, minimax_video, transcribe,
    video_providers, video_seedance,
)

STAGES = [
    {"id": "story", "name": "剧情", "desc": "一句话主题 + 逐镜头故事"},
    {"id": "storyboard", "name": "分镜", "desc": "景别、机位、运镜、配色"},
    {"id": "style", "name": "画风与设定图", "desc": "画风、角色三视图、道具"},
    {"id": "keyframes", "name": "首尾帧", "desc": "按模型要求生成参考帧"},
    {"id": "video_prompts", "name": "视频提示词", "desc": "七段式逐秒提示词"},
    {"id": "videos", "name": "生成视频", "desc": "逐镜头报价、确认和生成"},
    {"id": "post", "name": "后期", "desc": "拼接、音轨、输出成片"},
    {"id": "review", "name": "成片复核", "desc": "抽帧 + 技术检测 + 导演意见"},
    {"id": "copy", "name": "文案", "desc": "标题、简介、话题标签"},
]
STAGE_IDS = [s["id"] for s in STAGES]
FINAL_PATH = "05_成片/成片_v1.mp4"
REVIEW_PATH = "05_成片/复核报告.md"
COPY_PATH = "06_脚本/文案.md"
BOARD_PATH = "01_剧情和分镜/分镜表.md"
SHEET_PATH = "05_成片/复核抽帧.jpg"
ARTIFACT_DEPS = {
    "story": (),
    "storyboard": ("story",),
    "style": ("storyboard",),
    "keyframes": ("storyboard", "style"),
    "video_prompts": ("storyboard", "keyframes"),
}


class NotReady(ValueError):
    def __init__(self, missing, message="当前阶段的前置条件尚未满足", *, requirements=None):
        self.missing = list(missing)
        self.requirements = requirements or []
        super().__init__(message)


class OverBudget(NotReady):
    def __init__(self, quote):
        self.quote = quote
        super().__init__(["请调整项目预算"], "生成费用与已花费合计超过预算")


class QuoteConflict(NotReady):
    def __init__(self, quote, message):
        self.quote = quote
        super().__init__([message], message)


def stage_info(stage_id):
    return next((s for s in STAGES if s["id"] == stage_id), {"id": stage_id, "name": stage_id, "desc": ""})


def _provider(project):
    return video_providers.get(project.get("video_provider"))


def _frame_keys(project):
    provider = _provider(project)
    if provider is None:
        return ()
    return tuple(key for key, required in (
        ("first", provider.caps.needs_first_frame), ("last", provider.caps.needs_last_frame),
    ) if required)


def _source(project, kind):
    hashes = [store.artifact_hash(project, k) for k in ARTIFACT_DEPS[kind]]
    if kind == "keyframes":
        hashes.append(list(_frame_keys(project)))
    if kind == "video_prompts" and _provider(project):
        hashes.append(_provider(project).caps.uses_prompt)
    return hashes[0] if len(hashes) == 1 else store.content_hash(hashes)


def _put(project, kind, data, rerun=False):
    data = {**data, "source_hash": _source(project, kind)}
    if rerun:
        data["generation"] = uuid.uuid4().hex
    digest = store.put_artifact(project, kind, data)
    execution.emit("artifact_committed", "产物已写入项目", artifact_kind=kind, artifact_hash=digest,
                   artifact_version=store.artifact_versions(project, kind)[0]["version"])


def _artifacts(project):
    return {kind: store.get_artifact(project, kind) for kind in ARTIFACT_DEPS}


def _artifact_stale(project, artifacts):
    stale = set()
    for kind, upstream in ARTIFACT_DEPS.items():
        data = artifacts[kind]
        if data is None and upstream:
            history = store.artifact_versions(project, kind)
            if history and history[0]["cleared"] and any(not version["cleared"] for version in history[1:]):
                stale.add(kind)
        elif data and upstream and (
            data.get("source_hash") != _source(project, kind)
            or any(not artifacts[k] or k in stale for k in upstream)
        ):
            stale.add(kind)
    return stale


def _shots(project):
    return store.get_artifact(project, "shots") or (store.get_artifact(project, "storyboard") or {}).get("shots", [])


def clean_name(value, fallback="镜头"):
    return store.safe_folder_name(re.sub(r"\s+", "", str(value or ""))[:40] or fallback)


def shot_folder(shot):
    old = shot.get("folder")
    if old and old not in (".", "..") and not store.INVALID_CHARS.search(old):
        return old
    return f"{shot['id']}_{clean_name(shot.get('scene'), '场景')}"


def _clip_path(project, item):
    folder = f"03_视频/{item['folder']}"
    expected = store.safe_path(project, f"{folder}/视频_{item['id']}.mp4")
    if expected.is_file() or not item.get("legacy_folder"):
        return expected
    for path in sorted(expected.parent.glob("*.mp4")):
        meta = artifact_io.read_meta(path) or {}
        if meta.get("shot_id") == item["id"]:
            return path
    return expected


def _chat(project, role, content, kind="text", **extra):
    store.append_chat(project, role, content, kind, **extra)


def _directions(project, stage, prompt, validate=None, answer=None):
    if answer and stage != "story":
        prompt += f"\n\n用户对上一个问题的回答：{answer}"
    for attempt in range(2):
        execution.emit("director_request", "准备导演请求", stage=stage, retry_number=attempt + 1,
                       prompt_hash=hashlib.sha256(prompt.encode()).hexdigest(),
                       template_hash=artifact_io.digest(Path(prompts.__file__)),
                       revision=store.get(project["id"])["rev"], requested_provider=llm._provider_of(project))
        result = llm.call_json(store.get(project["id"]), prompt, stage)
        if not result.get("ok"):
            raise ValueError(result.get("error") or "导演没有返回结果")
        data = result.get("data")
        try:
            if not isinstance(data, dict):
                raise schema.SchemaError("需要返回 JSON 对象")
            if str(data.get("status", "")).lower() == "question":
                question = data.get("question")
                execution.emit("validation", "导演请求补充信息", stage=stage)
                return {"status": "question", "question": question if isinstance(question, str) and question.strip()
                        else "请补充缺少的信息。"}
            if validate is not None:
                data, notes = validate(data)
                for note in notes:
                    _chat(project, "system", note, "schema")
            execution.emit("validation", "导演输出通过结构校验", stage=stage, ok=True)
            return data
        except schema.SchemaError as exc:
            store.log_event(project, "schema_error", "导演输出未通过结构校验", stage=stage, attempt=attempt + 1)
            execution.emit("validation", "导演输出未通过结构校验", stage=stage, retry_number=attempt + 1, ok=False)
            if attempt:
                raise
            execution.emit("retry", "准备修正请求", stage=stage)
            prompt = prompts.schema_retry(prompt, str(exc))


def _normalized(project, data):
    shots, notes = schema.normalize_shots(data.get("shots"), project.get("duration"))
    old = {s["id"]: s for s in _shots(project)}
    time_start = 0.0
    for shot in shots:
        shot.pop("folder", None)
        if old.get(shot["id"], {}).get("folder"):
            shot["folder"] = old[shot["id"]]["folder"]
        shot["time_start"] = time_start
        time_start += shot["duration"]
    return {**data, "shots": shots}, notes


def _remapped(data, shots, fields):
    if not isinstance(data.get("shots"), list):
        raise schema.SchemaError("需要返回镜头列表")
    entries, notes = schema.remap_ids(data["shots"], [s["id"] for s in shots])
    for entry in entries:
        for field in fields:
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                raise schema.SchemaError(f"{entry['id']} 缺少 {field}")
        refs = entry.get("refs")
        if isinstance(refs, str):
            entry["refs"] = [refs]
        elif refs and (not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs)):
            raise schema.SchemaError(f"{entry['id']} 的参考图应为名称列表")
    return {"shots": entries}, notes


def _result(status="done", **data):
    return {"status": status, **data}


def _question(data):
    return _result("question", question=data["question"])


def _current(project, kind):
    artifacts = _artifacts(project)
    return artifacts[kind] if kind not in _artifact_stale(project, artifacts) else None


def _job_dir(project, ctx, suffix=""):
    return store.work_dir(project, f"{ctx.id}{suffix}")


def _media_ok(result, message):
    if not result.get("ok"):
        raise ValueError(f"{message}：{result.get('error') or '处理失败'}")
    return result


def _duration_issues(project, shots=None):
    provider = _provider(project)
    if not provider:
        return []
    issues = []
    for shot in _shots(project) if shots is None else shots:
        low, high = video_providers.duration_range(provider, project, shot)
        if not low <= float(shot["duration"]) <= high:
            issues.append({"id": shot["id"], "duration": shot["duration"], "min": low, "max": high})
    return issues


def _save_board(project, data, rerun=False):
    with store.tx():
        _put(project, "storyboard", data, rerun)
        store.put_artifact(project, "shots", data["shots"])


def stage_story(ctx, project, *, answer=None, approve=False, skip_images=False, rerun=False):
    if _current(project, "story") and not (rerun or answer):
        return _result()
    def validate(data):
        if not isinstance(data.get("story"), str) or not data["story"].strip():
            raise schema.SchemaError("缺少故事正文")
        return _normalized(project, data)
    data = _directions(project, "story", prompts.story_prompt(project, answer), validate)
    if data.get("status") == "question":
        return _question(data)
    _put(project, "story", data, rerun)
    _chat(project, "director", f"剧情定稿，共 {len(data['shots'])} 个镜头。\n\n{data.get('one_line', '')}", "artifact")
    return _result(shots=len(data["shots"]))


def stage_storyboard(ctx, project, *, answer=None, approve=False, skip_images=False, rerun=False):
    data = _current(project, "storyboard")
    if not data or rerun or answer:
        story = store.get_artifact(project, "story")
        data = _directions(project, "storyboard", prompts.storyboard_prompt(project, story),
                           lambda value: _normalized(project, value), answer)
        if data.get("status") == "question":
            return _question(data)
        _save_board(project, data, rerun)
        _chat(project, "director", f"分镜完成，共 {len(data['shots'])} 个镜头。", "artifact")
    issues = _duration_issues(project, data["shots"])
    return _result("duration", shots=issues) if issues else _result(shots=len(data["shots"]))


def _image_work(ctx, project, task_ids, skip_images):
    pending = []
    if not skip_images:
        for i, tid in enumerate(task_ids, 1):
            ctx.check_cancel()
            task = image_codex.get_task(project, tid)
            if task and not image_codex.task_ready(project, task):
                if image_codex.codex_status().get("exists"):
                    image_codex.generate_task(project, tid)
                else:
                    image_codex.write_manual_hint(project, task)
                task = image_codex.get_task(project, tid)
            if not task or not image_codex.task_ready(project, task):
                pending.append(tid)
            ctx.progress(i / len(task_ids), f"图片 {i}/{len(task_ids)}")
    if pending:
        _chat(project, "system", f"{len(pending)} 张图片等待生成，可在「图片队列」上传。", "images")
        return _result("images", task_ids=pending)
    return _result(tasks=len(task_ids))


def _validate_style(data):
    prompt = data.get("style_prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise schema.SchemaError("缺少画风描述")
    for key, label in (("characters", "角色"), ("props", "道具")):
        entries = data.get(key) or []
        if not isinstance(entries, list) or any(
            not isinstance(entry, dict) or any(not isinstance(entry.get(field), str) or not entry[field].strip()
                                               for field in ("name", "prompt"))
            for entry in entries
        ):
            raise schema.SchemaError(f"{label}设定应为带名称和提示词的列表")
    return data, []


def stage_style(ctx, project, *, answer=None, approve=False, skip_images=False, rerun=False):
    style = _current(project, "style")
    if not style or rerun or answer:
        board = store.get_artifact(project, "storyboard")
        style = _directions(project, "style", prompts.style_prompt(project, board), _validate_style, answer)
        if style.get("status") == "question":
            return _question(style)
        task_ids = []
        for field, bucket, label, name_suffix in (
            ("characters", "人物", "人物", "_三视图"), ("props", "道具", "道具", ""),
        ):
            for i, item in enumerate(style.get(field) or [], 1):
                name = clean_name(item.get("name"), label)
                rel = f"02_图片/{bucket}/{label}_{i:02d}_{name}{name_suffix}.png"
                prompt = f"{style.get('style_prompt', '')}\n\n{item.get('prompt', '')}\n纯色背景。"
                task = image_codex.create_task(project, rel, prompt, kind="character" if field == "characters" else "prop",
                                               rerun=rerun)
                task_ids.append(task["id"])
        style = {**style, "task_ids": task_ids, "images_skipped": skip_images}
        _put(project, "style", style, rerun)
        md = f"# 画风与设定\n\n{style.get('style_prompt', '')}\n\n"
        for item in (style.get("characters") or []) + (style.get("props") or []):
            md += f"## {item.get('name', '')}\n\n{item.get('prompt', '')}\n\n"
        store.write_text(project, "02_图片/设定说明.md", md)
    elif skip_images and not style.get("images_skipped"):
        style = {**style, "images_skipped": True}
        _put(project, "style", style)
    return _image_work(ctx, project, style.get("task_ids", []), skip_images or style.get("images_skipped"))


def _frame_path(shot, key):
    label = "首帧" if key == "first" else "尾帧"
    return f"03_视频/{shot_folder(shot)}/参考图/{label}.png"


def stage_keyframes(ctx, project, *, answer=None, approve=False, skip_images=False, rerun=False):
    if not _provider(project):
        return _result("provider", options=video_providers.ids())
    issues = _duration_issues(project)
    if issues:
        return _result("duration", shots=issues)
    frame_keys = _frame_keys(project)
    current = _current(project, "keyframes")
    if not frame_keys:
        if not current or rerun:
            _put(project, "keyframes", {"shots": [], "task_ids": [], "not_required": True}, rerun)
            _chat(project, "system", "本模型不需要首尾帧。", "artifact")
        return _result()
    if not current or rerun or answer:
        board = store.get_artifact(project, "storyboard")
        style = store.get_artifact(project, "style")
        shots = _shots(project)
        fields = tuple(f"{key}_prompt" for key in frame_keys)
        current = _directions(project, "keyframes", prompts.keyframes_prompt(project, board, style),
                              lambda data: _remapped(data, shots, fields), answer)
        if current.get("status") == "question":
            return _question(current)
        style_ids = set(style.get("task_ids", []))
        style_tasks = [t for t in store.load_image_tasks(project)
                       if t["id"] in style_ids and image_codex.task_ready(project, t)]
        task_ids = []
        for shot, entry in zip(shots, current["shots"]):
            names = entry.get("refs") or []
            refs = [t["target"] for t in style_tasks if any(
                str(name) in t["target"] or Path(t["target"]).name in str(name) for name in names
            )] or [t["target"] for t in style_tasks]
            for key in frame_keys:
                task = image_codex.create_task(project, _frame_path(shot, key), entry[f"{key}_prompt"], refs=refs,
                                               kind=f"keyframe_{key}", shot_id=shot["id"], rerun=rerun)
                task_ids.append(task["id"])
        current = {**current, "task_ids": task_ids, "images_skipped": skip_images}
        _put(project, "keyframes", current, rerun)
    elif skip_images and not current.get("images_skipped"):
        current = {**current, "images_skipped": True}
        _put(project, "keyframes", current)
    return _image_work(ctx, project, current.get("task_ids", []), skip_images or current.get("images_skipped"))


def stage_video_prompts(ctx, project, *, answer=None, approve=False, skip_images=False, rerun=False):
    if _current(project, "video_prompts") and not (rerun or answer):
        return _result()
    board = store.get_artifact(project, "storyboard")
    frames = store.get_artifact(project, "keyframes")
    provider = _provider(project)
    shots = _shots(project)
    if not provider:
        return _result("provider", options=video_providers.ids())
    if provider.caps.uses_prompt:
        data = _directions(project, "video_prompts", prompts.video_prompts_prompt(project, board, frames),
                           lambda value: _remapped(value, shots, ("prompt",)), answer)
        if data.get("status") == "question":
            return _question(data)
    else:
        data = {"shots": [{"id": s["id"], "prompt": s.get("prompt") or s.get("summary") or ""} for s in shots]}
    _put(project, "video_prompts", data, rerun)
    _chat(project, "director", f"视频提示词已就位，共 {len(shots)} 个镜头。", "artifact")
    return _result(shots=len(shots))


def _video_items(project):
    prompts_by_id = {p["id"]: p for p in (store.get_artifact(project, "video_prompts") or {}).get("shots", [])}
    frame_data = store.get_artifact(project, "keyframes")
    allowed_ids = frame_data.get("task_ids") if frame_data is not None else []
    allowed = set(allowed_ids) if allowed_ids is not None else None
    tasks = {t["target"]: t for t in store.load_image_tasks(project) if allowed is None or t["id"] in allowed}
    items = []
    for shot in _shots(project):
        item = {
            "id": shot["id"], "folder": shot_folder(shot), "legacy_folder": bool(shot.get("folder")),
            "duration": float(shot["duration"]),
            "prompt": shot.get("prompt") or prompts_by_id.get(shot["id"], {}).get("prompt", ""),
            "movement_type": shot.get("movement_type") or schema.movement_type(shot.get("movement", "")),
        }
        for key in ("first", "last"):
            target = _frame_path(shot, key)
            task = tasks.get(target)
            item[key] = target if task and image_codex.task_ready(project, task) else None
            if item[key]:
                path = store.safe_path(project, target)
                meta = artifact_io.read_meta(path) or {}
                item.setdefault("reference_jobs", {})[key] = {"path": target, "sha256": _file_hash(path),
                                                              "task_id": task["id"], "job_id": meta.get("job_id")}
        item["execution"] = render_plan.build(project, item)
        items.append(item)
    return items


_file_hash = artifact_io.digest


def _video_source(project, item):
    return render_plan.source(item.get("execution") or render_plan.build(project, item), item.get("prompt"))


def _current_file(path, expected, kind="video"):
    meta = artifact_io.read_meta(path) or {}
    source = expected
    if meta.get("source_hash") == "legacy" and meta.get("matches_plan") is not False and meta.get("legacy_input_hash") == expected:
        source = "legacy"
    return (artifact_io.is_current(path, source, kind)
            and meta.get("sha256") == _file_hash(path))


def _video_rows(project, items, upstream_stale=False):
    rows = []
    for item in items:
        path = _clip_path(project, item)
        source = _video_source(project, item)
        current = not upstream_stale and _current_file(path, source)
        rows.append((item, path, source, current))
    return rows


def preview_videos(project):
    invalid = bool(_artifact_stale(project, _artifacts(project)) & {"storyboard", "keyframes", "video_prompts"})
    return [{"id": item["id"], "path": store.rel_of(project, path) if path.is_file() else None,
             "stale": path.is_file() and not current, "missing": not path.is_file()}
            for item, path, _, current in _video_rows(project, _video_items(project), invalid)]


def _quote(project, rerun=False, rows=None):
    provider = _provider(project)
    if not provider:
        raise NotReady(["请选择视频模型"])
    if rows is None:
        rows = _video_rows(project, _video_items(project))
    pending = [(item, source) for item, _, source, current in rows if rerun or not current]
    quote = video_providers.quote(provider.id, [item for item, _ in pending])
    totals = billing.balance(project)
    unknown, recover = billing.outstanding(project["id"], {item["id"] for item, _ in pending}) if quote["paid"] else ([], [])
    for line, (item, _) in zip(quote["items"], pending):
        line["execution"] = item.get("execution") or {}
    quote.update({**totals, "budget_mode": totals["mode"], "over_budget": not billing.can_afford(totals, quote["total"]),
                  "unresolved_order_ids": unknown, "recovery_order_ids": recover})
    quote["input_hash"] = store.content_hash([(item["id"], source) for item, source in pending])
    quote["quote_id"] = store.content_hash({
        "project": project["id"], "provider": quote["provider"], "input_hash": quote["input_hash"],
        "amounts": [(line["id"], billing.cents(line["cost"])) for line in quote["items"]],
        "unknown": unknown, "recovery": recover,
        "published": [(item["id"], (artifact_io.read_meta(path) or {}).get("charge_id"))
                      for item, path, _, current in rows if rerun or not current],
    })
    return quote


def _validate_approval(quote, quote_id, accept_unresolved=False):
    if quote["recovery_order_ids"]:
        raise QuoteConflict(quote, "已有远端任务，请恢复原订单")
    if quote["over_budget"]:
        raise OverBudget(quote)
    if quote_id != quote["quote_id"]:
        raise QuoteConflict(quote, "报价已变化，请重新获取报价")
    if quote["unresolved_order_ids"] and (not accept_unresolved or not quote_id):
        raise QuoteConflict(quote, "前一次提交结果待核对，请单独确认再次付费")


def check_approval(project, quote_id=None, accept_unresolved=False):
    pending = project.get("pending") or {}
    if project.get("stage") != "videos" or pending.get("type") not in ("approval", "over_budget"):
        raise NotReady(["请先运行生成视频阶段获取报价"])
    rerun = bool(pending.get("rerun"))
    check_run(project, "videos", rerun=rerun)
    quote = _quote(project, rerun)
    previous = pending.get("quote") or {}
    _validate_approval(quote, quote_id or previous.get("quote_id"), bool(quote_id and accept_unresolved))
    return quote


def _generation_missing(project, items):
    provider = _provider(project)
    if not provider:
        return ["请选择视频模型"]
    missing = []
    for item in items:
        for key in _frame_keys(project):
            if not item[key]:
                missing.append(f"{item['id']} 缺少{'首帧' if key == 'first' else '尾帧'}")
        if item.get("execution"):
            error = item["execution"].get("blocker")
            if error:
                missing.append(f"{item['id']}：{error}")
    return missing


def _record_video_cost(pid, charge_id, cost):
    if not cost:
        return
    with store.project_lock(pid), store.tx():
        recorded = list(_project(pid).get("video_charge_ids") or [])
        if charge_id in recorded:
            return
        store.increment(pid, "video_spent", cost)
        store.patch(pid, video_charge_ids=[*recorded, charge_id])


def _archive_output(ctx, project, path):
    ctx.check_cancel()
    if path.is_file():
        relative = store.rel_of(project, path)
        store.move_to_history(project, relative, keep=None if relative == FINAL_PATH else 5, snapshot=True)


def _publish_video(ctx, project, item, out, tmp, work, source, charge_id, cost, order_id=None, result=None):
    if not _provider(project).caps.exact_duration:
        conformed = artifact_io.part_path(work / "定长.mp4")
        _media_ok(media.conform_duration(tmp, conformed, item["duration"], media.output_spec(project)["fps"]),
                  f"{item['id']} 对齐时长失败")
        tmp = conformed
    render_record = dict(item.get("execution") or {})
    if result and result.get("render_actual"):
        render_record["render_actual"] = result["render_actual"]
    lineage = {"storyboard_hash": store.artifact_hash(project, "storyboard"), "shots_hash": store.artifact_hash(project, "shots"),
               "prompt_hash": hashlib.sha256(str(item.get("prompt") or "").encode()).hexdigest(),
               "reference_jobs": item.get("reference_jobs", {})}
    execution_path = store.rel_of(project, out)
    execution.emit("validation", "校验镜头视频", shot_id=item["id"], order_id=order_id)
    meta = artifact_io.finalize(tmp, out, "video", item["duration"], source_hash=source,
                         before_replace=lambda: _archive_output(ctx, project, out),
                         charge_id=charge_id, order_id=order_id, shot_id=item["id"],
                         execution=render_record, job_id=ctx.id, lineage=lineage)
    if order_id:
        billing.delivered(order_id)
    else:
        _record_video_cost(project["id"], charge_id, cost)
    ctx.clear_ref()
    execution.emit("artifact_committed", "镜头视频已校验并发布", shot_id=item["id"], order_id=order_id,
                   output_path=execution_path, artifact_hash=meta["sha256"], input_version=source)
    return execution_path


def stage_videos(ctx, project, *, answer=None, approve=False, skip_images=False, rerun=False):
    provider = _provider(project)
    if not provider:
        return _result("provider", options=video_providers.ids())
    issues = _duration_issues(project)
    if issues:
        return _result("duration", shots=issues)
    items = _video_items(project)
    rows = _video_rows(project, items)
    quote = _quote(project, rerun, rows)
    if not quote["items"]:
        return _result(spent=0)
    if quote["over_budget"]:
        return _result("over_budget", quote=quote, rerun=rerun)
    approved = project.get("_approved_quote") or {}
    if not approve or approved.get("quote_id") != quote["quote_id"]:
        return _result("approval", quote=quote, rerun=rerun)
    pending = [(item, out, source) for item, out, source, current in rows if rerun or not current]
    return _generate_video_rows(ctx, project, pending, quote)


def _generate_video_rows(ctx, project, pending, quote, *, regenerate=False):
    provider = _provider(project)
    frames_only = provider.id == "blender" and all((item.get("execution") or {}).get("engine") == "frames"
                                                    for item, _, _ in pending)
    if not frames_only:
        status = video_providers.status(provider.id)
        if not status.get("available"):
            raise ValueError(f"{provider.name} 当前不可用：{status.get('message', '')}")
    costs = {line["id"]: line["cost"] for line in quote["items"]}
    connection = video_seedance.binding() if provider.id == "seedance" else None
    ctx.check_cancel()
    order_ids = billing.reserve(project["id"], ctx.id, [
        {"id": item["id"], "provider": provider.id, "source": source, "cost": costs[item["id"]],
         "ref": {"type": provider.id, "connection": (item.get("execution") or {}).get("connection") or connection,
                 "execution": item.get("execution") or {},
                 "regenerate": regenerate, "duration": item["duration"], "output": store.rel_of(project, out)}}
        for item, out, source in pending if provider.id == "seedance" or costs[item["id"]] > 0
    ])
    if order_ids:
        execution.emit("approval", "本次镜头报价已获批准，预算已预占", tool=provider.id,
                       input_version=quote.get("input_hash"), cost=quote["total"], stage="videos")
    spent = 0.0
    paths = []
    for i, (item, out, source) in enumerate(pending, 1):
        ctx.check_cancel()
        ctx.message(f"镜头 {i}/{len(pending)}")
        work = _job_dir(project, ctx, f"_{item['id']}")
        try:
            tmp = artifact_io.part_path(work / "片段.mp4")
            cost = costs[item["id"]]
            order_id = order_ids.get(item["id"])
            charge_id = order_id or f"{ctx.id}:{item['id']}"
            ctx.set_ref(project_id=project["id"], shot_id=item["id"], source_hash=source, cost=cost,
                        charge_id=charge_id, order_id=order_id, regenerate=regenerate, execution=item.get("execution"))
            execution.emit("shot_started", "准备镜头生成", shot_id=item["id"], tool=provider.id,
                           input_version=source, order_id=order_id, revision=project["rev"],
                           inputs=[{"role": role, **ref} for role, ref in item.get("reference_jobs", {}).items()])
            result = _media_ok(video_providers.generate(provider.id, project, {**item, "order_id": order_id}, tmp, work),
                               f"{item['id']} 生成失败")
            path = _publish_video(ctx, project, item, out, tmp, work, source, charge_id, cost, order_id, result)
            paths.append(path)
            spent += cost
            _chat(project, "system", f"{item['id']} 已生成：{path}", "artifact")
        finally:
            shutil.rmtree(work, ignore_errors=True)
        ctx.progress(i / len(pending), f"镜头 {i}/{len(pending)}")
    return _result(spent=round(spent, 2), provider=provider.id, paths=paths)


def quote_shot(project, shot_id):
    row = next((row for row in _video_rows(project, _video_items(project)) if row[0]["id"] == shot_id), None)
    if row is None:
        raise store.NotFound("镜头不存在")
    check = stage_checks(project)["video_prompts"]
    if not check["ok"]:
        raise NotReady(_missing(check, "video_prompts"))
    missing = _generation_missing(project, [row[0]])
    issues = [issue for issue in _duration_issues(project) if issue["id"] == shot_id]
    if issues:
        missing.append(f"{shot_id} 时长超出当前模型的范围")
    if missing:
        raise NotReady(missing)
    return _quote(project, True, [row]), row


def check_shot_approval(project, shot_id, quote_id, accept_unresolved=False):
    quote, row = quote_shot(project, shot_id)
    _validate_approval(quote, quote_id, accept_unresolved)
    return quote, row


def _return_to_video_or_post(pid):
    project = _project(pid)
    next_stage = "post" if stage_checks(project)["videos"]["ok"] else "videos"
    return store.patch(pid, stage=next_stage, stage_status="ready", pending=None)


def regenerate_shot(ctx, pid, shot_id, quote_id, accept_unresolved=False):
    project = _project(pid)
    quote, row = check_shot_approval(project, shot_id, quote_id, accept_unresolved)
    result = _generate_video_rows(ctx, project, [row[:3]], quote, regenerate=True)
    _return_to_video_or_post(pid)
    store.log_event(project, "shot_regenerated", f"{shot_id} 已重新生成", shot_id=shot_id)
    return {"ok": True, "path": result["paths"][0], "spent": result["spent"]}

def _audio_tracks(project):
    tracks = []
    for key in ("voiceover", "music", "sfx"):
        rel = project.get(key)
        path = store.safe_path(project, rel) if rel else None
        tracks.append(path if path and path.is_file() else None)
    return tracks


def _output_source(project, rows):
    return store.content_hash({
        "clips": [{"hash": _file_hash(path), "seconds": item["duration"], "source": source,
                   "revision": (artifact_io.read_meta(path) or {}).get("charge_id")}
                  for item, path, source, _ in rows],
        "audio": [(project.get(k), _file_hash(p)) for k, p in zip(("voiceover", "music", "sfx"), _audio_tracks(project))],
        "spec": media.output_spec(project),
        "mix": project.get("mix") or {},
        "av_policy": project.get("av_policy") or defaults.DEFAULT_AV_POLICY,
    })


def stage_post(ctx, project, *, answer=None, approve=False, skip_images=False, rerun=False):
    items = _video_items(project)
    rows = _video_rows(project, items)
    missing = [item["id"] for item, _, _, current in rows if not current]
    if missing or not rows:
        raise NotReady(missing or ["分镜中没有镜头"], "后期需要所有当前有效的视频片段")
    output = store.safe_path(project, FINAL_PATH)
    source = _output_source(project, rows)
    if not rerun and _current_file(output, source):
        return _result(path=FINAL_PATH)

    voice, music, sfx = _audio_tracks(project)
    planned = sum(item["duration"] for item in items)
    voice_duration = media.duration(voice) if voice else 0
    diff = voice_duration - planned
    policy = project.get("av_policy") or defaults.DEFAULT_AV_POLICY
    if diff > 0.3 and policy not in ("extend", "truncate"):
        return _result("av_mismatch", diff=round(diff, 3), voice_duration=voice_duration, video_duration=planned)
    extension = diff if diff > 0 and policy == "extend" else 0
    total = planned + extension
    spec = media.output_spec(project)
    work = _job_dir(project, ctx)
    cache = store.safe_path(project, ".studio/norm")
    try:
        clip_inputs = [{"shot_id": item["id"], "path": store.rel_of(project, path), "sha256": _file_hash(path),
                        "job_id": (artifact_io.read_meta(path) or {}).get("job_id")} for item, path, _, _ in rows]
        execution.emit("post_started", "校对成片输入", tool="ffmpeg", stage="post", input_version=source,
                       inputs=clip_inputs)
        clips = []
        for i, (item, path, _, _) in enumerate(rows, 1):
            target = item["duration"] + (extension if i == len(rows) else 0)
            execution.emit("normalize", "标准化镜头片段", tool="ffmpeg", shot_id=item["id"])
            result = _media_ok(media.normalize_clip(path, spec, cache, target_duration=target), "片段标准化失败")
            clips.append(result["path"])
            ctx.progress(0.75 * i / len(rows), f"标准化片段 {i}/{len(rows)}")
        joined = artifact_io.part_path(work / "拼接.mp4")
        execution.emit("concat", "拼接镜头与时间线", tool="ffmpeg")
        _media_ok(media.concat_normalized(clips, joined, total=total), "视频拼接失败")
        tmp = joined
        if any((voice, music, sfx)):
            execution.emit("mix", "合成项目音轨", tool="ffmpeg")
            mixed = work / "混音.m4a"
            _media_ok(media.mix_audio(voice, music, sfx, mixed, total, project.get("mix")), "音轨混合失败")
            tmp = artifact_io.part_path(work / "成片.mp4")
            _media_ok(media.mux_audio(joined, mixed, tmp, total), "音画合并失败")
        execution.emit("validation", "校验成片时长与媒体内容", stage="post")
        final_meta = artifact_io.finalize(tmp, output, "video", total, source_hash=source,
                             before_replace=lambda: _archive_output(ctx, project, output),
                             incomplete=bool(project.get("incomplete")), extension=extension, job_id=ctx.id,
                             lineage={"clips": clip_inputs, "input_version": source})
        execution.emit("artifact_committed", "成片已校验并发布", output_path=FINAL_PATH,
                       artifact_hash=final_meta["sha256"], input_version=source)
        media.prune_cache(cache)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _chat(project, "director", f"后期完成：{FINAL_PATH}（{len(clips)} 个镜头，{total:.1f} 秒）。", "artifact")
    return _result(path=FINAL_PATH, clips=len(clips))


def _document_current(project, path, source):
    candidate = store.safe_path(project, path)
    meta = artifact_io.read_meta(candidate) or {}
    return bool(source) and meta.get("source_hash") == source and meta.get("sha256") == _file_hash(candidate)


def _write_document(project, path, text, **meta):
    candidate = store.write_text(project, path, text)
    artifact_io.write_meta(candidate, **meta)
    return candidate


def _review_current(project, final_hash):
    if not _document_current(project, REVIEW_PATH, final_hash):
        return False
    meta = artifact_io.read_meta(store.safe_path(project, REVIEW_PATH)) or {}
    if meta.get("legacy") or not (store.get_artifact(project, "delivery_review") or {}).get("version"):
        return False
    return _current_file(store.safe_path(project, SHEET_PATH), final_hash, "image")


def _review_tech(ctx, project, final, work, rows):
    frames = []
    lines = ["| 检测项 | 预期 | 实测 |", "|---|---|---|"]
    start = 0.0
    ext = (artifact_io.read_meta(final) or {}).get("extension", 0)
    for i, (item, path, _, _) in enumerate(rows, 1):
        execution.emit("sample", "从成片提取复核画面", tool="ffmpeg", shot_id=item["id"])
        actual = media.duration(path)
        lines.append(f"| {item['id']} 源片段 | {item['duration']:.2f}s | {actual:.2f}s"
                     + ("（需核查） |" if abs(actual - item["duration"]) > 0.3 else " |"))
        seconds = item["duration"] + (ext if i == len(rows) else 0)
        for sample, fraction in enumerate((0.3, 0.7), 1):
            frame = work / f"镜头_{i:04d}_{sample}.jpg"
            _media_ok(media.extract_frame(final, start + fraction * seconds, frame), f"{item['id']} 抽帧失败")
            if frame.is_file():
                frames.append(frame)
        start += seconds
        ctx.progress(0.45 * i / len(rows), f"抽帧 {i}/{len(rows)}")
    scene_pattern = work / "切换_%02d.jpg"
    _media_ok(media.run(["-i", str(final), "-vf", "select='gt(scene,0.4)'", "-fps_mode", "vfr",
                         "-frames:v", "8", "-pix_fmt", "yuvj420p", "-f", "image2", str(scene_pattern)]),
              "场景切换抽帧失败")
    frames += sorted(work.glob("切换_*.jpg"))
    if not frames:
        raise ValueError("成片没有抽到任何画面")
    sheet = artifact_io.part_path(work / "抽帧.jpg")
    _media_ok(media.contact_sheet(frames, sheet), "抽帧拼图失败")
    execution.emit("technical_review", "检测成片时长、黑帧和音轨", tool="ffmpeg")
    black = media.detect_black(final)
    has_audio = artifact_io.probe(final)["has_audio"]
    silence = media.detect_silence(final) if has_audio else []
    lines.append("| 黑帧区间 | 无非预期黑帧 | " + _format_intervals(black) + " |")
    silence_note = _format_intervals(silence) if has_audio else "无声音流"
    lines.append("| 静音区间 | 按配音方案 | " + silence_note + " |")
    video_seconds = media.stream_duration(final, "v")
    audio_seconds = media.stream_duration(final, "a") if has_audio else 0
    lines.append(f"| 音画时长 | 同步 | 画面 {video_seconds:.2f}s；声音 {audio_seconds:.2f}s；"
                 f"相差 {abs(video_seconds - audio_seconds):.2f}s |")
    voice_note = ""
    if has_audio and _audio_tracks(project)[0]:
        ctx.message("转写成片音轨")
        observed = transcribe.transcribe(final, project.get("language") or "auto", work / "whisper")
        original = project.get("transcript")
        if observed.get("ok") and original:
            before = "".join(re.findall(r"\w", original.lower()))
            after = "".join(re.findall(r"\w", observed.get("text", "").lower()))
            deleted = [before[a:b] for op, a, b, _, _ in SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
                       if op in ("replace", "delete")]
            voice_note = f"口播对照（Whisper）：和原转写相比，疑似缺字或替换 {sum(map(len, deleted))} 字。"
            if deleted:
                voice_note += " 涉及：" + "、".join(deleted)[:400]
        elif observed.get("ok"):
            voice_note = "口播已转写，项目中暂无原始转写可供对照。"
        else:
            voice_note = f"口播转写失败：{observed.get('error', '未知错误')}"
    return sheet, "\n".join(lines), voice_note, {"black": black, "silence": silence,
                                                "video_seconds": video_seconds, "audio_seconds": audio_seconds}


def _format_intervals(items):
    return "、".join(f"{i['start']:.2f}–{i['end']:.2f}s" for i in items) or "未检出"


def stage_review(ctx, project, *, answer=None, approve=False, skip_images=False, rerun=False):
    final = store.safe_path(project, FINAL_PATH)
    final_hash = _file_hash(final)
    if not rerun and _review_current(project, final_hash) and delivery_state(project)["status"] != "pending":
        return _result(path=REVIEW_PATH)
    work = _job_dir(project, ctx)
    try:
        rows = _video_rows(project, _video_items(project))
        execution.emit("review_started", "开始成片复核", stage="review", artifact_hash=final_hash,
                       inputs=[{"role": "成片", "path": FINAL_PATH, "sha256": final_hash,
                                "job_id": (artifact_io.read_meta(final) or {}).get("job_id")}])
        sheet, technical, voice_note, measurements = _review_tech(ctx, project, final, work, rows)
        material = json.dumps({
            "story": (store.get_artifact(project, "story") or {}).get("one_line", ""),
            "storyboard": (store.get_artifact(project, "storyboard") or {}).get("shots", []),
        }, ensure_ascii=False)[:12000] + f"\n{technical}\n{voice_note}"
        visual = False
        data = None
        if config.REVIEW_MULTIMODAL:
            try:
                thumb = work / "复核缩略图.jpg"
                _media_ok(media.scale_image(sheet, thumb, 2048), "复核图缩放失败")
                result = llm.call_json_with_images(project, prompts.review_prompt(project, "成片与分镜", material, True), [thumb])
                if result.get("ok") and isinstance(result.get("data"), dict):
                    data, visual = result["data"], True
            except jobs.Cancelled:
                raise
            except Exception as exc:
                store.log_event(project, "review_image_error", str(exc))
        if data is None:
            if config.REVIEW_MULTIMODAL:
                execution.emit("provider_fallback", "视觉复核未完成，改为文本复核", stage="review")
            try:
                data = _directions(project, "review", prompts.review_prompt(project, "成片与分镜", material))
            except ValueError as exc:
                data = {"one_line": f"导演意见暂不可用：{exc}"}
                store.log_event(project, "review_director_error", str(exc))
        report = "# 成片复核\n\n## 技术检测\n\n" + technical
        report += f"\n\n[查看抽帧拼图](复核抽帧.jpg)\n\n{voice_note}\n\n## 导演意见\n\n"
        report += ("已查看抽帧拼图。" if visual else "未看画面，导演意见基于分镜和技术检测。") + "\n\n"
        report += f"{data.get('verdict', '')}\n\n{data.get('one_line', '')}\n\n"
        for issue in data.get("issues") or []:
            if isinstance(issue, dict):
                report += f"- **{issue.get('shot', '')}**：{issue.get('problem', '')}\n  - 建议：{issue.get('fix', '')}\n"
        artifact_io.finalize(sheet, store.safe_path(project, SHEET_PATH), "image", source_hash=final_hash)
        assessment = delivery.inspect(project, rows, _review_input(project, rows), director=data, visual=visual,
                                      technical={**measurements, "table": technical, "voice": voice_note, "contact_sheet": SHEET_PATH})
        labels = {"passed": "通过", "rework": "需返工", "needs_review": "待人工复核"}
        report += f"\n## 交付验收 · {labels[delivery.status(assessment)]}\n\n"
        for issue in assessment["issues"]:
            message = issue["message"].replace("\n", " ")
            links = " ".join(f"[查看 {sid}](#shot-{sid})" for sid in issue["shot_ids"] if re.fullmatch(r"S\d+", sid))
            report += f"- {message} {links}\n"
        if store.safe_path(project, REVIEW_PATH).is_file():
            store.move_to_history(project, REVIEW_PATH, keep=None, snapshot=True)
        _write_document(project, REVIEW_PATH, report, source_hash=final_hash)
        delivery.attach_report(project, assessment)
        assessment["review_job_id"] = ctx.id
        delivery.save(project, assessment)
        execution.emit("artifact_committed", "复核报告已保存", output_path=REVIEW_PATH,
                       artifact_hash=assessment["report_hash"], input_version=assessment["input_version"],
                       review_status=assessment["status"], visual_review=assessment["visual_review"])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _chat(project, "director", f"复核完成，报告已保存到 {REVIEW_PATH}。", "artifact")
    return _result(path=REVIEW_PATH)


def _copy_source(project):
    return store.content_hash([_file_hash(store.safe_path(project, FINAL_PATH)), project.get("transcript")])


def stage_copy(ctx, project, *, answer=None, approve=False, skip_images=False, rerun=False):
    source = _copy_source(project)
    if not rerun and _document_current(project, COPY_PATH, source):
        return _result(path=COPY_PATH)
    final = store.safe_path(project, FINAL_PATH)
    data = _directions(project, "copy", prompts.copy_prompt(project, project.get("transcript") or "",
                        f"成片：{FINAL_PATH}；时长约 {media.duration(final):.1f} 秒"), answer=answer)
    if data.get("status") == "question":
        return _question(data)
    md = "# 发布文案\n\n## 标题备选\n\n"
    md += "".join(f"- {t}\n" for t in data.get("titles") or [])
    md += f"\n## 开头钩子\n\n{data.get('hook', '')}\n\n## 简介\n\n{data.get('description', '')}\n"
    md += "\n## 话题\n\n" + " ".join(map(str, data.get("hashtags") or [])) + "\n\n## 分平台版本\n\n"
    for k, value in (data.get("platforms") or {}).items():
        md += f"### {k}\n\n{value}\n\n"
    _write_document(project, COPY_PATH, md, source_hash=source)
    _chat(project, "director", f"文案已保存到 {COPY_PATH}。", "artifact")
    return _result(path=COPY_PATH)


def _requirement(key, label, detail, *, ok=True, stale=False, target=None, tab="director", shot=None, missing=None):
    return {"id": key, "label": label, "object": target or shot or key, "ok": bool(ok and not stale),
            "status": "stale" if stale else "ready" if ok else "missing", "detail": detail,
            "missing": missing or detail,
            "action": {"tab": tab, "shot_id": shot, "label": {"images": "去图片队列", "shots": "编辑分镜",
                       "videos": "查看镜头与成片", "settings": "查看设置"}.get(tab, "查看导演台")}}


def _check(rows):
    missing = list(dict.fromkeys(r["missing"] for r in rows if not r["ok"]))
    return {"ok": not missing, "blocking": bool(missing), "missing": missing, "requirements": rows,
            "stale": any(r["status"] == "stale" for r in rows)}


def _review_input(project, rows):
    return store.content_hash([_output_source(project, rows), project.get("transcript"),
                               [store.artifact_hash(project, k) for k in ARTIFACT_DEPS]])


def delivery_state(project, *, detail=False, rows=None):
    if rows is None:
        rows = _video_rows(project, _video_items(project))
    current = delivery.current(project, _review_input(project, rows))
    if not detail:
        return {k: current.get(k) for k in ("status", "version", "input_version", "issues", "visual_review")}
    final_path = store.safe_path(project, FINAL_PATH)
    final_sha = _file_hash(final_path)
    final_meta = artifact_io.read_meta(final_path) or {}
    if final_sha and final_meta.get("sha256") == final_sha:
        current["final"] = {**(current.get("final") or {}), "path": FINAL_PATH, "sha256": final_sha,
                            "post_job_id": final_meta.get("job_id"), "review_job_id": final_meta.get("review_job_id"),
                            "lineage": final_meta.get("lineage")}
    if current["status"] == "pending":
        previous = store.get_artifact(project, "delivery_review") or {}
        last_final = previous.get("final") or {}
        if last_final.get("sha256") and last_final["sha256"] == _file_hash(store.safe_path(project, FINAL_PATH)):
            current["previous_review"] = {k: previous.get(k) for k in ("status", "version", "input_version")}
            if previous.get("report_hash") == _file_hash(store.safe_path(project, REVIEW_PATH)):
                current["report_path"] = previous.get("report_path")
    saved = {s["id"]: s for s in current.get("shots", [])}
    shots = []
    upstream_stale = bool(_artifact_stale(project, _artifacts(project)) & {"storyboard", "keyframes", "video_prompts"})
    for item, path, _, valid in rows:
        meta = artifact_io.read_meta(path) or {}
        digest = _file_hash(path)
        base = f"/api/projects/{urlquote(project['id'])}/delivery/shots/{urlquote(item['id'])}/frame"
        samples = [{"fraction": f, "url": f"{base}?fraction={f}&sha256={digest}"} for f in delivery.SAMPLE_FRACTIONS] if digest else []
        shots.append({**saved.get(item["id"], {}), "id": item["id"], "path": store.rel_of(project, path) if path.is_file() else None,
                      "missing": not path.is_file(), "stale": path.is_file() and (upstream_stale or not valid),
                      "expected_duration": item["duration"], "execution": meta.get("execution"),
                      "samples": samples, "planned_execution": item["execution"],
                      "job_id": meta.get("job_id") if digest and meta.get("sha256") == digest else None,
                      "lineage": meta.get("lineage") if digest and meta.get("sha256") == digest else None})
    return {**current, "shots": shots, "history": delivery.history(project),
            "migration": store.get_artifact(project, "migration_audit")}


def stage_checks(project):
    artifacts = _artifacts(project)
    stale = _artifact_stale(project, artifacts)
    tasks = {t["id"]: t for t in store.load_image_tasks(project)}
    checks = {}
    for kind in ARTIFACT_DEPS:
        data = artifacts[kind] or {}
        label = stage_info(kind)["name"]
        old = kind in stale
        reason = f"{label}的上游已更新" if old else f"{label}已就绪" if data else f"缺少{label}"
        entries = [_requirement(kind, label, reason, ok=bool(data), stale=old)]
        if kind == "storyboard":
            for s in _duration_issues(project):
                reason = f"{s['id']} 时长 {s['duration']:g} 秒超出范围 {s['min']:g}–{s['max']:g} 秒"
                entries.append(_requirement(f"duration.{s['id']}", "时长", reason, ok=False, shot=s["id"], tab="shots"))
        if kind == "keyframes" and not _provider(project):
            entries.append(_requirement("provider", "视频模型", "请选择视频模型", ok=False, tab="settings"))
        if kind in ("style", "keyframes") and not data.get("images_skipped"):
            for tid in data.get("task_ids", []):
                task = tasks.get(tid, {})
                path = task.get("target") or tid
                sid = task.get("shot_id") or next(iter(re.findall(r"S\d+", path + " " + tid)), None)
                ready = bool(task and image_codex.task_ready(project, task))
                label = ("尾帧" if "尾帧" in path else "首帧") if kind == "keyframes" else "设定图"
                detail = f"{sid or tid} {label}已就绪" if ready else f"{sid or tid} 缺{label} · {path}"
                entries.append(_requirement(tid, label, detail, ok=ready, target=tid, shot=sid, tab="images"))
        checks[kind] = _check(entries)
    invalid = bool(stale & {"storyboard", "keyframes", "video_prompts"}) or not artifacts["video_prompts"]
    rows = _video_rows(project, _video_items(project), invalid)
    video_entries = []
    for item, path, _, valid in rows:
        sid = item["id"]
        outdated = path.is_file() and not valid
        reason = "片段已过期" if outdated else "片段已就绪" if valid else "缺少片段"
        video_entries.append(_requirement(f"clip.{sid}", sid, f"{sid} {reason}", ok=valid, stale=outdated,
                                          shot=sid, tab="videos", missing=sid))
        if not valid:
            for j, cause in enumerate(_generation_missing(project, [item])):
                tab = "images" if "帧" in cause and ("首帧" in cause or "尾帧" in cause) else "shots"
                video_entries.append(_requirement(f"input.{sid}.{j}", sid, cause, ok=False, shot=sid, tab=tab))
    checks["videos"] = _check(video_entries or [_requirement("shots", "分镜", "没有可用分镜", ok=False, tab="shots")])
    final = store.safe_path(project, FINAL_PATH)
    valid = checks["videos"]["ok"] and _current_file(final, _output_source(project, rows))
    checks["post"] = _check([_requirement("final", "成片", "成片已就绪" if valid else "需要合成当前版本的全部镜头",
                                          ok=valid, stale=final.is_file() and not valid, target=FINAL_PATH, tab="videos")])
    record = delivery_state(project, rows=rows)
    review_rows = [_requirement("review", "成片复核", "成片复核通过" if record["status"] == "passed" else "成片需要复核",
                                ok=valid and record["status"] == "passed", stale=bool(final.is_file() and not valid), tab="videos")]
    for issue in record["issues"]:
        if not issue.get("confirmed"):
            review_rows.append(_requirement(issue["code"], "复核项", issue["message"], ok=False, shot=issue.get("shot_id"),
                                            tab=issue["action"]["tab"]))
    checks["review"] = _check(review_rows)
    copy = store.safe_path(project, COPY_PATH)
    copy_ok = valid and _document_current(project, COPY_PATH, _copy_source(project))
    checks["copy"] = _check([_requirement("copy", "发布文案", "文案已就绪" if copy_ok else "需要生成当前版本文案",
                                          ok=copy_ok, stale=copy.is_file() and not copy_ok), *review_rows])
    checks["done"] = checks["copy"]
    return checks


def stale_stages(project):
    return [stage for stage, result in stage_checks(project).items() if result["stale"]]


HANDLERS = {
    "story": stage_story, "storyboard": stage_storyboard, "style": stage_style,
    "keyframes": stage_keyframes, "video_prompts": stage_video_prompts, "videos": stage_videos,
    "post": stage_post, "review": stage_review, "copy": stage_copy,
}


def _project(pid):
    project = store.get(pid)
    if not project:
        raise store.NotFound(pid)
    return project


def _missing(check, stage):
    return check["missing"]


def check_run(project, stage=None, *, rerun=False):
    current = stage or project.get("stage") or "story"
    if current == "done":
        return
    if current not in HANDLERS:
        raise ValueError("未知阶段")
    if not rerun and stage and current != project.get("stage"):
        raise NotReady(["请先切换到该阶段"])
    if (project.get("pending") or {}).get("type") == "av_mismatch" and current == "post" and not rerun:
        raise NotReady(["请先选择音画对齐方案"])
    if (project.get("pending") or {}).get("type") == "duration" and current not in ("storyboard", "keyframes", "videos") and not rerun:
        raise NotReady(["请先调整超出模型范围的镜头"])
    if current == "story":
        return
    checks = stage_checks(project)
    previous = STAGE_IDS[STAGE_IDS.index(current) - 1]
    check = checks[previous]
    # The current handler can render a duration decision card after a late model selection.
    only_duration = current == "style" and previous == "storyboard" and bool(check["missing"]) and not check["stale"] and all(
        "时长" in item for item in check["missing"]
    )
    forced = previous in (project.get("forced_stages") or {}) and current not in ("post", "review")
    if not check["ok"] and not (only_duration or forced):
        raise NotReady(_missing(check, previous), requirements=check["requirements"])
    if current == "videos":
        items = _video_items(project)
        rows = _video_rows(project, items)
        missing = _generation_missing(project, [item for item, _, _, valid in rows if rerun or not valid])
        if missing and _provider(project):
            raise NotReady(missing)


def run_stage(ctx, pid, stage=None, *, answer=None, approve=False, skip_images=False, rerun=False,
              quote_id=None, accept_unresolved=False):
    project = _project(pid)
    current = stage or project.get("stage") or "story"
    if current == "done":
        return {"ok": True, "project": project}
    approved_quote = None
    if approve:
        if current != "videos":
            raise ValueError("只有生成视频阶段需要批准")
        approved_quote = check_approval(project, quote_id=quote_id, accept_unresolved=accept_unresolved)
    else:
        check_run(project, current, rerun=rerun)
    old_pending = project.get("pending")
    project = store.patch(pid, stage=current, stage_status="running", pending=None)
    execution.emit("stage_started", f"开始{stage_info(current)['name']}", stage=current, revision=project["rev"])
    store.log_event(project, "stage_start", f"开始 {stage_info(current)['name']}", stage=current)
    try:
        ctx.check_cancel()
        if approved_quote:
            project["_approved_quote"] = approved_quote
        result = HANDLERS[current](ctx, project, answer=answer, approve=approve, skip_images=skip_images, rerun=rerun)
        status = result["status"]
        if current in ARTIFACT_DEPS and status in ("done", "images", "duration"):
            render_md(_project(pid))
        if status == "done":
            project = store.patch(pid, stage_status="done", pending=None)
        else:
            pending = {"type": status, "stage": current, **{k: v for k, v in result.items() if k != "status"}}
            project = store.patch(pid, stage_status=f"awaiting_{status}", pending=pending)
            if status == "question":
                _chat(project, "director", pending["question"], "question")
            elif status == "approval":
                quote = pending["quote"]
                message = (f"预计 ¥{quote['total']:.2f}，确认后提交生成。" if quote["paid"]
                           else "本次不收费，确认后开始本地生成。")
                _chat(project, "system", message, "approval")
        store.log_event(project, "stage_result", stage_info(current)["name"], stage=current, status=status)
        return {"ok": True, "project": project, "result": result}
    except jobs.Cancelled:
        store.patch(pid, stage_status=f"awaiting_{old_pending['type']}" if old_pending else "ready", pending=old_pending)
        raise
    except Exception as exc:
        store.patch(pid, stage_status="error", pending={"type": "error", "stage": current, "error": str(exc)})
        store.log_event(project, "stage_error", str(exc), stage=current)
        raise


def advance_stage(pid, force=False, reason=""):
    if jobs.has_exclusive(pid):
        raise jobs.Busy("请等待当前任务完成")
    with store.project_lock(pid):
        project = _project(pid)
        stage = project.get("stage") or "story"
        if stage in ("done", "copy"):
            gate = stage_checks(project)["review"]
            if not gate["ok"]:
                raise NotReady(gate["missing"], "请先解决成片复核事项", requirements=gate["requirements"])
        if stage == "done":
            return {"ok": True, "project": project, "advanced": False}
        check = stage_checks(project)[stage]
        if force:
            if not config.app_settings()["expert_mode"] or not reason.strip():
                raise ValueError("强制继续需开启专家模式并填写原因")
            forced = {**(project.get("forced_stages") or {}), stage: reason.strip()}
            project = store.patch(pid, forced_stages=forced, incomplete=True)
            final = store.safe_path(project, FINAL_PATH)
            meta = artifact_io.read_meta(final)
            if meta:
                artifact_io.write_meta(final, **{**meta, "incomplete": True})
            store.log_event(project, "force_advance", "专家模式强制继续", stage=stage, reason=reason.strip())
        elif not check["ok"]:
            raise NotReady(_missing(check, stage), f"{stage_info(stage)['name']}尚未就绪", requirements=check["requirements"])
        index = STAGE_IDS.index(stage) + 1
        next_stage = STAGE_IDS[index] if index < len(STAGE_IDS) else "done"
        project = store.patch(pid, stage=next_stage, stage_status="done" if next_stage == "done" else "ready", pending=None)
        store.log_event(project, "advance", f"进入{stage_info(next_stage)['name']}", stage=next_stage)
        return {"ok": True, "project": project, "advanced": True}


def answer_question(ctx, pid, answer):
    project = _project(pid)
    if (project.get("pending") or {}).get("type") != "question":
        raise NotReady(["当前没有等待回答的问题"])
    return run_stage(ctx, pid, answer=answer)


def rerun_stage(ctx, pid, stage, confirm=True):
    if not confirm:
        raise ValueError("请确认重新生成该阶段")
    return run_stage(ctx, pid, stage, rerun=True)


def set_video_provider(pid, provider):
    selected = video_providers.get(provider)
    if provider and not selected:
        raise ValueError("请选择有效的视频模型")
    project = _project(pid)
    issues = _duration_issues({**project, "video_provider": selected.id if selected else None})
    fields = {"video_provider": selected.id if selected else None}
    if issues and project.get("stage") not in ("story",):
        fields.update(pending={"type": "duration", "stage": project["stage"], "shots": issues},
                      stage_status="awaiting_duration")
    elif (project.get("pending") or {}).get("type") in ("provider", "approval", "duration", "over_budget"):
        fields.update(pending=None, stage_status="ready")
    project = store.patch(pid, **fields)
    render_md(project)
    return {"ok": True, "project": project, "provider": selected.meta() if selected else None}


def resolve_pending(pid, choice):
    if jobs.has_exclusive(pid):
        raise jobs.Busy("请等待当前任务完成")
    with store.project_lock(pid):
        project = _project(pid)
        pending = project.get("pending") or {}
        if pending.get("type") == "av_mismatch" and choice in ("extend", "truncate"):
            return {"ok": True, "project": store.patch(pid, av_policy=choice, stage_status="ready", pending=None)}
        if pending.get("type") != "duration" or choice not in ("split", "truncate"):
            raise ValueError("当前没有适用的决策")
        provider = _provider(project)
        if not provider:
            raise NotReady(["请选择视频模型"])
        original = _shots(project)
        next_id = max(int(s["id"][1:]) for s in original) + 1
        output = []
        time_start = 0
        routes = dict(project.get("route_overrides") or {})
        for shot in original:
            low, high = video_providers.duration_range(provider, project, shot)
            units = round(float(shot["duration"]) * 100)
            parts = math.ceil(units / round(high * 100)) if choice == "split" and units > round(high * 100) else 1
            base, remainder = divmod(units, parts)
            for part in range(parts):
                seconds = min(high, max(low, (base + (part < remainder)) / 100))
                entry = {**shot, "duration": seconds, "time_start": time_start}
                if part:
                    entry["id"] = f"S{next_id:02d}"
                    entry.pop("folder", None)
                    if shot["id"] in routes:
                        routes[entry["id"]] = routes[shot["id"]]
                    next_id += 1
                output.append(entry)
                time_start += seconds
        result = update_shots(pid, output, project["rev"], route_overrides=routes)
        return {"ok": True, "project": result}

def transcribe_voiceover(ctx, pid):
    project = _project(pid)
    voice = _audio_tracks(project)[0]
    if not voice:
        raise ValueError("还没有上传口播音频")
    work = _job_dir(project, ctx)
    try:
        ctx.message("转写口播")
        result = transcribe.transcribe(voice, project.get("language") or "auto", work)
        if not result.get("ok"):
            store.patch(pid, transcribe_error=result.get("error", "转写失败"))
            return result
        ctx.check_cancel()
        wav = Path(result["wav"])
        tmp = artifact_io.part_path(work / "口播.wav")
        shutil.copyfile(wav, tmp)
        artifact_io.finalize(tmp, store.safe_path(project, "04_声音/音轨/口播.wav"), "audio",
                             source_hash=_file_hash(voice))
        store.write_text(project, "04_声音/口播转写.txt", result["text"] + "\n")
        store.write_text(project, "04_声音/口播转写.srt", transcribe.srt_from_segments(result["segments"]))
        store.patch(pid, transcript=result["text"], transcript_segments=result["segments"],
                    segments=result["segments"], transcribe_error=None)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _chat(project, "system", f"口播转写完成，共 {len(result['segments'])} 段。", "artifact")
    return {k: v for k, v in result.items() if k != "wav"}


def voiceover_plan(ctx, pid, confirm=False):
    project = _project(pid)
    segments = project.get("transcript_segments") or project.get("segments") or []
    if not segments:
        raise ValueError("还没有口播转写")
    if not confirm:
        artifacts = _artifacts(project)
        task_ids = {tid for kind in ("style", "keyframes") for tid in (artifacts[kind] or {}).get("task_ids", [])}
        images = sum(t["id"] in task_ids and image_codex.task_ready(project, t)
                     for t in store.load_image_tasks(project))
        videos = sum(not row["missing"] and not row["stale"] for row in preview_videos(project))
        return {"ok": True, "images": images, "videos": videos, "impact": {"images": images, "videos": videos}}
    data = _directions(project, "voiceover_plan", prompts.voiceover_plan_prompt(project, segments),
                       lambda value: _normalized(project, value))
    if data.get("status") == "question":
        raise ValueError(data["question"])
    ctx.check_cancel()
    narration = data.get("narration") or project.get("transcript") or ""
    board = {"color_palette": [], "shots": data["shots"]}
    issues = _duration_issues(project, data["shots"])
    with store.project_lock(pid), store.tx():
        _put(project, "story", {"one_line": narration[:80], "story": narration, "shots": data["shots"]}, rerun=True)
        _save_board(project, board, rerun=True)
        for kind in ("style", "keyframes", "video_prompts"):
            store.put_artifact(project, kind, None)
        project = store.patch(pid, stage="storyboard" if issues else "style",
                              stage_status="awaiting_duration" if issues else "ready",
                              pending={"type": "duration", "stage": "storyboard", "shots": issues} if issues else None)
    render_md(project)
    _chat(project, "director", f"口播分镜完成，共 {len(data['shots'])} 个镜头。", "artifact")
    return {"ok": True, "shots": len(data["shots"]), "project": project}


BOARD_COLUMNS = {
    "镜头": "id", "场景": "scene", "时长": "duration", "景别": "shot_size", "机位": "camera",
    "运镜": "movement", "走位": "blocking", "表情": "expression", "画面里什么在动": "motion", "转场": "transition",
    "运镜类型": "movement_type", "视频提示词": "prompt",
}
AUTO_HEADER = "<!-- 自动生成；请在工作台编辑或点“从文件导入” -->\n\n"


def _md_cell(value):
    return str(value if value is not None else "").replace("\\", "\\\\").replace("|", r"\|").replace("\n", r"\n")


def _render_document(project, path, content, source_hash, replace_changed=False):
    candidate = store.safe_path(project, path)
    meta = artifact_io.read_meta(candidate) or {}
    exists = candidate.is_file()
    dirty = exists and meta.get("sha256") != _file_hash(candidate)
    if dirty and not replace_changed:
        return
    boundary = "支持导入分镜表，导入前请核对差异" if path == BOARD_PATH else "只读导出，请在工作台编辑"
    text = f"<!-- 自动生成 · 版本 {source_hash} · {boundary} -->\n\n" + content
    text_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if dirty or meta.get("source_hash") != source_hash or meta.get("render_hash") != text_hash or not exists:
        _write_document(project, path, text, source_hash=source_hash, render_hash=text_hash)


def render_md(project, *, replace_board=False):
    artifacts = _artifacts(project)
    stale = _artifact_stale(project, artifacts)
    story = artifacts["story"]
    if story:
        md = f"# {project['title']} · 剧情\n\n## 一句话主题\n\n{story.get('one_line', '')}\n\n"
        md += f"## 故事\n\n{story.get('story', '')}\n\n## 镜头清单\n\n"
        md += "".join(f"- {s['id']}｜{s['scene']}｜{s['duration']:g} 秒｜{s.get('summary', '')}\n" for s in story["shots"])
        _render_document(project, "01_剧情和分镜/剧情.md", md, store.artifact_hash(project, "story"))
    board = artifacts["storyboard"]
    if board and "storyboard" not in stale:
        md = f"# {project['title']} · 分镜表\n\n"
        palette = board.get("color_palette")
        if isinstance(palette, list) and palette:
            md += "## 色表\n\n| 名称 | 色值 | 用途 |\n|---|---|---|\n"
            for row in palette:
                if isinstance(row, dict):
                    md += "| " + " | ".join(_md_cell(row.get(k)) for k in ("name", "hex", "usage")) + " |\n"
            md += "\n"
        elif isinstance(palette, str) and palette:
            md += f"## 色表\n\n{palette}\n\n"
        md += "| " + " | ".join(BOARD_COLUMNS) + " |\n"
        md += "|" + "---|" * len(BOARD_COLUMNS) + "\n"
        for shot in _shots(project):
            md += "| " + " | ".join(_md_cell(shot.get(field)) for field in BOARD_COLUMNS.values()) + " |\n"
        _render_document(project, BOARD_PATH, md, store.artifact_hash(project, "storyboard"), replace_board)
    frames = artifacts["keyframes"]
    if frames and "keyframes" not in stale:
        md = f"# {project['title']} · 首尾帧说明\n\n"
        if frames.get("not_required"):
            md += "本模型不需要首尾帧。\n"
        for shot in frames.get("shots") or []:
            md += f"## {shot['id']}\n\n"
            for field, label in (("first_prompt", "首帧"), ("last_prompt", "尾帧")):
                if shot.get(field):
                    md += f"**{label}**：{shot[field]}\n\n"
            if shot.get("refs"):
                md += "**参考图**：" + "、".join(map(str, shot["refs"])) + "\n\n"
        _render_document(project, "01_剧情和分镜/首尾帧说明.md", md, store.artifact_hash(project, "keyframes"))
    vp = artifacts["video_prompts"]
    if vp and "video_prompts" not in stale:
        provider = _provider(project)
        items = _video_items(project)
        quote = video_providers.quote(provider.id, items) if provider else {"items": []}
        costs = {q["id"]: q["cost"] for q in quote["items"]}
        for item in items:
            name = provider.name if provider else "待选择"
            resolution = (provider.caps.resolution_note if provider else "") or "按项目输出规格"
            md = f"# {item['id']} · 视频提示词\n\n"
            md += f"- 时长：{item['duration']:g} 秒\n- 模型：{name}\n- 分辨率：{resolution}\n"
            if provider:
                md += f"- 预计费用：¥{costs.get(item['id'], 0):.2f}\n"
            md += f"\n## 七段式提示词\n\n{item['prompt'] or ''}\n"
            base = f"03_视频/{item['folder']}"
            source = store.content_hash([item, name, resolution, costs.get(item["id"])])
            _render_document(project, f"{base}/提示词.md", md, source)
            if provider and provider.caps.needs_shot_mapping:
                task_md = blender_video.shot_task_markdown(item, project)
                _render_document(project, f"{base}/blender任务.md", task_md, store.content_hash(task_md))


def md_changed(project):
    path = store.safe_path(project, BOARD_PATH)
    meta = artifact_io.read_meta(path) or {}
    return path.is_file() and meta.get("sha256") != _file_hash(path)


def _md_row(line):
    inner = line.strip()
    if not inner.startswith("|") or not inner.endswith("|"):
        return []
    cells = []
    field = []
    escaped = False
    for char in inner[1:-1]:
        if escaped:
            field.append("\n" if char == "n" else char if char in ("|", "\\") else "\\" + char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "|":
            cells.append("".join(field).strip())
            field = []
        else:
            field.append(char)
    if escaped:
        field.append("\\")
    cells.append("".join(field).strip())
    return cells


def preview_storyboard_md(pid):
    project = _project(pid)
    previous = {s["id"]: s for s in _shots(project)}
    path = store.safe_path(project, BOARD_PATH)
    if not path.is_file():
        raise ValueError("没有可导入的分镜表")
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    fields = []
    shots = []
    for line in text.splitlines():
        cells = _md_row(line)
        if not cells:
            if shots:
                break
            continue
        if not fields:
            if {"镜头", "时长"} <= set(cells):
                fields = [BOARD_COLUMNS.get(c) for c in cells]
            continue
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
            continue
        if len(cells) != len(fields):
            raise schema.SchemaError("分镜表中的镜头行列数与表头不一致")
        data = {k: v for k, v in zip(fields, cells) if k}
        shots.append({**previous.get(data.get("id"), {}), **data})
    normalized, _ = schema.normalize_shots(shots, project.get("duration"))
    by_id = {s["id"]: s for s in normalized}
    differences = []
    def difference(sid, field, old, new):
        if old != new:
            differences.append({"id": sid, "field": field, "before": old, "after": new})
    for sid in dict.fromkeys([*previous, *by_id]):
        if sid not in previous or sid not in by_id:
            difference(sid, "镜头", previous.get(sid), by_id.get(sid))
        else:
            for key in dict.fromkeys([*previous[sid], *by_id[sid]]):
                difference(sid, key, previous[sid].get(key), by_id[sid].get(key))
    if set(previous) == set(by_id):
        difference("分镜表", "顺序", list(previous), list(by_id))
    return {"shots": normalized, "rev": project["rev"], "file_hash": hashlib.sha256(raw).hexdigest(), "diff": differences}


def import_storyboard_md(pid, expected_rev=None, file_hash=None):
    preview = preview_storyboard_md(pid)
    if expected_rev is not None and expected_rev != preview["rev"]:
        raise store.Conflict("分镜版本已更新，请重新查看差异")
    if file_hash is not None and file_hash != preview["file_hash"]:
        raise store.Conflict("分镜表文件已发生变化，请重新查看差异")
    return update_shots(pid, preview["shots"], preview["rev"], _replace_board=True)



_UNSET = object()


def update_shots(pid, shots, expected_rev, *, route_overrides=_UNSET, blender_shots=_UNSET, _replace_board=False):
    if jobs.has_exclusive(pid):
        raise jobs.Busy("请等当前任务完成后再编辑分镜")
    with store.project_lock(pid), store.tx():
        project = _project(pid)
        if project["rev"] != expected_rev:
            raise store.Conflict(f"分镜已更新（当前版本 {project['rev']}），请刷新后再试")
        board = store.get_artifact(project, "storyboard")
        if not store.get_artifact(project, "story"):
            raise NotReady(["请先完成剧情"])
        normalized, notes = schema.normalize_shots(shots, project.get("duration"))
        old = {s["id"]: s for s in _shots(project)}
        time_start = 0.0
        for shot in normalized:
            prior = old.get(shot["id"], {})
            shot.pop("folder", None)
            if prior.get("folder"):
                shot["folder"] = prior["folder"]
            shot["time_start"] = time_start
            time_start += shot["duration"]
        data = dict(board or {})
        data.pop("generation", None)
        data["shots"] = normalized
        _save_board(project, data)
        issues = _duration_issues(project, normalized)
        status = "awaiting_duration" if issues else "done"
        fields = {"stage": "storyboard", "stage_status": status, "pending": None}
        if issues:
            fields["pending"] = {"type": "duration", "stage": "storyboard", "shots": issues}
        if route_overrides is not _UNSET:
            fields["route_overrides"] = route_overrides
        if blender_shots is not _UNSET:
            fields["blender_shots"] = blender_shots
        project = store.patch(pid, expected_rev=expected_rev, **fields)
    render_md(project, replace_board=_replace_board)
    for note in notes:
        _chat(project, "system", note, "schema")
    return project


def _old_blender_binding(project, item):
    """Recognize the source hash written by the v0.3 Blender importer."""
    if video_providers.normalize_id(project.get("video_provider")) != "blender":
        return None
    return store.content_hash({
        "provider": "blender", "prompt": item.get("prompt"), "duration": item["duration"],
        "movement_type": item["movement_type"], "inputs": {
            "mapping": blender_video.shot_mapping(project, item["id"]), "output": media.output_spec(project)},
        **{key: _file_hash(store.safe_path(project, item[key])) if item.get(key) else "" for key in ("first", "last")},
    })


def adopt_legacy_media(project):
    """Keep original media viewable and record the evidence for each adoption decision."""
    items = _video_items(project)
    rows = _video_rows(project, items)
    report_path = store.safe_path(project, REVIEW_PATH)
    report = report_path.read_text(encoding="utf-8-sig", errors="replace") if report_path.is_file() else ""
    verdict = re.search(r"(?m)^\s*(?:\*\*)?结论[：:]\s*([^\r\n]+)", report)
    notes = [{"shot": m[1], "problem": m[2]} for m in re.finditer(r"(?m)^- \*\*(S\d+)\*\*[：:]\s*(.+)$", report)]
    source = _output_source(project, rows)
    assessment = delivery.inspect(project, rows, _review_input(project, rows), legacy=True,
                                  director={"verdict": verdict[1].strip("* ") if verdict else "", "issues": notes})
    found = {row[1].resolve() for row in rows}
    folder = store.safe_path(project, "03_视频")
    warnings = list(store.get_artifact(project, "migration_warnings") or [])
    for path in sorted(folder.rglob("*.mp4")):
        if path.resolve() not in found:
            warnings.append({"path": str(path.relative_to(folder.parent)), "reason": "不能确认归属的镜头文件"})
    def bind(path, facts, source, compatible=(), **fields):
        meta = artifact_io.read_meta(path) or {}
        if not facts["readable"] or (meta and meta.get("source_hash") != "legacy"):
            return
        # A changed file or an old binding cannot be attributed to today's inputs.
        prior = meta.get("legacy_input_hash")
        verified = not meta or (meta.get("sha256") == facts["sha256"] and prior and prior in (source, *compatible))
        artifact_io.write_meta(path, kind="video", duration=facts["actual_duration"], source_hash="legacy",
                               legacy_input_hash=source if verified else meta.get("legacy_input_hash"),
                               matches_plan=facts["matches_plan"] and verified, **fields)
    for (item, path, shot_source, _), shot in zip(rows, assessment["shots"]):
        bind(path, shot, shot_source, compatible=(_old_blender_binding(project, item),), shot_id=item["id"])
    final_path = store.safe_path(project, FINAL_PATH)
    legacy_clips = [{"hash": _file_hash(path), "seconds": item["duration"], "source": _old_blender_binding(project, item)}
                    for item, path, _, _ in rows]
    prior_spec = {"audio": [_file_hash(p) for p in _audio_tracks(project)], "spec": media.output_spec(project),
                  "mix": project.get("mix") or {}, "av_policy": project.get("av_policy") or defaults.DEFAULT_AV_POLICY}
    old_sources = [store.content_hash({**prior_spec, "clips": legacy_clips})]
    old_sources.append(store.content_hash({**prior_spec, "clips": [
        {"hash": _file_hash(path), "seconds": item["duration"], "source": s,
         "revision": (artifact_io.read_meta(path) or {}).get("charge_id")} for item, path, s, _ in rows]}))
    bind(final_path, assessment["final"], source, compatible=old_sources)
    assessment["warnings"] = warnings
    previous_audit = store.get_artifact(project, "migration_audit") or {}
    assessment["original_stage"] = previous_audit.get("original_stage") or project.get("stage")
    assessment["status"] = delivery.status(assessment)
    with store.tx():
        store.put_artifact(project, "migration_audit", assessment)
        delivery.save(project, assessment)
        if project.get("stage") in ("done", "copy") and assessment["status"] != "passed":
            stage = "videos" if any(not s["matches_plan"] for s in assessment["shots"]) else (
                "post" if not assessment["final"]["matches_plan"] else "review")
            store.patch(project["id"], stage=stage, stage_status="ready", pending=None)
        store.log_event(project, "migration_audit", "已按原始分镜核对历史素材", status=assessment["status"],
                        issues=assessment["issues"], warnings=warnings)
    documents = [
        (REVIEW_PATH, None), (COPY_PATH, None),
        ("01_剧情和分镜/剧情.md", "story"), (BOARD_PATH, "storyboard"),
        ("01_剧情和分镜/首尾帧说明.md", "keyframes"),
        *((f"03_视频/{item['folder']}/{name}", "video_prompts")
          for item in items for name in ("提示词.md", "blender任务.md")),
    ]
    for rel, kind in documents:
        path = store.safe_path(project, rel)
        if path.is_file() and not artifact_io.read_meta(path):
            artifact_io.write_meta(path, source_hash=store.artifact_hash(project, kind) if kind else "historical", legacy=True)


def _comfyui_download(ref, tmp):
    try:
        return comfyui_video.wait_and_download(ref["base"], ref["prompt_id"], tmp, config.comfyui_settings()["timeout"])
    finally:
        comfyui_video._delete_uploaded(ref.get("uploaded") or [])


def _resume_video(ctx, ref):
    pid = ref["project_id"]
    project = _project(pid)
    item = next((i for i in _video_items(project) if i["id"] == ref.get("shot_id")), None)
    stale = _artifact_stale(project, _artifacts(project))
    if not item or stale & {"storyboard", "keyframes", "video_prompts"} or _video_source(project, item) != ref.get("source_hash"):
        raise NotReady(["原镜头的生成条件已更改"])
    out = _clip_path(project, item)
    order_id = ref.get("order_id")
    charge_id = order_id or ref.get("charge_id") or ref.get("task_id") or ref["prompt_id"]
    cost = ref.get("cost") or 0
    meta = artifact_io.read_meta(out) or {}
    if meta.get("charge_id") == charge_id and _current_file(out, ref["source_hash"]):
        if order_id:
            billing.delivered(order_id)
        else:
            _record_video_cost(pid, charge_id, cost)
        ctx.clear_ref()
        if ref.get("regenerate"):
            _return_to_video_or_post(pid)
        return {"ok": True, "path": store.rel_of(project, out)}
    ctx.set_ref(**ref)
    work = _job_dir(project, ctx)
    try:
        ctx.message(f"恢复 {item['id']} 的视频生成")
        tmp = artifact_io.part_path(work / "恢复.mp4")
        if ref.get("retry_create") and order_id:
            result = video_providers.generate("seedance", project, {**item, "order_id": order_id}, tmp, work)
        elif ref["type"] == "seedance":
            result = video_seedance.continue_order(ctx, ref, tmp)
        elif ref["type"] == "comfyui_video":
            result = _comfyui_download(ref, tmp)
        else:
            result = minimax_video.resume_download(ref, tmp)
        _media_ok(result, "恢复视频失败")
        path = _publish_video(ctx, project, item, out, tmp, work, ref["source_hash"], charge_id, cost, order_id)
        if ref.get("regenerate"):
            _return_to_video_or_post(pid)
        else:
            store.patch(pid, stage_status="ready", pending=None)
        return {"ok": True, "path": path}
    finally:
        shutil.rmtree(work, ignore_errors=True)


for provider_ref_kind in ("seedance", "comfyui_video", "minimax_video"):
    jobs.RESUMERS[provider_ref_kind] = _resume_video
