"""每日健康纯逻辑；调用方持久化 state，本模块不进行 I/O。"""

import hashlib
import math
from datetime import date
from random import Random


def _number(value: object, default: float = 0.0) -> float:
    """过滤布尔值、异常数值及非有限数。"""
    if isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if math.isfinite(result) else default


def _day(value: object) -> str:
    """只接受规范的 YYYY-MM-DD 日期。"""
    if not isinstance(value, str):
        return ""
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return ""
    return value if parsed.isoformat() == value else ""


def _clear(state: dict) -> None:
    """清除病情，保留日期去重记录。"""
    state.update(sick=False, label="", recovery=100)


def _normalize(state: dict) -> None:
    """规范病情及持久化去重字段，兼容旧存档。"""
    state["sick"] = state.get("sick") is True
    state["recovery"] = int(max(0, min(100, _number(state.get("recovery")))))
    label = state.get("label")
    state["label"] = label.strip() if isinstance(label, str) else ""
    for field in ("last_day", "care_day", "positive_day"):
        state[field] = _day(state.get(field))
    if not state["sick"]:
        _clear(state)
    elif not state["label"]:
        state["label"] = "轻微不适"


def _event(day: str, text: str, joy: int) -> dict:
    return {"key": f"{day}:health", "text": text, "joy": joy}


def _risk(ctx: dict) -> tuple[float, bool]:
    """基准日概率 0.5%，仅大温差及已知饮食异常增加风险。"""
    probability = 0.005
    if _number(ctx.get("temp_swing")) >= 10:
        probability += 0.005
    meals = ctx.get("yesterday_meals")
    known = isinstance(meals, int) and not isinstance(meals, bool)
    no_meals = known and meals == 0
    if no_meals:
        probability += 0.01
    elif known and meals == 1:
        probability += 0.005
    return min(0.02, probability), no_meals


def advance(state: dict, ctx: dict) -> list[dict]:
    """原地推进健康状态，返回发病或康复事件。

    持久化字段：
    sick、label、recovery：病情及恢复进度。
    last_day：最后每日判定或自然恢复日期，关闭时也消费当天机会。
    care_day、positive_day：最后获得陪伴、正面情绪加速的日期。

    自然恢复每天 25 点，发病后通常四次日推进康复；不补算漏掉的天数。
    后续同日调用仍可获得陪伴 10 点、正面情绪 5 点，各每天一次。
    care 必须由调用方根据真实私聊关怀提供，且角色在家、不忙。
    ctx.sick 不覆盖存档；普通恢复进度不发事件或奖励。
    """
    _normalize(state)
    today = _day(ctx.get("day"))
    previous = state["last_day"]

    if not ctx.get("health_enabled", False):
        _clear(state)
        if today and (not previous or today > previous):
            state["last_day"] = today
        return []

    if not today or (previous and today < previous):
        return []

    new_day = today != previous
    if new_day:
        state["last_day"] = today

    if not state["sick"]:
        if not new_day:
            return []
        probability, no_meals = _risk(ctx)
        seed = ctx.get("seed")
        seed = seed if isinstance(seed, str) else ""
        material = f"daily_health:v2:{seed}:{today}"
        digest = hashlib.sha256(material.encode("utf-8")).digest()
        rng = Random(int.from_bytes(digest, "big"))
        if rng.random() >= probability:
            return []
        label = "肠胃不适" if no_meals else "轻微感冒"
        state.update(sick=True, label=label, recovery=0)
        return [_event(today, f"今天有些{label}，想放慢节奏，好好休息。", -1)]

    gain = 25 if new_day else 0
    if (
        ctx.get("care") is True
        and ctx.get("home") is True
        and ctx.get("busy") is False
        and state["care_day"] != today
    ):
        gain += 10
        state["care_day"] = today
    if ctx.get("mood") == "positive" and state["positive_day"] != today:
        gain += 5
        state["positive_day"] = today

    state["recovery"] = min(100, state["recovery"] + gain)
    if state["recovery"] == 100:
        _clear(state)
        return [_event(today, "今天身体已经恢复了，可以轻松安排生活啦。", 1)]
    return []


def plan_hint(state: dict) -> str:
    """只读生成次日提示，不预设已经康复。"""
    if state.get("sick") is not True:
        return "身体状态良好，次日可按正常节奏安排生活。"
    label = state.get("label")
    label = label.strip() if isinstance(label, str) else ""
    recovery = int(max(0, min(100, _number(state.get("recovery")))))
    return (
        f"仍有{label or '轻微不适'}，恢复进度{recovery}%；"
        "次日适当减少劳累，安排休息和规律饮食。"
        "自然恢复通常需要3至5天；在家且不忙时的真实私聊关怀、"
        "积极心情每天各可有限帮助恢复一次，不要预设已经康复。"
    )
