"""可取消的子进程执行：在当前任务被取消或超时时结束整个进程树。"""

import os
import queue
import subprocess
import threading
import time
from collections import deque

from . import jobs

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class Result:
    def __init__(self, returncode: int, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, creationflags=CREATE_NO_WINDOW)
        else:
            proc.kill()
    except Exception:
        pass


def run(cmd: list[str], timeout: float = 900, cwd: str | None = None, input=None,
        text: bool = True, env: dict | None = None) -> Result:
    """像 subprocess.run(capture_output=True) 一样，但响应任务取消。超时抛 subprocess.TimeoutExpired。"""
    jobs.check_cancel()
    kwargs = dict(stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env,
                  creationflags=CREATE_NO_WINDOW)
    if text:
        kwargs.update(text=True, encoding="utf-8", errors="replace")
    proc = subprocess.Popen(cmd, **kwargs)
    ctx = jobs.current()
    remove = ctx.on_cancel(lambda: kill_tree(proc)) if ctx else (lambda: None)
    deadline = time.time() + timeout
    first = True
    try:
        while True:
            try:
                out, err = proc.communicate(input=input if first else None, timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                first = False
                if ctx and ctx.cancelled:
                    kill_tree(proc)
                    proc.communicate()
                    raise jobs.Cancelled("任务已取消")
                if time.time() > deadline:
                    kill_tree(proc)
                    proc.communicate()
                    raise subprocess.TimeoutExpired(cmd, timeout)
    finally:
        remove()
    if ctx and ctx.cancelled:
        raise jobs.Cancelled("任务已取消")
    return Result(proc.returncode, out, err)


def run_stream(cmd: list[str], *, on_line=None, on_stderr=None, timeout: float = 900,
               cwd: str | None = None, input: str | None = None, env: dict | None = None) -> Result:
    """Drain both pipes while delivering decoded lines on the caller's job thread."""
    jobs.check_cancel()
    child = subprocess.Popen(cmd, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env,
                             text=True, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW)
    ctx = jobs.current()
    unregister = ctx.on_cancel(lambda: kill_tree(child)) if ctx else lambda: None
    ready = queue.Queue(maxsize=128)
    stop = threading.Event()
    tail = {"stdout": deque(maxlen=128), "stderr": deque(maxlen=128)}

    def forward(channel, pipe):
        try:
            with pipe:
                for line in pipe:
                    while not stop.is_set():
                        try:
                            ready.put((channel, line), timeout=.1)
                            break
                        except queue.Full:
                            continue
                    if stop.is_set():
                        return
        finally:
            if not stop.is_set():
                while not stop.is_set():
                    try:
                        ready.put((channel, None), timeout=.1)
                        break
                    except queue.Full:
                        continue

    def write_input():
        try:
            with child.stdin as stream:
                stream.write(input)
        except (BrokenPipeError, OSError):
            pass

    for channel, pipe in (("stdout", child.stdout), ("stderr", child.stderr)):
        threading.Thread(target=forward, args=(channel, pipe), daemon=True).start()
    if input is not None:
        threading.Thread(target=write_input, daemon=True).start()
    deadline = time.monotonic() + timeout
    open_pipes = 2
    try:
        while open_pipes or child.poll() is None:
            jobs.check_cancel()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(cmd, timeout)
            try:
                channel, line = ready.get(timeout=min(.1, remaining))
            except queue.Empty:
                continue
            if line is None:
                open_pipes -= 1
                continue
            tail[channel].append(line[-8192:])
            callback = on_line if channel == "stdout" else on_stderr
            if callback is not None:
                callback(line.rstrip("\r\n"))
        jobs.check_cancel()
        return Result(child.returncode, "".join(tail["stdout"]), "".join(tail["stderr"]))
    finally:
        stop.set()
        unregister()
        if child.poll() is None:
            kill_tree(child)
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
