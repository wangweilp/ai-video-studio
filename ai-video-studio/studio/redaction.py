"""日志与诊断文本使用的脱敏边界。"""

import os
import re
import time
from functools import lru_cache

from . import secrets

_LINK = re.compile(r"(?i)\b(?:https?|wss?)://[^\s<>\x22\x27\u3000]+")
_REASONING = re.compile(r"(?is)<(think|thinking|analysis|reasoning)\b[^>]*>.*?(?:</\1\s*>|$)")
_BEARER = re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9+/_=.-]+")
_KEY = re.compile(r"(?i)\b(?:sk-|ghp_|gho_|github_pat_|hf_)[A-Za-z0-9_-]{8,}")
_ASSIGNMENT = re.compile(
    r"""(?ix)
    (\b(?:[a-z_]*(?:api[_-]?key|access[_-]?key|auth[_-]?token|client[_-]?secret)[a-z_]*|
       key|token|x[_-]?studio[_-]?token|authorization|cookie|password|secret|signature|
       api[_-]?secret|reasoning_content|chain_of_thought)\b["']?\s*[:=]\s*)
    (?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;}\]]+)
    """
)
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@lru_cache(maxsize=1)
def _configured_values(window: int) -> tuple[str, ...]:
    del window
    found = {os.getenv(name, "") for name in (*secrets.NAMES, "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY",
                                               "HF_TOKEN", "GITHUB_TOKEN", "STUDIO_TOKEN", "X_STUDIO_TOKEN")}
    for name in secrets.NAMES:
        try:
            found.add(secrets.get(name))
        except (OSError, UnicodeError, ValueError):
            pass
    return tuple(sorted((v for v in found if len(v) >= 6), key=len, reverse=True))


def redact(text: object, limit: int = 4000) -> str:
    value = str(text or "")
    for secret in _configured_values(int(time.monotonic()) // 30):
        value = value.replace(secret, "[已脱敏]")
    value = _REASONING.sub("[内部内容已省略]", value)
    value = _LINK.sub("[链接已隐藏]", value)
    value = _BEARER.sub("[凭据已脱敏]", value)
    value = _KEY.sub("[凭据已脱敏]", value)
    value = _ASSIGNMENT.sub(r"\1[已脱敏]", value)
    return _CONTROLS.sub("", value)[:limit]

