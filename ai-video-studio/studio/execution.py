"""工作台的持久化执行事件、公开草稿和本地诊断证据。"""

import json
import math
import re
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from . import store
from .redaction import redact

_STEP = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_UUID = re.compile(r"^[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}$")
_FRAME_LIMIT = 96
_FRAME_BYTES = 768 * 1024
_SCENE_BYTES = 12 * 1024 * 1024
_DRAFT_INTERVAL = 0.25
_SUMMARY_FIELDS = {
    "tool", "provider", "channel", "version", "tool_version", "stage", "shot_id", "task_id",
    "upstream_task_id", "remote_id", "thread_id", "session_id", "model", "model_source", "upstream", "remote_state",
    "configured_model", "response_model", "reported_model", "returned_model", "upstream_host", "remote_status",
}
_FIELDS = _SUMMARY_FIELDS | {
    "attempt_id", "status", "error_code", "phase", "operation", "mode", "engine", "node",
    "prompt_hash", "template_hash", "revision", "artifact_kind", "artifact_hash", "output_path", "path",
    "input_version", "output_version", "downstream_job_id", "order_id", "candidate_id", "status_code",
    "request_id", "prompt_id", "task_ref", "workflow_hash", "route_id", "frame_id", "artifact_id", "name",
    "frame", "total", "first_frame", "completed", "frame_time", "fps", "width", "height", "elapsed",
    "elapsed_ms", "duration", "timeout", "percent", "progress", "bytes", "cost", "seconds", "retry",
    "queue_position", "node_id", "device", "path_kind", "job_kind", "remote_status", "cancellable", "available",
    "completed_frames", "total_frames", "limits", "format", "resolution", "transport", "input_hash", "plan_hash",
    "source_hash", "returned_model", "configured_model", "observed", "output_count", "usage", "model_identity",
    "provider_task_id", "artifact_path", "artifact_name", "frame_index", "speed", "retry_count", "cancel_result",
    "duration_ms", "expected", "actual", "motion", "step_name", "milestones", "elapsed_seconds",
    "image_count", "retry_number", "retry_delay_ms", "http_status", "artifact_version", "requested_provider",
    "message_id", "review_status", "visual_review", "external_id", "total_seconds", "previous_job_id",
    "root_job_id", "attempt_no", "level", "transport_status", "timing_source", "port",
    "ok", "resume", "exit_code", "output_dir", "reason", "client", "destination", "visual_destination",
    "endpoint", "from_provider", "to_provider", "received_frames", "expected_frames", "expected_seconds",
    "length_step", "length_offset", "min_length", "max_length", "downloaded", "total_bytes",
}
_INPUT_FIELDS = {"id", "kind", "role", "name", "label", "shot_id", "path", "sha256", "hash", "version", "revision", "size", "bytes"}
_PATH_FIELDS = {"path", "output_path", "artifact_path", "output_dir"}
_SUPPRESSED_STEPS = {"analysis", "thinking", "reasoning", "chain_of_thought", "internal_thought", "raw_stdout", "raw_stderr"}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _current():
    from . import jobs
    return jobs.current()


def _relative(value: str) -> str | None:
    value = value.replace("\\", "/")
    part = PurePosixPath(value)
    if (not value.strip() or part.is_absolute() or ":" in value
            or any(p == ".." or p.rstrip(". ").casefold() == ".studio" for p in part.parts)):
        return None
    return part.as_posix()


def _fields(values: dict) -> dict:
    output = {}
    for key, value in values.items():
        if key == "inputs" and isinstance(value, (list, tuple)):
            output[key] = [
                {k: v for k, raw in item.items()
                 if k in _INPUT_FIELDS and (v := _field_value(k, raw)) is not None}
                for item in value[:16] if isinstance(item, dict)
            ]
        elif key in _FIELDS:
            cleaned = _field_value(key, value)
            if cleaned is not None:
                output[key] = cleaned
    return output


def _field_value(key: str, value):
    if isinstance(value, str):
        if key in _PATH_FIELDS:
            return _relative(redact(value, 350))
        if key == "thread_id":
            return value if _UUID.fullmatch(value) else None
        if key.endswith("_id") or key == "task_ref":
            return value if _IDENTIFIER.fullmatch(value) and redact(value) == value else None
        if "hash" in key:
            return value if re.fullmatch(r"[a-fA-F0-9]{8,128}", value) else None
        return redact(value, 240)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and abs(value) < 10**18 and math.isfinite(value):
        return value
    return None


def register_run(conn, job_id: str, previous_id: str | None = None) -> None:
    previous = conn.execute("SELECT * FROM execution_runs WHERE job_id=?", (previous_id,)).fetchone() if previous_id else None
    summary = json.loads(previous["summary"]) if previous else {}
    row = (job_id, previous_id, previous["root_job_id"] if previous else previous_id or job_id,
           previous["attempt_no"] + 1 if previous else 2 if previous_id else 1, _now(), json.dumps(summary, ensure_ascii=False))
    conn.execute("""INSERT OR IGNORE INTO execution_runs(job_id,previous_job_id,root_job_id,attempt_no,updated_at,summary)
                    VALUES(?,?,?,?,?,?)""", row)


def append(conn, job_id: str, project_id: str | None, step: str, message: str, fields: dict | None = None) -> int:
    fields = _fields(fields or {})
    ts = _now()
    cur = conn.execute(
        "INSERT INTO execution_events(job_id,project_id,ts,step,message,data) VALUES(?,?,?,?,?,?)",
        (job_id, project_id, ts, step, redact(message, 6000 if step == "draft" else 2000),
         json.dumps(fields, ensure_ascii=False)),
    )
    if step != "draft":
        summary = {key: value for key, value in fields.items() if key in _SUMMARY_FIELDS}
        register_run(conn, job_id)
        row = conn.execute("SELECT summary FROM execution_runs WHERE job_id=?", (job_id,)).fetchone()
        updated = {**json.loads(row["summary"]), **summary}
        conn.execute("UPDATE execution_runs SET updated_at=?,summary=? WHERE job_id=?",
                     (ts, json.dumps(updated, ensure_ascii=False), job_id))
    return cur.lastrowid


def _append_for(ctx, step: str, message: str, fields: dict) -> int:
    if "elapsed_ms" not in fields:
        started = getattr(ctx, "_running_at", None)
        if started is not None:
            fields = {**fields, "elapsed_ms": int((time.monotonic() - started) * 1000)}
    with store.tx() as conn:
        return append(conn, ctx.id, ctx.project_id, step, message, fields)


def _good_step(step: str) -> bool:
    return bool(isinstance(step, str) and _STEP.fullmatch(step)
                and not (_SUPPRESSED_STEPS & set(re.split(r"[.-]", step))))


def emit(step: str, message: str = "", *, ctx=None, **fields) -> int | None:
    ctx = ctx or _current()
    if not ctx or not _good_step(step):
        return None
    with ctx._execution_lock:
        flush_draft(ctx)
        return _append_for(ctx, step, message, fields)


def emit_for(job_id: str, step: str, message: str = "", **fields) -> int | None:
    if not store.valid_id(job_id) or not _good_step(step):
        return None
    ctx = _current()
    if ctx and ctx.id == job_id:
        return emit(step, message, ctx=ctx, **fields)
    with store.tx() as conn:
        job = conn.execute("SELECT project_id FROM jobs WHERE id=?", (job_id,)).fetchone()
        return append(conn, job_id, job["project_id"], step, message, fields) if job else None


def draft(text: str, *, ctx=None, **fields) -> int | None:
    ctx = ctx or _current()
    if not ctx or not text:
        return None
    cleaned = redact(text, 6000)
    safe_fields = _fields(fields)
    key = safe_fields.get("attempt_id") or safe_fields.get("tool") or "public"
    with ctx._execution_lock:
        if ctx._draft_last_text.get(key) == cleaned:
            ctx._draft_pending.pop(key, None)
            return None
        now = time.monotonic()
        if now - ctx._draft_last_write.get(key, 0) < _DRAFT_INTERVAL:
            ctx._draft_pending[key] = (cleaned, safe_fields)
            return None
        ctx._draft_pending.pop(key, None)
        ctx._draft_last_write[key] = now
        ctx._draft_last_text[key] = cleaned
        return _append_for(ctx, "draft", cleaned, safe_fields)


def flush_draft(ctx=None) -> None:
    ctx = ctx or _current()
    if not ctx:
        return
    with ctx._execution_lock:
        for key, (text, fields) in list(ctx._draft_pending.items()):
            if ctx._draft_last_text.get(key) != text:
                _append_for(ctx, "draft", text, fields)
                ctx._draft_last_text[key] = text
                ctx._draft_last_write[key] = time.monotonic()
            ctx._draft_pending.pop(key, None)


def _artifact_url(job_id: str, evidence_id: str, kind: str) -> str:
    collection = "frames" if kind == "frame" else "artifacts"
    return f"/api/jobs/{quote(job_id, safe='')}/execution/{collection}/{quote(evidence_id, safe='')}"


def _save_evidence(ctx, src: Path, kind: str, fields: dict) -> str | None:
    from . import jobs
    from .tools import artifact_io, media

    if not ctx.project_id or not src.is_file():
        return None
    project = store.get(ctx.project_id)
    if not project:
        return None
    limit = _FRAME_LIMIT if kind == "frame" else 2
    size_limit = _FRAME_BYTES if kind == "frame" else _SCENE_BYTES
    with ctx._execution_lock:
        count = store.conn().execute("SELECT COUNT(*) FROM execution_evidence WHERE job_id=? AND kind=?",
                                     (ctx.id, kind)).fetchone()[0]
        if count >= limit:
            return None
        root = store.project_dir(project).resolve()
        if kind == "scene":
            src = src.resolve()
            work_root = root / store.WORK_DIR
            if not src.is_relative_to(work_root):
                return None
            parts = src.relative_to(work_root).parts
            if (len(parts) < 2 or not (parts[0] == ctx.id or parts[0].startswith(ctx.id + "_"))
                    or src.suffix.lower() != ".blend" or src.stat().st_size > size_limit):
                return None
        elif src.stat().st_size > 48 * 1024 * 1024 or not artifact_io.image_type(src):
            return None
        aid = "evi_" + uuid.uuid4().hex
        rel = f".studio/execution/{ctx.id}/{aid}{'.jpg' if kind == 'frame' else '.blend'}"
        path = store.safe_path(project, rel)
        if path != root / rel:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".part")
        try:
            if kind == "scene":
                with src.open("rb") as incoming, temp.open("xb") as dest:
                    shutil.copyfileobj(incoming, dest)
            else:
                output = media.scale_image(src, temp, 800, quality=5)
                if not output.get("ok") or artifact_io.image_type(temp) != "jpeg":
                    return None
            length = temp.stat().st_size
            if not (0 < length <= size_limit):
                return None
            digest = artifact_io.sha256_file(temp)
            temp.replace(path)
            store.register_owned_file(path, "execution_evidence")
            started = getattr(ctx, "_running_at", None)
            if started is not None:
                fields = {**fields, "elapsed_ms": int((time.monotonic() - started) * 1000)}
            safe = _fields(fields)
            tag = {"frame_id": aid} if kind == "frame" else {"artifact_id": aid, "artifact_kind": "scene"}
            with store.tx() as conn:
                conn.execute(
                    "INSERT INTO execution_evidence(id,job_id,project_id,path,sha256,bytes,kind,ts,data) VALUES(?,?,?,?,?,?,?,?,?)",
                    (aid, ctx.id, ctx.project_id, rel, digest, length, kind, _now(), json.dumps(safe, ensure_ascii=False)),
                )
                append(conn, ctx.id, ctx.project_id, "frame" if kind == "frame" else "artifact",
                       "已捕捉实际渲染帧" if kind == "frame" else "已保存渲染场景快照",
                       {**safe, **tag, "bytes": length, "artifact_hash": digest})
            return aid
        except (jobs.Cancelled, OSError, ValueError):
            return None
        finally:
            temp.unlink(missing_ok=True)


def frame(path, frame: int, total: int, *, ctx=None, **fields) -> str | None:
    ctx = ctx or _current()
    if not ctx:
        return None
    ordinal = int(fields.get("completed") or (frame - int(fields.get("first_frame", 1)) + 1))
    if ordinal < 1 or total < ordinal:
        return None
    stride = max(1, math.ceil(total / (_FRAME_LIMIT - 2)))
    if ordinal not in (1, total) and (ordinal - 1) % stride:
        return None
    return _save_evidence(ctx, Path(path), "frame", {**fields, "frame": frame, "total": total, "completed": ordinal})


def scene(path, *, ctx=None, **fields) -> str | None:
    ctx = ctx or _current()
    return _save_evidence(ctx, Path(path), "scene", {**fields, "name": Path(path).name}) if ctx else None


def snapshot(job: dict, resumable: bool = False) -> dict:
    row = store.conn().execute("SELECT * FROM execution_runs WHERE job_id=?", (job["id"],)).fetchone()
    fields = ("id", "project_id", "kind", "status", "progress", "created_at", "started_at",
              "finished_at", "active", "cancel_requested")
    public = {key: job.get(key) for key in fields}
    public.update(resumable=resumable, label=redact(job.get("label"), 160), message=redact(job.get("message")),
                  error=redact(job.get("error")),
                  attempt_no=row["attempt_no"] if row else 1, root_job_id=row["root_job_id"] if row else job["id"],
                  previous_job_id=row["previous_job_id"] if row else None,
                  updated_at=row["updated_at"] if row else job.get("finished_at") or job.get("started_at") or job["created_at"])
    return {**public, **(json.loads(row["summary"]) if row else {})}


def decode_event(row) -> dict:
    data = json.loads(row["data"])
    event = {k: row[k] for k in ("id", "job_id", "project_id", "ts", "step", "message")}
    if data.get("frame_id"):
        data["url"] = _artifact_url(row["job_id"], data["frame_id"], "frame")
    if data.get("artifact_id"):
        data["url"] = _artifact_url(row["job_id"], data["artifact_id"], "scene")
    return {**event, **data}


def history_events(*, job_id: str | None = None, project_id: str | None = None,
                   since: int = 0, limit: int = 256) -> tuple[list[dict], bool]:
    key, value = ("job_id", job_id) if job_id else ("project_id", project_id)
    rows = store.conn().execute(
        f"SELECT * FROM execution_events WHERE {key}=? AND id>? ORDER BY id LIMIT ?", (value, since, limit + 1)
    ).fetchall()
    return [decode_event(row) for row in rows[:limit]], len(rows) > limit


def artifacts(job: dict) -> list[dict]:
    rows = store.conn().execute("SELECT * FROM execution_evidence WHERE job_id=? ORDER BY rowid", (job["id"],))
    evidence = [
        {"id": row["id"], "kind": row["kind"], "ts": row["ts"], "sha256": row["sha256"], "bytes": row["bytes"],
         **json.loads(row["data"]), "url": _artifact_url(job["id"], row["id"], row["kind"])}
        for row in rows
    ]
    project = store.get(job["project_id"]) if job.get("project_id") else None
    if not project:
        return evidence
    outputs = store.conn().execute(
        """SELECT * FROM execution_events WHERE job_id=? AND json_extract(data,'$.output_path') IS NOT NULL
           ORDER BY id DESC LIMIT 64""", (job["id"],),
    )
    seen = set()
    for row in outputs:
        data = json.loads(row["data"])
        rel = data["output_path"]
        if rel in seen:
            continue
        seen.add(rel)
        available = _verified_output(project, data) is not None
        evidence.append({"id": f"event_{row['id']}", "kind": "output", "ts": row["ts"], "name": PurePosixPath(rel).name,
                         **data, "available": available,
                         "url": f"/api/jobs/{job['id']}/execution/outputs/{row['id']}" if available else None})
    return evidence


def _verified_output(project: dict, data: dict, *, strict: bool = False) -> Path | None:
    from .tools import artifact_io

    rel = data.get("output_path")
    expected = data.get("artifact_hash")
    if (not rel or not expected or _relative(rel) != rel
            or rel.lower().endswith((".part", ".meta.json"))):
        return None
    try:
        path = store.safe_path(project, rel)
        if path != store.project_dir(project).resolve() / rel or not path.is_file():
            return None
        current = artifact_io.sha256_file(path) if strict else artifact_io.digest(path)
        return path if current == expected else None
    except (OSError, ValueError):
        return None


def output_path(job_id: str, event_id: int) -> Path | None:
    row = store.conn().execute("SELECT project_id,data FROM execution_events WHERE job_id=? AND id=?",
                               (job_id, event_id)).fetchone()
    project = store.get(row["project_id"]) if row and row["project_id"] else None
    return _verified_output(project, json.loads(row["data"]), strict=True) if project else None


def evidence_path(job_id: str, aid: str, kind: str) -> Path | None:
    from .tools import artifact_io

    row = store.conn().execute("SELECT * FROM execution_evidence WHERE job_id=? AND id=? AND kind=?",
                               (job_id, aid, kind)).fetchone()
    if not row:
        return None
    project = store.get(row["project_id"])
    if not project:
        return None
    try:
        expected = f".studio/execution/{job_id}/{aid}{'.jpg' if kind == 'frame' else '.blend'}"
        if expected != row["path"]:
            return None
        path = store.safe_path(project, expected)
        if (not store.is_owned_file(path, "execution_evidence") or path.stat().st_size != row["bytes"]
                or artifact_io.sha256_file(path) != row["sha256"]):
            return None
        return path
    except (OSError, ValueError):
        return None


def attempts(job: dict) -> list[dict]:
    root = job["root_job_id"]
    rows = store.conn().execute(
        """SELECT jobs.id, jobs.status,jobs.created_at,jobs.started_at,jobs.finished_at,
                  runs.previous_job_id,runs.attempt_no,runs.summary
           FROM jobs JOIN execution_runs runs ON runs.job_id=jobs.id
           WHERE runs.root_job_id=? ORDER BY runs.attempt_no""", (root,),
    ).fetchall()
    records = []
    if not rows or (root != job["id"] and root not in {row["id"] for row in rows}):
        old = store.conn().execute(
            "SELECT id,status,created_at,started_at,finished_at FROM jobs WHERE id=?", (root,),
        ).fetchone()
        if old:
            records.append({"kind": "job", "job_id": old["id"], "attempt_no": 1, **dict(old)})
    for row in rows:
        data = dict(row)
        details = json.loads(data.pop("summary"))
        records.append({"kind": "job", "job_id": data["id"], **data, **details})
    tools = {}
    markers = store.conn().execute(
        """SELECT ts,step,data FROM execution_events WHERE job_id=? AND step!='draft'
           AND json_extract(data,'$.attempt_id') IS NOT NULL ORDER BY id LIMIT 2000""", (job["id"],),
    )
    for row in markers:
        fields = json.loads(row["data"])
        key = fields["attempt_id"]
        current = tools.setdefault(key, {
            "kind": "tool", "id": key, "attempt_id": key, "job_id": job["id"],
            "attempt_no": len(tools) + 1, "started_at": row["ts"], "finished_at": job.get("finished_at"),
        })
        current.update({k: fields[k] for k in (_SUMMARY_FIELDS | {"status"}) if k in fields})
        if row["step"].endswith(("finished", "failed", "done", "_result", ".result")):
            current["finished_at"] = row["ts"]
        current["updated_at"] = row["ts"]
    return [*records, *tools.values()]

