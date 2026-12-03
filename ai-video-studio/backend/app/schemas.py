"""API 请求体。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from studio import defaults


Fit = Literal["pad", "crop"]
Language = str
Aspect = Literal["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"]
AudioKind = Literal["music", "sfx"]
Route = Literal["auto", "h3", "blender25d"]
BudgetMode = Literal["free_only", "limited", "unlimited"]


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ProjectCreate(RequestBody):
    title: str = Field(min_length=1, max_length=200)
    idea: str = ""
    duration: int = Field(default=30, ge=1, le=3600)
    aspect: Aspect = "16:9"
    budget: float = Field(default=0.0, ge=0, le=100_000_000)
    budget_mode: BudgetMode | None = None
    style: str = ""
    director_provider: Literal["auto", "claude", "kedaya"] | None = None
    video_provider: str | None = None
    fps: int = Field(default=defaults.DEFAULT_FPS, ge=1, le=120)
    fit: Fit = defaults.DEFAULT_FIT
    language: Language = Field(default="auto", pattern=r"^(auto|[a-z]{2,3})$")


class MixBody(RequestBody):
    voice: float = Field(default=defaults.MIX_VOICE, ge=0, le=4)
    music: float = Field(default=defaults.MIX_MUSIC, ge=0, le=4)
    sfx: float = Field(default=defaults.MIX_SFX, ge=0, le=4)
    ducking: bool = defaults.MIX_DUCKING


class ProjectPatch(RequestBody):
    rev: int = Field(ge=1)
    aspect: Aspect | None = None
    budget: float | None = Field(default=None, ge=0, le=100_000_000)
    budget_mode: BudgetMode | None = None
    fps: int | None = Field(default=None, ge=1, le=120)
    fit: Fit | None = None
    language: Language | None = Field(default=None, pattern=r"^(auto|[a-z]{2,3})$")
    mix: MixBody | None = None
    av_policy: Literal["video", "extend", "truncate"] | None = None
    blender_shots: dict[str, dict] | None = None
    route_overrides: dict[str, Route] | None = None


class ShotsBody(RequestBody):
    rev: int = Field(ge=1)
    shots: list[dict]
    route_overrides: dict[str, Route] | None = None
    blender_shots: dict[str, dict] | None = None


class MessageBody(RequestBody):
    message: str = Field(min_length=1, max_length=20000)


class ApprovalBody(RequestBody):
    quote_id: str | None = Field(default=None, max_length=64)
    accept_unresolved: bool = False


class RunBody(ApprovalBody):
    stage: str | None = None
    approve: bool = False
    skip_images: bool = False


class AnswerBody(RequestBody):
    answer: str = Field(min_length=1, max_length=20000)


class ProviderBody(RequestBody):
    provider: str


class NextBody(RequestBody):
    force: bool = False
    reason: str = Field(default="", max_length=2000)


class ConfirmBody(RequestBody):
    confirm: bool = False


class RegenerateBody(ApprovalBody):
    confirm: bool = False


class ReconcileBody(ConfirmBody):
    disposition: Literal["charged", "not_charged", "attach"]
    remote_id: str | None = Field(default=None, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


class PendingBody(RequestBody):
    choice: Literal["split", "truncate", "extend"]


class TTSBody(RequestBody):
    text: str = Field(min_length=1, max_length=4000)
    voices: list[str] = Field(default_factory=list, max_length=4)
    rate: str = Field(default="+0%", pattern=r"^[+-]\d{1,3}%$")


class VoiceSelectBody(RequestBody):
    path: str


class TaskRunBody(RequestBody):
    task_id: str


class SeedanceTestBody(RegenerateBody):
    duration: float = Field(default=5, ge=defaults.SEEDANCE_MIN_SECONDS, le=defaults.SEEDANCE_MAX_SECONDS)


class SecretBody(RequestBody):
    value: str = Field(max_length=4096, pattern=r"^[^\r\n\x00]*$")


class AudioGenerateBody(RequestBody):
    kind: AudioKind = "music"
    prompt: str = Field(default="", max_length=4000)
    duration: float = Field(default=10, ge=1, le=180)
    lyrics: str = Field(default="", max_length=8000)
    bpm: int = Field(default=90, ge=20, le=300)
    language: str = "en"
    keyscale: str = "A minor"
    seed: int | None = Field(default=None, ge=0, le=2**63 - 1)


class AudioSelectBody(RequestBody):
    path: str
    kind: AudioKind = "music"

