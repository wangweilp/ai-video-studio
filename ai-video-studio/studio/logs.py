"""结构化日志：logs/app.log，JSON 行，10MB × 3 轮转。"""

import json
import logging
import logging.handlers
from datetime import datetime
from pathlib import Path

from .redaction import redact

_CONFIGURED = False


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage(), 8000),
        }
        for key in ("job_id", "project_id", "kind", "elapsed", "status"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info), 8000)
        return json.dumps(payload, ensure_ascii=False, default=str)


class _ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record), 8000)


def setup(log_dir: Path) -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        log_dir / "app.log", maxBytes=10 * 1024 * 1024, backupCount=3, encoding="utf-8",
    )
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger("studio")
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    console = logging.StreamHandler()
    console.setFormatter(_ConsoleFormatter("[%(levelname)s] %(name)s: %(message)s"))
    root.addHandler(console)
    _CONFIGURED = True


def rotating_writer(path: Path, max_bytes: int = 10 * 1024 * 1024, backups: int = 3):
    """给子进程 stdout 用的轮转写入器（返回一个 write(line: bytes) 函数和 close）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger = logging.Logger(f"proc:{path.name}")
    logger.addHandler(handler)

    def write(line: bytes) -> None:
        logger.info(redact(line.decode("utf-8", "replace").rstrip("\r\n"), 8000))

    def close() -> None:
        handler.close()

    return write, close


def get(name: str) -> logging.Logger:
    return logging.getLogger(f"studio.{name}")
