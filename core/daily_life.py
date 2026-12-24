"""城市日常状态、事务记账与健康休息适配。"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import hashlib
import json
try:
    from astrbot.api import logger as _plugin_logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
    _plugin_logger = _NullLogger()
from math import isfinite
from typing import Any

from . import daily_choices, daily_health, mind_link, funds


_REST = "【健康休息】"


def _key(cid: str) -> str:
    return f"daily_life:{cid}"


def _read(conn, cid: str) -> dict:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (_key(cid),)).fetchone()
    try:
        value = json.loads(row[0]) if row else {}
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def _number(value, default=0.0) -> float:
    try:
        number = float(value)
        return number if isfinite(number) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _normalize(state: dict, day: str, enabled: bool) -> None:
    for name in ("choices", "health"):
        if not isinstance(state.get(name), dict):
            state[name] = {}
    choices = state["choices"]
    if state.get("day") != day:
        previous = state.get("day")
        state["yesterday_meals"] = None
        try:
            if previous and (datetime.fromisoformat(day)
                             - datetime.fromisoformat(previous)).days == 1:
                state["yesterday_meals"] = int(
                    _number(choices.get("meals_today"))
                )
        except (ValueError, TypeError):
            pass
        choices["meals_today"] = 0
        state.update(day=day, events=[], advanced_hour="", context_hour="")
    if not isinstance(state.get("events"), list):
        state["events"] = []
    choices.setdefault("fullness", 70)
    choices.setdefault("meals_today", 0)
    choices.setdefault("wish", {})
    choices.setdefault("assets", [])
    choices.setdefault("favorites", [])
    if not enabled:
        health = state["health"]
        state["health"] = {"sick": False, "label": "", "recovery": 0}
        if "last_day" in health:
            state["health"]["last_day"] = health["last_day"]


def _context(engine, cid: str, now: datetime) -> dict:
    """所有可能产生 HTTP 的读取均在锁和写事务之外执行。"""
    ctx = {
        "day": now.strftime("%Y-%m-%d"), "hour": now.hour,
        "character_id": cid, "seed": cid, "mood": "neutral", "rain": False,
        "temp_swing": 0.0, "busy": False, "home": True, "_mind_emotion_ok": False,
    }
    try:
        hint_data = engine._fetch_emotion_mood_hint(cid)
        ctx["_mind_emotion_ok"] = mind_link.emotion_ok(hint_data)
        axes = hint_data.get("axes", {}) if isinstance(hint_data, dict) else {}
        if isinstance(axes, dict):
            valence = _number(axes.get("valence"), 50)
            energy = _number(axes.get("energy"), 50)
            hurt = _number(axes.get("hurt"), 0)
            anger = _number(axes.get("anger"), 0)
            ctx["mood"] = (
                "negative" if valence < 40 or hurt >= 60 or anger >= 60
                else "tired" if energy < 35
                else "positive" if valence >= 65 else "neutral"
            )
    except Exception:
        pass
    try:
        weather = engine.storage.load_weather(ctx["day"])
        if weather:
            hourly = next(
                (h for h in weather.hourly if h.get("hour") == now.hour), {}
            )
            condition = str(hourly.get("condition", weather.condition))
            severity = hourly.get("severity", weather.severity)
            ctx["rain"] = severity == "rain" or any(
                word in condition for word in ("雨", "雷暴")
            )
            ctx["temp_swing"] = max(
                0.0, _number(weather.temp_max_c) - _number(weather.temp_min_c)
            )
    except Exception:
        pass
    try:
        plan, block, _ = engine.get_current_block(cid, now=now)
        if block:
            ctx["busy"] = bool(
                block.job_id or block.trip_id
                or block.block_kind in {"work", "job", "travel", "transport"}
            )
            city = engine.city_map_for_date(plan.date)
            ctx["home"] = any(
                poi.poi_id == block.poi_id and poi.category == "home"
                for poi in city.pois
            )
    except Exception:
        pass
    return ctx


def _advance(conn, engine, cid, state, ctx, name, module, stamp) -> list[dict]:
    """先演算，再校验整批支出；不足时不保留未付款带来的状态。"""
    candidate = deepcopy(state[name])
    generated = module.advance(candidate, dict(ctx)) or []
    if not isinstance(generated, list):
        return []
    prepared, seen, total = [], set(), 0.0
    for event in generated:
        if not isinstance(event, dict) or not event.get("key"):
            return []
        cost = _number(event.get("cost", 0), -1)
        if cost < 0:
            return []
        cost = round(cost, 2)
        identity = json.dumps(
            [cid, ctx["day"], name, str(event["key"])], ensure_ascii=False
        )
        operation = "daily_life:" + hashlib.sha256(identity.encode()).hexdigest()
        if (
            operation in seen
            or any(
                isinstance(existing, dict)
                and (
                    existing.get("operation_key") == operation
                    or (
                        existing.get("day") == ctx["day"]
                        and str(existing.get("key")) == str(event["key"])
                        and existing.get("source", name) == name
                    )
                )
                for existing in state["events"]
            )
            or conn.execute(
                "SELECT 1 FROM ledger_entries WHERE operation_key=?", (operation,)
            ).fetchone()
        ):
            return []
        seen.add(operation)
        total = round(total + cost, 2)
        prepared.append((event, operation, cost))
    if total > ctx["balance"]:
        return []
    result = []
    for event, operation, cost in prepared:
        text = str(event.get("text", ""))[:300]
        kind = str(event.get("kind") or (
            "health" if name == "health" else "daily"
        ))[:40]
        if cost > 0:
            engine.storage._post_wallet_entry(
                conn, cid, -cost, kind, operation, stamp, text
            )
        result.append({
            "operation_key": operation, "source": name,
            "key": str(event["key"]), "day": ctx["day"],
            "time": stamp[11:16], "text": text, "cost": cost, "kind": kind,
            "joy": max(-2.0, min(2.0, _number(event.get("joy")))),
        })
    if name == "choices" and any(event["kind"] == "wardrobe" for event in result):
        from .wardrobe import acquire_wardrobe_item
        acquire_wardrobe_item(conn, cid, ctx["_funds"]["acquire"])
    if name == "choices" and any(event["kind"] == "purchase" for event in result):
        try:
            from .home_service import HomeService
            asset = candidate["assets"][-1]["name"]
            item = daily_choices._catalog(candidate, {})[asset]
            HomeService(engine).place_purchase(conn, cid, asset, item)
        except Exception:
            _plugin_logger.warning("个人物品摆放失败 (%s)", cid, exc_info=True)
    state[name] = candidate
    ctx["balance"] = round(ctx["balance"] - total, 2)
    state["events"].extend(result)
    return result


def tick(engine, cid: str, now: datetime, care: bool = False) -> list[dict]:
    """由调度器或真实关怀触发；聊天读取不推进生活。"""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now 必须是带时区的 datetime")
    if not getattr(engine, "daily_enabled", True):
        return []
    enabled = bool(getattr(engine, "health_enabled", False))
    autonomous = bool(engine.get_panel_settings().get("enable_ai_autonomy", False))
    day, hour = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%dT%H%z")
    with engine._mutation_thread_lock:
        pending = getattr(engine, "_daily_life_pending", None)
        if pending is None:
            pending = engine._daily_life_pending = set()
        pending_care = getattr(engine, "_daily_life_pending_care", None)
        if pending_care is None:
            pending_care = engine._daily_life_pending_care = set()
        if cid in pending:
            if care:
                pending_care.add(cid)
            return []
        with engine.storage._connect() as conn:
            state = _read(conn, cid)
        stored_health = deepcopy(state.get("health"))
        _normalize(state, day, enabled)
        if care and not (enabled and state["health"].get("sick")):
            return []
        cleanup = not enabled and stored_health != state["health"]
        if not care and (
            not autonomous or state.get("advanced_hour") == hour
        ) and not cleanup:
            return []
        pending.add(cid)
    emitted = []
    try:
        should_advance = care or (
            autonomous and state.get("advanced_hour") != hour
        )
        mind_session = None
        if should_advance:
            ctx = (deepcopy(state["context"])
                   if state.get("context_hour") == hour
                   and isinstance(state.get("context"), dict)
                   else _context(engine, cid, now))
            if not care:
                mind_session = mind_link.prepare(engine, cid, day)
        else:
            ctx = {}
        with engine._mutation_thread_lock:
            with engine.storage._connect(immediate=True) as conn:
                state = _read(conn, cid)
                _normalize(state, day, enabled)
                if should_advance and (
                    care or state.get("advanced_hour") != hour
                ):
                    stamp = now.isoformat()
                    engine.storage._ensure_wallet(conn, cid, stamp)
                    balance = conn.execute(
                        "SELECT balance FROM wallets WHERE character_id=?", (cid,)
                    ).fetchone()[0]
                    state.update(context=deepcopy(ctx), context_hour=hour)
                    ctx.update(
                        balance=max(0.0, _number(balance)), care=bool(care),
                        health_enabled=enabled,
                        sick=bool(state["health"].get("sick")),
                        yesterday_meals=state.get("yesterday_meals"),
                    )
                    if enabled and (not care or ctx["sick"]):
                        emitted.extend(_advance(
                            conn, engine, cid, state, ctx,
                            "health", daily_health, stamp,
                        ))
                    ctx["sick"] = bool(state["health"].get("sick"))
                    if not care:
                        ctx["_funds"] = funds.context(conn, cid)
                        if mind_session is not None:
                            ctx["_mind"] = mind_session
                        emitted.extend(_advance(
                            conn, engine, cid, state, ctx,
                            "choices", daily_choices, stamp,
                        ))
                        ctx.pop("_mind", None)
                        state["advanced_hour"] = hour
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                    (_key(cid), json.dumps(
                        state, ensure_ascii=False, allow_nan=False
                    )),
                )
        # 离开事务上下文后才算提交成功；失败的推送不补发。
        mind_link.record_committed(mind_session, cid, day, emitted)
        if any(event["kind"] == "purchase" for event in emitted):
            from .emotion_growth_bridge import emit_item_or_wish_emotion
            from .transport import OWNED_VEHICLE_MODES
            assets = state["choices"].get("assets", [])
            if assets:
                title = assets[-1]["name"]
                mode = OWNED_VEHICLE_MODES.get(title)
                emit_item_or_wish_emotion(engine, cid, title=title,
                                          unlocked_vehicle=mode.name if mode else "")
        joy = sum(event["joy"] for event in emitted if event["kind"] != "purchase")
        if joy:
            try:
                engine._push_emotion_life_event(
                    cid, "daily_life", "日常生活",
                    [{"axis": "valence", "dir": "up" if joy > 0 else "down",
                      "tier": "low"}],
                    excerpt="；".join(e["text"] for e in emitted)[:160],
                )
            except Exception:
                pass
        return emitted
    finally:
        with engine._mutation_thread_lock:
            pending.discard(cid)
            replay_care = cid in pending_care
            pending_care.discard(cid)
        if replay_care:
            emitted.extend(tick(engine, cid, now, care=True))


def snapshot(engine, cid: str, now: datetime) -> dict:
    """只读预算预览，不结算或购买。"""
    enabled = bool(getattr(engine, "health_enabled", False))
    with engine.storage._connect() as conn:
        state = _read(conn, cid)
        wallet = conn.execute(
            "SELECT balance FROM wallets WHERE character_id=?", (cid,)
        ).fetchone()
        _normalize(state, now.strftime("%Y-%m-%d"), enabled)
        budget, _ = funds.prepare(conn,cid,now,state["choices"],_number(wallet[0] if wallet else 100))
    choices, health = state["choices"], state["health"]
    events = [
        {key: event.get(key) for key in ("day", "time", "text", "cost", "kind")}
        for event in state["events"]
        if isinstance(event, dict)
        and event.get("day") == state["day"]
        and (
            enabled
            or (
                event.get("source") != "health"
                and event.get("kind") != "health"
            )
        )
    ]
    events.sort(key=lambda event: str(event.get("time", "")))
    return {
        "fullness": max(0.0, min(100.0, _number(choices.get("fullness"), 70))),
        "health_enabled": enabled,
        "health": {
            "sick": bool(health.get("sick", False)),
            "label": str(health.get("label", "")),
            "recovery": health.get("recovery", 0),
        },
        "meals_today": max(0, int(_number(choices.get("meals_today")))),
        "wish": deepcopy(choices.get("wish") or {}),
        "assets": deepcopy(choices.get("assets") or []),
        "favorites": deepcopy(choices.get("favorites") or []),
        "events": events,
        "today_cost": round(sum(_number(e["cost"]) for e in events), 2),
        "budget": budget,
        "available_savings": budget["rows"][1]["saved"],
    }


def hint(engine, cid: str, now: datetime) -> str:
    """聊天和计划仅引用已发生的生活事实。"""
    if not getattr(engine, "daily_enabled", True):
        return ""
    return format_hint(snapshot(engine, cid, now))


def format_hint(data: dict) -> str:
    if not data:
        return ""
    parts = [f"饱腹度{data['fullness']:g}/100，今天已吃{data['meals_today']}餐"]
    if data["health_enabled"] and data["health"]["sick"]:
        parts.append(f"身体不适：{data['health']['label']}，宜休息")
    facts = [str(e["text"]) for e in data["events"][-3:] if e.get("text")]
    travel = data["budget"]["rows"][0]
    priority = data["budget"].get("priority")
    if priority and priority["next_label"]:
        parts.append(f"跨日心愿（仅供空闲安排，不代表已完成或约定）：{priority['name']}，"
                     f"{priority['reason']}，{priority['review']}再考虑：{priority['next_label']}。不改工作和已有约定")
    if travel["name"] and travel["saved"] > 0 and not (priority and priority["key"] == "travel"):
        parts.append(f"旅行心愿（尚未订票）：{travel['name']}，往返已留{travel['saved']:g}/{travel['price']:g}元")
    if facts:
        parts.append("最近生活事实：" + "；".join(facts))
    return "。".join(parts)


def adapt(engine, plan, now: datetime | None = None) -> bool:
    """只微调一个未开始的休闲块；交通重算和保存由调用方完成。"""
    if not (getattr(engine, "daily_enabled", True)
            and getattr(engine, "health_enabled", False)
            and engine.get_panel_settings().get("enable_ai_autonomy", False)):
        return False
    cid = plan.character_id
    with engine.storage._connect() as conn:
        state = _read(conn, cid)
    if not state.get("health", {}).get("sick"):
        return False
    if any(_REST in str(block.activity) for block in plan.blocks):
        return False
    home = next(
        (poi for poi in engine.city_map_for_date(plan.date).pois
         if poi.category == "home"), None
    )
    if home is None:
        return False
    current = now or datetime.now().astimezone()
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now 必须是带时区的 datetime")
    for block in sorted(plan.blocks, key=lambda item: item.start_at):
        if (block.status not in {"planned", "modified"}
                or block.block_kind != "leisure"
                or block.meetup_id or block.meetup_note
                or block.job_id or block.trip_id):
            continue
        # 未识别的承诺标记也按承诺保护，避免改动有约束的活动。
        if any(getattr(block, name, False) for name in (
            "is_commitment", "commitment_id", "is_promised", "is_locked"
        )):
            continue
        try:
            start = datetime.fromisoformat(block.start_at)
            if start.tzinfo is None or start.utcoffset() is None or start <= current:
                continue
        except (TypeError, ValueError):
            continue
        block.poi_id, block.poi_name = home.poi_id, home.name
        block.is_indoor = True
        block.activity = f"{_REST}在家休息，照顾身体"
        block.scene_hint_en = home.scene_anchor_en or ""
        block.activity_cost = 0.0
        block.status = "modified"
        return True
    return False
