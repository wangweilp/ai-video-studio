"""ACE-Step 1.5 本地 AI 配乐 / 音效（通过 ComfyUI）。

- 生成作为持久化任务运行（jobs 表），记录 prompt_id，服务重启后可以恢复轮询并下载。
- 模型清单在 defaults.ACE_MODELS / local_settings.json 的 ace_models 里配置；设置页可启动下载任务（显示进度、校验 sha256）。
- 下载的音频走 .part + 校验。
"""

import hashlib
import random
import shutil
import time
import uuid
from pathlib import Path

import httpx

from .. import config, defaults, jobs, store
from . import artifact_io, comfyui_video


def _models_root() -> Path | None:
    settings = config.comfyui_settings()
    configured = settings.get("models_dir")
    if not configured and not settings.get("home"):
        return None
    base = Path(configured) if configured else Path(settings["home"]) / "models"
    nested = base / "models"
    if not (base / "diffusion_models").exists() and (nested / "diffusion_models").exists():
        return nested.resolve()
    return base.resolve()


def _model_files(root: Path | None) -> list[dict]:
    rows = []
    for key, m in config.ace_models().items():
        path = (root / m["folder"] / m["name"]).resolve() if root else None
        if path and root not in path.parents:
            raise ValueError(f"ACE-Step 模型路径超出模型目录：{key}")
        size = path.stat().st_size if path and path.is_file() else 0
        expected = int(m["bytes"])
        # 旧清单的预估大小可能与已安装的模型略有差异。
        minimum = expected - min(expected // 100, 1024 * 1024)
        rows.append({**m, "key": key, "path": str(path) if path else "", "size": size,
                     "complete": 0 < minimum <= size,
                     "percent": round(min(100.0, size / expected * 100), 1) if expected > 0 else 0})
    return rows


def status(force: bool = False) -> dict:
    cs = comfyui_video.status(force)
    root = _models_root()
    files = _model_files(root)
    missing = [f"{f['folder']}/{f['name']}" for f in files if not f["complete"]]
    downloadable = bool(root and missing and all(f.get("url") for f in files if not f["complete"]))
    if root is None:
        message = "请在设置里配置 ComfyUI 安装目录或模型目录"
    elif not cs.get("running"):
        message = "ComfyUI 未连接，无法生成 AI 音频"
    elif missing:
        message = f"缺少 {len(missing)} 个 ACE-Step 模型文件" + ("（可在下方一键下载）" if downloadable else "（请在 local_settings.json 的 ace_models 里配置下载地址，或手动放入模型目录）")
    else:
        message = "ACE-Step 1.5 已就绪，本地免费"
    return {
        "available": bool(cs.get("running")) and not missing,
        "message": message, "engine": "ACE-Step 1.5", "missing": missing,
        "progress": [{k: v for k, v in item.items() if k not in {"url", "sha256"}} for item in files],
        "downloadable": downloadable, "models_root": str(root) if root else "",
    }


def download_models(ctx: jobs.JobContext) -> dict:
    root = _models_root()
    if root is None:
        return {"ok": False, "error": "请先配置 ComfyUI 模型目录"}
    files = [f for f in _model_files(root) if not f["complete"]]
    total = sum(int(f["bytes"]) for f in files) or 1
    if not files:
        return {"ok": True}
    root.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(root).free < total:
        return {"ok": False, "error": f"ComfyUI 模型目录所在磁盘至少需要 {total / 1024**3:.1f} GiB 可用空间"}
    done = 0
    with httpx.Client(timeout=60, follow_redirects=True, headers={"Accept-Encoding": "identity"}) as client:
        for f in files:
            if not f.get("url"):
                return {"ok": False, "error": f"{f['name']} 没有配置下载地址"}
            ctx.check_cancel()
            dst = Path(f["path"])
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = artifact_io.part_path(dst)
            try:
                digest = hashlib.sha256()
                received = 0
                with client.stream("GET", f["url"]) as response:
                    if response.status_code != 200:
                        return {"ok": False, "error": f"下载 {f['name']} 失败 HTTP {response.status_code}"}
                    content_type = response.headers.get("content-type", "").lower()
                    if content_type.startswith(("text/", "application/json")):
                        return {"ok": False, "error": f"{f['name']} 下载地址返回了文本或错误页"}
                    with tmp.open("wb") as out:
                        for chunk in response.iter_bytes(1024 * 1024):
                            ctx.check_cancel()
                            out.write(chunk)
                            digest.update(chunk)
                            received += len(chunk)
                            ctx.progress(min(0.99, (done + received) / total), f"下载 {f['name']}")
                expected_hash = str(f.get("sha256") or "").strip().lower()
                if expected_hash and digest.hexdigest() != expected_hash:
                    return {"ok": False, "error": f"{f['name']} sha256 校验失败"}
                if not received or (not expected_hash and received < int(f["bytes"])):
                    return {"ok": False, "error": f"{f['name']} 下载文件不完整"}
                ctx.check_cancel()
                tmp.replace(dst)
                done += received
            except httpx.HTTPError:
                return {"ok": False, "error": f"{f['name']} 下载连接中断，请稍后重试"}
            finally:
                tmp.unlink(missing_ok=True)
    return {"ok": True}


def list_candidates(project: dict) -> list[dict]:
    return store.list_candidates(project, ["music", "sfx"])


def _workflow(prompt: str, duration: float, lyrics: str, bpm: int, language: str, keyscale: str,
              seed: int, prefix: str) -> dict:
    m = config.ace_models()
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": m["diffusion"]["name"], "weight_dtype": "default"}},
        "2": {"class_type": "DualCLIPLoader", "inputs": {"clip_name1": m["clip_small"]["name"], "clip_name2": m["clip_large"]["name"],
                                                          "type": "ace", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": m["vae"]["name"]}},
        "4": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
        "5": {"class_type": "TextEncodeAceStepAudio1.5", "inputs": {
            "clip": ["2", 0], "tags": prompt, "lyrics": lyrics, "seed": seed, "bpm": int(bpm), "duration": float(duration),
            "timesignature": "4", "language": language, "keyscale": keyscale, "generate_audio_codes": True,
            "cfg_scale": 2.0, "temperature": 0.85, "top_p": 0.9, "top_k": 0, "min_p": 0.0}},
        "6": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["5", 0]}},
        "7": {"class_type": "EmptyAceStep1.5LatentAudio", "inputs": {"seconds": float(duration), "batch_size": 1}},
        "8": {"class_type": "KSampler", "inputs": {
            "model": ["4", 0], "positive": ["5", 0], "negative": ["6", 0], "latent_image": ["7", 0], "seed": seed,
            "steps": 8, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0}},
        "9": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveAudioMP3", "inputs": {"audio": ["9", 0], "filename_prefix": prefix, "quality": "320k"}},
    }


def _find_audio(outputs: dict) -> dict | None:
    for node_out in (outputs or {}).values():
        if not isinstance(node_out, dict):
            continue
        for key in ("audio", "audios", "files"):
            for item in node_out.get(key) or []:
                if isinstance(item, dict) and str(item.get("filename") or "").lower().endswith((".mp3", ".flac", ".wav", ".ogg", ".m4a")):
                    return item
    return None


def _target(project: dict, kind: str) -> Path:
    folder = "配乐" if kind == "music" else "音效"
    return store.project_dir(project) / "04_声音" / folder / f"AI_{kind}_{time.strftime('%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}.mp3"


def _finish(project: dict, base: str, prompt_id: str, meta: dict) -> dict:
    target = _target(project, meta["kind"])
    result = comfyui_video.wait_and_download(base, prompt_id, target, defaults.ACE_TIMEOUT, find=_find_audio, kind="audio")
    if not result.get("ok"):
        return result
    item = {**meta, "engine": "ACE-Step 1.5", "path": store.rel_of(project, target),
            "bytes": target.stat().st_size, "created_at": store.now_iso()}
    store.add_candidate(project, meta["kind"], item, owned=True)
    store.append_chat(project, "system", f"AI {'音效' if meta['kind'] == 'sfx' else '配乐'}已生成：{item['path']}", "artifact")
    return {"ok": True, **item}


def generate(ctx: jobs.JobContext, project_id: str, kind: str, prompt: str, duration: float, lyrics: str = "",
             bpm: int = 90, language: str = "en", keyscale: str = "A minor", seed: int | None = None) -> dict:
    project = store.get(project_id)
    st = status()
    if not st.get("available"):
        return {"ok": False, "error": st.get("message") or "ACE-Step 不可用"}
    seed = int(seed if seed is not None else random.randint(1, 2_147_483_647))
    base = comfyui_video.status().get("base")
    prefix = f"workbench/{kind}_{uuid.uuid4().hex[:8]}"
    workflow = _workflow(prompt, duration, lyrics or "", bpm or 90, language or "en", keyscale or "A minor", seed, prefix)
    with httpx.Client(timeout=60, trust_env=False) as client:
        r = client.post(f"{base}/prompt", json={"prompt": workflow})
    if r.status_code != 200:
        return {"ok": False, "error": f"提交 ComfyUI 失败 {r.status_code}：{r.text[:300]}"}
    prompt_id = (r.json() or {}).get("prompt_id")
    if not prompt_id:
        return {"ok": False, "error": "ComfyUI 没有返回 prompt_id"}
    meta = {"kind": kind, "prompt": prompt, "lyrics": lyrics or "", "duration": duration, "bpm": int(bpm or 90), "seed": seed}
    ctx.set_ref(type="ace_audio", base=base, prompt_id=prompt_id, project_id=project_id, meta=meta)
    ctx.progress(0.1, "ACE-Step 生成中（首次会加载模型）")
    return _finish(project, base, prompt_id, meta)


def resume(ctx: jobs.JobContext, ref: dict) -> dict:
    project = store.get(ref.get("project_id", ""))
    if not project:
        return {"ok": False, "error": "项目不存在"}
    return _finish(project, ref["base"], ref["prompt_id"], ref["meta"])


jobs.RESUMERS["ace_audio"] = resume
