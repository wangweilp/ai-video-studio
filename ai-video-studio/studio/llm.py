"""导演 LLM 通道：Claude Code CLI 优先，失败时退回 kedaya（OpenAI 兼容）。

项目字段（session_id、cost、last_provider）只通过 store.mutate/increment 修改，不整份写回。
"""

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

from . import config, execution, jobs, proc, prompts, store

DISALLOWED_TOOLS = "*"

_PREFLIGHT = {"ts": 0.0, "ok": False, "message": "尚未检测"}
_RATE_LIMIT_UNTIL = 0.0
_CLAUDE_DOWN_UNTIL = 0.0


def _claude_env() -> dict:
    try:
        data = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8"))
        env = data.get("env")
        return env if isinstance(env, dict) else {}
    except Exception:
        return {}


def has_claude_key() -> bool:
    return bool(_claude_env().get("ANTHROPIC_AUTH_TOKEN"))


def claude_cached() -> dict:
    """不发网络请求，只返回最近一次检测结果（健康检查用）。"""
    if time.time() < max(_RATE_LIMIT_UNTIL, _CLAUDE_DOWN_UNTIL):
        return {"ok": False, "message": "Claude 通道刚限流或超时，5 分钟后可重试", "model": config.CLAUDE_MODEL}
    if _PREFLIGHT["ts"] == 0:
        return {"ok": None, "message": "尚未检测（点「测试连接」）", "model": config.CLAUDE_MODEL}
    return dict(_PREFLIGHT)


def claude_preflight(force: bool = False) -> dict:
    global _PREFLIGHT
    if time.time() < max(_RATE_LIMIT_UNTIL, _CLAUDE_DOWN_UNTIL):
        return claude_cached()
    if not force and time.time() - _PREFLIGHT["ts"] < 300:
        return dict(_PREFLIGHT)
    env = _claude_env()
    key = env.get("ANTHROPIC_AUTH_TOKEN", "")
    base = (env.get("ANTHROPIC_BASE_URL") or "https://kedaya.ai/v1").rstrip("/")
    model = env.get("ANTHROPIC_MODEL") or "claude-opus-5-5"
    if not key:
        _PREFLIGHT = {"ts": time.time(), "ok": False, "message": "没有找到 Claude Code 的 API 配置", "model": model}
        return dict(_PREFLIGHT)
    try:
        with httpx.Client(timeout=10) as client:
            r = client.post(base + "/messages",
                            headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                            json={"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]})
        if r.status_code == 200:
            _PREFLIGHT = {"ts": time.time(), "ok": True, "message": "ok", "model": model}
        else:
            _PREFLIGHT = {"ts": time.time(), "ok": False, "message": f"Claude 通道返回 HTTP {r.status_code}", "model": model}
    except httpx.HTTPError:
        _PREFLIGHT = {"ts": time.time(), "ok": False, "message": "Claude 通道连接失败", "model": model}
    return dict(_PREFLIGHT)


def _base_command() -> list[str]:
    binary = config.CLAUDE_BIN
    lower = binary.lower()
    if lower.endswith((".cmd", ".bat")):
        return ["cmd.exe", "/c", binary]
    if lower.endswith(".ps1"):
        return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", binary]
    return [binary]


def _clean_json_text(text: str) -> str:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s*```$", "", text).strip()


def _friendly_text(text: str) -> str:
    text = (text or "").strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            for key in ("message", "reply", "content", "text", "answer"):
                if isinstance(data.get(key), str) and data[key].strip():
                    return data[key].strip()
    except Exception:
        pass
    return text


def parse_json_text(text: str):
    cleaned = _clean_json_text(text)
    if not cleaned:
        raise ValueError("模型没有返回内容")
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    start = cleaned.find("{")
    if start >= 0:
        try:
            obj, _ = json.JSONDecoder().raw_decode(cleaned[start:])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    raise ValueError("模型返回的不是合法 JSON")


def _parse_cli_output(stdout: str) -> dict:
    stdout = (stdout or "").strip()
    if not stdout:
        raise ValueError("Claude Code 没有输出")
    try:
        data = json.loads(stdout)
        if isinstance(data, dict) and ("result" in data or data.get("type") == "result"):
            return data
    except Exception:
        pass
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                if isinstance(data, dict) and data.get("type") == "result":
                    return data
            except Exception:
                continue
    raise ValueError("无法解析 Claude Code 输出")


class ResumeError(Exception):
    pass


class ProviderUnavailable(Exception):
    pass


def _upstream(address):
    try:
        return urlsplit(address).hostname or "由客户端配置决定"
    except ValueError:
        return "由客户端配置决定"


def _session_id(value):
    try:
        return str(UUID(value)) if isinstance(value, str) else None
    except ValueError:
        return None


class _ClaudeStream:
    def __init__(self, fields):
        self.fields = fields
        self.result = None
        self.public_text = ""
        self.last_update = 0.0
        self.session = None
        self.model = None
        self.preview_changed = False

    def flush(self):
        if self.preview_changed:
            execution.draft(self.public_text, **self.fields)
            self.preview_changed = False
            self.last_update = time.monotonic()

    def update_session(self, message):
        session = _session_id(message.get("session_id"))
        if session and session != self.session:
            self.session = session
            execution.emit("session", "CLI 已返回会话 ID", session_id=session, **self.fields)

    def update_model(self, model):
        if isinstance(model, str) and model and self.model != model:
            self.model = model
            execution.emit("model", "收到上游响应的模型值", model=model, model_source="response", **self.fields)

    def on_line(self, line):
        try:
            message = json.loads(line)
        except ValueError:
            return
        if not isinstance(message, dict) or message.get("parent_tool_use_id"):
            return
        kind = message.get("type")
        if kind == "system" and message.get("subtype") == "init":
            self.update_session(message)
            execution.emit("waiting", "CLI 已初始化，等待公开输出",
                           model=message.get("model"), model_source="configuration",
                           tool_version=message.get("claude_code_version"), **self.fields)
        elif kind == "system" and message.get("subtype") == "api_retry":
            execution.emit("retry", "Claude Code 正在重试上游请求", retry_number=message.get("attempt"),
                           retry_delay_ms=message.get("retry_delay_ms"), http_status=message.get("error_status"), **self.fields)
        elif kind == "stream_event":
            event = message.get("event") or {}
            if event.get("type") == "message_start":
                self.update_model((event.get("message") or {}).get("model"))
            delta = event.get("delta") or {}
            text = delta.get("text")
            if event.get("type") == "content_block_delta" and delta.get("type") == "text_delta" and isinstance(text, str):
                self.public_text = (self.public_text + text)[-8000:]
                self.preview_changed = True
                if time.monotonic() - self.last_update >= .8:
                    self.flush()
        elif kind == "assistant":
            self.update_session(message)
            self.update_model((message.get("message") or {}).get("model"))
        elif kind == "result":
            self.result = message
            self.update_session(message)
            self.flush()


def _run_cli(prompt: str, session_id: str | None, timeout: int) -> dict:
    global _RATE_LIMIT_UNTIL
    cmd = _base_command() + ["-p", "--input-format", "text",
            "--output-format", "stream-json", "--verbose", "--include-partial-messages",
            "--max-turns", "1", "--disallowedTools", DISALLOWED_TOOLS]
    session_id = _session_id(session_id)
    if session_id:
        cmd += ["--resume", session_id]
    env = os.environ.copy()
    env.setdefault("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
    fields = {"tool": "claude_code", "attempt_id": uuid4().hex}
    claude_settings = _claude_env()
    address = env.get("ANTHROPIC_BASE_URL") or claude_settings.get("ANTHROPIC_BASE_URL") or ""
    execution.emit("tool_started", "启动本机 Claude Code", **fields,
                   upstream=_upstream(address), model=env.get("ANTHROPIC_MODEL") or claude_settings.get("ANTHROPIC_MODEL"),
                   model_source="configuration", prompt_hash=hashlib.sha256(prompt.encode()).hexdigest(),
                   template_hash=hashlib.sha256(prompts.DIRECTOR_SYSTEM.encode()).hexdigest(), resume=bool(session_id))
    stream = _ClaudeStream(fields)
    try:
        with tempfile.TemporaryDirectory(prefix="studio-director-") as temporary:
            system_prompt = Path(temporary) / "director.txt"
            system_prompt.write_text(prompts.DIRECTOR_SYSTEM, encoding="utf-8")
            r = proc.run_stream([*cmd, "--append-system-prompt-file", str(system_prompt)], timeout=timeout,
                                cwd=str(config.BASE_DIR), input=prompt, env=env, on_line=stream.on_line)
    except subprocess.TimeoutExpired:
        execution.emit("tool_failed", "等待 Claude Code 超时", **fields)
        raise
    except OSError:
        execution.emit("tool_failed", "无法启动本机 Claude Code", **fields)
        raise
    finally:
        stream.flush()
    stdout, stderr = r.stdout or "", r.stderr or ""
    if r.returncode != 0:
        combined = stdout + "\n" + stderr
        lower = combined.lower()
        execution.emit("tool_failed", "Claude Code 进程退出", exit_code=r.returncode, **fields)
        if session_id and ("no conversation" in lower or "not found" in lower):
            raise ResumeError(stderr.strip() or "resume failed")
        if "429" in lower or "rate limit" in lower:
            _RATE_LIMIT_UNTIL = time.time() + 300
        if any(k in lower for k in ("503", "no available accounts", "api_error", "429", "rate limit")):
            raise ProviderUnavailable("Claude Code 上游暂不可用或限流")
        raise RuntimeError(f"Claude Code 退出码 {r.returncode}")
    _RATE_LIMIT_UNTIL = 0.0
    result = stream.result or _parse_cli_output(stdout)
    if stream.session:
        result["session_id"] = stream.session
    execution.emit("tool_result", "收到 Claude Code 最终响应", ok=not result.get("is_error"), **fields)
    return result


def _record_claude(project: dict, raw: dict) -> None:
    session_id = _session_id(raw.get("session_id"))
    cost = float(raw.get("total_cost_usd") or 0)

    def apply(p: dict):
        if session_id:
            p["session_id"] = session_id
            p["session_started"] = True
        p["cost"] = round(float(p.get("cost") or 0) + cost, 4)
        p["last_provider"] = "claude"
    fresh = store.mutate(project["id"], apply)
    project.update({k: fresh.get(k) for k in ("session_id", "session_started", "cost", "last_provider", "rev")})


def _claude_once(project: dict, prompt: str) -> dict:
    try:
        return _run_cli(prompt, project.get("session_id"), config.CLAUDE_TIMEOUT)
    except ResumeError:
        execution.emit("retry", "原 Claude 会话不可恢复，创建新会话", tool="claude_code")
        store.patch(project["id"], session_id=None)
        project["session_id"] = None
        return _run_cli(prompt, None, config.CLAUDE_TIMEOUT)


def _call_claude_json(project: dict, prompt: str, retry_json: bool = True) -> dict:
    global _CLAUDE_DOWN_UNTIL
    last_error, current_prompt = "", prompt
    for attempt in range(2 if retry_json else 1):
        try:
            raw = _claude_once(project, current_prompt)
        except subprocess.TimeoutExpired:
            _CLAUDE_DOWN_UNTIL = time.time() + 300
            return {"ok": False, "error": f"Claude Code 超时（{config.CLAUDE_TIMEOUT} 秒）", "provider": "claude"}
        except jobs.Cancelled:
            raise
        except Exception as exc:
            return {"ok": False, "error": str(exc), "provider": "claude"}
        _record_claude(project, raw)
        text = raw.get("result") or ""
        if raw.get("is_error"):
            last_error = "Claude Code 返回失败状态"
            break
        try:
            data = parse_json_text(text)
            if not isinstance(data, dict):
                raise ValueError("返回 JSON 不是对象")
            return {"ok": True, "data": data, "text": text, "provider": "claude"}
        except Exception as exc:
            last_error = str(exc)
            if retry_json and attempt == 0:
                execution.emit("retry", "导演输出未通过 JSON 校验，重新请求", tool="claude_code")
                current_prompt = prompt + "\n\n重要：上一次输出不是合法 JSON。请只输出一个 JSON 对象，不要代码块、不要解释。"
                continue
            break
    return {"ok": False, "error": last_error or "生成失败", "provider": "claude"}


def _kedaya(messages: list, json_mode: bool, max_tokens: int = 8000, *, vision=False) -> dict:
    key = config.chat_key()
    if not key:
        return {"ok": False, "error": "没有配置 KEDAYA_CHAT_KEY（在设置页填写）", "provider": "kedaya"}
    details = {"tool": "kedaya", "attempt_id": uuid4().hex, "upstream": _upstream(config.KEDAYA_BASE)}
    execution.emit("tool_started", "请求 Kedaya 视觉通道" if vision else "请求 Kedaya 文本通道",
                   model=config.KEDAYA_CHAT_MODEL, model_source="configuration", **details)
    payload = {"model": config.KEDAYA_CHAT_MODEL, "messages": messages, "temperature": 0.7, "max_tokens": max_tokens}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    try:
        with httpx.Client(timeout=180) as client:
            r = client.post(config.KEDAYA_BASE + "/v1/chat/completions", headers=headers, json=payload)
            if r.status_code == 400 and json_mode:
                execution.emit("retry", "上游拒绝 JSON 格式参数，重新请求", http_status=400, **details)
                payload.pop("response_format", None)
                details["attempt_id"] = uuid4().hex
                r = client.post(config.KEDAYA_BASE + "/v1/chat/completions", headers=headers, json=payload)
        if r.status_code != 200:
            execution.emit("tool_failed", "Kedaya 请求失败", http_status=r.status_code, **details)
            return {"ok": False, "error": f"Kedaya 通道返回 HTTP {r.status_code}", "provider": "kedaya"}
        body = r.json()
        content = (body.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        model = body.get("model")
        execution.emit("tool_result", "收到 Kedaya 最终响应", **details,
                       model=model or config.KEDAYA_CHAT_MODEL, model_source="response" if model else "configuration")
        return {"ok": True, "text": content, "provider": "kedaya"}
    except (ValueError, httpx.HTTPError):
        execution.emit("tool_failed", "Kedaya 无法连接或响应格式不兼容", **details)
        return {"ok": False, "error": "Kedaya 无法连接或响应格式不兼容", "provider": "kedaya"}


def _call_kedaya_json(prompt: str, images: list[Path] | None = None) -> dict:
    user: object = prompt
    if images:
        user = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(p.read_bytes()).decode("ascii")}}
            for p in images if p.exists()
        ]
    res = _kedaya([{"role": "system", "content": prompts.DIRECTOR_SYSTEM}, {"role": "user", "content": user}],
                  json_mode=True, vision=bool(images))
    if not res.get("ok"):
        return res
    try:
        return {"ok": True, "data": parse_json_text(res["text"]), "text": res["text"], "provider": "kedaya"}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "provider": "kedaya"}


def _provider_of(project: dict) -> str:
    provider = (project.get("director_provider") or config.DIRECTOR_PROVIDER or "auto").lower()
    return provider if provider in {"auto", "claude", "kedaya"} else "auto"


def _record_last(project: dict, provider: str) -> None:
    if project.get("last_provider") != provider:
        store.patch(project["id"], last_provider=provider)
        project["last_provider"] = provider


def call_json(project: dict, prompt: str, stage: str = "", retry_json: bool = True) -> dict:
    provider = _provider_of(project)
    claude_msg = ""
    if provider in {"auto", "claude"}:
        execution.emit("preflight", "检查 Claude Code 通道", tool="claude_code", stage=stage, requested_provider=provider)
        status = claude_preflight()
        if status.get("ok"):
            result = _call_claude_json(project, prompt, retry_json=retry_json)
            if result.get("ok") or provider == "claude":
                return result
            claude_msg = result.get("error", "")
        else:
            execution.emit("tool_failed", "Claude Code 通道预检未通过", tool="claude_code")
            claude_msg = status.get("message", "")
            if provider == "claude":
                return {"ok": False, "error": claude_msg or "Claude 通道不可用", "provider": "claude"}
    if provider == "auto":
        execution.emit("provider_fallback", "Claude 通道未完成，切换到 Kedaya", tool="kedaya", stage=stage)
    result = _call_kedaya_json(prompt)
    if result.get("ok"):
        _record_last(project, "kedaya")
    elif claude_msg:
        result["error"] = f"{result.get('error')}；Claude 通道：{claude_msg}"
    return result


def call_json_with_images(project: dict, prompt: str, images: list[Path]) -> dict:
    """多模态请求（复核看抽帧图）。只走支持图片的 OpenAI 兼容通道；不可用时返回 ok=False。"""
    if not config.chat_key():
        execution.emit("visual_unavailable", "视觉通道缺少凭据，抽帧未发送", tool="kedaya")
        return {"ok": False, "error": "没有可用的多模态通道", "provider": "kedaya"}
    execution.emit("visual_submit", "将抽帧发送给 Kedaya 视觉通道", tool="kedaya",
                   upstream=_upstream(config.KEDAYA_BASE), image_count=len(images))
    result = _call_kedaya_json(prompt, images=images)
    if result.get("ok"):
        _record_last(project, "kedaya")
    return result


def chat(project: dict, message: str) -> dict:
    global _CLAUDE_DOWN_UNTIL
    prompt = prompts.free_chat_prompt(project, message)
    provider = _provider_of(project)
    last_error = ""
    if provider in {"auto", "claude"}:
        execution.emit("preflight", "检查 Claude Code 对话通道", tool="claude_code", requested_provider=provider)
        status = claude_preflight()
        if status.get("ok"):
            try:
                raw = _claude_once(project, prompt)
            except subprocess.TimeoutExpired:
                _CLAUDE_DOWN_UNTIL = time.time() + 300
                last_error = f"Claude Code 超时（{config.CLAUDE_TIMEOUT} 秒）"
            except jobs.Cancelled:
                raise
            except Exception as exc:
                last_error = str(exc)
            else:
                _record_claude(project, raw)
                text = _friendly_text(raw.get("result") or "")
                if raw.get("is_error") or not text:
                    last_error = "Claude Code 未返回有效公开文本"
                else:
                    return {"ok": True, "text": text, "provider": "claude", "cost": float(raw.get("total_cost_usd") or 0)}
        else:
            last_error = status.get("message", "")
        if provider == "claude":
            return {"ok": False, "error": last_error or "Claude 通道不可用", "provider": "claude"}
        execution.emit("provider_fallback", "Claude 对话未完成，切换到 Kedaya", tool="kedaya")
    res = _kedaya([{"role": "system", "content": prompts.DIRECTOR_SYSTEM}, {"role": "user", "content": prompt}],
                  json_mode=False, max_tokens=4000)
    if res.get("ok"):
        _record_last(project, "kedaya")
        return {"ok": True, "text": _friendly_text(res["text"]), "provider": "kedaya", "cost": 0}
    if last_error:
        res["error"] = f"{res.get('error')}；Claude 通道：{last_error}"
    return res


def reset_session(project_id: str) -> dict:
    return store.patch(project_id, session_id=None, session_started=False)


def set_provider(project_id: str, provider: str) -> dict:
    if provider not in {"auto", "claude", "kedaya"}:
        raise ValueError("provider 必须是 auto/claude/kedaya")
    return store.patch(project_id, director_provider=provider)
