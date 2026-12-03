"""素材完整性：原子写入 + 校验 + sidecar 元数据。

生成/下载 → <目标>.part → validate() → os.replace(<目标>) → <目标>.meta.json
跳过已生成镜头的条件：sidecar 存在、source_hash 一致、文件 sha256 与 sidecar 一致、校验通过。
"""

import hashlib
import json
import os
import re
from functools import lru_cache
from pathlib import Path

import imageio_ffmpeg

from .. import defaults, jobs, proc, store

IMAGE_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
)
BAD_CONTENT_TYPES = ("text/html", "application/json", "text/plain", "application/xml", "text/xml")


class InvalidArtifact(Exception):
    pass


def ffmpeg_exe() -> str:
    return imageio_ffmpeg.get_ffmpeg_exe()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


@lru_cache(maxsize=2048)
def _unchanged_digest(path: Path, inode: int, size: int, written: int, changed: int) -> str:
    return sha256_file(path)


def digest(path: Path | None) -> str:
    """Hash on first use and when filesystem metadata changes."""
    if path is None:
        return ""
    try:
        stat = path.stat()
        return _unchanged_digest(path, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    except OSError:
        return ""


def part_path(path: Path) -> Path:
    part = path.with_name(path.name + ".part")
    store.reserve_owned_part(part)
    return part


def meta_path(path: Path) -> Path:
    return path.with_name(path.name + ".meta.json")


def staged_meta_path(path: Path) -> Path:
    meta = meta_path(path)
    return meta.with_name(meta.name + ".part")


# ---------------------------------------------------------------- 探测

_DUR = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VID = re.compile(r"Stream #\d+:\d+.*?: Video: .*?(\d{2,5})x(\d{2,5})")
_FPS = re.compile(r"(\d+(?:\.\d+)?) fps")


def probe(path: Path) -> dict:
    """解析 ffmpeg -i 的输出：时长、是否有视频/音频流、分辨率、帧率。"""
    info = {"ok": False, "duration": 0.0, "has_video": False, "has_audio": False,
            "width": 0, "height": 0, "fps": 0.0, "error": ""}
    try:
        r = proc.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)], timeout=60)
    except jobs.Cancelled:
        raise
    except Exception as exc:
        info["error"] = str(exc)
        return info
    err = r.stderr or ""
    m = _DUR.search(err)
    if m:
        h, mi, s = m.groups()
        info["duration"] = int(h) * 3600 + int(mi) * 60 + float(s)
    for line in err.splitlines():
        if "Video:" in line and "Stream #" in line and "attached pic" not in line:
            info["has_video"] = True
            vm = _VID.search(line)
            if vm:
                info["width"], info["height"] = int(vm.group(1)), int(vm.group(2))
            fm = _FPS.search(line)
            if fm:
                info["fps"] = float(fm.group(1))
        if "Audio:" in line and "Stream #" in line:
            info["has_audio"] = True
    if "Invalid data" in err or "moov atom not found" in err:
        info["error"] = "文件损坏或不是媒体文件"
        return info
    info["ok"] = info["duration"] > 0 and (info["has_video"] or info["has_audio"])
    if not info["ok"] and not info["error"]:
        info["error"] = "无法识别为媒体文件"
    return info


def duration(path: Path) -> float:
    return probe(path).get("duration", 0.0) if Path(path).exists() else 0.0


def _decode_tail(path: Path, seconds: float = 1.0) -> str:
    """解码文件最后一段，截断/损坏的文件会报错。"""
    try:
        r = proc.run([ffmpeg_exe(), "-hide_banner", "-v", "error", "-xerror", "-err_detect", "explode",
                      "-sseof", f"-{seconds}", "-i", str(path), "-f", "null", "-"], timeout=120)
    except jobs.Cancelled:
        raise
    except Exception as exc:
        return str(exc)
    err = (r.stderr or "").strip()
    if r.returncode != 0:
        return err[-300:] or "解码失败"
    fatal = [ln for ln in err.splitlines() if any(k in ln.lower() for k in ("invalid", "corrupt", "error while decoding", "truncat"))]
    return "；".join(fatal[:3])


def _check_video_header(path: Path) -> bool:
    with open(path, "rb") as f:
        head = f.read(12)
    return head[4:8] == b"ftyp" or head[:4] == b"\x1a\x45\xdf\xa3"


def validate_video(path: Path, expect_duration: float | None = None,
                   tolerance: float = defaults.CLIP_DURATION_TOLERANCE, need_video: bool = True) -> dict:
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        raise InvalidArtifact("视频文件不存在或为空")
    if not _check_video_header(path):
        raise InvalidArtifact("不是有效的 MP4/WebM 文件（可能是错误页或半截文件）")
    info = probe(path)
    if not info["ok"]:
        raise InvalidArtifact(f"视频无法解析：{info['error']}")
    if need_video and not info["has_video"]:
        raise InvalidArtifact("文件里没有视频流")
    tail = _decode_tail(path)
    if tail:
        raise InvalidArtifact(f"视频末尾解码失败（文件可能被截断）：{tail}")
    if expect_duration and abs(info["duration"] - float(expect_duration)) > tolerance:
        raise InvalidArtifact(f"视频时长 {info['duration']:.2f}s 与期望 {float(expect_duration):.2f}s 相差超过 {tolerance}s")
    return info


def validate_audio(path: Path) -> dict:
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        raise InvalidArtifact("音频文件不存在或为空")
    with open(path, "rb") as f:
        head = f.read(16)
    if head.lstrip()[:1] in (b"<", b"{"):
        raise InvalidArtifact("下载内容是网页/JSON，不是音频")
    info = probe(path)
    if not info["ok"] or not info["has_audio"]:
        raise InvalidArtifact(f"音频无法解析：{info['error'] or '没有音频流'}")
    tail = _decode_tail(path, 0.5)
    if tail:
        raise InvalidArtifact(f"音频末尾解码失败：{tail}")
    return info


def image_type(path: Path) -> str:
    with open(path, "rb") as f:
        head = f.read(16)
    for magic, kind in IMAGE_MAGIC:
        if head.startswith(magic):
            return kind
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return ""


def validate_image(path: Path) -> str:
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        raise InvalidArtifact("图片不存在或为空")
    kind = image_type(path)
    if not kind:
        raise InvalidArtifact("不是 PNG/JPEG/WebP/GIF 图片")
    result = proc.run([ffmpeg_exe(), "-hide_banner", "-v", "error", "-xerror", "-i", str(path),
                       "-map", "0:v:0", "-frames:v", "1", "-f", "null", "-"], timeout=60)
    if result.returncode != 0 or (result.stderr or "").strip():
        raise InvalidArtifact("图片无法解码，可能损坏或上传不完整")
    return kind


# ---------------------------------------------------------------- 原子落盘

def write_meta(path: Path, **meta) -> dict:
    data = {**meta, "sha256": sha256_file(path), "bytes": path.stat().st_size}
    mp = meta_path(path)
    tmp = part_path(mp)
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, mp)
    return data


def read_meta(path: Path) -> dict | None:
    mp = meta_path(Path(path))
    if not mp.exists():
        return None
    try:
        data = json.loads(mp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def finalize(tmp: Path, dst: Path, kind: str, expect_duration: float | None = None,
             tolerance: float = defaults.CLIP_DURATION_TOLERANCE, *, before_replace=None, **meta) -> dict:
    """校验临时文件，通过后原子替换到目标位置并写 sidecar。失败时删除临时文件并抛 InvalidArtifact。"""
    tmp, dst = Path(tmp), Path(dst)
    try:
        if kind == "video":
            info = validate_video(tmp, expect_duration, tolerance)
        elif kind == "audio":
            info = validate_audio(tmp)
        elif kind == "image":
            info = {"format": validate_image(tmp)}
        else:
            raise ValueError(kind)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    dst.parent.mkdir(parents=True, exist_ok=True)
    meta_info = {k: info.get(k) for k in ("duration", "width", "height", "fps", "has_audio", "format") if k in info}
    data = {"kind": kind, **meta_info, **meta, "sha256": sha256_file(tmp), "bytes": tmp.stat().st_size}
    staged = part_path(meta_path(dst))
    try:
        if staged.is_symlink():
            raise ValueError("素材校验文件不能指向其他位置")
        with staged.open("w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, default=str)
            stream.flush()
            os.fsync(stream.fileno())
        if before_replace:
            before_replace()
        os.replace(tmp, dst)
    except Exception:
        staged.unlink(missing_ok=True)
        raise
    # If publication stops between these replacements, recover the sidecar
    # only after verifying that the destination matches the staged digest.
    os.replace(staged, meta_path(dst))
    return data


def is_current(path: Path, source_hash: str | None = None, kind: str = "video") -> bool:
    """文件存在、sidecar 记录一致、（可选）来源哈希一致。只做轻量校验，不重新解码。"""
    path = Path(path)
    meta = read_meta(path)
    if not meta or meta.get("kind") not in (None, kind):
        return False
    try:
        same_size = meta.get("bytes") == path.stat().st_size
    except OSError:
        return False
    if not same_size:
        return False
    if source_hash is not None and meta.get("source_hash") != source_hash:
        return False
    return True


def verify_sha(path: Path) -> bool:
    meta = read_meta(path)
    return bool(meta) and meta.get("sha256") == sha256_file(path)


def download(client, url: str, dst: Path, kind: str, headers: dict | None = None,
             expect_duration: float | None = None, tolerance: float = 99999.0, **meta) -> dict:
    """流式下载到 .part；检查 Content-Type/Content-Length，校验通过后原子替换。"""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = part_path(dst)
    try:
        with client.stream("GET", url, headers=headers or {}) as r:
            if r.status_code != 200:
                raise InvalidArtifact(f"下载失败 HTTP {r.status_code}")
            ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
            if ctype in BAD_CONTENT_TYPES:
                raise InvalidArtifact(f"下载到的是 {ctype}，不是{'视频' if kind == 'video' else '音频'}")
            expected_len = int(r.headers.get("content-length") or 0) if not r.headers.get("content-encoding") else 0
            written = 0
            with open(tmp, "wb") as f:
                for chunk in r.iter_bytes():
                    jobs.check_cancel()
                    f.write(chunk)
                    written += len(chunk)
        if expected_len and written != expected_len:
            raise InvalidArtifact(f"下载不完整：{written}/{expected_len} 字节")
        return finalize(tmp, dst, kind, expect_duration, tolerance, **meta)
    finally:
        tmp.unlink(missing_ok=True)


def cleanup_parts(root: Path) -> int:
    n = 0
    if not root.exists():
        return 0
    for p in root.rglob("*.part"):
        if not store.is_owned_file(p, "part"):
            continue
        try:
            p.unlink()
            n += 1
        except OSError:
            pass
    return n
