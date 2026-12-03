"""集中管理的默认值（原先散落在代码里的魔法数字）。

两层覆盖：
- 全局层：这里的默认值 ← .env ← local_settings.json（设置页）
- 项目层：画幅 / fps / 混音 / 音画对齐策略 等写在项目字段里，见 project_spec()
"""

# ---------- 成片输出规格（项目层） ----------
ASPECT_SIZES = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "4:3": (1440, 1080),
    "3:4": (1080, 1440),
    "21:9": (2560, 1080),
}
DEFAULT_FPS = 30
DEFAULT_FIT = "pad"          # pad = 加黑边保留全画面；crop = 裁切铺满
DEFAULT_AV_POLICY = "video"  # video = 以画面为准；口播比画面长时阻塞并提示
MIX_VOICE = 1.0
MIX_MUSIC = 0.28
MIX_SFX = 0.6
MIX_DUCKING = False          # 人声出现时自动压低配乐（sidechaincompress）

# ---------- 视频片段校验 ----------
CLIP_DURATION_TOLERANCE = 0.5   # 片段时长与分镜时长允许的偏差（秒）
CONFORM_THRESHOLD = 0.3         # 偏差超过这个值时自动重采样到分镜时长

# ---------- ComfyUI H3 ----------
COMFYUI_WIDTH = 672
COMFYUI_HEIGHT = 384
COMFYUI_FPS = 24
COMFYUI_LENGTH_STEP = 17       # MiniMaxH3ImageToVideo 要求 17k+5
COMFYUI_LENGTH_OFFSET = 5
COMFYUI_MIN_LENGTH = 124       # H3 工作流原默认值，也是模型训练范围下界
COMFYUI_MAX_LENGTH = 226       # 保留原 241 帧上限内最大的合法 17k+5 档位
COMFYUI_TIMEOUT = 1800
COMFYUI_NODE_MAP = "comfy_h3_workflow.map.json"

# ---------- Seedance ----------
SEEDANCE_MIN_SECONDS = 1
SEEDANCE_MAX_SECONDS = 15
SEEDANCE_REF_MAX_SIDE = 1920
SEEDANCE_REF_JPEG_QUALITY = 4   # ffmpeg -q:v，2~5 约等于 q85~q95
SEEDANCE_TIMEOUT = 1200

# ---------- MiniMax 本地 ----------
MINIMAX_TIMEOUT = 1200

# ---------- Blender ----------
BLENDER_TIMEOUT = 3600
BLENDER_25D_ENGINE = "eevee"
BLENDER_25D_SAMPLES = 32

# ---------- 静帧动效（ffmpeg） ----------
STILL_MOTION_ZOOM = 1.10

# ---------- ACE-Step ----------
# Comfy Org 的 ComfyUI 打包版本，按发布文件的 SHA-256 校验下载。
# https://huggingface.co/Comfy-Org/ACE-Step-1.5
ACE_MODEL_SOURCE = "https://huggingface.co/Comfy-Org/ACE-Step-1.5/resolve"
ACE_MODELS = {
    "diffusion": {
        "folder": "diffusion_models", "name": "acestep_v1.5_turbo.safetensors", "bytes": 4_787_825_604,
        "url": f"{ACE_MODEL_SOURCE}/7dd2725ac97012f9ddd916cee3915bcaed438ee1/split_files/diffusion_models/acestep_v1.5_turbo.safetensors",
        "sha256": "3f6e0797fad420a39bd33979eb6e840e30989e34a3794e843d23b60ec6e422d7",
    },
    "clip_small": {
        "folder": "text_encoders", "name": "qwen_0.6b_ace15.safetensors", "bytes": 1_191_588_248,
        "url": f"{ACE_MODEL_SOURCE}/c62f52cfe7f552a36ec64d0ac24ce4dd330c3453/split_files/text_encoders/qwen_0.6b_ace15.safetensors",
        "sha256": "fd4590c82153b8ddb67e15a2e7aaa8afa8b83a858c8a9b82a4831063156aa7a7",
    },
    "clip_large": {
        "folder": "text_encoders", "name": "qwen_4b_ace15.safetensors", "bytes": 8_379_154_232,
        "url": f"{ACE_MODEL_SOURCE}/76a9fb05916e5598b5836f5d8ac64bdda8211954/split_files/text_encoders/qwen_4b_ace15.safetensors",
        "sha256": "ffe5ffb855086c2ab55e467e9859fb01894781020a0376484dd19de166b79873",
    },
    "vae": {
        "folder": "vae", "name": "ace_1.5_vae.safetensors", "bytes": 337_431_732,
        "url": f"{ACE_MODEL_SOURCE}/76a9fb05916e5598b5836f5d8ac64bdda8211954/split_files/vae/ace_1.5_vae.safetensors",
        "sha256": "6de92e3a862acd287e08b024ac90f0783a8635451b728721a33ff03565bcb2bb",
    },
}
ACE_TIMEOUT = 1800

# ---------- 候选与回收 ----------
CANDIDATE_KEEP = 12             # 每类候选音频保留的未选中条数
CANDIDATE_MAX_AGE_DAYS = 7
TRASH_MAX_AGE_DAYS = 30
HISTORY_KEEP = 5
NORM_CACHE_MAX_MB = 4096

# ---------- 上传 ----------
UPLOAD_LIMITS_MB = {"image": 20, "audio": 200, "voiceover": 500}

# ---------- 健康检查 ----------
HEALTH_CACHE_SECONDS = 30
HEALTH_PROBE_TIMEOUT = 2.0
