"""项目数据存储：SQLite（WAL）+ 按项目加锁 + 修订号。

- 所有对项目字段的写入只走 patch()/mutate()：在锁内读取最新数据、只改动指定字段、rev+1，
  不存在“持有一份旧字典整份写回”的路径，因此不会丢更新。
- chat / events 是自增 id 的表，前端按 since 游标增量读取。
- 阶段产物（剧情、分镜、画风、首尾帧、视频提示词、镜头清单）按版本存在 artifacts 表，带内容哈希。
- 素材文件（图片、视频、音频）仍按原有目录规范放在项目文件夹里。
"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import config

STUDIO_DIR = ".studio"
WORK_DIR = f"{STUDIO_DIR}/work"
HISTORY_DIR = f"{STUDIO_DIR}/history"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

PROJECT_FOLDERS = [
    "01_剧情和分镜",
    "02_图片",
    "02_图片/场景",
    "02_图片/人物",
    "02_图片/道具",
    "02_图片/待生成",
    "03_视频",
    "04_声音",
    "04_声音/声音样本",
    "04_声音/配乐",
    "04_声音/音效",
    "04_声音/音轨",
    "05_成片",
    "06_脚本",
    STUDIO_DIR,
]

INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}

_DB_LOCK = threading.RLock()
_PROJECT_LOCKS: dict[str, threading.RLock] = {}
_LOCAL = threading.local()
_SCHEMA_READY: set[str] = set()


class Conflict(Exception):
    """expected_rev 与当前 rev 不一致。"""


class NotFound(Exception):
    pass


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def valid_id(value: str) -> bool:
    return bool(ID_RE.fullmatch(str(value or "")))


def content_hash(data) -> str:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- 连接

SCHEMA = """
CREATE TABLE IF NOT EXISTS migration_problems (path TEXT PRIMARY KEY, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    folder TEXT UNIQUE NOT NULL,
    rev INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS artifacts (
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    version INTEGER NOT NULL,
    hash TEXT NOT NULL,
    data TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, kind, version)
);
CREATE TABLE IF NOT EXISTS image_tasks (
    project_id TEXT NOT NULL,
    id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (project_id, id)
);
CREATE TABLE IF NOT EXISTS candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS owned_files (
    project_id TEXT NOT NULL,
    path TEXT NOT NULL,
    kind TEXT NOT NULL,
    device INTEGER NOT NULL,
    inode INTEGER NOT NULL,
    PRIMARY KEY (project_id, path)
);
CREATE TABLE IF NOT EXISTS chat (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT,
    kind TEXT NOT NULL,
    label TEXT,
    status TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0,
    message TEXT,
    error TEXT,
    result TEXT,
    provider_ref TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_chat_pid ON chat(project_id, id);
CREATE INDEX IF NOT EXISTS idx_events_pid ON events(project_id, id);
CREATE INDEX IF NOT EXISTS idx_jobs_pid ON jobs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_cand_pid ON candidates(project_id, kind, id);
CREATE TABLE IF NOT EXISTS execution_runs (
    job_id TEXT PRIMARY KEY,
    previous_job_id TEXT,
    root_job_id TEXT NOT NULL,
    attempt_no INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS execution_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    project_id TEXT,
    ts TEXT NOT NULL,
    step TEXT NOT NULL,
    message TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_execution_job ON execution_events(job_id, id);
CREATE INDEX IF NOT EXISTS idx_execution_project ON execution_events(project_id, id);
CREATE TABLE IF NOT EXISTS execution_evidence (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    kind TEXT NOT NULL,
    ts TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_execution_evidence_job ON execution_evidence(job_id, ts);
CREATE TABLE IF NOT EXISTS video_orders (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    shot_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    approved_cents INTEGER NOT NULL,
    reserved_cents INTEGER NOT NULL,
    settled_cents INTEGER NOT NULL DEFAULT 0,
    remote_id TEXT,
    delivery_state TEXT NOT NULL,
    settlement_state TEXT NOT NULL,
    ref TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_order_project ON video_orders(project_id, shot_id);
CREATE INDEX IF NOT EXISTS idx_order_job ON video_orders(job_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_order_remote ON video_orders(provider, remote_id) WHERE remote_id IS NOT NULL;
"""


def db_path() -> Path:
    return config.WORKSPACE / "studio.db"


def conn() -> sqlite3.Connection:
    """每个线程一个连接；WORKSPACE 变化（测试）时自动重连。"""
    path = db_path()
    c = getattr(_LOCAL, "conn", None)
    if c is not None and getattr(_LOCAL, "path", None) == path:
        return c
    if c is not None:
        try:
            c.close()
        except Exception:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(path), timeout=30, isolation_level=None, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=30000")
    with _DB_LOCK:
        if str(path) not in _SCHEMA_READY:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
            _SCHEMA_READY.add(str(path))
    c.execute("PRAGMA synchronous=NORMAL")
    _LOCAL.conn = c
    _LOCAL.path = path
    return c


@contextmanager
def tx():
    c = conn()
    if c.in_transaction:
        name = "nested_" + uuid.uuid4().hex
        c.execute(f"SAVEPOINT {name}")
        try:
            yield c
        except BaseException:
            c.execute(f"ROLLBACK TO {name}")
            raise
        finally:
            c.execute(f"RELEASE {name}")
        return
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise


def project_lock(pid: str) -> threading.RLock:
    with _DB_LOCK:
        lock = _PROJECT_LOCKS.get(pid)
        if lock is None:
            lock = _PROJECT_LOCKS[pid] = threading.RLock()
        return lock


# ---------------------------------------------------------------- 项目

def safe_folder_name(title: str) -> str:
    name = INVALID_CHARS.sub("_", (title or "").strip())
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = "未命名项目"
    if name.upper().split(".")[0] in RESERVED_NAMES:
        name = f"_{name}"
    return name[:80]


def unique_project_dir(title: str) -> Path:
    base = safe_folder_name(title)
    candidate = config.WORKSPACE / base
    n = 2
    while candidate.exists():
        candidate = config.WORKSPACE / f"{base}_{n}"
        n += 1
    return candidate


def _row_to_project(row) -> dict:
    data = json.loads(row["data"])
    data["id"] = row["id"]
    data["folder"] = row["folder"]
    data["rev"] = row["rev"]
    data["updated_at"] = row["updated_at"]
    return data


def create_project(title: str, idea: str = "", duration: int = 30, aspect: str = "16:9",
                   budget: float = 0.0, style: str = "", video_provider: str = "", **extra) -> dict:
    while True:
        root = unique_project_dir(title)
        try:
            root.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            continue
        break
    for folder in PROJECT_FOLDERS:
        (root / folder).mkdir(parents=True, exist_ok=True)
    pid = uuid.uuid4().hex
    fps = int(extra.pop("fps", 0) or 30)
    project = {
        "title": (title or "").strip() or root.name,
        "idea": (idea or "").strip(),
        "duration": int(duration or 30),
        "aspect": aspect or "16:9",
        "fps": fps,
        "budget": float(budget or 0),
        "budget_mode": "limited" if budget else "free_only",
        "style": (style or "").strip(),
        "video_provider": video_provider or None,
        "stage": "story",
        "stage_status": "ready",
        "pending": None,
        "session_id": None,
        "session_started": False,
        "cost": 0.0,
        "video_spent": 0.0,
        "transcript": None,
        "transcript_segments": [],
        "voiceover": None,
        "language": "auto",
        "created_at": now_iso(),
        **extra,
    }
    with tx() as c:
        c.execute(
            "INSERT INTO projects(id, folder, rev, updated_at, data) VALUES (?,?,?,?,?)",
            (pid, root.name, 1, now_iso(), json.dumps(project, ensure_ascii=False)),
        )
    project = get(pid)
    write_text(project, "06_脚本/项目说明.md",
               f"# {project['title']}\n\n"
               f"- 片长：{project['duration']} 秒\n"
               f"- 画幅：{project['aspect']}\n"
               f"- 预算：¥{project['budget']:.2f}\n"
               f"- 画风：{project['style'] or '待定'}\n\n"
               f"## 最初的想法\n\n{project['idea'] or '（未填写）'}\n")
    append_chat(project, "system", f"项目已创建：{project['title']}。文件夹结构已按规范建好。")
    log_event(project, "project_created", "项目已创建")
    return project


def get(pid: str) -> dict | None:
    if not pid or not valid_id(pid):
        return None
    row = conn().execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    return _row_to_project(row) if row else None


load_project = get


def list_projects() -> list[dict]:
    rows = conn().execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
    return [_row_to_project(r) for r in rows]


_META_KEYS = {"id", "folder", "rev", "updated_at"}


def mutate(pid: str, fn, expected_rev: int | None = None) -> dict:
    """在项目锁 + 事务内：读最新 → fn(project) → rev+1 → 写回。"""
    with project_lock(pid):
        with tx() as c:
            row = c.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
            if not row:
                raise NotFound(pid)
            if expected_rev is not None and int(expected_rev) != int(row["rev"]):
                raise Conflict(f"项目已被修改（当前版本 {row['rev']}，你的版本 {expected_rev}），请刷新后再试")
            project = _row_to_project(row)
            result = fn(project)
            if isinstance(result, dict):
                project = result
            data = {k: v for k, v in project.items() if k not in _META_KEYS}
            rev = int(row["rev"]) + 1
            updated = now_iso()
            c.execute(
                "UPDATE projects SET rev=?, updated_at=?, data=? WHERE id=?",
                (rev, updated, json.dumps(data, ensure_ascii=False, default=str), pid),
            )
        project.update({"rev": rev, "updated_at": updated, "id": pid, "folder": row["folder"]})
        return project


def patch(pid: str, expected_rev: int | None = None, **fields) -> dict:
    return mutate(pid, lambda p: p.update(fields), expected_rev=expected_rev)


def increment(pid: str, field: str, amount: float) -> dict:
    def apply(project: dict):
        project[field] = round(float(project.get(field) or 0) + float(amount or 0), 4)
    return mutate(pid, apply)


def project_dir(project: dict) -> Path:
    return config.WORKSPACE / project["folder"]


# ---------------------------------------------------------------- 产物（版本化）

def get_artifact(project: dict, kind: str):
    row = conn().execute(
        "SELECT data FROM artifacts WHERE project_id=? AND kind=? ORDER BY version DESC LIMIT 1",
        (project["id"], kind),
    ).fetchone()
    if not row or row["data"] is None:
        return None
    return json.loads(row["data"])


def artifact_hash(project: dict, kind: str) -> str:
    row = conn().execute(
        "SELECT hash, data FROM artifacts WHERE project_id=? AND kind=? ORDER BY version DESC LIMIT 1",
        (project["id"], kind),
    ).fetchone()
    if not row or row["data"] is None:
        return ""
    return row["hash"]


def put_artifact(project: dict, kind: str, data) -> str:
    """写入新版本；data=None 表示清除（历史版本仍保留）。内容不变时不新增版本。"""
    h = content_hash(data) if data is not None else ""
    with tx() as c:
        row = c.execute(
            "SELECT version, hash, data IS NULL AS cleared FROM artifacts "
            "WHERE project_id=? AND kind=? ORDER BY version DESC LIMIT 1",
            (project["id"], kind),
        ).fetchone()
        if row and ((data is None and row["cleared"]) or (data is not None and row["hash"] == h and not row["cleared"])):
            return h
        version = int(row["version"]) + 1 if row else 1
        c.execute(
            "INSERT INTO artifacts(project_id, kind, version, hash, data, created_at) VALUES (?,?,?,?,?,?)",
            (project["id"], kind, version, h,
             json.dumps(data, ensure_ascii=False) if data is not None else None, now_iso()),
        )
        c.execute(
            "DELETE FROM artifacts WHERE project_id=? AND kind=? AND version <= ?",
            (project["id"], kind, version - 20),
        )
    return h


def artifact_versions(project: dict, kind: str) -> list[dict]:
    rows = conn().execute(
        "SELECT version, hash, created_at, data IS NULL AS cleared FROM artifacts "
        "WHERE project_id=? AND kind=? ORDER BY version DESC",
        (project["id"], kind),
    ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- 图片任务

def load_image_tasks(project: dict) -> list[dict]:
    rows = conn().execute(
        "SELECT data FROM image_tasks WHERE project_id=? ORDER BY seq", (project["id"],)
    ).fetchall()
    return [json.loads(r["data"]) for r in rows]


def get_image_task(project: dict, task_id: str) -> dict | None:
    if not valid_id(task_id):
        return None
    row = conn().execute(
        "SELECT data FROM image_tasks WHERE project_id=? AND id=?", (project["id"], task_id)
    ).fetchone()
    return json.loads(row["data"]) if row else None


def put_image_task(project: dict, task: dict) -> dict:
    with tx() as c:
        row = c.execute(
            "SELECT seq FROM image_tasks WHERE project_id=? AND id=?", (project["id"], task["id"])
        ).fetchone()
        if row:
            c.execute(
                "UPDATE image_tasks SET data=? WHERE project_id=? AND id=?",
                (json.dumps(task, ensure_ascii=False), project["id"], task["id"]),
            )
        else:
            seq = c.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS s FROM image_tasks WHERE project_id=?", (project["id"],)
            ).fetchone()["s"]
            c.execute(
                "INSERT INTO image_tasks(project_id, id, seq, data) VALUES (?,?,?,?)",
                (project["id"], task["id"], seq, json.dumps(task, ensure_ascii=False)),
            )
    return task


def update_image_task(project: dict, task_id: str, **fields) -> dict | None:
    with project_lock(project["id"]):
        task = get_image_task(project, task_id)
        if not task:
            return None
        task.update(fields)
        task["updated_at"] = now_iso()
        return put_image_task(project, task)


# ---------------------------------------------------------------- 候选音频（TTS / 配乐 / 音效）

def add_candidate(project: dict, kind: str, item: dict, *, owned: bool = False) -> None:
    with tx() as c:
        c.execute(
            "INSERT INTO candidates(project_id, kind, path, data, created_at) VALUES (?,?,?,?,?)",
            (project["id"], kind, item.get("path", ""), json.dumps(item, ensure_ascii=False), now_iso()),
        )
        if owned and item.get("path"):
            path = safe_path(project, item["path"])
            scope = "image_candidate" if kind == "image" else "audio_candidate"
            register_owned_file(path, scope)
            sidecar = path.with_name(path.name + ".meta.json")
            if sidecar.is_file():
                register_owned_file(sidecar, scope)


def list_candidates(project: dict, kinds: list[str]) -> list[dict]:
    q = ",".join("?" for _ in kinds)
    rows = conn().execute(
        f"SELECT id, kind, data, created_at FROM candidates WHERE project_id=? AND kind IN ({q}) ORDER BY id DESC",
        (project["id"], *kinds),
    ).fetchall()
    out = []
    for r in rows:
        item = json.loads(r["data"])
        item["kind"] = r["kind"]
        item["candidate_id"] = r["id"]
        item.setdefault("created_at", r["created_at"])
        out.append(item)
    return out


def delete_candidate(project: dict, candidate_id: int) -> None:
    with tx() as c:
        c.execute("DELETE FROM candidates WHERE project_id=? AND id=?", (project["id"], candidate_id))


# ---------------------------------------------------------------- chat / events

def append_chat(project: dict, role: str, content: str, kind: str = "text", **extra) -> dict:
    msg = {"ts": now_iso(), "role": role, "content": content, "kind": kind, **extra}
    with tx() as c:
        cur = c.execute(
            "INSERT INTO chat(project_id, ts, data) VALUES (?,?,?)",
            (project["id"], msg["ts"], json.dumps(msg, ensure_ascii=False, default=str)),
        )
        msg["id"] = cur.lastrowid
    return msg


def read_chat(project: dict, since: int = 0, limit: int = 300) -> list[dict]:
    if since:
        rows = conn().execute(
            "SELECT id, data FROM chat WHERE project_id=? AND id>? ORDER BY id LIMIT ?",
            (project["id"], since, limit),
        ).fetchall()
    else:
        rows = conn().execute(
            "SELECT id, data FROM (SELECT id, data FROM chat WHERE project_id=? ORDER BY id DESC LIMIT ?) ORDER BY id",
            (project["id"], limit),
        ).fetchall()
    return [{**json.loads(r["data"]), "id": r["id"]} for r in rows]


def log_event(project: dict, event: str, message: str, **data) -> None:
    payload = {"ts": now_iso(), "event": event, "message": message, "data": data}
    with tx() as c:
        c.execute(
            "INSERT INTO events(project_id, ts, data) VALUES (?,?,?)",
            (project["id"], payload["ts"], json.dumps(payload, ensure_ascii=False, default=str)),
        )


def read_events(project: dict, since: int = 0, limit: int = 120) -> list[dict]:
    if since:
        rows = conn().execute(
            "SELECT id, data FROM events WHERE project_id=? AND id>? ORDER BY id LIMIT ?",
            (project["id"], since, limit),
        ).fetchall()
    else:
        rows = conn().execute(
            "SELECT id, data FROM (SELECT id, data FROM events WHERE project_id=? ORDER BY id DESC LIMIT ?) ORDER BY id",
            (project["id"], limit),
        ).fetchall()
    return [{**json.loads(r["data"]), "id": r["id"]} for r in rows]


def last_ids(project: dict) -> dict:
    c = conn()
    chat_id = c.execute("SELECT COALESCE(MAX(id),0) AS m FROM chat WHERE project_id=?", (project["id"],)).fetchone()["m"]
    ev_id = c.execute("SELECT COALESCE(MAX(id),0) AS m FROM events WHERE project_id=?", (project["id"],)).fetchone()["m"]
    return {"chat": int(chat_id), "events": int(ev_id)}


# ---------------------------------------------------------------- 文件

def safe_path(project: dict, relative: str) -> Path:
    root = project_dir(project).resolve()
    target = (root / str(relative or "")).resolve()
    if target != root and root not in target.parents:
        raise ValueError("路径越界")
    return target


def is_internal(relative: str) -> bool:
    parts = Path(str(relative or "").replace("\\", "/")).parts
    return any(part.casefold() == STUDIO_DIR for part in parts)


def rel_of(project: dict, path: Path) -> str:
    return Path(path).resolve().relative_to(project_dir(project).resolve()).as_posix()


def write_text(project: dict, relative: str, text: str) -> Path:
    path = safe_path(project, relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    reserve_owned_part(tmp)
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path


def read_text(project: dict, relative: str) -> str:
    return safe_path(project, relative).read_text(encoding="utf-8")


def work_dir(project: dict, name: str) -> Path:
    if not name or name in (".", "..") or INVALID_CHARS.search(name):
        raise ValueError("无效的工作目录名称")
    path = project_dir(project).resolve() / WORK_DIR / name
    if path != safe_path(project, f"{WORK_DIR}/{name}"):
        raise ValueError("工作目录不能指向其他目录")
    try:
        path.mkdir(parents=True)
    except FileExistsError:
        if not path.is_dir():
            raise
    else:
        register_owned_file(path, "work")
    return path


_OWNED_PREFIXES = {
    "work": {WORK_DIR},
    "history": {HISTORY_DIR},
    "trash": {".studio/trash"},
    "normalized": {".studio/norm", ".studio/cache/norm"},
    "image_candidate": {"02_图片/候选"},
    "audio_candidate": {"04_声音/声音样本", "04_声音/配乐", "04_声音/音效"},
    "execution_evidence": {".studio/execution"},
}


def _owned_location(path: Path, kind: str):
    workspace = config.WORKSPACE.resolve()
    path = Path(path).absolute()
    if not path.is_relative_to(workspace) or path.resolve() != path:
        return None
    parts = path.relative_to(workspace).parts
    if len(parts) < 3:
        return None
    relative = Path(*parts[1:]).as_posix()
    if kind == "part":
        if path.suffix.lower() != ".part" or parts[1] not in PROJECT_FOLDERS:
            return None
    elif not any(relative.startswith(prefix + "/") for prefix in _OWNED_PREFIXES.get(kind, ())):
        return None
    row = conn().execute("SELECT id FROM projects WHERE folder=?", (parts[0],)).fetchone()
    return (row["id"], relative) if row else None


def register_owned_file(path: Path, kind: str) -> None:
    location = _owned_location(path, kind)
    if not location:
        return
    info = path.stat()
    with tx() as c:
        c.execute("INSERT OR REPLACE INTO owned_files(project_id,path,kind,device,inode) VALUES(?,?,?,?,?)",
                  (*location, kind, info.st_dev, info.st_ino))


def reserve_owned_part(path: Path) -> None:
    """Reserve a previously unused temporary name and record the created file identity."""
    if not path.parent.is_dir() or not _owned_location(path, "part"):
        return
    try:
        with path.open("xb"):
            pass
    except FileExistsError:
        if not is_owned_file(path, "part"):
            raise ValueError("临时文件名已被其他文件占用")
    else:
        register_owned_file(path, "part")


def is_owned_file(path: Path, kind: str) -> bool:
    try:
        location = _owned_location(path, kind)
        if not location:
            return False
        identity = path.stat()
    except OSError:
        return False
    return conn().execute("SELECT 1 FROM owned_files WHERE project_id=? AND path=? AND kind=? AND device=? AND inode=?",
                          (*location, kind, identity.st_dev, identity.st_ino)).fetchone() is not None


def owned_entries(project: dict) -> list[dict]:
    return [dict(row) for row in conn().execute(
        "SELECT path, kind FROM owned_files WHERE project_id=? ORDER BY path DESC", (project["id"],),
    )]


def forget_owned_file(project: dict, relative: str) -> None:
    with tx() as c:
        c.execute("DELETE FROM owned_files WHERE project_id=? AND path=?", (project["id"], relative))


def move_to_history(project: dict, relative: str, keep: int | None = 5, *, snapshot=False) -> str | None:
    """把即将被覆盖的文件移到 .studio/history/<时间戳>/<原路径>；每个原路径保留最近 keep 个版本。"""
    try:
        src = safe_path(project, relative)
    except ValueError:
        return None
    if not src.is_file() or src != project_dir(project).resolve() / relative:
        return None
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f") + f"_{uuid.uuid4().hex[:4]}"
    rel = str(relative).replace("\\", "/")
    dst = safe_path(project, f"{HISTORY_DIR}/{stamp}/{rel}")
    if dst != project_dir(project).resolve() / HISTORY_DIR / stamp / rel:
        raise ValueError("历史目录不能指向其他位置")
    dst.parent.mkdir(parents=True, exist_ok=True)
    archive = shutil.copy2 if snapshot else shutil.move
    archive(str(src), str(dst))
    register_owned_file(dst, "history")
    sidecar = src.with_name(src.name + ".meta.json")
    if sidecar.exists():
        history_sidecar = dst.with_name(dst.name + ".meta.json")
        archive(str(sidecar), str(history_sidecar))
        register_owned_file(history_sidecar, "history")
    if keep is not None:
        _prune_history(project, rel, keep)
    return rel_of(project, dst)


def _prune_history(project: dict, rel: str, keep: int) -> None:
    root = safe_path(project, HISTORY_DIR)
    if not root.exists():
        return
    versions = sorted((d / rel for d in root.iterdir() if is_owned_file(d / rel, "history")), key=lambda path: path.parts)
    for path in versions[:-keep] if keep > 0 else versions:
        try:
            path.unlink(missing_ok=True)
            forget_owned_file(project, rel_of(project, path))
            meta = path.with_name(path.name + ".meta.json")
            if is_owned_file(meta, "history"):
                meta.unlink(missing_ok=True)
                forget_owned_file(project, rel_of(project, meta))
            for directory in path.parents:
                if directory == root:
                    break
                directory.rmdir()
        except OSError:
            pass


_KINDS = {
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image", ".gif": "image",
    ".mp4": "video", ".mov": "video", ".webm": "video", ".mkv": "video",
    ".mp3": "audio", ".wav": "audio", ".m4a": "audio", ".ogg": "audio", ".flac": "audio",
    ".aac": "audio", ".opus": "audio", ".aif": "audio", ".aiff": "audio", ".wma": "audio",
}


def file_kind(name: str) -> str:
    return _KINDS.get(Path(name).suffix.lower(), "text")


def _hidden(name: str) -> bool:
    return name == STUDIO_DIR or name.endswith((".part", ".meta.json"))


def list_dir(project: dict, relative: str = "") -> dict:
    """按目录列出一层（不递归），隐藏 .studio 和临时/附属文件。"""
    relative = (relative or "").strip("/")
    if is_internal(relative):
        raise ValueError("内部目录不可浏览")
    base = safe_path(project, relative)
    dirs, files = [], []
    if base.is_dir():
        with os.scandir(base) as it:
            for entry in it:
                if _hidden(entry.name):
                    continue
                rel = f"{relative}/{entry.name}" if relative else entry.name
                if entry.is_dir():
                    dirs.append({"path": rel, "name": entry.name})
                else:
                    st = entry.stat()
                    files.append({
                        "path": rel, "name": entry.name, "size": st.st_size,
                        "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                        "kind": file_kind(entry.name),
                    })
    dirs.sort(key=lambda d: d["name"])
    files.sort(key=lambda f: f["name"])
    return {"dir": relative, "dirs": dirs, "files": files}


def list_files(project: dict, under: str = "", kinds: set[str] | None = None) -> list[dict]:
    """递归列出某个子目录下的文件（不截断，跳过 .studio）。"""
    root = project_dir(project)
    start = safe_path(project, under)
    rows = []
    if not start.exists():
        return rows
    for dirpath, dirnames, filenames in os.walk(start):
        dirnames[:] = [d for d in dirnames if d != STUDIO_DIR]
        for name in filenames:
            if _hidden(name):
                continue
            kind = file_kind(name)
            if kinds and kind not in kinds:
                continue
            full = Path(dirpath) / name
            st = full.stat()
            rows.append({
                "path": full.relative_to(root).as_posix(), "name": name, "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                "kind": kind,
            })
    rows.sort(key=lambda x: x["path"])
    return rows


# ---------------------------------------------------------------- 从旧版 JSON 迁移

def _read_json_file(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _read_jsonl_file(path: Path) -> list[dict]:
    rows = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if line:
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    rows.append(value)
            except Exception:
                continue
    return rows


LEGACY_FILES = ("project.json", "artifacts.json", "shots.json", "image_tasks.json",
                "chat.jsonl", "events.jsonl", "tts_candidates.json", "audio_candidates.json")


def _legacy_diagnostics(studio):
    from .schema import parse_seconds
    warnings = []
    for name in LEGACY_FILES:
        path = studio / name
        if not path.is_file():
            continue
        try:
            raw = path.read_text(encoding="utf-8-sig")
            if name.endswith("jsonl"):
                for n, line in enumerate(raw.splitlines(), 1):
                    if not line.strip():
                        continue
                    try:
                        if not isinstance(json.loads(line), dict):
                            raise ValueError("该行不是记录")
                    except ValueError as exc:
                        warnings.append({"path": name, "line": n, "reason": str(exc)})
                continue
            data = json.loads(raw)
            expected = dict if name in ("artifacts.json", "project.json") else list
            if not isinstance(data, expected):
                raise ValueError("顶层数据结构错误")
            if isinstance(data, list):
                seen = set()
                for n, row in enumerate(data, 1):
                    reason = None
                    if not isinstance(row, dict):
                        reason = "该项不是记录"
                    elif name in ("shots.json", "image_tasks.json"):
                        key = row.get("id", "")
                        if not isinstance(key, str) or not valid_id(key) or key in seen:
                            reason = "ID 无效或重复"
                        else:
                            seen.add(key)
                            if name == "shots.json":
                                try:
                                    parse_seconds(row.get("duration"))
                                except ValueError as exc:
                                    reason = str(exc)
                    if reason:
                        warnings.append({"path": name, "row": n, "reason": reason})
        except (ValueError, OSError) as exc:
            warnings.append({"path": name, "reason": str(exc)})
    return warnings


def _migration_problem(path, reason):
    from . import logs
    with tx() as c:
        c.execute("INSERT OR REPLACE INTO migration_problems(path, reason) VALUES (?, ?)", (str(path), reason))
    logs.get("migration").warning("%s: %s", path, reason)


def migration_problems():
    return [dict(row) for row in conn().execute("SELECT path, reason FROM migration_problems ORDER BY path")]


def _legacy_shots(shots) -> list[dict]:
    if not isinstance(shots, list):
        return []

    def clean(value: str, fallback: str) -> str:
        return re.sub(r"\s+", "", INVALID_CHARS.sub("_", value.strip()))[:40] or fallback

    from .schema import parse_seconds
    result = []
    seen = set()
    for shot in shots:
        sid = shot.get("id") if isinstance(shot, dict) else None
        if not isinstance(sid, str) or not valid_id(sid) or sid in seen:
            continue
        try:
            shot = {**shot, "duration": parse_seconds(shot.get("duration"))}
        except ValueError:
            continue
        seen.add(sid)
        scene = clean(str(shot.get("scene") or "场景"), "场景")
        number = clean(str(shot.get("shot") or shot.get("id") or "1"), "1")
        folder = shot.get("folder")
        if not isinstance(folder, str) or not folder or folder in {".", ".."} or INVALID_CHARS.search(folder):
            folder = f"{scene}_{number}"
        result.append({**shot, "folder": folder, "legacy_folder": True})
    return result


def _import_legacy_project(d: Path, pid: str, data: dict) -> dict:
    from . import defaults, pipeline
    from .tools import video_providers

    studio = d / STUDIO_DIR
    artifacts = _read_json_file(studio / "artifacts.json", {})
    if not isinstance(artifacts, dict):
        artifacts = {}
    storyboard = artifacts.get("storyboard")
    storyboard = storyboard if isinstance(storyboard, dict) else {}
    shots = _legacy_shots(_read_json_file(studio / "shots.json", None) or storyboard.get("shots"))
    provider = video_providers.get(data.get("video_provider"))
    if provider and not (provider.caps.needs_first_frame or provider.caps.needs_last_frame) and artifacts.get("video_prompts"):
        # Completed v1 projects could skip both stages for a provider that renders without frames.
        if not artifacts.get("style"):
            artifacts["style"] = {"style_prompt": data.get("style") or "", "characters": [], "props": [], "images_skipped": True}
        if not artifacts.get("keyframes"):
            artifacts["keyframes"] = {"shots": [], "not_required": True}
    updated = data.get("updated_at") or now_iso()
    data = {k: v for k, v in data.items() if k not in _META_KEYS}
    data["_legacy_fps_declared"] = bool(data.get("fps"))
    data.setdefault("fps", defaults.DEFAULT_FPS)
    data.setdefault("language", "auto")
    data.setdefault("transcript_segments", [])
    if data.get("video_provider"):
        data["video_provider"] = video_providers.normalize_id(data["video_provider"])
    if data.get("stage_status") == "running":
        data["stage_status"] = "ready"
    data["_legacy_media_pending"] = True
    with tx() as c:
        c.execute("INSERT INTO projects(id, folder, rev, updated_at, data) VALUES (?,?,?,?,?)",
                  (pid, d.name, 1, updated, json.dumps(data, ensure_ascii=False)))
        project = get(pid)
        put_artifact(project, "migration_warnings", _legacy_diagnostics(studio))
        for kind in pipeline.ARTIFACT_DEPS:
            artifact = artifacts.get(kind)
            if isinstance(artifact, dict) and artifact:
                if kind == "storyboard":
                    artifact = {**artifact, "shots": shots}
                put_artifact(project, kind, {**artifact, "source_hash": pipeline._source(project, kind)})
        if shots:
            put_artifact(project, "shots", shots)
        tasks = _read_json_file(studio / "image_tasks.json", [])
        for task in tasks if isinstance(tasks, list) else []:
            if isinstance(task, dict) and isinstance(task.get("id"), str) and valid_id(task["id"]):
                put_image_task(project, task)
        for fname, default_kind in (("tts_candidates.json", "tts"), ("audio_candidates.json", "music")):
            source = _read_json_file(studio / fname, [])
            if isinstance(source, list):
                for item in reversed(source):
                    if isinstance(item, dict):
                        add_candidate(project, "sfx" if item.get("kind") == "sfx" else default_kind, item)
        for table in ("chat", "events"):
            for item in _read_jsonl_file(studio / f"{table}.jsonl"):
                c.execute(f"INSERT INTO {table}(project_id, ts, data) VALUES (?,?,?)",
                          (pid, item.get("ts", now_iso()), json.dumps(item, ensure_ascii=False)))
    return project


def migrate_legacy(workspace: Path | None = None) -> list[str]:
    """把旧版 .studio/*.json(l) 导入 SQLite；原文件改名为 .bak。幂等。"""
    from . import pipeline

    workspace = Path(workspace or config.WORKSPACE).resolve()
    if workspace != config.WORKSPACE.resolve():
        raise ValueError("迁移目录必须与工作台配置的 WORKSPACE 一致")
    workspace.mkdir(parents=True, exist_ok=True)
    migrated = []
    for d in sorted(workspace.iterdir()):
        studio = d / STUDIO_DIR
        meta = studio / "project.json"
        if not d.is_dir() or d.resolve() != d or studio.resolve() != studio or not meta.is_file() or meta.is_symlink():
            continue
        data = _read_json_file(meta, None)
        if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not valid_id(data["id"]):
            _migration_problem(meta, "项目 JSON 无法解析、缺少 ID 或 ID 无效")
            continue
        pid = data["id"]
        with project_lock(pid):
            project = get(pid)
            if project and project["folder"] != d.name:
                _migration_problem(meta, f"项目 ID 与 {project['folder']} 重复")
                continue
            if not project or project.get("_legacy_media_pending"):
                with tx() as c:
                    c.execute("DELETE FROM migration_problems WHERE path=?", (str(meta),))
            if project is None:
                project = _import_legacy_project(d, pid, data)
                migrated.append(d.name)
            if project.get("_legacy_media_pending"):
                pipeline.adopt_legacy_media(project)
                patch(pid, _legacy_media_pending=False)
            # Keep project.json until the very last operation so an interrupted rename can be retried.
            for fname in (*LEGACY_FILES[1:], LEGACY_FILES[0]):
                src = studio / fname
                if src.is_file() and not src.is_symlink():
                    backup = src.with_name(src.name + ".bak")
                    if backup.exists():
                        backup = src.with_name(f"{src.name}.{uuid.uuid4().hex[:8]}.bak")
                    os.replace(src, backup)
    for project in list_projects():
        if "_legacy_media_pending" not in project:
            continue
        audit = get_artifact(project, "migration_audit")
        if audit and audit.get("schema_version") == 2:
            continue
        # A subsequent edit or human review belongs to the user.
        if audit:
            latest = get_artifact(project, "delivery_review") or {}
            if (not latest.get("legacy") or latest.get("version") != audit.get("version")
                    or any(i.get("confirmed") for i in latest.get("issues", []))
                    or any(len(artifact_versions(project, k)) > 1 for k in pipeline.ARTIFACT_DEPS)):
                continue
        with project_lock(project["id"]):
            pipeline.adopt_legacy_media(project)
    return migrated
