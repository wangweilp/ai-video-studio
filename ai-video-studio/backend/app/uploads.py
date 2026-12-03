"""把上传流写入唯一的临时文件，按字节检查上限。"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, UploadFile

from studio import defaults, store

AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".aif", ".aiff", ".wma"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}


@contextmanager
def temporary_upload(project: dict, file: UploadFile, kind: str, suffix: str) -> Iterator[Path]:
    limit_mb = defaults.UPLOAD_LIMITS_MB[kind]
    limit = limit_mb * 1024 * 1024
    if file.size is not None and file.size > limit:
        raise HTTPException(413, f"上传文件不能超过 {limit_mb} MB")
    path = store.safe_path(project, f".studio/uploads/{uuid4().hex}{suffix}.part")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        received = 0
        with path.open("xb") as dst:
            store.register_owned_file(path, "part")
            while chunk := file.file.read(1024 * 1024):
                received += len(chunk)
                if received > limit:
                    raise HTTPException(413, f"上传文件不能超过 {limit_mb} MB")
                dst.write(chunk)
        yield path
    finally:
        path.unlink(missing_ok=True)


def validate_media_header(path: Path) -> None:
    """只交给 ffmpeg 已识别的媒体容器，拦截伪装成音视频的清单和文本。"""
    with path.open("rb") as handle:
        header = handle.read(32)
    valid = (
        header.startswith((b"ID3", b"OggS", b"fLaC", b"\x1aE\xdf\xa3",
                           b"\x30\x26\xb2\x75\x8e\x66\xcf\x11", b"RF64"))
        or (header.startswith(b"\xff") and len(header) >= 2 and header[1] & 0xE0 == 0xE0)
        or (header.startswith((b"RIFF", b"FORM")) and header[8:12] in (b"WAVE", b"AVI ", b"AIFF", b"AIFC"))
        or header[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free")
    )
    if not valid:
        raise ValueError("无法识别的音视频文件头")

