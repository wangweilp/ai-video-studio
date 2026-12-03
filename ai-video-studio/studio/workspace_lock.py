"""Hold a single OS lock for the lifetime of each workspace instance."""

import os
from hashlib import sha256
from pathlib import Path


class WorkspaceBusy(RuntimeError):
    pass


def workspace_id(root: Path) -> str:
    return sha256(os.fsencode(os.path.normcase(root.resolve()))).hexdigest()[:24]


class WorkspaceLock:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.handle = None

    def __enter__(self):
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / ".studio.lock"
        if path.resolve() != path:
            raise ValueError("工作区锁文件不能指向其他位置")
        handle = path.open("a+b")
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            if isinstance(exc, BlockingIOError) or exc.errno in (11, 13, 36):
                raise WorkspaceBusy(f"工作区已由另一个实例打开：{self.root}") from exc
            raise
        self.handle = handle
        return self

    def __exit__(self, *_exc):
        if self.handle is not None:
            self.handle.close()
            self.handle = None
