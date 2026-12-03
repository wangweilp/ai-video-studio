"""ffmpeg 工具：按项目规格标准化片段、concat demuxer 拼接、音画对齐、混音、复核用的抽帧与检测。"""

import hashlib
import re
import shutil
import time
from pathlib import Path

from .. import defaults, execution, jobs, proc, store
from . import artifact_io

ffmpeg_exe = artifact_io.ffmpeg_exe
duration = artifact_io.duration


def run(args: list[str], timeout: int = 900, *, progress: tuple[str, float] | None = None) -> dict:
    cmd = [ffmpeg_exe(), "-hide_banner", "-y"] + args
    try:
        if progress is None or jobs.current() is None:
            r = proc.run(cmd, timeout=timeout)
        else:
            operation, total = progress
            last = 0.0
            def update(line):
                nonlocal last
                if line.startswith("out_time_us=") and time.monotonic() - last >= 1:
                    value = line.removeprefix("out_time_us=")
                    if value.lstrip("-").isdigit():
                        seconds = max(0, int(value) / 1_000_000)
                        execution.emit("encoding", operation, tool="ffmpeg", seconds=seconds, total_seconds=total)
                        last = time.monotonic()
            r = proc.run_stream([*cmd[:3], "-progress", "pipe:1", "-nostats", *cmd[3:]],
                                timeout=timeout, on_line=update)
    except jobs.Cancelled:
        raise
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or "ffmpeg 失败")[-2000:]}
    return {"ok": True, "stderr": (r.stderr or "")[-20000:]}


# ---------------------------------------------------------------- 输出规格

def output_spec(project: dict) -> dict:
    aspect = str(project.get("aspect") or "16:9")
    width, height = defaults.ASPECT_SIZES.get(aspect, defaults.ASPECT_SIZES["16:9"])
    return {
        "aspect": aspect,
        "width": width,
        "height": height,
        "fps": int(project.get("fps") or defaults.DEFAULT_FPS),
        "fit": str(project.get("fit") or defaults.DEFAULT_FIT),
    }


def fit_filter(spec: dict) -> str:
    w, h = spec["width"], spec["height"]
    if spec.get("fit") == "crop":
        return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    return f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"


def _cache_key(src: Path, spec: dict, extra: str = "") -> str:
    st = src.stat()
    raw = f"{src.resolve()}|{st.st_size}|{st.st_mtime_ns}|{spec['width']}x{spec['height']}@{spec['fps']}|{spec.get('fit')}|{extra}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def normalize_clip(src: Path, spec: dict, cache_dir: Path, target_duration: float | None = None) -> dict:
    """把一个片段统一到项目规格（分辨率/帧率/像素格式/静音轨），结果按内容缓存，片段没变就不重编码。"""
    src = Path(src)
    cache_dir.mkdir(parents=True, exist_ok=True)
    out = cache_dir / f"{_cache_key(src, spec, str(target_duration or ''))}.mp4"
    if artifact_io.is_current(out):
        out.touch()
        return {"ok": True, "path": out, "cached": True}
    vf = [fit_filter(spec), "setsar=1", f"fps={spec['fps']}", "format=yuv420p"]
    if target_duration:
        vf.append(f"tpad=stop_mode=clone:stop_duration={float(target_duration):.3f}")
    tmp = artifact_io.part_path(out)
    args = [
        "-i", str(src),
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", ",".join(vf),
    ]
    if target_duration:
        args += ["-t", f"{float(target_duration):.3f}"]
    else:
        args += ["-shortest"]
    args += [
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-r", str(spec["fps"]),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart", "-f", "mp4", str(tmp),
    ]
    result = run(args, timeout=1800, progress=("标准化正在编码", target_duration) if target_duration else None)
    if not result.get("ok"):
        tmp.unlink(missing_ok=True)
        return {"ok": False, "error": "片段标准化失败：" + str(result.get("error", ""))[-800:]}
    try:
        artifact_io.finalize(tmp, out, "video")
        store.register_owned_file(out, "normalized")
        store.register_owned_file(artifact_io.meta_path(out), "normalized")
    except artifact_io.InvalidArtifact as exc:
        return {"ok": False, "error": f"片段标准化结果无效：{exc}"}
    return {"ok": True, "path": out, "cached": False}


def prune_cache(cache_dir: Path, max_mb: int = defaults.NORM_CACHE_MAX_MB) -> int:
    """标准化缓存超过容量时按最近使用时间淘汰。"""
    if not cache_dir.exists():
        return 0
    files = sorted((p for p in cache_dir.glob("*.mp4") if store.is_owned_file(p, "normalized")),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    total, removed = 0, 0
    for p in files:
        total += p.stat().st_size
        if total > max_mb * 1024 * 1024:
            p.unlink(missing_ok=True)
            sidecar = artifact_io.meta_path(p)
            if store.is_owned_file(sidecar, "normalized"):
                sidecar.unlink(missing_ok=True)
            removed += 1
    return removed


def concat_normalized(clips: list[Path], output: Path, *, total: float | None = None) -> dict:
    """concat demuxer + 流拷贝：命令行长度与镜头数无关。"""
    if not clips:
        return {"ok": False, "error": "没有可用的视频片段"}
    output.parent.mkdir(parents=True, exist_ok=True)
    listfile = output.with_name(output.stem + ".concat.txt")
    lines = []
    for clip in clips:
        p = str(Path(clip).resolve()).replace("\\", "/").replace("'", "'\\''")
        lines.append(f"file '{p}'")
    listfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        return run(["-f", "concat", "-safe", "0", "-i", str(listfile), "-c", "copy",
                    "-movflags", "+faststart", "-f", "mp4", str(output)], timeout=1800,
                   progress=("拼接正在写入", total) if total else None)
    finally:
        listfile.unlink(missing_ok=True)


def mux_audio(video: Path, audio: Path, output: Path, total: float) -> dict:
    """把音轨铺到整片：短了补静音，长度显式等于画面时长（不用 -shortest）。"""
    return run([
        "-i", str(video), "-i", str(audio),
        "-filter_complex", f"[1:a]aresample=48000,apad=whole_dur={total:.3f},atrim=0:{total:.3f}[a]",
        "-map", "0:v:0", "-map", "[a]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
        "-t", f"{total:.3f}", "-movflags", "+faststart", "-f", "mp4", str(output),
    ], timeout=1800, progress=("合并音轨", total))


def mix_audio(voice: Path | None, music: Path | None, sfx: Path | None, output: Path,
              total: float, mix: dict | None = None) -> dict:
    """人声 + 配乐（循环铺满）+ 音效 → 一条音轨，长度 = total。可选人声闪避（ducking）。"""
    mix = mix or {}
    vol = {
        "voice": float(mix.get("voice", defaults.MIX_VOICE)),
        "music": float(mix.get("music", defaults.MIX_MUSIC)),
        "sfx": float(mix.get("sfx", defaults.MIX_SFX)),
    }
    ducking = bool(mix.get("ducking", defaults.MIX_DUCKING))
    inputs, labels = [], {}
    for name, path, loop in (("voice", voice, False), ("music", music, True), ("sfx", sfx, False)):
        if not path or not Path(path).exists():
            continue
        if loop:
            inputs += ["-stream_loop", "-1"]
        inputs += ["-i", str(path)]
        labels[name] = len(labels)
    if not labels:
        return {"ok": False, "error": "没有可混合的音频"}
    filters = []
    for name, i in labels.items():
        filters.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,volume={vol[name]},"
                       f"apad=whole_dur={total:.3f},atrim=0:{total:.3f}[{name}]")
    if ducking and "voice" in labels and "music" in labels:
        filters.append("[voice]asplit=2[voice_out][vkey]")
        filters.append("[music][vkey]sidechaincompress=threshold=0.05:ratio=8:attack=20:release=300[music_out]")
        names = ["voice_out", "music_out"] + (["sfx"] if "sfx" in labels else [])
    else:
        names = list(labels.keys())
    if len(names) == 1:
        filters.append(f"[{names[0]}]anull[aout]")
    else:
        filters.append("".join(f"[{n}]" for n in names) +
                       f"amix=inputs={len(names)}:duration=longest:dropout_transition=0:normalize=0[aout]")
    output.parent.mkdir(parents=True, exist_ok=True)
    return run(inputs + ["-filter_complex", ";".join(filters), "-map", "[aout]",
                         "-t", f"{total:.3f}", "-c:a", "aac", "-b:a", "192k", str(output)], timeout=1800)


def conform_duration(src: Path, out: Path, target: float, fps: int | None = None) -> dict:
    """把片段变速到目标时长（只用于本身无法精确控制时长的模型）。"""
    src_seconds = duration(src)
    if src_seconds <= 0:
        return {"ok": False, "error": "无法读取片段时长"}
    ratio = float(target) / src_seconds
    vf = [f"setpts={ratio:.6f}*PTS"]
    if fps:
        vf.append(f"fps={int(fps)}")
    vf.append(f"tpad=stop_mode=clone:stop_duration=0.5")
    return run(["-i", str(src), "-vf", ",".join(vf), "-an", "-t", f"{float(target):.3f}",
                "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", "-f", "mp4", str(out)], timeout=1800)


def scale_image(src: Path, out: Path, max_side: int, quality: int = 4) -> dict:
    """缩到长边不超过 max_side，输出 JPEG。"""
    vf = (f"scale='if(gte(iw,ih),min({max_side},iw),-2)':'if(gte(iw,ih),-2,min({max_side},ih))'")
    return run(["-i", str(src), "-vf", vf, "-frames:v", "1", "-q:v", str(quality), "-f", "image2", str(out)], timeout=120)


def extract_frame(video: Path, seconds: float, output: Path) -> dict:
    output.parent.mkdir(parents=True, exist_ok=True)
    return run(["-ss", f"{max(0.0, seconds):.3f}", "-i", str(video), "-frames:v", "1", "-q:v", "3",
                "-f", "image2", str(output)], timeout=120)


def contact_sheet(frames: list[Path], output: Path, columns: int = 4, thumb_width: int = 480) -> dict:
    """把若干帧拼成一张抽帧图（按顺序排列）。"""
    frames = [Path(f) for f in frames if Path(f).exists()]
    if not frames:
        return {"ok": False, "error": "没有可拼接的帧"}
    seq_dir = output.parent / (output.stem + "_seq")
    if seq_dir.exists():
        shutil.rmtree(seq_dir, ignore_errors=True)
    seq_dir.mkdir(parents=True)
    try:
        for i, f in enumerate(frames, 1):
            shutil.copy2(f, seq_dir / f"f_{i:04d}.jpg")
        rows = (len(frames) + columns - 1) // columns
        return run(["-framerate", "1", "-i", str(seq_dir / "f_%04d.jpg"),
                    "-vf", f"scale={thumb_width}:-2,tile={columns}x{rows}:padding=4:color=black",
                    "-frames:v", "1", "-q:v", "3", "-f", "image2", str(output)], timeout=300)
    finally:
        shutil.rmtree(seq_dir, ignore_errors=True)


_BLACK = re.compile(r"black_start:(\d+(?:\.\d+)?)\s+black_end:(\d+(?:\.\d+)?)\s+black_duration:(\d+(?:\.\d+)?)")
_SIL_START = re.compile(r"silence_start:\s*(-?\d+(?:\.\d+)?)")
_SIL_END = re.compile(r"silence_end:\s*(\d+(?:\.\d+)?)\s*\|\s*silence_duration:\s*(\d+(?:\.\d+)?)")


def stream_duration(path: Path, kind: str) -> float:
    """Measure the end timestamp of a single audio or video stream."""
    if kind not in ("a", "v"):
        raise ValueError("未知媒体流")
    result = run(["-loglevel", "error", "-nostats", "-progress", "pipe:2", "-i", str(path),
                  "-map", f"0:{kind}:0", "-f", "null", "-"])
    if not result.get("ok"):
        raise ValueError(f"无法读取{kind}流时长：{result.get('error', '')}")
    values = re.findall(r"^out_time_us=(\d+)", result["stderr"], re.MULTILINE)
    return int(values[-1]) / 1_000_000 if values else 0.0


def detect_black(video: Path, min_duration: float = 0.5) -> list[dict]:
    r = run(["-i", str(video), "-vf", f"blackdetect=d={min_duration}:pix_th=0.10", "-an", "-f", "null", "-"], timeout=1800)
    if not r.get("ok"):
        raise ValueError(f"黑帧检测失败：{r.get('error', '')}")
    text = r["stderr"]
    return [{"start": float(a), "end": float(b), "duration": float(c)} for a, b, c in _BLACK.findall(text)]


def detect_silence(media_path: Path, min_duration: float = 1.5, noise_db: int = -45) -> list[dict]:
    r = run(["-i", str(media_path), "-af", f"silencedetect=noise={noise_db}dB:d={min_duration}", "-vn", "-f", "null", "-"],
            timeout=1800)
    if not r.get("ok"):
        raise ValueError(f"静音检测失败：{r.get('error', '')}")
    text = r["stderr"]
    starts = [float(x) for x in _SIL_START.findall(text)]
    ends = [(float(a), float(b)) for a, b in _SIL_END.findall(text)]
    return [{"start": starts[i] if i < len(starts) else end - dur, "end": end, "duration": dur}
            for i, (end, dur) in enumerate(ends)]
