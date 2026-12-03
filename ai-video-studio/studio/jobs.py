"""持久化后台任务，支持进度、取消与外部任务恢复。"""

import contextvars
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext

from . import billing, execution, logs, store
from .redaction import redact

log = logs.get("jobs")

_current: contextvars.ContextVar = contextvars.ContextVar("studio_job", default=None)
_EXEC: ThreadPoolExecutor | None = None
_QUEUE_LOCK = threading.Lock()
_STOPPING = False
_ACTIVE: dict[str, "JobContext"] = {}
_ACTIVE_LOCK = threading.Lock()
RESUMERS: dict = {}


class Cancelled(Exception):
    pass


class Busy(Exception):
    pass


class JobContext:
    def __init__(self, job_id: str, project_id: str | None, kind: str, exclusive: bool):
        self.id = job_id
        self.project_id = project_id
        self.kind = kind
        self.exclusive = exclusive
        self.cancel_event = threading.Event()
        self._cancel_lock = threading.Lock()
        self._callbacks: list = []
        self._last_progress = 0.0
        self._last_progress_event = 0.0
        self._execution_lock = threading.RLock()
        self._draft_pending: dict = {}
        self._draft_last_write: dict = {}
        self._draft_last_text: dict = {}
        self._running_at: float | None = None

    def progress(self, fraction: float, message: str = "") -> None:
        fraction = max(0.0, min(1.0, float(fraction)))
        now = time.monotonic()
        if now - self._last_progress < 0.3 and fraction < 1.0:
            return
        self._last_progress = now
        with store.tx() as c:
            safe = redact(message)
            c.execute("UPDATE jobs SET progress=?, message=? WHERE id=?", (fraction, safe, self.id))
            if now - self._last_progress_event >= 1 or fraction >= 1:
                self._last_progress_event = now
                execution.append(c, self.id, self.project_id, "progress", safe or "任务进度已更新",
                                 {"percent": round(fraction * 100, 1)})

    def message(self, message: str) -> None:
        with store.tx() as c:
            c.execute("UPDATE jobs SET message=? WHERE id=?", (redact(message), self.id))

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def check_cancel(self) -> None:
        if self.cancelled:
            raise Cancelled("任务已取消")

    def on_cancel(self, fn):
        with self._cancel_lock:
            already_cancelled = self.cancelled
            if not already_cancelled:
                self._callbacks.append(fn)
        if already_cancelled:
            _cancel_callbacks([fn])

        def remove():
            with self._cancel_lock:
                if fn in self._callbacks:
                    self._callbacks.remove(fn)
        return remove

    def request_cancel(self) -> None:
        with self._cancel_lock:
            if self.cancelled:
                return
            self.cancel_event.set()
            callbacks, self._callbacks = self._callbacks, []
        if callbacks:
            threading.Thread(target=_cancel_callbacks, args=(callbacks,), name=f"{self.id}-cancel",
                             daemon=True).start()

    def sleep(self, seconds: float) -> None:
        if self.cancel_event.wait(seconds):
            raise Cancelled("任务已取消")

    def set_ref(self, **ref) -> None:
        with store.tx() as c:
            row = c.execute("SELECT provider_ref FROM jobs WHERE id=?", (self.id,)).fetchone()
            current = json.loads(row["provider_ref"]) if row and row["provider_ref"] else {}
            last_external = current.get("task_id") or current.get("prompt_id")
            current.update(ref)
            c.execute("UPDATE jobs SET provider_ref=? WHERE id=?", (json.dumps(current, ensure_ascii=False), self.id))
            external = current.get("task_id") or current.get("prompt_id")
            if external and external != last_external:
                execution.append(c, self.id, self.project_id, "upstream_linked", "已记录远端任务标识",
                                 {"external_id": external, "upstream_task_id": external,
                                  "provider": current.get("type"), "shot_id": current.get("shot_id"),
                                  "order_id": current.get("order_id")})

    def clear_ref(self) -> None:
        with store.tx() as c:
            c.execute("UPDATE jobs SET provider_ref=NULL WHERE id=?", (self.id,))


def _cancel_callbacks(callbacks) -> None:
    for fn in callbacks:
        try:
            fn()
        except Exception:
            log.exception("cancel callback failed")


def current() -> JobContext | None:
    return _current.get()


def check_cancel() -> None:
    ctx = _current.get()
    if ctx is not None:
        ctx.check_cancel()


def _executor() -> ThreadPoolExecutor:
    global _EXEC
    if _EXEC is None:
        _EXEC = ThreadPoolExecutor(max_workers=6, thread_name_prefix="job")
    return _EXEC


def _row(job_id: str) -> dict | None:
    r = store.conn().execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return _to_dict(r) if r else None


def _to_dict(r) -> dict:
    d = dict(r)
    for key in ("result", "provider_ref"):
        if d.get(key):
            try:
                d[key] = json.loads(d[key])
            except (TypeError, json.JSONDecodeError):
                pass
    d["cancel_requested"] = bool(d.get("cancel_requested"))
    with _ACTIVE_LOCK:
        d["active"] = d["id"] in _ACTIVE and d["status"] in ("queued", "running")
    return d


def get(job_id: str) -> dict | None:
    if not store.valid_id(job_id):
        return None
    return _row(job_id)


def list_for_project(project_id: str, limit: int = 20) -> list[dict]:
    rows = store.conn().execute(
        "SELECT * FROM jobs WHERE project_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?", (project_id, limit)
    ).fetchall()
    return [_to_dict(r) for r in rows]


def active_for_project(project_id: str) -> list[dict]:
    rows = store.conn().execute(
        "SELECT * FROM jobs WHERE project_id=? AND status IN ('queued','running') ORDER BY created_at, rowid",
        (project_id,),
    ).fetchall()
    return [_to_dict(r) for r in rows]


def has_exclusive(project_id: str) -> bool:
    with _ACTIVE_LOCK:
        return any(c.project_id == project_id and c.exclusive for c in _ACTIVE.values())


def submit(kind: str, project_id: str | None, fn, *args, label: str = "", exclusive: bool = False,
           notify_chat: bool = True, **kwargs) -> dict:
    ctx = JobContext("job_" + uuid.uuid4().hex[:12], project_id, kind, exclusive)
    return _enqueue(ctx, fn, args, kwargs, label or kind, notify_chat)


def _enqueue(ctx, fn, args, kwargs, label, notify_chat, previous=None):
    project_lock = store.project_lock(ctx.project_id) if ctx.project_id else nullcontext()
    with project_lock, _QUEUE_LOCK:
        if _STOPPING:
            raise Busy("工作台正在关闭")
        if ctx.exclusive and ctx.project_id and has_exclusive(ctx.project_id):
            raise Busy("这个项目正在运行另一个任务，请等它完成或先取消")
        with store.tx() as c:
            ref = None
            previous_event = None
            if previous:
                changed = c.execute("UPDATE jobs SET status='resumed' WHERE id=? AND status=?",
                                    (previous["id"], previous["status"])).rowcount
                if not changed:
                    raise Busy("这个任务已在另一处恢复")
                ref = json.dumps(previous["provider_ref"], ensure_ascii=False)
                order_id = previous["provider_ref"].get("order_id")
                if order_id:
                    changed = c.execute("UPDATE video_orders SET job_id=? WHERE id=? AND job_id=?",
                                        (ctx.id, order_id, previous["id"])).rowcount
                    if changed != 1:
                        raise Busy("订单已由另一个任务恢复")
            c.execute(
                "INSERT INTO jobs(id, project_id, kind, label, status, created_at, provider_ref) VALUES (?,?,?,?,?,?,?)",
                (ctx.id, ctx.project_id, ctx.kind, redact(label, 180), "queued", store.now_iso(), ref),
            )
            previous_id = previous["id"] if previous else None
            execution.register_run(c, ctx.id, previous_id)
            execution.append(c, ctx.id, ctx.project_id, "queued", "任务已进入队列",
                             {"job_kind": ctx.kind, "previous_job_id": previous_id, "status": "queued"})
            if previous:
                previous_event = execution.append(c, previous_id, ctx.project_id, "resumed", "任务已恢复，正在继续原执行",
                                                  {"downstream_job_id": ctx.id, "status": "resumed"})
        with _ACTIVE_LOCK:
            _ACTIVE[ctx.id] = ctx
        try:
            _executor().submit(_run_job, ctx, fn, args, kwargs, label, notify_chat)
        except BaseException:
            with _ACTIVE_LOCK:
                _ACTIVE.pop(ctx.id, None)
            with store.tx() as c:
                c.execute("DELETE FROM jobs WHERE id=?", (ctx.id,))
                c.execute("DELETE FROM execution_runs WHERE job_id=?", (ctx.id,))
                c.execute("DELETE FROM execution_events WHERE job_id=? OR id=?", (ctx.id, previous_event))
                if previous:
                    c.execute("UPDATE jobs SET status=? WHERE id=?", (previous["status"], previous["id"]))
                    c.execute("UPDATE video_orders SET job_id=? WHERE job_id=?", (previous["id"], ctx.id))
            raise
    return _row(ctx.id)


def _run_job(ctx, fn, args, kwargs, label, notify_chat):
    token = _current.set(ctx)
    started = time.monotonic()
    ctx._running_at = started
    status, error, result = "done", "", None
    try:
        ctx.check_cancel()
        with store.tx() as c:
            c.execute("UPDATE jobs SET status='running', started_at=? WHERE id=?", (store.now_iso(), ctx.id))
            execution.append(c, ctx.id, ctx.project_id, "started", "任务已开始", {"status": "running"})
        ctx.check_cancel()
        result = fn(ctx, *args, **kwargs)
        if isinstance(result, dict) and result.get("ok") is False:
            status, error = "failed", str(result.get("error") or "失败")
    except Cancelled:
        status, error = "cancelled", "已取消"
    except Exception as exc:
        status, error = "failed", f"{type(exc).__name__}: {exc}"
        log.exception("job crashed", extra={"job_id": ctx.id, "project_id": ctx.project_id, "kind": ctx.kind})
    finally:
        project_lock = store.project_lock(ctx.project_id) if ctx.project_id else nullcontext()
        with project_lock:
            try:
                _finish_job(ctx, status, error, result, label, notify_chat, started)
            finally:
                with _ACTIVE_LOCK:
                    _ACTIVE.pop(ctx.id, None)
                _current.reset(token)


def _finish_job(ctx, status, error, result, label, notify_chat, started):
    execution.flush_draft(ctx)
    elapsed = round(time.monotonic() - started, 2)
    payload = None
    if isinstance(result, dict):
        try:
            payload = json.dumps({k: v for k, v in result.items() if k != "project"},
                                 ensure_ascii=False, default=str, allow_nan=False)
        except (ValueError, TypeError):
            log.exception("job result is not valid JSON", extra={"job_id": ctx.id})
    error = redact(error)
    with store.tx() as c:
        billing.finish_jobs(c, ctx.id)
        c.execute(
            "UPDATE jobs SET status=?, error=?, result=?, finished_at=?, "
            "progress=CASE WHEN ?='done' THEN 1 ELSE progress END WHERE id=?",
            (status, error, payload, store.now_iso(), status, ctx.id),
        )
        message = {"done": "任务已完成", "cancelled": "任务已取消", "failed": "任务失败"}[status]
        execution.append(c, ctx.id, ctx.project_id, status, f"{message}：{error}" if error else message,
                         {"status": status, "elapsed_ms": int(elapsed * 1000)})
    log.info("job %s", status, extra={"job_id": ctx.id, "project_id": ctx.project_id, "kind": ctx.kind,
                                      "elapsed": elapsed, "status": status})
    if ctx.project_id and status in ("failed", "cancelled") and notify_chat:
        project = store.get(ctx.project_id)
        if project:
            message = "已取消" if status == "cancelled" else "失败：" + error
            store.append_chat(project, "system", f"{redact(label, 180)} {message}",
                              "error" if status == "failed" else "text", job_id=ctx.id)


def cancel(job_id: str) -> bool:
    with _ACTIVE_LOCK:
        ctx = _ACTIVE.get(job_id)
    if not ctx:
        return False
    with store.tx() as c:
        changed = c.execute("UPDATE jobs SET cancel_requested=1 WHERE id=? AND status IN ('queued','running') AND cancel_requested=0",
                            (job_id,)).rowcount
        if changed:
            execution.append(c, ctx.id, ctx.project_id, "cancel_requested", "已请求取消任务")
    if changed:
        ctx.request_cancel()
    return bool(changed)


def mark_interrupted() -> int:
    global _STOPPING
    with _QUEUE_LOCK:
        with _ACTIVE_LOCK:
            if _ACTIVE:
                raise Busy("上次服务的任务还未停止")
        with store.tx() as c:
            now = store.now_iso()
            old_jobs = c.execute("SELECT id,project_id FROM jobs WHERE status IN ('queued','running')").fetchall()
            cur = c.execute(
                "UPDATE jobs SET status='interrupted', error='服务重启时任务被中断', finished_at=? "
                "WHERE status IN ('queued','running')",
                (now,),
            )
            c.execute("UPDATE projects SET data=json_set(data,'$.stage_status','ready'), rev=rev+1, updated_at=? "
                      "WHERE json_extract(data,'$.stage_status')='running'", (now,))
            c.execute("UPDATE image_tasks SET data=json_set(data,'$.status','pending','$.updated_at',?) "
                      "WHERE json_extract(data,'$.status')='running'", (now,))
            billing.finish_jobs(c)
            for job in old_jobs:
                execution.append(c, job["id"], job["project_id"], "interrupted", "服务重启时任务被中断",
                                 {"status": "interrupted"})
        _STOPPING = False
        return cur.rowcount


def resumable(job: dict) -> bool:
    if job.get("status") not in ("interrupted", "failed", "cancelled"):
        return False
    ref = billing.recovery_ref(job) or {}
    return (ref.get("type") in RESUMERS
            and (job["status"] == "interrupted" or bool(ref.get("order_id"))))


def resume(job_id: str, order_id: str | None = None) -> dict:
    job = get(job_id)
    if not job or not resumable(job):
        raise Busy("这个任务不能恢复")
    ref = billing.recovery_ref(job)
    if not ref or (order_id and ref.get("order_id") != order_id):
        raise Busy("订单已由另一任务恢复")
    job["provider_ref"] = ref
    project_id = job.get("project_id")
    kind = job["kind"].removesuffix("_resume") + "_resume"
    ctx = JobContext("job_" + uuid.uuid4().hex[:12], project_id, kind, exclusive=bool(project_id))
    label = f"恢复：{(job.get('label') or job['kind']).removeprefix('恢复：')}"
    return _enqueue(ctx, RESUMERS[ref["type"]], (ref,), {}, label, notify_chat=True, previous=job)


def shutdown(wait_seconds: float = 10.0) -> None:
    global _STOPPING, _EXEC
    with _QUEUE_LOCK:
        _STOPPING = True
        executor, _EXEC = _EXEC, None
        with _ACTIVE_LOCK:
            active = list(_ACTIVE)
    for job_id in active:
        cancel(job_id)
    if executor:
        executor.shutdown(wait=False)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        with _ACTIVE_LOCK:
            if not _ACTIVE:
                break
        time.sleep(0.1)

