"""同步伙伴社交决策；仅使用传入的档案，不访问文件或其他实例。"""

from __future__ import annotations

import hashlib
import math
from datetime import datetime
from typing import Any

__all__ = ["propose", "decide"]

_COSTS = {
    "meal_aa": (18, 18),
    "meal_treat": (36, 0),
    "gift": (12, 0),
    "game": (0, 0),
    "visit": (10, 0),
}
_MOODS = {"negative", "positive", "tired", "neutral"}
_BOOL_FIELDS = ("busy", "sick", "health_enabled", "home", "console")
_MEAL_WINDOWS = {
    "lunch": (10 * 60 + 30, 10 * 60 + 55, 11 * 60),
    "dinner": (16 * 60 + 30, 16 * 60 + 55, 17 * 60),
}
# 礼物、游戏都从午餐后开始，避免晨起送礼抢占当天机会。
_ACTIVITY_WINDOWS = {
    "gift": ((14, 16), (19, 20)),
    "game": ((13, 16), (20, 22)),
    "visit": ((14, 16), (18, 20)),
}


def _number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _valid_profile(value: Any) -> bool:
    """不完整或类型错误的档案不能参与社交。"""
    if not isinstance(value, dict):
        return False
    if not all(
        isinstance(value.get(key), str) and value[key]
        for key in ("cid", "name", "city")
    ):
        return False
    peers = value.get("peers")
    relations = value.get("relations")
    return (
        isinstance(peers, list)
        and all(isinstance(peer, str) for peer in peers)
        and all(isinstance(value.get(key), bool) for key in _BOOL_FIELDS)
        and value.get("mood") in _MOODS
        and _number(value.get("balance"))
        and _number(value.get("fullness"))
        and isinstance(relations, dict)
        and all(
            isinstance(key, str)
            and isinstance(score, int)
            and not isinstance(score, bool)
            for key, score in relations.items()
        )
        and value.get("meal_slot") in ("lunch", "dinner", "")
    )


def _awake(now: Any) -> bool:
    """病中也可能清醒，不能在这里用 sick 拦截探病。"""
    return (
        isinstance(now, datetime)
        and now.tzinfo is not None
        and now.utcoffset() is not None
        and 7 <= now.hour < 23
    )


def _roll(
    action: str,
    now: datetime,
    a: str,
    b: str,
    kind: str,
    slot: str,
    period: str,
) -> float:
    """按日期、角色、活动及固定时段抽签，不使用秒数或事件 UUID。"""
    parts = (action, now.date().isoformat(), a, b, kind, slot, period)
    payload = "".join(f"{len(part)}:{part}" for part in parts)
    digest = hashlib.sha256(payload.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") / (1 << 64)


def _familiarity(me: dict, peer: dict) -> float:
    score = me["relations"].get(peer["cid"], 0)
    return max(0.0, min(1.0, score / 100.0))


def _mood_bonus(me: dict) -> float:
    return {
        "negative": -0.12,
        "positive": 0.12,
        "tired": -0.20,
        "neutral": 0.0,
    }[me["mood"]]


def _afford(me: dict, cost: int) -> bool:
    # 免费活动不要求本来就有十元；付费后必须留足十元。
    return cost == 0 or me["balance"] - cost >= 10


def _meal_slot(now: datetime, accepting: bool = False) -> str:
    minute = now.hour * 60 + now.minute
    for slot, (start, last_invite, deadline) in _MEAL_WINDOWS.items():
        if accepting:
            if start <= minute < deadline:
                return slot
        elif start <= minute <= last_invite:
            return slot
    return ""


def _period(kind: str, now: datetime) -> str:
    for start, end in _ACTIVITY_WINDOWS.get(kind, ()):
        if start <= now.hour < end:
            return f"{start:02d}-{end:02d}"
    return ""


def _connected(a: dict, b: dict) -> bool:
    """在线心跳由共享邀请板筛选，本模块不推测未提供的心跳字段。"""
    return (
        a["cid"] != b["cid"]
        and a["city"] == b["city"]
        and b["cid"] in a["peers"]
        and a["cid"] in b["peers"]
        and not a["busy"]
        and not b["busy"]
    )


def _eligible(
    a: dict,
    b: dict,
    kind: str,
    slot: str,
    now: datetime,
    accepting: bool = False,
) -> bool:
    if not _connected(a, b):
        return False

    cost_a, cost_b = _COSTS[kind]
    if not _afford(a, cost_a) or not _afford(b, cost_b):
        return False

    if kind == "visit":
        return (
            bool(_period(kind, now))
            and not a["sick"]
            and b["sick"]
            and b["health_enabled"]
        )

    if a["sick"] or b["sick"]:
        return False

    if kind.startswith("meal_"):
        return (
            bool(slot)
            and slot == _meal_slot(now, accepting)
            and a["meal_slot"] == slot
            and b["meal_slot"] == slot
            and a["fullness"] < 75
            and b["fullness"] < 75
        )

    if not _period(kind, now):
        return False
    if kind == "game":
        return a["home"] and a["console"]
    return kind == "gift"


def _proposal_chance(a: dict, b: dict, kind: str) -> float:
    familiarity = _familiarity(a, b)
    if kind.startswith("meal_"):
        chance = 0.58 + 0.18 * familiarity
    else:
        chance = {
            "gift": 0.08,
            "game": 0.12,
            "visit": 0.22,
        }[kind] + 0.08 * familiarity
    return max(0.02, min(0.90, chance + _mood_bonus(a) * 0.35))


def _acceptance_chance(me: dict, other: dict, kind: str) -> float:
    base = {
        "meal_aa": 0.43,
        "meal_treat": 0.58,
        "gift": 0.62,
        "game": 0.40,
        "visit": 0.62,
    }[kind]
    chance = base + 0.24 * _familiarity(me, other) + _mood_bonus(me)
    if kind == "meal_aa" and me["balance"] < 40:
        chance -= 0.12
    if kind == "game" and me["mood"] == "tired":
        chance -= 0.10
    return max(0.05, min(0.94, chance))


def propose(me: dict, others: list[dict], now: datetime) -> dict | None:
    """在稳定的活动时段内稀疏提出邀请；返回普通 dict 或 None。"""
    if not _awake(now) or not _valid_profile(me):
        return None
    if me["busy"] or me["sick"] or not isinstance(others, list):
        return None

    slot = _meal_slot(now)
    kinds = ("meal_aa", "meal_treat") if slot else ("gift", "game", "visit")
    candidates: list[tuple[float, str, str, dict]] = []

    for other in others:
        if not _valid_profile(other):
            continue
        for kind in kinds:
            event_slot = slot if kind.startswith("meal_") else ""
            if not _eligible(me, other, kind, event_slot, now):
                continue
            period = event_slot or _period(kind, now)
            chance = _proposal_chance(me, other, kind)
            if _roll(
                "propose", now, me["cid"], other["cid"], kind, event_slot, period
            ) >= chance:
                continue
            priority = _roll(
                "priority", now, me["cid"], other["cid"], kind, event_slot, period
            )
            invitation = {
                "peer": other["cid"],
                "kind": kind,
                "slot": event_slot,
            }
            candidates.append((priority, other["cid"], kind, invitation))

    if not candidates:
        return None
    return min(candidates, key=lambda item: item[:3])[3]


def decide(me: dict, other: dict, event: dict, now: datetime) -> bool:
    """受邀者自主回应；检查身份、费用和边界后作稳定的概率决策。"""
    if not _awake(now) or not _valid_profile(me) or not _valid_profile(other):
        return False
    if not isinstance(event, dict):
        return False

    kind = event.get("kind")
    slot = event.get("slot")
    if not isinstance(kind, str) or kind not in _COSTS:
        return False
    if not isinstance(slot, str):
        return False
    if (
        not isinstance(event.get("id"), str)
        or not event["id"]
        or event.get("a") != other["cid"]
        or event.get("b") != me["cid"]
        or event.get("a_name") != other["name"]
        or event.get("b_name") != me["name"]
        or event.get("day") != now.date().isoformat()
        or event.get("status") != "pending"
    ):
        return False

    cost_a, cost_b = _COSTS[kind]
    if (
        not _number(event.get("cost_a"))
        or not _number(event.get("cost_b"))
        or event["cost_a"] != cost_a
        or event["cost_b"] != cost_b
    ):
        return False
    if kind.startswith("meal_"):
        if slot not in _MEAL_WINDOWS:
            return False
    elif slot != "":
        return False

    if not _eligible(other, me, kind, slot, now, accepting=True):
        return False

    period = slot or _period(kind, now)
    return bool(
        _roll("decide", now, other["cid"], me["cid"], kind, slot, period)
        < _acceptance_chance(me, other, kind)
    )
