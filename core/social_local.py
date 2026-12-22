"""伙伴社交的本机资料、钱包预扣、终态结算与只读快照。"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
import hashlib
import json
from math import isfinite
from typing import Any

try:
    from astrbot.api import logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
    logger = _NullLogger()

from . import daily_life


_COSTS = {
    "meal_aa": (18.0, 18.0),
    "meal_treat": (36.0, 0.0),
    "gift": (12.0, 0.0),
    "game": (0.0, 0.0),
    "visit": (10.0, 0.0),
}
_TERMINAL = {"done", "rejected", "expired"}
_MAX_EVENTS = 80
_MAX_GIFTS = 64
_MAX_RELATIONS = 256


def _key(cid: str) -> str:
    return f"social_local:{cid}"


def _number(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
        return result if isfinite(result) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _instant(value: Any, now: datetime) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value)
        if result.tzinfo is None:
            result = result.replace(tzinfo=now.tzinfo)
        return result
    except (ValueError, TypeError, OverflowError):
        return None


def _check_now(now: datetime) -> None:
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("社交时间必须是带时区的 datetime")


def _load(conn, cid: str) -> dict:
    row = conn.execute(
        "SELECT value FROM meta WHERE key=?", (_key(cid),)
    ).fetchone()
    try:
        value = json.loads(row[0]) if row else {}
    except (ValueError, TypeError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    relations = value.get("relations")
    if not isinstance(relations, dict):
        relations = {}
    value["relations"] = {
        str(peer): int(max(-100, min(100, _number(score))))
        for peer, score in list(relations.items())[-_MAX_RELATIONS:]
        if isinstance(peer, str) and peer != cid
    }
    for field, limit in (
        ("events", _MAX_EVENTS), ("gifts", _MAX_GIFTS)
    ):
        items = value.get(field)
        value[field] = (
            [item for item in items if isinstance(item, dict)][:limit]
            if isinstance(items, list) else []
        )
    if not isinstance(value.get("active"), dict):
        value["active"] = {}
    marker = value.get("recovery_day")
    value["recovery_day"] = marker if isinstance(marker, str) else ""
    return value


def _save(conn, cid: str, state: dict) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
        (_key(cid), json.dumps(
            state, ensure_ascii=False, allow_nan=False
        )),
    )


def _operation(event_id: str, cid: str, phase: str) -> str:
    payload = json.dumps(
        [event_id, cid], ensure_ascii=False, separators=(",", ":")
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"social_local:{digest}:{phase}"


def _entry(conn, operation_key: str, cid: str):
    return conn.execute(
        "SELECT amount,created_at FROM ledger_entries "
        "WHERE operation_key=? AND character_id=?",
        (operation_key, cid),
    ).fetchone()


def _event(event: dict, cid: str) -> dict:
    """只接受约定中的事件字段和固定价格，不信任外部报价。"""
    if not isinstance(event, dict):
        raise ValueError("社交事件必须是字典")
    for field in ("id", "a", "b"):
        value = event.get(field)
        if not isinstance(value, str) or not value or len(value) > 512:
            raise ValueError(f"社交事件的 {field} 无效")
    if event["a"] == event["b"] or cid not in (event["a"], event["b"]):
        raise ValueError("社交事件的参与者无效")
    kind = event.get("kind")
    if kind not in _COSTS:
        raise ValueError("未知的社交活动")
    status = event.get("status")
    if status not in {"pending", "accepted", *_TERMINAL}:
        raise ValueError("未知的社交状态")
    day = event.get("day")
    if not isinstance(day, str):
        raise ValueError("社交日期无效")
    try:
        parsed_day = datetime.strptime(day, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("社交日期无效") from exc
    if parsed_day.strftime("%Y-%m-%d") != day:
        raise ValueError("社交日期格式无效")
    slot = event.get("slot")
    if kind.startswith("meal_"):
        if slot not in {"lunch", "dinner"}:
            raise ValueError("共餐必须指定午餐或晚餐")
    elif slot != "":
        raise ValueError("非共餐活动的餐次必须为空")
    for field, expected in zip(("cost_a", "cost_b"), _COSTS[kind]):
        amount = event.get(field)
        if (
            isinstance(amount, bool)
            or not isinstance(amount, (int, float))
            or not isfinite(amount)
            or amount != expected
        ):
            raise ValueError("社交事件价格与约定不一致")
    result = {
        field: event[field]
        for field in ("id", "a", "b", "kind", "slot", "day", "status")
    }
    for field, fallback in (
        ("a_name", event["a"]), ("b_name", event["b"])
    ):
        name = event.get(field)
        result[field] = (
            name[:80] if isinstance(name, str) and name else fallback[:80]
        )
    result["cost_a"], result["cost_b"] = _COSTS[kind]
    return result


def _console(asset: Any) -> bool:
    if isinstance(asset, str):
        values = [asset]
    elif isinstance(asset, dict):
        values = [
            asset.get(field, "")
            for field in ("name", "type", "kind", "id", "asset_id", "label")
        ]
    else:
        return False
    labels = {
        "console", "game_console", "gaming_console", "switch",
        "nintendo_switch", "playstation", "ps4", "ps5", "xbox",
    }
    return any(
        isinstance(value, str)
        and (
            "游戏机" in value
            or value.strip().lower() in labels
        )
        for value in values
    )


def _hard_block(block: Any) -> bool:
    return bool(
        getattr(block, "job_id", "")
        or getattr(block, "trip_id", "")
        or getattr(block, "meetup_id", "")
        or getattr(block, "block_kind", "") in {
            "work", "job", "travel", "transport",
            "meetup", "social", "appointment",
        }
    )


def _busy(engine, cid: str, now: datetime, context: dict, local: dict) -> bool:
    if context.get("busy"):
        return True
    until = _instant(local.get("active", {}).get("until"), now)
    if until is not None and until > now:
        return True
    end = now + timedelta(minutes=30)
    dates = {now.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")}
    try:
        for day in dates:
            plan = engine.storage.load_plan(cid, day)
            for block in getattr(plan, "blocks", ()) or ():
                if getattr(block, "status", "") in {"cancelled", "completed"}:
                    continue
                if not _hard_block(block):
                    continue
                start = _instant(getattr(block, "start_at", None), now)
                stop = _instant(getattr(block, "end_at", None), now)
                if start is None or stop is None or stop <= start:
                    return True
                if start <= end and stop > now:
                    return True
        return False
    except Exception:
        logger.error("读取社交活动冲突失败，暂按忙碌处理")
        return True


def _profile_context(engine, cid: str, now: datetime) -> dict:
    """本机社交心跳每小时最多请求一次生活情绪上下文。"""
    from collections.abc import Mapping

    key = f"city_social_hour_context:{cid}"
    hour = now.replace(minute=0, second=0, microsecond=0).isoformat()
    try:
        cached = engine.storage.get_setting(key, default=None)
        if (
            isinstance(cached, Mapping)
            and cached.get("hour") == hour
            and isinstance(cached.get("context"), Mapping)
        ):
            return dict(cached["context"])
        # 先记录本小时尝试，失败时也避免三分钟心跳反复请求。
        engine.storage.set_setting(key, {"hour": hour, "context": {}})
    except Exception as exc:
        logger.error("读取或记录本机社交小时上下文失败 (%s): %s", cid, exc)
        return {}

    try:
        context = daily_life._context(engine, cid, now)
        if not isinstance(context, Mapping):
            return {}
        context = dict(context)
        engine.storage.set_setting(key, {"hour": hour, "context": context})
        return context
    except Exception as exc:
        logger.error("获取本机社交小时上下文失败 (%s): %s", cid, exc)
        return {}


def profile(
    engine, cid: str, name: str, city: str, peers: list[str], now: datetime
) -> dict:
    """提供邀请板必要资料，不访问其他角色的数据库。"""
    _check_now(now)
    enabled = bool(getattr(engine, "health_enabled", False))
    context = _profile_context(engine, cid, now)
    available = bool(context)
    # 情绪沿用小时缓存，是否在家每轮读取本机当前日程。
    context["home"] = True
    try:
        plan, block, _ = engine.get_current_block(cid, now=now)
        if block:
            city_map = engine.city_map_for_date(plan.date)
            context["home"] = any(
                poi.poi_id == block.poi_id and poi.category == "home"
                for poi in city_map.pois
            )
    except Exception as exc:
        logger.error("刷新本机社交居家状态失败 (%s): %s", cid, exc)
    try:
        with engine.storage._connect() as conn:
            daily = daily_life._read(conn, cid)
            local = _load(conn, cid)
            row = conn.execute(
                "SELECT balance FROM wallets WHERE character_id=?", (cid,)
            ).fetchone()
        balance = _number(row[0] if row else 100)
        daily_life._normalize(daily, now.strftime("%Y-%m-%d"), enabled)
    except Exception:
        logger.error("读取本机社交资料失败，暂不参与邀请")
        available = False
        balance = 0.0
        daily = {}
        local = {"relations": {}, "active": {}}
        daily_life._normalize(daily, now.strftime("%Y-%m-%d"), enabled)
    choices = daily["choices"]
    assets = choices.get("assets")
    minute = now.hour * 60 + now.minute
    meal_slot = ""
    if 630 <= minute < 660:
        meal_slot = "lunch"
    elif 990 <= minute < 1020:
        meal_slot = "dinner"
    mood = context.get("mood", "neutral")
    if mood not in {"negative", "positive", "tired", "neutral"}:
        mood = "neutral"
    peer_list = list(dict.fromkeys(
        peer for peer in peers
        if isinstance(peer, str) and peer and peer != cid
    )) if isinstance(peers, list) else []
    return {
        "cid": cid,
        "name": str(name)[:80],
        "city": str(city),
        "peers": peer_list,
        "busy": not available or _busy(engine, cid, now, context, local),
        "sick": enabled and bool(daily["health"].get("sick", False)),
        "health_enabled": enabled,
        "home": bool(context.get("home", False)),
        "console": (
            any(_console(asset) for asset in assets)
            if isinstance(assets, list) else False
        ),
        "mood": mood,
        "balance": balance,
        "fullness": max(
            0.0, min(100.0, _number(choices.get("fullness"), 70))
        ),
        "relations": {
            peer: local["relations"].get(peer, 0) for peer in peer_list
        },
        "meal_slot": meal_slot,
    }


def reserve(engine, cid: str, event: dict, now: datetime) -> bool:
    """幂等预扣本机份额；收费活动始终保留十元余额。"""
    _check_now(now)
    try:
        item = _event(event, cid)
        reserve_key = _operation(item["id"], cid, "reserve")
        finish_key = _operation(item["id"], cid, "finish")
        cost = item["cost_a"] if cid == item["a"] else item["cost_b"]
        with engine.storage._connect(immediate=True) as conn:
            reserved = _entry(conn, reserve_key, cid)
            settled = _entry(conn, finish_key, cid)
            if settled is not None:
                return bool(
                    reserved is not None
                    and item["status"] == "done"
                    and _number(settled[0]) == 0
                )
            if reserved is not None:
                return _number(reserved[0], float("inf")) == -cost
            if item["status"] != "accepted":
                return False
            if item["day"] != now.strftime("%Y-%m-%d"):
                return False
            if item["kind"].startswith("meal_"):
                deadline = 11 if item["slot"] == "lunch" else 17
                if now.hour >= deadline:
                    return False
            stamp = now.isoformat()
            engine.storage._ensure_wallet(conn, cid, stamp)
            wallet = conn.execute(
                "SELECT balance FROM wallets WHERE character_id=?", (cid,)
            ).fetchone()
            balance = _number(wallet[0], -1) if wallet else -1
            if balance < 0 or (cost > 0 and round(balance - cost, 2) < 10):
                return False
            engine.storage._post_wallet_entry(
                conn, cid, -cost, "social_reserve", reserve_key, stamp,
                f"伙伴社交预扣：{item['kind']}",
            )
        return True
    except Exception:
        logger.error("伙伴社交预扣失败，本次未确认预留成功")
        return False


def _text(item: dict, cid: str) -> str:
    peer = item["b_name"] if cid == item["a"] else item["a_name"]
    if item["status"] == "rejected":
        return f"与{peer}的邀请未达成。"
    if item["status"] == "expired":
        return f"与{peer}的邀请已过期。"
    kind = item["kind"]
    if kind == "meal_aa":
        return f"和{peer}AA吃了{'午餐' if item['slot'] == 'lunch' else '晚餐'}。"
    if kind == "meal_treat":
        if cid == item["a"]:
            return f"请{peer}吃了{'午餐' if item['slot'] == 'lunch' else '晚餐'}。"
        return f"{peer}请我吃了{'午餐' if item['slot'] == 'lunch' else '晚餐'}。"
    if kind == "gift":
        return (
            f"送给{peer}一束花。" if cid == item["a"]
            else f"收到了{peer}送的花束。"
        )
    if kind == "visit":
        return (
            f"带水果探望了{peer}。" if cid == item["a"]
            else f"{peer}带水果来探望我。"
        )
    return f"和{peer}一起玩了游戏。"


def _daily_effects(
    conn, engine, cid: str, item: dict, now: datetime,
    local: dict, cost: float, text: str, happened: datetime,
) -> None:
    daily = daily_life._read(conn, cid)
    today = now.strftime("%Y-%m-%d")
    stored_day = daily.get("day")
    # 延迟领取只结钱包、关系和社交动态，不改写其他日期的生活状态。
    if item["day"] != today:
        return
    if isinstance(stored_day, str) and stored_day > today:
        return
    daily_life._normalize(
        daily, today, bool(getattr(engine, "health_enabled", False))
    )
    choices, health = daily["choices"], daily["health"]
    changed = False
    if item["kind"].startswith("meal_"):
        days = choices.get("_days")
        if not isinstance(days, dict):
            days = {}
        daily_ledger = days.get(today)
        if not isinstance(daily_ledger, dict):
            daily_ledger = {}
        seen = daily_ledger.get("seen")
        seen = list(seen) if isinstance(seen, list) else []
        meals = max(0, int(_number(daily_ledger.get(
            "meals", choices.get("meals_today", 0)
        ))))
        if item["slot"] not in seen:
            seen.append(item["slot"])
            meals += 1
        daily_ledger.update(
            seen=seen,
            meals=meals,
            snacks=max(0, int(_number(daily_ledger.get("snacks")))),
        )
        days[today] = daily_ledger
        cutoff = (now - timedelta(days=6)).strftime("%Y-%m-%d")
        choices["_days"] = {
            day: value for day, value in days.items()
            if isinstance(day, str) and cutoff <= day <= today
        }
        choices["meals_today"] = meals
        choices["fullness"] = min(
            100.0, max(0.0, _number(choices.get("fullness"), 70)) + 45
        )
        # 历史共餐不能令下一次饮食衰减从更早时间重新计算。
        meal_hour = happened.replace(minute=0, second=0, microsecond=0)
        previous_tick = _instant(choices.get("last_tick"), now)
        if previous_tick is None or previous_tick < meal_hour:
            choices["last_tick"] = meal_hour.replace(tzinfo=None).isoformat()
        events = daily["events"]
        fingerprint = _operation(item["id"], cid, "daily")
        if not any(
            isinstance(entry, dict)
            and entry.get("social_operation") == fingerprint
            for entry in events
        ):
            events.append({
                "day": today,
                "time": happened.strftime("%H:%M"),
                "text": text,
                "cost": cost,
                "kind": "meal",
                "source": "social",
                "joy": 0,
                "social_operation": fingerprint,
            })
        changed = True
    elif item["kind"] == "visit" and cid == item["b"]:
        if (
            getattr(engine, "health_enabled", False)
            and health.get("sick", False)
            and local.get("recovery_day") != today
        ):
            health["recovery"] = min(
                100.0, max(0.0, _number(health.get("recovery"))) + 5.0
            )
            if health["recovery"] >= 100.0:
                health["sick"] = False
                health["label"] = ""
            local["recovery_day"] = today
            changed = True
    elif item["kind"] == "game" and cid == item["a"]:
        assets = choices.get("assets")
        if isinstance(assets, list):
            for index, asset in enumerate(assets):
                if not _console(asset):
                    continue
                if isinstance(asset, str):
                    asset = {"name": asset}
                    assets[index] = asset
                last_use = asset.get("last_use")
                # 旧格式只记录日期，视为当天已经使用。
                if last_use == happened.date().isoformat():
                    continue
                previous_use = _instant(last_use, now)
                if previous_use is None or previous_use < happened:
                    asset["last_use"] = happened.date().isoformat()
                    changed = True
    if changed:
        conn.execute(
            "INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
            (daily_life._key(cid), json.dumps(
                daily, ensure_ascii=False, allow_nan=False
            )),
        )


def finish(engine, cid: str, event: dict, now: datetime) -> None:
    """终态一次结算；事务提交后才尝试发送一次低档情绪事件。"""
    _check_now(now)
    item = _event(event, cid)
    if item["status"] not in _TERMINAL:
        return
    reserve_key = _operation(item["id"], cid, "reserve")
    finish_key = _operation(item["id"], cid, "finish")
    push = False
    ritual = ""
    text = _text(item, cid)
    try:
        with engine.storage._connect(immediate=True) as conn:
            if _entry(conn, finish_key, cid) is not None:
                return
            reserved = _entry(conn, reserve_key, cid)
            cost = item["cost_a"] if cid == item["a"] else item["cost_b"]
            if reserved is not None and _number(
                reserved[0], float("inf")
            ) != -cost:
                raise ValueError("社交预扣金额与终态不一致")
            if item["status"] == "done" and reserved is None:
                raise ValueError("缺少本机预扣记录，不能完成社交结算")
            stamp = now.isoformat()
            engine.storage._ensure_wallet(conn, cid, stamp)
            refund = cost if reserved is not None and item["status"] != "done" else 0
            # 零额终态流水也是永久幂等凭据，不依赖可裁剪的显示动态。
            engine.storage._post_wallet_entry(
                conn, cid, refund, "social_finish", finish_key, stamp, text
            )
            local = _load(conn, cid)
            happened = (
                _instant(reserved[1], now) if reserved is not None else now
            ) or now
            happened = happened.astimezone(now.tzinfo)
            local["events"].insert(0, {
                "id": item["id"],
                "text": text,
                "time": happened.isoformat(),
                "kind": item["kind"],
                "status": item["status"],
            })
            local["events"] = local["events"][:_MAX_EVENTS]
            if item["status"] == "done":
                peer = item["b"] if cid == item["a"] else item["a"]
                gain = {
                    "meal_aa": 2, "meal_treat": 3,
                    "gift": 3, "game": 2, "visit": 3,
                }[item["kind"]]
                relations = local["relations"]
                score = min(100, relations.pop(peer, 0) + gain)
                relations[peer] = score
                local["relations"] = dict(
                    list(relations.items())[-_MAX_RELATIONS:]
                )
                until = happened + timedelta(minutes=30)
                current_until = _instant(
                    local.get("active", {}).get("until"), now
                )
                if until > now and (
                    current_until is None or current_until < until
                ):
                    local["active"] = {
                        "id": item["id"],
                        "text": text.rstrip("。"),
                        "until": until.isoformat(),
                    }
                if item["kind"] == "gift" and cid == item["b"]:
                    local["gifts"].insert(0, {
                        "id": item["id"],
                        "name": "花束",
                        "from": item["a"],
                        "from_name": item["a_name"],
                        "day": item["day"],
                        "time": happened.isoformat(),
                    })
                    local["gifts"] = local["gifts"][:_MAX_GIFTS]
                _daily_effects(
                    conn, engine, cid, item, now,
                    local, cost, text, happened,
                )
                if item["kind"] in ("visit", "game", "meal_aa", "meal_treat"):
                    from .autonomous_lifestyle import habit
                    label = {"game":"游戏夜", "visit":"小屋串门"}.get(item["kind"],"一起吃饭")
                    if habit(conn,cid,peer,label,item["day"]):
                        friend = item["b_name"] if cid == item["a"] else item["a_name"]
                        ritual = f"和{friend}的共同习惯：{label}"
                push = True
            _save(conn, cid, local)
    except Exception:
        logger.error("伙伴社交结算失败，保留事件供邀请板重试")
        raise
    if push:
        try:
            engine._push_emotion_life_event(
                cid,
                "home_ritual" if ritual else "social",
                ritual or "伙伴社交",
                memory_note=ritual,
                deltas=[{"axis": "valence", "dir": "up", "tier": "low"}],
                excerpt=text[:160],
            )
        except Exception:
            logger.error("伙伴社交已结算，情绪推送暂不可用")


def snapshot(engine, cid: str, now: datetime) -> dict:
    """只读社交面板；不建钱包、不推进状态、不触发网络。"""
    _check_now(now)
    try:
        with engine.storage._connect() as conn:
            state = _load(conn, cid)
    except Exception:
        logger.error("读取伙伴社交面板失败")
        return {"events": [], "relations": {}, "gifts": [], "active": ""}
    events = [
        {
            "text": str(item.get("text", "")),
            "time": str(item.get("time", "")),
            "kind": str(item.get("kind", "")),
            "status": str(item.get("status", "")),
        }
        for item in state["events"]
    ]
    events.sort(key=lambda item: item["time"], reverse=True)
    active = state["active"]
    until = _instant(active.get("until"), now)
    return {
        "events": events,
        "relations": deepcopy(state["relations"]),
        "gifts": deepcopy(state["gifts"]),
        "active": (
            str(active.get("text", ""))
            if until is not None and until > now else ""
        ),
    }
