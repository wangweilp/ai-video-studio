"""Inspect actual media and bind delivery decisions to the reviewed inputs and final."""
import itertools
import re
from functools import lru_cache
from urllib.parse import quote

from . import execution, proc, store
from .tools import artifact_io, media

FINAL = "05_成片/成片_v1.mp4"
REPORT = "05_成片/复核报告.md"
SAMPLE_FRACTIONS = (0.1, 0.5, 0.9)


def issue(code, message, severity="blocking", shot_ids=(), tab="videos"):
    ids = list(shot_ids)
    action = {"tab": tab, "label": "查看镜头" if ids else "查看成片"}
    if ids:
        action["shot_id"] = ids[0]
    return {"code": code, "message": message, "severity": severity, "shot_ids": ids,
            "shot_id": ids[0] if ids else None, "action": action}


def measure(project, path, seconds, issues, sid=None):
    ids = [sid] if sid else []
    key = sid or "final"
    result = {"id": key, "path": store.rel_of(project, path) if path.is_file() else None,
              "expected_duration": round(seconds, 4), "actual_duration": None, "sha256": artifact_io.digest(path),
              "readable": False, "matches_plan": False}
    try:
        info = artifact_io.validate_video(path)
        actual = media.stream_duration(path, "v") if info["has_audio"] else info["duration"]
    except (artifact_io.InvalidArtifact, ValueError, OSError) as exc:
        issues.append(issue(f"unreadable.{key}", f"{sid or '成片'} 无法读取：{exc}", shot_ids=ids))
        return result
    delta = round(actual - seconds, 4)
    matches = abs(delta) <= max(.08, 1.5 / (info["fps"] or 24))
    result.update(readable=True, actual_duration=actual, delta=delta, matches_plan=matches,
                  **{k: info[k] for k in ("width", "height", "fps", "has_audio")})
    if not matches:
        issues.append(issue(f"duration.{key}", f"{sid or '成片'} 计划 {seconds:g} 秒，实测 {actual:g} 秒（{delta:+g} 秒）",
                            shot_ids=ids))
    return result


def _samples(path, seconds):
    samples = []
    for fraction in SAMPLE_FRACTIONS:
        frame = proc.run([artifact_io.ffmpeg_exe(), "-v", "error", "-ss", f"{fraction * seconds:.4f}",
                          "-i", str(path), "-frames:v", "1", "-vf", "scale=32:18,format=gray",
                          "-threads", "1", "-f", "rawvideo", "pipe:1"], text=False, timeout=60)
        if frame.returncode or len(frame.stdout) != 32 * 18:
            raise ValueError("10%、50%、90% 取样未能完整解码")
        samples.append(frame.stdout)
    return samples


@lru_cache(maxsize=64)
def preview_frame(path, sha256, fraction):
    seconds = artifact_io.duration(path)
    result = proc.run([artifact_io.ffmpeg_exe(), "-v", "error", "-ss", f"{seconds * fraction:.4f}", "-i", str(path),
                       "-frames:v", "1", "-vf", "scale=480:-2", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"],
                      text=False, timeout=60)
    if result.returncode or not result.stdout:
        raise ValueError("无法解码所选抽帧")
    if artifact_io.digest(path) != sha256:
        raise store.Conflict("镜头版本已更新")
    return result.stdout


def inspect(project, rows, input_version, *, legacy=False, director=None, visual=False, technical=None):
    issues, shots, samples = [], [], {}
    for item, path, _, _ in rows:
        sid = item["id"]
        shot = measure(project, path, item["duration"], issues, sid)
        shot["execution"] = (artifact_io.read_meta(path) or {}).get("execution")
        shots.append(shot)
        if shot["readable"] and len(rows) > 1:
            try:
                samples[sid] = _samples(path, shot["actual_duration"])
            except (ValueError, OSError) as exc:
                issues.append(issue(f"sample.{sid}", f"{sid}：{exc}", "manual", [sid]))
    for a, b in itertools.combinations(samples, 2):
        distances = [sum(abs(x-y) for x, y in zip(left, right)) / len(left)
                     for left, right in zip(samples[a], samples[b])]
        if max(distances) <= 1.0:
            match = issue(f"similar.{a}.{b}", f"{a} 与 {b} 三处抽样画面高度相似，请核对是否有意复用",
                          "manual", [a, b])
            match.update(mean_pixel_differences=[round(d, 4) for d in distances], fractions=list(SAMPLE_FRACTIONS))
            issues.append(match)
    final_path = store.safe_path(project, FINAL)
    final_meta = artifact_io.read_meta(final_path) or {}
    expected = sum(i["expected_duration"] for i in shots)
    if project.get("av_policy") == "extend":
        expected += max(0, float(final_meta.get("extension") or 0))
    final = measure(project, final_path, expected, issues)
    spec = media.output_spec(project)
    final["expected_spec"] = spec
    required = [k for k in ("voiceover", "music", "sfx") if project.get(k)]
    final["required_tracks"] = required
    if final["readable"]:
        if final["width"] * spec["height"] != final["height"] * spec["width"] or (
                not legacy and (final["width"], final["height"]) != (spec["width"], spec["height"])):
            issues.append(issue("aspect.final", f"成片画幅与项目不符，实测 {final['width']}×{final['height']}"))
        if (not legacy or project.get("_legacy_fps_declared")) and abs(final["fps"] - spec["fps"]) > .05:
            issues.append(issue("fps.final", f"成片帧率应为 {spec['fps']}，实测 {final['fps']}"))
        if required and not final["has_audio"]:
            issues.append(issue("audio.final", "成片缺少项目要求的音轨"))
        final["matches_plan"] = not any(i["severity"] == "blocking" and not i["shot_ids"] for i in issues)
    if not shots:
        issues.append(issue("empty.shots", "没有可核对的分镜", tab="shots"))
    if technical:
        if technical.get("black"):
            issues.append(issue("black.final", "检测到连续黑帧，请核对是否为有意的转场或留黑", "manual"))
        if required and technical.get("silence"):
            issues.append(issue("silence.final", "成片存在静音区间，请对照配音方案", "manual"))
        if final.get("has_audio") and abs(technical.get("audio_seconds", 0) - technical.get("video_seconds", 0)) > .3:
            issues.append(issue("sync.final", "成片音画时长相差超过 0.3 秒，请检查音轨"))
    if not visual:
        issues.append(issue("visual.review", "请查看成片、分镜与抽帧并记录复核意见", "manual"))
    data = director or {}
    verdict = str(data.get("verdict") or "")
    if re.search(r"不通过|需返工|拒绝|reject|fail", verdict, re.I):
        issues.append(issue("verdict.review", f"{'历史报告' if legacy else '导演复核'}结论：{verdict}，请返工后重新复核"))
    elif visual and verdict.strip() not in {"通过", "可发布", "合格", "pass", "passed"}:
        issues.append(issue("verdict.unknown", "导演没有给出明确通过结论，请人工复核", "manual"))
    for index, item in enumerate(data.get("issues") or []):
        if isinstance(item, dict) and item.get("problem"):
            ids = re.findall(r"S\d+", str(item.get("shot") or ""))
            issues.append(issue(f"director.{index}", str(item["problem"]), "manual", ids))
    report = store.safe_path(project, REPORT)
    collage = (technical or {}).get("contact_sheet")
    version = store.content_hash([input_version, final["sha256"], artifact_io.digest(report),
                                 [i["code"] for i in issues]])
    return {"schema_version": 2, "version": version, "input_version": input_version, "final": final, "shots": shots, "issues": issues,
            "visual_review": "model" if visual else "unconfirmed", "director": data, "technical": technical or {},
            "report_path": REPORT if report.is_file() else None, "report_hash": artifact_io.digest(report),
            "collage_path": collage if collage and store.safe_path(project, collage).is_file() else None,
            "legacy": legacy, "created_at": store.now_iso()}


def status(record):
    unresolved = [i for i in record["issues"] if not i.get("confirmed")]
    if any(i["severity"] == "blocking" for i in unresolved):
        return "rework"
    return "needs_review" if unresolved else "passed"


def attach_report(project, record):
    path = store.safe_path(project, REPORT)
    report_hash = artifact_io.digest(path)
    record.update(report_path=REPORT if report_hash else None, report_hash=report_hash,
                  version=store.content_hash([record["input_version"], record["final"]["sha256"], report_hash,
                                              [i["code"] for i in record["issues"]]]))


def save(project, record):
    record["status"] = status(record)
    store.put_artifact(project, "delivery_review", record)
    path = store.safe_path(project, FINAL)
    meta = artifact_io.read_meta(path)
    if meta and record["final"]["sha256"] == artifact_io.digest(path):
        artifact_io.write_meta(path, **{**meta, "delivery_version": record["version"], "delivery_status": record["status"],
                                       "input_version": record["input_version"], "reviewed_at": record["created_at"],
                                       "review_job_id": record.get("review_job_id")})
    return record


def current(project, input_version):
    record = store.get_artifact(project, "delivery_review")
    final = store.safe_path(project, FINAL)
    if record and (record["input_version"] == input_version and record["final"]["sha256"] == artifact_io.digest(final)
                   and record["report_hash"] == artifact_io.digest(store.safe_path(project, REPORT))):
        return record
    message = "输入、成片或报告已变更，请重新复核" if record else "成片尚未复核"
    return {"status": "pending", "version": None, "input_version": input_version,
            "issues": [issue("review.pending", message)], "shots": [], "final": None}


def confirm(project, record, version, codes, reason):
    if not version or version != record.get("version"):
        raise store.Conflict("复核版本已更新，请重新查看")
    if not reason.strip() or not codes:
        raise ValueError("请选择人工复核项并填写理由")
    allowed = {i["code"] for i in record["issues"] if i["severity"] == "manual" and not i.get("confirmed")}
    if not set(codes) <= allowed:
        raise ValueError("只可确认本版本尚待人工复核的事项")
    for i in record["issues"]:
        if i["code"] in codes:
            i["confirmed"] = {"reason": reason.strip(), "at": store.now_iso()}
    if "visual.review" in codes:
        record["visual_review"] = "human"
    save(project, record)
    store.log_event(project, "delivery_confirm", reason.strip(), version=version, codes=codes)
    if record.get("review_job_id"):
        execution.emit_for(record["review_job_id"], "review_confirmed", "人工复核已写入本版验收",
                           artifact_hash=record["report_hash"], review_status=record["status"], visual_review=record["visual_review"])
    store.patch(project["id"], delivery_version=version)
    return record


def history(project):
    root = store.safe_path(project, ".studio/history")
    rows = []
    if root.is_dir():
        for path in sorted(root.glob(f"*/{FINAL}"), reverse=True):
            if path.resolve() != path or not path.is_file():
                continue
            meta = artifact_io.read_meta(path) or {}
            stamp = path.relative_to(root).parts[0]
            if not re.fullmatch(r"\d{8}_\d{6}_\d{6}_[a-f0-9]{4}", stamp):
                continue
            url = f"/api/projects/{quote(project['id'])}/delivery/history/{stamp}/video"
            digest = artifact_io.digest(path)
            verified = digest and digest == meta.get("sha256")
            rows.append({"id": stamp, "url": url, "path": store.rel_of(project, path),
                         "version": meta.get("delivery_version") if verified else None,
                         "status": meta.get("delivery_status", "pending") if verified else "pending",
                         "post_job_id": meta.get("job_id") if verified else None,
                         "review_job_id": meta.get("review_job_id") if verified else None,
                         "input_version": meta.get("input_version") or meta.get("source_hash"),
                         "created_at": meta.get("reviewed_at") or stamp, "sha256": digest})
    return rows
