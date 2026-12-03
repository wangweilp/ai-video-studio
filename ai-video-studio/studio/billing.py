"""镜头订单、预算预留及核对。金额在 SQLite 中以分存储。"""

import json
import sqlite3
import uuid
from decimal import Decimal, ROUND_HALF_UP

from . import store


class BudgetExceeded(ValueError):
    pass


def cents(value) -> int:
    return int((Decimal(str(value or 0)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def mode(project: dict) -> str:
    return project.get("budget_mode") or ("limited" if cents(project.get("budget")) else "legacy_unlimited")


def balance(project: dict) -> dict:
    rows = store.conn().execute(
        """SELECT COALESCE(SUM(reserved_cents),0) AS reserved,
           COALESCE(SUM(CASE WHEN settlement_state='pending_reconciliation' THEN reserved_cents ELSE 0 END),0) AS uncertain,
           COALESCE(SUM(CASE WHEN delivery_state='remote_completed' THEN reserved_cents ELSE 0 END),0) AS completed
           FROM video_orders WHERE project_id=?""", (project["id"],),
    ).fetchone()
    limit, spent = cents(project.get("budget")), cents(project.get("video_spent"))
    policy = mode(project)
    available = None
    if policy == "free_only":
        available = 0
    elif policy == "limited":
        available = max(0, limit - spent - rows["reserved"]) / 100
    return {"mode": policy, "budget": limit / 100, "spent": spent / 100,
            "estimated_incurred": (spent + rows["completed"]) / 100,
            "reserved": rows["reserved"] / 100, "pending_reconciliation": rows["uncertain"] / 100,
            "available": available}


def can_afford(totals: dict, estimate: float) -> bool:
    amount = cents(estimate)
    if amount < 0:
        raise ValueError("报价金额不能为负数")
    return amount == 0 or totals["available"] is None or amount <= cents(totals["available"])


def _public(row) -> dict | None:
    if not row:
        return None
    data = dict(row)
    for key in ("approved", "reserved", "settled"):
        data[key] = data.pop(f"{key}_cents") / 100
    data["ref"] = json.loads(data["ref"])
    return data


def get(order_id: str) -> dict | None:
    return _public(store.conn().execute("SELECT * FROM video_orders WHERE id=?", (order_id,)).fetchone())


def list_orders(pid: str) -> list[dict]:
    rows = store.conn().execute("SELECT * FROM video_orders WHERE project_id=? ORDER BY rowid DESC", (pid,))
    return [_public(row) for row in rows]


def outstanding(pid: str, shots: set[str]) -> tuple[list[str], list[str]]:
    unknown, known = [], []
    for order in list_orders(pid):
        if order["shot_id"] not in shots:
            continue
        state = order["delivery_state"]
        if state == "unknown_submission":
            unknown.append(order["id"])
        elif state in ("accepted", "remote_completed"):
            known.append(order["id"])
    return unknown, known


def reserve(project_id: str, job_id: str, entries: list[dict]) -> dict[str, str]:
    """预占本次获批的费用。所有条目一起写入，网络提交在事务之后。"""
    if not entries:
        return {}
    with store.project_lock(project_id), store.tx() as conn:
        project = store.get(project_id)
        if not can_afford(balance(project), sum(cents(e["cost"]) for e in entries) / 100):
            raise BudgetExceeded("当前预算不足，未提交视频请求")
        now = store.now_iso()
        ids = {}
        for entry in entries:
            oid = "ord_" + uuid.uuid4().hex
            ref = {**entry.get("ref", {}), "order_id": oid, "project_id": project_id,
                   "shot_id": entry["id"], "source_hash": entry["source"], "cost": entry["cost"]}
            value = cents(entry["cost"])
            conn.execute(
                """INSERT INTO video_orders(id, project_id, job_id, shot_id, provider, source_hash,
                   approved_cents, reserved_cents, delivery_state, settlement_state, ref, created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,'reserved','reserved',?,?,?)""",
                (oid, project_id, job_id, entry["id"], entry["provider"], entry["source"],
                 value, value, json.dumps(ref, ensure_ascii=False), now, now),
            )
            ids[entry["id"]] = oid
        return ids


def can_retry_same_key(order: dict | None) -> bool:
    if order is None:
        return False
    connection = order["ref"].get("connection") or {}
    header = connection.get("idempotency_header") or ""
    return (order["delivery_state"] == "unknown_submission" and not order["remote_id"]
            and header.lower() in ("idempotency-key", "x-idempotency-key"))


def sending(order_id: str, retry_same_key: bool = False) -> None:
    with store.tx() as conn:
        order = get(order_id)
        expected = "unknown_submission" if retry_same_key and can_retry_same_key(order) else "reserved"
        changed = conn.execute(
            "UPDATE video_orders SET delivery_state='submitting',updated_at=? WHERE id=? AND delivery_state=?",
            (store.now_iso(), order_id, expected),
        ).rowcount
        if changed != 1:
            raise ValueError("订单已提交或已撤销，请检查原订单")


def accepted(order_id: str, remote_id: str) -> dict:
    with store.tx() as conn:
        order = get(order_id)
        if order["remote_id"] == remote_id:
            return {**order["ref"], "task_id": remote_id}
        if order["remote_id"] or order["delivery_state"] not in ("reserved", "submitting", "unknown_submission"):
            raise ValueError("订单远端任务号已经确定")
        conn.execute(
            """UPDATE video_orders SET remote_id=?,delivery_state='accepted',
               settlement_state='reserved',error=NULL,updated_at=? WHERE id=?""",
            (remote_id, store.now_iso(), order_id),
        )
        return {**order["ref"], "task_id": remote_id}


def rejected(order_id: str, message: str) -> None:
    with store.tx() as conn:
        conn.execute(
            """UPDATE video_orders SET delivery_state='rejected',settlement_state='released',reserved_cents=0,
               error=?,updated_at=? WHERE id=? AND remote_id IS NULL AND delivery_state IN ('reserved','submitting')""",
            (message[:500], store.now_iso(), order_id),
        )


def uncertain(order_id: str, message: str) -> None:
    with store.tx() as conn:
        conn.execute(
            """UPDATE video_orders SET delivery_state=CASE WHEN remote_id IS NULL THEN 'unknown_submission' ELSE delivery_state END,
               settlement_state='pending_reconciliation',error=?,updated_at=?
               WHERE id=? AND delivery_state IN ('submitting','accepted','remote_completed','unknown_submission')""",
            (message[:500], store.now_iso(), order_id),
        )


def remote_completed(order_id: str) -> None:
    with store.tx() as conn:
        conn.execute(
            """UPDATE video_orders SET delivery_state='remote_completed',settlement_state='reserved',
               error=NULL,updated_at=? WHERE id=? AND delivery_state='accepted'""",
            (store.now_iso(), order_id),
        )


def _finish(order_id: str, delivery: str, settlement: str, charge: bool) -> dict:
    pid = get(order_id)["project_id"]
    with store.project_lock(pid), store.tx() as conn:
        order = get(order_id)
        if order["settlement_state"] in ("estimated", "settled", "released"):
            return order
        amount = order["approved"] if charge else 0
        if amount:
            spent = cents(store.get(pid).get("video_spent")) + cents(amount)
            store.patch(pid, video_spent=spent / 100)
        conn.execute(
            """UPDATE video_orders SET delivery_state=?,settlement_state=?,settled_cents=?,reserved_cents=0,
               error=NULL,updated_at=? WHERE id=?""",
            (delivery, settlement, cents(amount), store.now_iso(), order_id),
        )
        return get(order_id)


def delivered(order_id: str) -> dict:
    return _finish(order_id, "delivered", "estimated", charge=True)


def reconcile(order_id: str, choice: str, remote_id: str | None = None) -> dict:
    order = get(order_id)
    if order["settlement_state"] != "pending_reconciliation" and order["delivery_state"] not in ("accepted", "remote_completed"):
        raise ValueError("此订单不处于待核对状态")
    if choice == "attach":
        if order["delivery_state"] != "unknown_submission" or not remote_id:
            raise ValueError("请填写供应商订单页显示的远端任务号")
        try:
            accepted(order_id, remote_id)
        except sqlite3.IntegrityError as exc:
            raise ValueError("此远端任务号已绑定其他订单") from exc
        return get(order_id)
    return _finish(order_id, "closed", "settled" if choice == "charged" else "released",
                   charge=choice == "charged")


def finish_jobs(conn, job_id: str | None = None) -> None:
    """释放确定未发送的条目。已发送但回执未知的条目保留预占。"""
    where = " AND job_id=?" if job_id else ""
    args = (store.now_iso(), job_id) if job_id else (store.now_iso(),)
    conn.execute(
        """UPDATE video_orders SET delivery_state='rejected',settlement_state='released',reserved_cents=0,updated_at=?
           WHERE delivery_state='reserved'""" + where, args,
    )
    conn.execute(
        """UPDATE video_orders SET delivery_state='unknown_submission',settlement_state='pending_reconciliation',
           error='提交请求已开始，但未确认远端任务号',updated_at=? WHERE delivery_state='submitting'""" + where, args,
    )


def recovery_ref(job: dict) -> dict | None:
    row = store.conn().execute(
        """SELECT * FROM video_orders WHERE job_id=?
           AND delivery_state IN ('accepted','remote_completed','unknown_submission')
           ORDER BY remote_id IS NULL, rowid DESC LIMIT 1""",
        (job["id"],),
    ).fetchone()
    order = _public(row)
    if order and order["remote_id"]:
        return {**order["ref"], "task_id": order["remote_id"]}
    if order and can_retry_same_key(order):
        return {**order["ref"], "retry_create": True}
    ref = job.get("provider_ref")
    if isinstance(ref, dict) and ref.get("order_id"):
        linked = get(ref["order_id"])
        if linked and linked["delivery_state"] in ("closed", "rejected", "unknown_submission"):
            return None
    return ref if isinstance(ref, dict) else None


def recover_published() -> int:
    """按验证过的 sidecar 恢复发布和结算，不重新请求远端。"""
    from .tools import artifact_io

    orders = store.conn().execute(
        "SELECT * FROM video_orders WHERE delivery_state IN ('remote_completed','accepted')"
    ).fetchall()
    count = 0
    for row in orders:
        order = _public(row)
        project = store.get(order["project_id"])
        relative = order["ref"].get("output")
        if not project or not relative:
            continue
        try:
            path = store.safe_path(project, relative)
            meta = artifact_io.read_meta(path) or {}
            if not _verified_order_metadata(order, meta, path, artifact_io):
                prepared = artifact_io.staged_meta_path(path)
                if not store.is_owned_file(prepared, "part"):
                    continue
                draft = json.loads(prepared.read_text(encoding="utf-8"))
                if not _verified_order_metadata(order, draft, path, artifact_io):
                    continue
                prepared.replace(artifact_io.meta_path(path))
                store.forget_owned_file(project, store.rel_of(project, prepared))
            delivered(order["id"])
            count += 1
        except (OSError, ValueError):
            continue
    return count


def _verified_order_metadata(order: dict, meta: object, path, artifact_io) -> bool:
    return bool(isinstance(meta, dict) and meta.get("kind") == "video"
                and meta.get("order_id") == order["id"]
                and meta.get("source_hash") == order["source_hash"] and path.is_file()
                and meta.get("bytes") == path.stat().st_size
                and meta.get("sha256") == artifact_io.sha256_file(path))

