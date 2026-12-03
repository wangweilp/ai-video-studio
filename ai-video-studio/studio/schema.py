"""LLM 输出的结构校验与规范化。

- duration 支持 "4 秒" / "4s" / "4.5" / 4，解析失败报错而不是崩溃；
- 镜头 ID 统一为 S01..Snn，重复/缺失时自动重新编号并给出提示；
- movement 文本映射为结构化的 movement_type（供路由和静帧动效使用）；
- 时长总和与项目时长偏差超过 ±20% 时给出警告。
"""

import re

MOVEMENT_TYPES = {
    "static": ("固定", "不推不拉", "静止", "定镜", "static", "locked"),
    "push_in": ("推近", "推镜", "推进", "缓慢推", "push", "dolly in", "zoom in"),
    "pull_out": ("拉远", "拉出", "后拉", "由近拉远", "pull", "dolly out", "zoom out"),
    "pan_left": ("左摇", "向左摇", "左移", "pan left"),
    "pan_right": ("右摇", "向右摇", "右移", "pan right"),
    "pan_up": ("上摇", "仰拍", "向上"),
    "top_down": ("俯拍", "俯视", "鸟瞰", "top down", "overhead"),
    "follow": ("跟随", "跟拍", "follow", "tracking"),
}
MOVEMENT_LABELS = {"static": "固定", "push_in": "推近", "pull_out": "拉远", "pan_left": "左摇", "pan_right": "右摇",
                   "pan_up": "上摇/仰拍", "top_down": "俯拍", "follow": "跟随"}


class SchemaError(ValueError):
    pass


def parse_seconds(value) -> float:
    if isinstance(value, bool):
        raise SchemaError(f"时长不是数字：{value!r}")
    if isinstance(value, (int, float)):
        seconds = float(value)
    else:
        m = re.fullmatch(r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(?:秒(?:钟)?|s(?:ec(?:onds?)?)?)?\s*",
                         str(value or ""), re.IGNORECASE)
        if not m:
            raise SchemaError(f"时长不是数字：{value!r}")
        seconds = float(m.group(1))
    if not 0.2 <= seconds <= 600:
        raise SchemaError(f"时长超出范围：{seconds}")
    return round(seconds, 2)


def movement_type(text: str) -> str:
    """把自由文本运镜映射为结构化类型。带否定前缀的词（不要推近、别拉远）不算。"""
    t = str(text or "").lower()
    if not t or "不推不拉" in t:
        return "static"
    for key, words in MOVEMENT_TYPES.items():
        if key == "static":
            continue
        for w in words:
            start = 0
            while True:
                idx = t.find(w, start)
                if idx < 0:
                    break
                prefix = t[max(0, idx - 3):idx]
                if not any(neg in prefix for neg in ("不", "别", "勿", "无", "没")):
                    return key
                start = idx + 1
    return "static"


def normalize_shots(shots, project_duration: float | None = None, require: tuple = ()) -> tuple[list[dict], list[str]]:
    """返回 (规范化后的镜头列表, 提示信息列表)。不合格时抛 SchemaError。"""
    if not isinstance(shots, list) or not shots:
        raise SchemaError("没有返回镜头列表")
    notes = []
    out = []
    seen = set()
    renumber = False
    for idx, raw in enumerate(shots, 1):
        if not isinstance(raw, dict):
            raise SchemaError(f"第 {idx} 个镜头不是对象")
        shot = dict(raw)
        if "prompt" in shot and not isinstance(shot["prompt"], str):
            raise SchemaError(f"第 {idx} 个镜头的提示词必须是文字")
        for key in require:
            if not str(shot.get(key) or "").strip():
                raise SchemaError(f"第 {idx} 个镜头缺少字段 {key}")
        raw_id = str(shot.get("id") or "").strip().upper()
        m = re.search(r"(\d+)", raw_id)
        sid = f"S{int(m.group(1)):02d}" if m else ""
        if not sid or sid in seen:
            renumber = True
        seen.add(sid)
        shot["_orig_id"] = raw_id
        shot["id"] = sid
        try:
            shot["duration"] = parse_seconds(shot.get("duration", 4))
        except SchemaError as exc:
            raise SchemaError(f"镜头 {raw_id or idx}：{exc}")
        if "movement" in shot or "movement_type" in shot:
            mt = str(shot.get("movement_type") or "")
            shot["movement_type"] = mt if mt in MOVEMENT_LABELS else movement_type(shot.get("movement", ""))
        shot["scene"] = str(shot.get("scene") or "场景").strip() or "场景"
        out.append(shot)
    if renumber:
        for idx, shot in enumerate(out, 1):
            shot["id"] = f"S{idx:02d}"
        notes.append("镜头 ID 有重复或缺失，已按顺序重新编号为 S01–S%02d" % len(out))
    for idx, shot in enumerate(out, 1):
        shot["shot"] = str(idx)
        shot.pop("_orig_id", None)
    if project_duration:
        total = sum(s["duration"] for s in out)
        if abs(total - float(project_duration)) > 0.2 * float(project_duration):
            notes.append(f"镜头总时长 {total:g} 秒，与项目设定 {float(project_duration):g} 秒相差超过 20%")
    return out, notes


def remap_ids(items: list[dict], valid_ids: list[str]) -> tuple[list[dict], list[str]]:
    """后续阶段（首尾帧/提示词）返回的镜头 ID 规范化并按分镜顺序对齐；缺失镜头报错。"""
    by_id = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        m = re.search(r"(\d+)", str(item.get("id") or ""))
        if m:
            by_id.setdefault(f"S{int(m.group(1)):02d}", item)
    missing = [sid for sid in valid_ids if sid not in by_id]
    if missing:
        raise SchemaError("缺少这些镜头：" + "、".join(missing))
    out = []
    for sid in valid_ids:
        item = dict(by_id[sid])
        item["id"] = sid
        out.append(item)
    extra = [k for k in by_id if k not in valid_ids]
    return out, ([f"忽略了分镜里不存在的镜头：{'、'.join(extra)}"] if extra else [])
