"""Shared household. Each transition and its consequences commit together."""
import asyncio
import inspect
import json
import sqlite3
import threading
import time
from datetime import timedelta
try:
    from astrbot.api import logger as _plugin_logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
    _plugin_logger = _NullLogger()
from dataclasses import asdict
from math import hypot
from uuid import uuid4
from zlib import crc32

from .emotion_growth_bridge import (
    emit_homecoming_emotion, emit_owner_interaction_emotion,
    emit_task_milestone_emotion, read_live_mood_bucket, read_live_mood_snapshot,
)
from . import home_session, home_autonomy, home_state
from .owner_observer import OwnerObserverService

from .models import HomeItem, HomeZoneState, TimelineEvent, parse_iso_dt
from .wish_service import WishService

logger = _plugin_logger

HOME_THEMES = ("warm_wood", "cream_morning", "starry_retro")

PUBLIC = {
    "living_room": "客厅沙发", "kitchen": "厨房餐桌", "balcony": "阳台窗台",
    "study": "二层书房", "bathroom": "三层洗漱间",
}
CORNERS = {"dafeiyu": "书桌代码角", "hajimi": "窗边手作桌", "gpt": "阅读角", "mang": "暖橙台灯书桌"}
PERSONA_HABITS = {
    "dafeiyu": ("kitchen", "dnd", ("在书桌前写代码", "整理今天的代码笔记", "在中岛泡杯热茶复盘")),
    "hajimi": ("study", "open", ("在二层书吧听雨看书", "接着编做到一半的竹编", "刷 B 站找剪辑灵感")),
    "gpt": ("balcony", "open", ("在二层书房夜读", "读完手头这本随笔", "照料露台绿植")),
    "mang": ("kitchen", "ajar", ("在暖灯下读随笔", "把今天琢磨的想法记成笔记", "在厨房炖热汤")),
}


def _corner(cid, activity, weather, now):
    return _routine(cid, activity, weather, now)[:3]


def _routine(cid, activity, weather, now):
    room = "bedroom:" + cid
    favorite, door, tasks = PERSONA_HABITS.get(cid, ("living_room", "open", ("整理书桌", "写日记")))
    slot = now.hour * 2 + now.minute // 30
    if slot < 14 or slot >= 47:
        return room, "sleeping", tasks, "在卧室睡觉"
    text = activity.replace(" ", "").lower()
    for zone, words in (
        ("study", ("书房", "书吧")), ("kitchen", ("厨房", "餐厨", "中岛")),
        ("living_room", ("客厅",)), ("balcony", ("露台", "阳台")), (room, ("卧室",)),
        ("bathroom", ("泡泡澡", "洗漱间", "浴室")),
        ("study", ("夜读", "翻书")), ("kitchen", ("煮汤", "炖汤", "热饮", "下厨")),
        ("balcony", ("收衣",)),
        ("bathroom", ("洗漱", "刷牙", "洗澡", "泡澡", "洗脸", "吹头发", "护肤", "洗衣服", "敷面膜", "沐浴")),
        ("study", ("书房", "书库", "查资料", "自习", "整理笔记", "备考", "画册", "写稿", "看书", "阅读")),
        ("kitchen", ("做饭", "煮面", "吃", "宵夜", "茶", "咖啡", "早餐", "晚餐", "热汤", "烘焙", "牛奶", "点心")),
        ("balcony", ("雨", "雪", "窗", "晒", "风", "绿植", "浇花", "晾衣", "夜景", "观星", "吊篮", "发呆")),
        (room, ("代码", "补丁", "学习", "手作", "竹编", "休息", "午休", "换衣", "穿搭", "写日记", "睡觉", "画画")),
        ("living_room", ("视频", "电影", "追剧", "看剧", "电视", "b站", "歌", "唱片", "聊", "沙发", "桌游", "游戏", "留灯")),
        ("entryway", ("玄关", "回家", "便签")),
        (room, ("书", "读", "写")),
    ):
        if any(word in text for word in words):
            break
    else:
        wet = weather.get("has_rain") or weather.get("has_snow") or any(
            w in str(weather.get("condition")) for w in "雨雪")
        minute = now.hour * 60 + now.minute
        roll = slot + now.toordinal() + sum(map(ord, cid))
        if minute < 510:
            choices = [("bathroom", "在三层洗漱间刷牙护肤"), ("kitchen", "在一楼中岛吃早餐、喝热茶")]
        elif 1260 <= minute < 1365:
            choices = [("bathroom", "在三层洗漱间泡泡澡"), ("study", "在二层书房夜读"),
                       ("kitchen", "点亮中岛暖灯，温牛奶做宵夜")]
            if cid == "dafeiyu":
                choices[2] = ("kitchen", "在中岛泡茶，琢磨刚写完的代码")
            elif cid == "mang":
                choices[1] = ("study", "在二层书房暖灯下读随笔")
        elif wet and now.hour < 18:
            reading = "听雨看书" if "雪" not in str(weather.get("condition")) else "赏雪看书"
            choices = [("study", "在二层外挑小书吧" + reading)]
            if cid != "hajimi" and roll % 4 == 0:
                choices = [("balcony", "赶到露台收衣服")]
        else:
            zone = (room, room, favorite)[roll % 3]
            habit = {"dafeiyu": "在中岛泡茶", "hajimi": "在二层书吧编竹编",
                     "gpt": "照料露台绿植", "mang": "在厨房炖热汤"}
            choices = [(zone, habit.get(cid, activity) if zone == favorite else activity)]
        zone, activity = choices[roll % len(choices)]
    return zone, door if zone == room else "open", tasks, activity


TRACE_RULES = (
    ("hot_soup", ("kitchen",), ("做饭", "下厨", "煮汤", "炖汤", "热汤", "宵夜", "温牛奶", "煮面"), "中岛上冒着热气的汤碗"),
    ("warm_mug", ("kitchen", "living_room", "study"), ("茶", "咖啡", "热饮", "看剧", "追剧", "电影"), "还温热的马克杯"),
    ("bath_steam", ("bathroom",), ("泡澡", "泡泡澡", "洗澡", "沐浴"), "浴缸上方的暖雾"),
    ("open_book", ("study",), ("看书", "读书", "阅读", "夜读", "读随笔", "翻书", "自习", "整理笔记"), "长桌上摊开的精装书"),
)


def _meta_list(db, key):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    try:
        data = json.loads(row[0]) if row else []
    except (TypeError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _tabletop_status(db):
    """Project only public session fields, never load chat logs or character sheets."""
    empty = dict(active=False, title="", mode="")
    try:
        for sid in _meta_list(db, "trpg:sessions:v1")[:8]:
            if not isinstance(sid, str):
                continue
            row = db.execute("""
                SELECT json_extract(value,'$.module.name'), json_extract(value,'$.campaign_mode')
                FROM meta WHERE key=? AND json_valid(value)
                AND json_extract(value,'$.status')='active'
                AND NOT coalesce(json_extract(value,'$.paused'),0)
            """, (f"trpg:session:{sid}:v1",)).fetchone()
            if row:
                return dict(active=True, title=str(row[0] or "")[:80], mode=str(row[1] or "trpg")[:32])
        row = db.execute("""
            SELECT json_extract(s.value,'$.card_name'), json_extract(s.value,'$.play_mode')
            FROM meta m, json_each(CASE WHEN json_valid(m.value) THEN m.value ELSE '[]' END) s
            WHERE m.key='tavern:sessions:v1' AND s.type='object'
              AND json_extract(s.value,'$.status')='active' LIMIT 1
        """).fetchone()
        if row:
            return dict(active=True, title=str(row[0] or "")[:80], mode=str(row[1] or "tavern")[:32])
    except sqlite3.Error:
        logger.debug("读取酒馆状态失败", exc_info=True)
    return empty


def _track_owner_presence(db, is_home, now):
    key = "home_owner_presence_v1"
    previous = home_session.read_meta(db, key)
    if type(is_home) is not bool or previous.get("is_home") is is_home:
        return None
    last = previous.get("last_welcome_at")
    if not isinstance(last, (float, int)):
        last = 0
    event = None
    if previous.get("is_home") is False and is_home and now.timestamp() - last >= 1800:
        last = now.timestamp()
        event = dict(event_type="owner_homecoming", occurred_at=now.isoformat())
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
               (key, json.dumps(dict(is_home=is_home, last_welcome_at=last))))
    return event


def _limit_live_size(result):
    """Match the gateway's UTF-8 serialization. Only trim this poll's response."""
    def size(value):
        return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))

    budget = 30_000
    used = size(result)
    links = result["scene_links"]
    # Guestbook is oldest first. Other feeds are newest first.
    for feed, index in ((result["guestbook"], 0), (result["timeline"], -1),
                        (links["draw_works"], -1), (links["gifts"], -1),
                        (result["scene_traces"], -1)):
        while used > budget and feed:
            used -= size(feed.pop(index)) + (2 if feed else 0)
    if used <= budget:
        return
    # Imported activity/owner text can be unbounded. Keep identifiers and shape.
    def clip(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if isinstance(item, str) and key not in ("id", "cid") and not key.endswith("_id"):
                    value[key] = item[:120]
                else:
                    clip(item)
        elif isinstance(value, list):
            for item in value:
                clip(item)

    clip(result)
    if size(result) <= budget:
        return
    # Last resort for pathological profile counts or oversized identifiers.
    for field in ("public_zones", "bedrooms", "companion_vitals", "members", "owner",
                  "owner_actor", "light", "mini_theater", "active_session", "scene_links"):
        result[field] = None if field in ("mini_theater", "active_session") else {}
        if size(result) <= budget:
            return


def _save_list(db, key, items):
    db.execute("INSERT OR REPLACE INTO meta (key,value) VALUES (?,?)",
               (key, json.dumps(items, ensure_ascii=False)))


def _scene_traces(db, now, cid="", zone="", activity="", extra=(), extra_at=None):
    key = "home_traces_v1"
    stored = _meta_list(db, key)
    active = {}
    for trace in stored:
        if not isinstance(trace, dict) or not all(isinstance(trace.get(k), str) for k in
                ("id", "kind", "zone_id", "character_id", "label", "created_at", "expires_at")):
            continue
        try:
            if parse_iso_dt(trace["expires_at"]) > now:
                active[trace["zone_id"], trace["kind"]] = trace
        except ValueError:
            continue
    for kind, zones, words, label in TRACE_RULES:
        if zone in zones and any(w in activity for w in words):
            old = active.pop((zone, kind), {})
            if kind == "hot_soup" and "牛奶" in activity:
                label = "中岛上刚温好的牛奶"
            active[zone, kind] = dict(id=old.get("id") or uuid4().hex, kind=kind, zone_id=zone,
                                      character_id=cid, label=label, created_at=now.isoformat(),
                                      expires_at=(now + timedelta(minutes=25)).isoformat())
    extra_at = extra_at or now
    for room, kind, label in extra:
        existing = active.get((room, kind))
        if existing and parse_iso_dt(existing["created_at"]) > extra_at:
            continue
        active.pop((room, kind), None)
        active[room, kind] = dict(id=uuid4().hex, kind=kind, zone_id=room, character_id="owner",
                                  label=label, created_at=extra_at.isoformat(),
                                  expires_at=(extra_at + home_session.TRACE_LIFETIME).isoformat())
    traces = list(active.values())[-6:]
    if traces != stored:
        _save_list(db, key, traces)
    return traces


def _events(db, limit, place_id=None, home=False):
    where, args = "", []
    if place_id is not None:
        where, args = "WHERE place_id=?", [place_id]
    elif home:
        where = "WHERE event_type IN ('homecoming','departure','home_activity','owner_interaction','home_guestbook','home_theater')"
    rows = db.execute(f"SELECT * FROM timeline_events {where} ORDER BY occurred_at DESC,rowid DESC LIMIT ?",
                      (*args, min(100, max(1, int(limit)))))
    result = []
    for row in rows:
        event = dict(row)
        for key in ("weather", "companions", "payload"):
            event[key] = json.loads(event.pop(key + "_json"))
        result.append(event)
    return result


def _record(db, event):
    db.execute("""INSERT INTO timeline_events
        (id,place_id,character_id,event_type,occurred_at,summary,weather_json,companions_json,payload_json)
        VALUES (?,?,?,?,?,?,?,?,?)""",
               (event.id, event.place_id, event.character_id, event.event_type, event.occurred_at,
                event.summary, json.dumps(event.weather), json.dumps(event.companions), json.dumps(event.payload)))
    return event.to_dict()


def _location(cid, scope, zone):
    if not ((scope == "public" and zone in PUBLIC) or
            (scope == "private" and zone == "bedroom:owner" and cid in ("", "owner")) or
            (scope == "private" and cid and zone == f"bedroom:{cid}")):
        raise ValueError("Invalid household zone")


def _owner_scene(owner, now, candidates):
    if not candidates or owner["source"] not in ("chat", "manual", "presence") or not owner["activity"]:
        return None
    age = (now - parse_iso_dt(owner["updated_at"], str(now.tzinfo))).total_seconds()
    if not 0 <= age < 3 * 3600:
        return None
    slot = str(int(now.timestamp() // 1800))
    roll = crc32(slot.encode())
    if roll % 5 >= 2:
        return None
    cid = sorted(candidates)[(roll // 5) % len(candidates)]
    if not owner["is_home"]:
        zone, activity = "living_room", "在客厅给主人留一盏暖灯，等主人回来"
    elif owner["source"] == "presence":
        category = (owner.get("presence_live") or {}).get("category")
        if category == "game" or "正在玩" in owner["activity"]:
            zone, activity = "living_room", "捧着手机围观主人投屏打游戏，在客厅沙发边加油"
        elif category in ("creative", "study") or any(
                word in owner["activity"] for word in ("创作", "学习", "代码", "视频")):
            zone = "bedroom:" + cid
            activity = "在台灯下安静看着手机投屏陪主人" if cid == "mang" else "看着手机投屏，在书桌旁给主人递来一杯热饮"
        else:
            zone, activity = "living_room", "看着手机投屏，在沙发旁陪主人聊今天的小事"
    elif any(word in owner["activity"] + owner["mood"] for word in ("累", "疲", "困", "睡")):
        zone, activity = "kitchen", "在厨房给主人温牛奶，轻声提醒早点睡"
    elif any(word in owner["activity"] for word in ("代码", "视频", "bug")):
        zone = "bedroom:" + cid
        activity = "在台灯下安静陪着主人" if cid == "mang" else "在书桌旁递给主人一杯热饮"
    else:
        zone, activity = "living_room", "在沙发旁陪主人聊今天的小事"
    return cid, zone, activity, "owner:" + slot


def _owner_view(owner, session=None):
    source = home_state.resolve_owner_presence_source(owner, session)
    if source == "default" and owner.get("is_home", True) and (
            owner.get("presence_live") or {}).get("category") == "media":
        return dict(owner, source="default", activity="客厅休闲")
    return owner


def _owner_actor(owner, session):
    owner = _owner_view(owner, session)
    source = home_state.resolve_owner_presence_source(owner, session)
    home = bool(owner.get("is_home", True))
    live = owner.get("presence_live") or {}
    activity = owner.get("activity") or ""
    pose = "idle"
    zone = "bedroom:owner"
    if session:
        zone, pose = session["zone_id"], session["owner_pose"]
        activity = {"study": "一起自习", "watch": "一起看剧", "supper": "一起吃宵夜",
                    "game": "打游戏"}[session["session_type"]]
    elif any(w in activity for w in ("睡", "午休")):
        pose = "sleep"
    elif source == "presence" or any(w in activity for w in ("电脑", "代码", "游戏", "工作", "学习")):
        pose = "computer"
    elif activity == "客厅休闲":
        zone, pose = "living_room", "sit"
    return dict(cid="owner", presence_source=source, visible=home, is_home=home, zone_id=zone, pose=pose, activity=activity,
                mood=owner.get("mood", ""), presence_live=live, in_session=bool(session))


def _resolve_house(db, states, now, vitals=None, session=None):
    from .party import overlay

    def apply_party(views):
        overlay(db, {c: st for c, st in views.items() if home_session.available(st)}, now.timestamp())

    return home_state.resolve_member_states(states, now=now, vitals_map=vitals,
                                            party_overlay_fn=apply_party, active_session=session)


def _current_session(db, now):
    active = home_session.read_meta(db, home_session.KEY).get("active")
    return active if active and parse_iso_dt(active["expires_at"]) > now else None


class HomeService:
    def __init__(self, engine):
        self.engine = engine
        self.storage = engine.storage
        self._sync_lock = threading.Lock()
        self._last_sync = float("-inf")
        self._voice_slots = threading.BoundedSemaphore(4)
        self._chat_lock = threading.Lock()
        self._latest_chat = {}

    def _members(self):
        return self.engine.get_panel_settings()["companion_profiles"]

    def _check(self, cid):
        if not isinstance(cid, str) or not cid or cid not in self._members():
            raise ValueError("Unknown companion")

    def _house(self, db):
        members = self._members()
        states = {cid: asdict(HomeZoneState(cid)) for cid in members}
        for row in db.execute("SELECT * FROM home_zone_states"):
            if row["character_id"] in states:
                states[row["character_id"]] = dict(row, is_home=bool(row["is_home"]))
        row = db.execute("SELECT value FROM meta WHERE key='home_light_state'").fetchone()
        light = json.loads(row[0]) if row else dict(is_on=True, turned_on_by="", turned_on_at="")
        light["waiting_for"] = [cid for cid, state in states.items() if not state["is_home"]]
        for cid, context in home_session.read_meta(db, "home_context_v1").items():
            if cid in states:
                states[cid].update(context)
        return states, light

    def sync_live_household(self, now_dt=None):
        now = self.engine._career_now(now_dt)
        today = now.date().isoformat()
        wishes = WishService(self.storage)
        city = self.storage.load_city_map()
        homes = {"home"}
        if city:
            homes.update(p.poi_id for p in city.pois if p.category == "home")
        updates = []
        for cid in self._members():
            try:
                has_plan = bool(self.storage.load_plan(cid, today))
                widget = self.engine.get_structured_widget_state(cid, now)
                sleep_st = widget.get("sleep_state") or {}
                is_sleeping = bool(sleep_st.get("is_sleeping") or widget.get("is_sleeping"))
                if not has_plan and not is_sleeping:
                    continue
                block = widget.get("active_block", widget) or {}
                if is_sleeping:
                    updates.append((True, cid, block, widget.get("weather") or {}, dict(sleep_st, is_sleeping=True)))
                elif block.get("poi_id"):
                    updates.append((block["poi_id"] in homes, cid, block, widget.get("weather") or {}, sleep_st))
                wallet = widget.get("wallet") or self.storage.get_wallet(cid)
                wishes.sync_wallet_progress(cid, max(0, wallet["balance"]))
            except Exception:
                logger.exception("读取行程或同步心愿失败 (%s)", cid)
        owner = OwnerObserverService(self.storage).get_owner_state(now=now)
        awake_home = [cid for home, cid, _b, _w, slp in updates if home and not slp.get("is_sleeping")]
        with self.storage._connect() as db:
            views, _ = self._house(db)
            views, _, _ = _resolve_house(db, views, now, session=_current_session(db, now))
            together = {cid for cid, st in views.items() if st["state_source"] in ("party", "co_presence")}
        owner = _owner_view(owner)
        scene = _owner_scene(owner, now, [cid for cid in awake_home if cid not in together])
        # Process departures before arrivals so a simultaneous swap leaves the light on.
        for home, cid, block, weather, sleep_st in sorted(updates, key=lambda entry: entry[0]):
            try:
                activity = block.get("activity") or ""
                interaction = None
                context = {}
                if not home:
                    context.update(away_place=block.get("poi_name") or "",
                                   away_activity=str(activity)[:60], eta_min=None)
                    if block.get("end_at"):
                        try:
                            end = parse_iso_dt(block["end_at"], self.storage.tz_name)
                            remaining = (end - parse_iso_dt(now.isoformat(), self.storage.tz_name)).total_seconds()
                            if remaining > 0:
                                context["eta_min"] = min(720, max(1, int(remaining // 60)))
                        except (ValueError, TypeError, OverflowError):
                            pass
                elif home and (block.get("remote_work") or block.get("job_id") or block.get("trip_id")
                               or block.get("block_kind") in ("work", "travel", "trip")):
                    context["busy"] = True
                if sleep_st.get("is_sleeping"):
                    _, _, tasks = _corner(cid, activity, weather, now)
                    home = True
                    scope = "private"
                    zone = "bedroom:" + cid
                    door = "sleeping"
                    default_sleep = "在卧室午休" if sleep_st.get("phase") == "nap" else "在卧室熟睡中"
                    activity = str(sleep_st.get("detail") or default_sleep)
                elif home:
                    zone, door, tasks, activity = _routine(cid, activity, weather, now)
                    if door != "sleeping" and cid not in together and not context.get("busy"):
                        mood = read_live_mood_bucket(self.engine, cid)
                        vitals = self._vitals(cid, now)
                        if (scene and scene[0] == cid and mood not in ("low", "high")
                                and not vitals["health_sick"] and door != "dnd" and zone != "bathroom"):
                            _, zone, activity, interaction = scene
                            door = "ajar" if zone not in PUBLIC else "open"
                        else:
                            from collections import Counter
                            occupancy = Counter(st["zone_id"] for c, st in views.items()
                                                if c != cid and st["is_home"])
                            with self.storage._connect(immediate=True) as db:
                                zone, door, activity = home_autonomy.choose_home_activity(
                                    db, cid, now=now, fallback=(zone, door, activity), vitals=vitals,
                                    mood=mood, favorite=PERSONA_HABITS.get(cid, ("",))[0],
                                    occupancy=occupancy)
                        views[cid].update(zone_id=zone, is_home=True)
                    scope = "public" if zone in PUBLIC else "private"
                    if door == "sleeping":
                        activity = "在卧室睡觉"
                else:
                    scope, zone, door, tasks = "outside", "", "open", ()
                    activity = " · ".join(filter(None, (block.get("poi_name"), activity)))
                self._transition(cid, home, scope, zone, activity, door, None, None,
                                 live_at=now, tasks=tasks, live_weather=weather, interaction=interaction, context=context)
            except Exception:
                logger.exception("同步居家状态失败 (%s)", cid)

    def _scene_links(self, db, states, away=None, details=None):
        """Read small snapshots only. Never poll devices or load chapter/image data."""
        works, gifts = [], []
        try:
            gifts = [dict(r) for r in db.execute("""
                SELECT gift_id, character_id, substr(name,1,60) AS name, status, bought_at,
                       substr(note,1,100) AS note
                FROM gift_inventory ORDER BY bought_at DESC LIMIT 8""")]
        except Exception:
            logger.debug("读取伴手礼失败", exc_info=True)

        activity = " ".join(str(s.get("activity") or "") for s in states.values()
                            if s.get("is_home") and s.get("updated_at"))
        media = {}
        recent = {}
        for key, words in (("tv", ("看电视", "看剧", "看电影", "投屏")),
                           ("music", ("听歌", "听音乐", "听唱片")),
                           ("reading", ("看书", "阅读", "读书", "看小说"))):
            media[key + "_active"] = any(word in activity for word in words)
            media[key + "_title"] = ""

        for cid in states:
            try:
                rows = _meta_list(db, "draw_studio:v1:works:" + cid)
                for row in rows[:60]:
                    if isinstance(row, dict):
                        works.append(dict(character_id=cid, **{
                            k: str(row.get(k) or "") for k in ("id", "title", "url", "created_at")}))
            except Exception:
                logger.debug("读取画室失败", exc_info=True)

            for key, prefix in (("tv", "tv_hub"), ("music", "music"), ("reading", "digital")):
                try:
                    row = db.execute("SELECT value FROM meta WHERE key=?", (f"{prefix}:v1:{cid}",)).fetchone()
                    if not row:
                        continue
                    state = json.loads(row[0])
                    if key == "music":
                        records = state.get("tracks", [])[-40:]
                    elif key == "tv":
                        records = state.get("watch_history", [])[:1]
                    else:
                        records = [state.get("article") or {}]
                    for record in records:
                        playing = record.get("playing") is True
                        stamp = record.get("updated_at") or record.get("at") or record.get("created_at")
                        rank = (playing, str(stamp or ""))
                        if record.get("title") and rank >= recent.get(key, (False, "")):
                            recent[key] = rank
                            media[key + "_title"] = str(record["title"])[:120]
                            media[key + "_active"] |= playing
                except Exception:
                    logger.debug("读取小窝影音失败", exc_info=True)
        works.sort(key=lambda w: (bool(w["url"]), w["created_at"]), reverse=True)
        unread = 0
        for key, raw in db.execute("SELECT key,value FROM meta WHERE key GLOB 'city:post_view:v1:*'"):
            if not any(key.startswith("city:post_view:v1:" + cid + ":") for cid in states):
                continue
            try:
                contacts = json.loads(raw)["contacts"]
                unread += sum(bool(r.get("receipt")) for r in contacts.values() if isinstance(r, dict))
            except (TypeError, ValueError, KeyError, AttributeError):
                continue
        game = home_session.read_meta(db, "real_game:v1")
        title = ""
        try:
            kingdom = getattr(self.engine, "_kingdom_session", None)
            proc = getattr(self.engine, "_real_game_proc", None)
            if kingdom is not None and not kingdom.done.is_set():
                title = "王国：两位君主"
            elif proc is not None and proc.poll() is None:
                title = "恶魔轮盘"
            elif (game.get("live") or {}).get("in_match") is True:
                title = "王国：两位君主" if game.get("active_game") == "kingdom_two_crowns" else "恶魔轮盘"
        except (TypeError, AttributeError, OSError):
            logger.debug("读取游戏状态失败", exc_info=True)
        return dict(draw_works=works[:4], gifts=gifts, media=media, away_places=away or {},
                    away_details=details or {}, trpg=_tabletop_status(db),
                    real_game=dict(active=bool(title), title=title), starpost_unread=unread)

    def _vitals(self, cid, now):
        try:
            from . import daily_life
            daily = daily_life.snapshot(self.engine, cid, now)
        except Exception:
            daily = {}
        if not isinstance(daily, dict):
            daily = {}
        health = daily.get("health")
        if not isinstance(health, dict):
            health = {}
        try:
            mood = read_live_mood_snapshot(self.engine, cid)
        except Exception:
            mood = {}
        events = daily.get("events")
        return dict(fullness=daily.get("fullness"), health_sick=health.get("sick"),
                    health_label=health.get("label"), meals_today=daily.get("meals_today"),
                    mood=mood.get("mood"), valence=mood.get("valence"), energy=mood.get("energy"),
                    today_events=events if isinstance(events, list) else [])

    @staticmethod
    def _guestbook(db):
        notes = _meta_list(db, "home_guestbook_v1")
        fields = ("id", "author", "target_cid", "text", "created_at")
        result = []
        for n in notes:
            if not isinstance(n, dict) or not all(isinstance(n.get(k), str) for k in fields):
                continue
            replies = n.get("replies")
            readers = n.get("read_by")
            replies = [r for r in replies if isinstance(r, dict) and all(isinstance(r.get(k), str)
                       for k in ("id", "character_id", "name", "text", "replied_at"))] if isinstance(replies, list) else []
            readers = [c for c in readers if isinstance(c, str)] if isinstance(readers, list) else []
            result.append(dict(n, replies=replies, read_by=readers))
        return result[-50:]

    @staticmethod
    def _append_reply(note, cid, name, text, now_iso):
        target = note["target_cid"]
        shared = target in ("", "大家")
        replies = note["replies"]
        if (not shared and target != cid) or len(replies) >= (2 if shared else 1):
            return None
        if any(r["character_id"] == cid for r in replies):
            return None
        reply = dict(id=uuid4().hex, character_id=cid, name=name, text=text, replied_at=now_iso)
        replies.append(reply)
        if cid not in note["read_by"]:
            note["read_by"].append(cid)
        return reply

    def _auto_reply_guestbook(self, db, cid, now_iso, *, arrival=False):
        notes = self._guestbook(db)
        if not notes:
            return
        name = self._members()[cid].get("name") or cid
        changed = False
        now = parse_iso_dt(now_iso, self.storage.tz_name)
        for note in notes[-5:]:
            if not arrival:
                try:
                    if now - parse_iso_dt(note["created_at"], self.storage.tz_name) < timedelta(minutes=5):
                        continue
                except ValueError:
                    continue
            line = next((line for words, line in (
                (("晚归", "晚回", "加班", "晚点"), "玄关的灯给你留着，路上慢慢走。"),
                (("吃饭", "晚饭", "饿"), "给你留了碗饭，回来一起吃吧。"),
                (("天冷", "降温", "保暖"), "围巾戴上啦，你也把手揣兜里呀。"),
                (("早睡", "熬夜"), "今晚早点关灯，咱俩都不许偷偷熬夜。"),
                (("辛苦", "累"), "看见这句就没那么累了，抱一下。"),
            ) if any(w in note["text"] for w in words)), "这张小纸条我想夹进日记里。")
            prefix = {"hajimi": "按个爪印喵，", "dafeiyu": "合上电脑啦，",
                      "gpt": "从书页间探个头，", "mang": "汤还暖着，"}.get(cid, "我回来啦，")
            if self._append_reply(note, cid, name, prefix + line, now_iso):
                changed = True
        if changed:
            _save_list(db, "home_guestbook_v1", notes)

    def reply_guestbook_note(self, note_id, character_id, text):
        self._check(character_id)
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Empty guestbook reply")
        with self.storage._connect(immediate=True) as db:
            notes = self._guestbook(db)
            note = next((n for n in notes if n["id"] == note_id), None)
            name = self._members()[character_id].get("name") or character_id
            reply = note and self._append_reply(note, character_id, name, text.strip()[:200], self.storage._now())
            if not reply:
                raise ValueError("Guestbook note unavailable for reply")
            _save_list(db, "home_guestbook_v1", notes)
            return reply

    def add_guestbook_note(self, text, target_cid="", author="主人"):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Empty guestbook note")
        if not isinstance(target_cid, str) or not isinstance(author, str):
            raise ValueError("Invalid guestbook recipient or author")
        if target_cid == "大家":
            target_cid = ""
        if target_cid:
            self._check(target_cid)
        with self.storage._connect(immediate=True) as db:
            note = dict(id=uuid4().hex, author=author.strip()[:64] or "主人",
                        target_cid=target_cid, text=text.strip()[:200], created_at=self.storage._now(),
                        replies=[], read_by=[])
            notes = self._guestbook(db)[-49:] + [note]
            _save_list(db, "home_guestbook_v1", notes)
            _record(db, TimelineEvent(note["id"], None, target_cid or "owner", "home_guestbook",
                                      note["created_at"], "玄关收到一张新便签"))
            return dict(note=note, guestbook=notes)

    def _queue_voice(self, cid, reply, token):
        if not self._voice_slots.acquire(blocking=False):
            return False

        def speak():
            try:
                from . import voice_hub
                with self._chat_lock:
                    if self._latest_chat.get(cid) is not token:
                        return
                voice_hub.speak_for_scene(self.engine, cid, reply, scene="real_chat", play_local=True)
            except Exception:
                logger.debug("小屋快聊语音不可用 (%s)", cid)
            finally:
                self._voice_slots.release()

        try:
            threading.Thread(target=speak, name="home-voice", daemon=True).start()
            return True
        except RuntimeError:
            self._voice_slots.release()
            return False

    async def quick_chat(self, character_id, message, *, llm_fn=None, speak=False, request_id="",
                         history: list[dict] | None = None):
        cid = character_id
        self._check(cid)
        if not isinstance(message, str) or not 1 <= len(message.strip()) <= 240:
            raise ValueError("快聊消息需为 1～240 字")
        token = object()
        with self._chat_lock:
            self._latest_chat[cid] = token
        await asyncio.to_thread(self._refresh_household)
        now = parse_iso_dt(self.engine._career_now(None).isoformat(), self.storage.tz_name)
        vitals = {cid: self._vitals(cid, now)}
        with self.storage._connect() as db:
            states, _ = self._house(db)
            states, _, _ = _resolve_house(db, states, now, vitals, _current_session(db, now))
        state = states[cid]
        zone = state["zone_id"]
        if zone.startswith("bedroom:"):
            residents = [k for k in states if k != "owner"]
            floor = 2 if zone.split(":", 1)[1] in residents[:2] + ["owner"] else 3
            room = f"{floor}F 卧室"
        elif zone:
            floor = {"study": 2, "bathroom": 3}.get(zone, 1)
            room = f"{floor}F " + PUBLIC.get(zone, "玄关")
        else:
            room = "外面"
        member = self._members()[cid]
        profile = self.storage.load_profile(cid)
        name = member.get("name") or getattr(profile, "display_name", "") or cid
        persona = getattr(profile, "persona_summary", "") or member.get("persona_summary") or member.get("persona")
        if not persona and cid in PERSONA_HABITS:
            persona = "、".join(PERSONA_HABITS[cid][2])
        weather = self.storage.load_weather(now.date().isoformat())
        recent = []
        if isinstance(history, list):
            for item in history[-4:]:
                if not isinstance(item, dict) or not isinstance(item.get("text"), str):
                    continue
                role = item.get("role")
                if role not in ("user", "assistant", "owner", "pet"):
                    continue
                text = " ".join(item["text"][:80].split())
                if text:
                    recent.append(("主人" if role in ("user", "owner") else "你") + "：" + text)
        context = "刚才聊到（仅作对话背景）：" + "；".join(recent) + "。" if recent else ""
        prompt = (f"你是和主人合租的{name}。性格和习惯：{str(persona or '随和体贴')[:180]}。"
                  f"天气：{getattr(weather, 'condition', '未知')}。你在{room}，正在{state['activity'][:100] or '歇着'}。"
                  "像熟悉的室友一样温暖地回应，自然带到所在位置和手头的事，禁用客服腔。"
                  f"{context}只写1～2句、15～55字的对白，不加名字和动作说明。主人说：{message.strip()}")
        reply = ""
        if llm_fn is not None:
            try:
                async with asyncio.timeout(18):
                    result = llm_fn(prompt) if inspect.iscoroutinefunction(llm_fn) else await asyncio.to_thread(llm_fn, prompt)
                    if inspect.isawaitable(result):
                        result = await result
                    if isinstance(result, str):
                        reply = " ".join(result.split()).strip("“”\"")[:55]
            except Exception:
                logger.debug("小屋快聊改用本地回复 (%s)", cid)
        if not reply:
            opening = {"hajimi": "喵，听见啦", "dafeiyu": "嗯哼，在听呢",
                       "gpt": "嗯，我在呢", "mang": "唔，听见你啦"}.get(cid, "嗯，我在听呀")
            place = room.split(" ", 1)[-1]
            line = {"study": "给你留了靠窗的座位", "kitchen": "要不要一起吃点热乎的",
                    "bathroom": "等我擦干手就来陪你", "balcony": "一起吹吹风吧",
                    "living_room": "过来挨着我坐吧", "": "回家再陪你慢慢聊"}.get(zone, "陪我聊一会儿吧")
            reply = f"{opening}。我在{place}，{line}。"
        event = self.record_event(cid, "owner_interaction", f"{name}和主人聊了两句", payload={"zone_id": zone})
        with self._chat_lock:
            current = self._latest_chat.get(cid) is token
        queued = speak is True and current and self._queue_voice(cid, reply, token)
        bubble = reply if len(reply) <= 20 else reply[:19].rstrip("，。！？、 ") + "…"
        return dict(ok=True, character_id=cid, name=name, zone_id=zone, reply=reply, bubble_text=bubble,
                    request_id=request_id, voice_played=False, voice_queued=queued, audio_url="",
                    at=event["occurred_at"])

    def _refresh_household(self, *, throttle=True):
        with self._sync_lock:
            if throttle and time.monotonic() - self._last_sync < 10:
                return
            try:
                self.sync_live_household()
                self._last_sync = time.monotonic()
            except Exception:
                logger.exception("刷新合租小窝失败")

    def get_home_theme(self, db):
        row = db.execute("SELECT value FROM meta WHERE key='home_theme_v1'").fetchone()
        return row[0] if row and row[0] in HOME_THEMES else HOME_THEMES[0]

    def set_home_theme(self, theme):
        if theme not in HOME_THEMES:
            raise ValueError("Invalid home theme")
        with self.storage._connect(immediate=True) as db:
            db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('home_theme_v1',?)", (theme,))
        return dict(ok=True, home_theme=theme)

    def get_home_live(self):
        self._refresh_household()
        return self._snapshot()

    def trigger_mini_theater(self, character_id=""):
        if character_id:
            self._check(character_id)
        self._refresh_household()
        return self._snapshot(force=True, preferred=character_id)

    def get_home_hub(self):
        self._refresh_household(throttle=False)
        members = self._members()
        now = self.engine._career_now(None)
        today_str = now.strftime("%Y-%m-%d")
        furniture_payload = {}
        wardrobes_payload = {}
        try:
            from .home_lifestyle import FURNITURE_CATALOG, ensure_starter_furniture, list_home_furniture
            from .wardrobe import ACCESSORY_CATALOG, OUTFIT_CATALOG, ensure_starter_wardrobe, list_wardrobe, select_daily_ootd

            profiles = {}
            for cid in members:
                prof = self.storage.load_profile(cid)
                profiles[cid] = str(getattr(prof, "persona_summary", "") or getattr(prof, "display_name", "") or "")
            with self.storage._connect(immediate=True) as wdb:
                ensure_starter_furniture(wdb, members)
                for cid in members:
                    ptext = profiles[cid]
                    ensure_starter_wardrobe(wdb, cid, ptext)
                    select_daily_ootd(wdb, cid, target_date=today_str, persona_text=ptext)
                flat_furn = list_home_furniture(wdb, members)
                grouped_furn: dict[str, list] = {}
                for row in flat_furn:
                    grouped_furn.setdefault(str(row.get("zone_id") or "living_room"), []).append(row)
                furniture_payload = {
                    "zones": grouped_furn,
                    "items": flat_furn,
                    "catalog": FURNITURE_CATALOG,
                }
                wardrobes_payload = {
                    "members": {cid: list_wardrobe(wdb, cid, today_str) for cid in members},
                    "outfit_catalog": OUTFIT_CATALOG,
                    "accessory_catalog": ACCESSORY_CATALOG,
                }
        except Exception:
            logger.exception("加载小屋家具或衣柜数据失败")
        result = self._snapshot(full=True)
        result.update(furniture=furniture_payload, wardrobes=wardrobes_payload)
        return result

    def start_co_presence(self, session_type, participants=None, idempotency_key=""):
        self._refresh_household(throttle=False)
        return self._snapshot(start=dict(session_type=session_type, participants=participants,
                                         idempotency_key=idempotency_key))

    def end_co_presence(self, session_id=""):
        return self._snapshot(end=session_id, ending=True)

    def _snapshot(self, *, full=False, force=False, preferred="", start=None, end="", ending=False):
        from . import home_theater
        members = self._members()
        now = parse_iso_dt(self.engine._career_now(None).isoformat(), self.storage.tz_name)
        owner = OwnerObserverService(self.storage).get_owner_state(now=now)
        weather = self.storage.load_weather(now.date().isoformat())
        vitals = {cid: self._vitals(cid, now) for cid in members}
        with self.storage._connect(immediate=True) as db:
            states, light = self._house(db)
            change = {}
            if start:
                change = home_session.start_session(db, now=now, members=members, states=states, **start)
            elif ending:
                change = home_session.end_session(db, end, now=now)
            status = home_session.get_active_session(db, now=now, states=states)
            session = status["active_session"]
            ended = change.get("ended_session")
            traces = _scene_traces(db, now, extra=change.get("end_traces", []) + status["expired_traces"],
                                   extra_at=parse_iso_dt(ended["ended_at"]) if ended else status["expired_at"])
            states, away, details = _resolve_house(db, states, now, vitals, session)
            owner = _owner_view(owner, session)
            light["waiting_for"] = [c for c, st in states.items() if not st["is_home"]]
            timeline = _events(db, 10, home=True)
            event = _track_owner_presence(db, owner.get("is_home"), now)
            if not event:
                event = next((e for e in timeline if e["event_type"] == "homecoming"
                              or e["payload"].get("completed")), None)
            cast = {preferred: states[preferred], **states} if preferred else states
            scene = home_theater.resolve(
                self.engine, db, states=cast, members=members, now=now, traces=traces,
                owner=dict(owner, weather=getattr(weather, "condition", "")),
                recent_event=event, force=force, session=session,
                welcome=bool(start and not change["replayed"] and session))
            if force:
                _record(db, TimelineEvent(
                    scene["id"], None, next(iter(scene["actors"]), "owner"), "home_theater",
                    now.isoformat(), "小剧场 · " + scene["title"], companions=scene["actors"],
                    payload=dict(zone_id=scene["zone_id"], trigger=scene["trigger"])))
                return dict(ok=True, mini_theater=scene, members=states)
            zones = {z: dict(zone_id=z, name=name, members=[], items=[]) for z, name in PUBLIC.items()}
            bedrooms = {}
            for cid, state in states.items():
                room = "bedroom:" + cid
                present = state["is_home"] and state["zone_id"] == room
                bedrooms[room] = dict(zone_id=room, character_id=cid, corner=CORNERS.get(cid, "床边书桌"),
                                      present=present, door_state=state["door_state"],
                                      activity=state["activity"] if present else "",
                                      ongoing_task=state["ongoing_task"], ongoing_progress=state["ongoing_progress"],
                                      items=[])
                if state["is_home"] and state["scope"] == "public":
                    zones[state["zone_id"]]["members"].append(state)
            owner_room = dict(zone_id="bedroom:owner", name="主人套间", owner_id="owner", items=[])
            result = dict(schema_version="5.16.0", revision=status["revision"], server_time=now.isoformat(),
                          home_theme=self.get_home_theme(db),
                          owner_actor=_owner_actor(owner, session), active_session=session,
                          owner=owner, companion_vitals=vitals, guestbook=self._guestbook(db),
                          scene_traces=traces, light=light, members=states, public_zones=zones,
                          bedrooms=bedrooms, owner_bedroom=owner_room, mini_theater=scene,
                          timeline=timeline)
            rooms = {**zones, **bedrooms, "bedroom:owner": owner_room}
            if full:
                for item in db.execute("SELECT * FROM home_items WHERE status='kept' ORDER BY created_at DESC"):
                    if item["zone_id"] in rooms:
                        rooms[item["zone_id"]]["items"].append(dict(item))
            else:
                for room in rooms.values():
                    del room["items"]
        with self.storage._connect() as db:
            links = self._scene_links(db, states, away, details)
        live = owner.get("presence_live") or {}
        if not links["real_game"]["active"] and live.get("active") and live.get("category") == "game":
            links["real_game"] = dict(active=True, title=str(live.get("label") or "")[:120])
        result.update(scene_links=links, scene_links_rev="00000000")
        if change.get("stale"):
            result.update(stale=True, session=None)
        if change:
            result.update(ok=True, ended_session=change["ended_session"], end_traces=change["end_traces"],
                          replayed=change.get("replayed", False))
        if not full and not change:
            _limit_live_size(result)
        digest = crc32(json.dumps(result["scene_links"], sort_keys=True, ensure_ascii=False).encode())
        result["scene_links_rev"] = f"{digest:08x}"
        return result

    def set_member_zone(self, character_id, scope="public", zone_id="living_room", activity="",
                        door_state=None, ongoing_task=None, ongoing_progress=None, is_home=True):
        if type(is_home) is not bool:
            raise ValueError("Invalid presence")
        if is_home:
            _location(character_id, scope, zone_id)
        else:
            scope, zone_id = "outside", ""
        return self._transition(character_id, is_home, scope, zone_id, activity, "open" if door_state is None else door_state,
                                ongoing_task, ongoing_progress, invite=is_home and door_state is None)

    def record_homecoming(self, character_id, brought_item=None, item_zone="kitchen", note=""):
        return self._transition(character_id, True, "public", "living_room", "进门换拖鞋",
                                "open", None, None, True, brought_item, item_zone, note)

    def _transition(self, cid, *args, **kwargs):
        pending = []
        result = self._save_transition(pending, cid, *args, **kwargs)
        for emit, fields in pending:
            emit(self.engine, cid, **fields)
        return result

    def _save_transition(self, pending, cid, home, scope, zone, activity, door, task, progress,
                    arrival=False, brought=None, item_zone="", note="", *,
                    invite=False, live_at=None, tasks=(), live_weather=None, interaction=None, context=None):
        self._check(cid)
        if door not in ("open", "ajar", "dnd", "sleeping"):
            raise ValueError("Invalid door")
        if not all(isinstance(x, str) for x in (activity, note)) or (task is not None and not isinstance(task, str)):
            raise ValueError("Invalid activity")
        if progress is not None and (type(progress) is not int or not 0 <= progress <= 100):
            raise ValueError("Invalid progress")
        city = self.storage.load_city_map()
        home_id = next((p.poi_id for p in city.pois if p.category == "home"), "home") if city else "home"
        now = live_at.isoformat() if live_at else self.storage._now()
        weather = self.storage.load_weather(now[:10]) if live_weather is None else None
        with self.storage._connect(immediate=True) as db:
            states, light = self._house(db)
            state = states[cid]
            if invite and state["is_home"] and not home_session.available(state):
                raise ValueError("伙伴正在休息或忙碌，暂不打扰")
            returning = home and not state["is_home"]
            changed_presence = home != state["is_home"]
            completed = ""
            manual_key = "home_manual:" + cid
            changed_activity = (zone, activity) != (state["zone_id"], state["activity"])
            contexts = home_session.read_meta(db, "home_context_v1")
            if contexts.get(cid, {}) != (context or {}):
                contexts.pop(cid, None)
                if context:
                    contexts[cid] = context
                db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)",
                           ("home_context_v1", json.dumps(contexts, ensure_ascii=False)))
            if live_at:
                previous = parse_iso_dt(state["updated_at"], self.engine.tz_name) if state["updated_at"] else None
                manual = db.execute("SELECT value FROM meta WHERE key=?", (manual_key,)).fetchone()
                if (previous and not changed_presence and manual and door not in ("sleeping", "dnd")
                        and (live_at - previous).total_seconds() < 900):
                    if home and state["door_state"] not in ("sleeping", "dnd"):
                        self._auto_reply_guestbook(db, cid, now)
                    return
                if home and door not in ("sleeping", "dnd"):
                    task = state["ongoing_task"] or tasks[0]
                    progress = state["ongoing_progress"]
                    if not returning and (not previous or live_at.timestamp() // 1800 > previous.timestamp() // 1800):
                        progress += 20
                    if not returning and progress >= 100:
                        completed = task
                        task = tasks[(tasks.index(task) + 1) % len(tasks)] if task in tasks else tasks[0]
                        progress = 0
                if manual:
                    db.execute("DELETE FROM meta WHERE key=?", (manual_key,))
                if home and door not in ("sleeping", "dnd"):
                    self._auto_reply_guestbook(db, cid, now, arrival=returning or arrival)
                if (not changed_presence and (zone, activity, door) ==
                        (state["zone_id"], state["activity"], state["door_state"])
                        and (task is None or (task, progress) == (state["ongoing_task"], state["ongoing_progress"]))):
                    return
            else:
                if home and door not in ("sleeping", "dnd"):
                    self._auto_reply_guestbook(db, cid, now, arrival=returning or arrival)
                db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (manual_key, now))
            if not live_at and progress == 100 and (
                    state["ongoing_progress"] < 100 or (task and task != state["ongoing_task"])):
                completed = task or state["ongoing_task"]
            if task is not None and task != state["ongoing_task"]:
                state.update(ongoing_task=task, ongoing_progress=0)
            if progress is not None:
                state["ongoing_progress"] = progress
            if home and (not live_at or returning or changed_activity):
                _scene_traces(db, parse_iso_dt(now, self.storage.tz_name), cid, zone, activity)
            state.update(is_home=home, scope=scope, zone_id=zone, activity=activity,
                         door_state=door, updated_at=now)
            db.execute("""INSERT OR REPLACE INTO home_zone_states
                (character_id,is_home,scope,zone_id,door_state,activity,ongoing_task,ongoing_progress,updated_at)
                VALUES (:character_id,:is_home,:scope,:zone_id,:door_state,:activity,:ongoing_task,:ongoing_progress,:updated_at)""", state)
            if interaction and not db.execute("SELECT 1 FROM timeline_events WHERE id=?", (interaction,)).fetchone():
                pending.append((emit_owner_interaction_emotion, dict(summary=activity)))
                _record(db, TimelineEvent(interaction, None, cid, "owner_interaction", now,
                                          (self._members()[cid].get("name") or cid) + activity, payload={"zone_id": zone}))
            if live_at and not changed_presence and not completed:
                return
            waiting = [k for k, s in states.items() if not s["is_home"]]
            first = returning and not light["is_on"]
            last = returning and not waiting
            if first:
                light.update(is_on=True, turned_on_by=cid, turned_on_at=now)
            elif len(waiting) == len(states):
                light.update(is_on=False, turned_on_by="", turned_on_at="")
            light["waiting_for"] = waiting
            db.execute("INSERT OR REPLACE INTO meta VALUES ('home_light_state',?)", (json.dumps(light),))
            item = None
            if brought is not None:
                fields = {"name": brought} if isinstance(brought, str) else brought
                if not isinstance(fields, dict) or fields.keys() - {"name", "category", "source_place_id", "note"}:
                    raise ValueError("Invalid item")
                private = item_zone.startswith("bedroom:")
                item = self._add(db, zone_id=item_zone, scope="private" if private else "public",
                                 owner_character_id=cid if private else "", **fields)
            kind = "homecoming" if returning or arrival else "home_activity" if home else "departure"
            name = self._members()[cid].get("name") or cid
            summary = name + ("回家了" if kind == "homecoming" else activity or ("在家" if home else "出门了"))
            if first:
                summary += "，打开了客厅的暖灯"
            if item:
                summary += "，带回了" + item["name"]
            if last:
                summary += "，大家齐声说「回来了！」"
            if first or last or item:
                pending.append((emit_homecoming_emotion, dict(
                    first_home=first, all_home=last, brought_item=item["name"] if item else "")))
            if completed:
                pending.append((emit_task_milestone_emotion, dict(task_name=completed)))
                summary = (summary + "，" if returning else name) + "完成了「" + completed + "」"
            place = db.execute("SELECT id FROM places WHERE map_id='default' AND poi_id=?", (home_id,)).fetchone()
            event = _record(db, TimelineEvent(
                uuid4().hex, place[0] if place else None, cid, kind, now, summary,
                weather={"condition": weather.condition} if weather else (live_weather or {}),
                companions=[k for k in states if k != cid and k not in waiting],
                payload=dict(first=first, last=last, item=item, note=note, zone_id=zone, completed=completed)))
            return dict(member=state, light=light, item=item, event=event)

    def _add(self, db, name, category="misc", scope="public", zone_id="living_room",
             owner_character_id="", source_place_id="", note=""):
        if not all(isinstance(v, str) for v in (name, category, owner_character_id, source_place_id, note)) or not name.strip():
            raise ValueError("Invalid item")
        if owner_character_id and owner_character_id != "owner":
            self._check(owner_character_id)
        _location(owner_character_id, scope, zone_id)
        now = self.storage._now()
        item = asdict(HomeItem(uuid4().hex, name.strip(), category, scope, zone_id, owner_character_id,
                               source_place_id, note=note, created_at=now, updated_at=now))
        db.execute("""INSERT INTO home_items
            (id,name,category,scope,zone_id,owner_character_id,source_place_id,status,note,created_at,updated_at)
            VALUES (:id,:name,:category,:scope,:zone_id,:owner_character_id,:source_place_id,:status,:note,:created_at,:updated_at)""", item)
        return item

    def place_purchase(self, db, cid, name, item):
        """与日常扣款共享事务，私人摆放只能进入购买者卧室。"""
        if item["category"] == "transport":
            return
        zone = item["zone"]
        public = zone in PUBLIC
        return self._add(db, name, category=item["category"], owner_character_id=cid,
                         scope="public" if public else "private",
                         zone_id=zone if public else f"bedroom:{cid}", note=item["purpose"])

    def add_home_item(self, **fields):
        with self.storage._connect(immediate=True) as db:
            return self._add(db, **fields)

    def consume_home_item(self, item_id):
        with self.storage._connect(immediate=True) as db:
            if not db.execute("UPDATE home_items SET status='consumed',updated_at=? WHERE id=? AND status='kept'",
                              (self.storage._now(), item_id)).rowcount:
                raise KeyError(item_id)

    def delete_home_item(self, item_id):
        with self.storage._connect(immediate=True) as db:
            if not db.execute("DELETE FROM home_items WHERE id=?", (item_id,)).rowcount:
                raise KeyError(item_id)

    def record_event(self, character_id, event_type, summary, place_id=None, **details):
        with self.storage._connect(immediate=True) as db:
            return _record(db, TimelineEvent(uuid4().hex, place_id, character_id, event_type,
                                             self.storage._now(), summary, **details))

    def list_place_timeline(self, place_id, limit=30):
        with self.storage._connect() as db:
            if not db.execute("SELECT 1 FROM places WHERE id=?", (place_id,)).fetchone():
                raise KeyError(place_id)
            return _events(db, limit, place_id)

    def list_recent_events(self, limit=5):
        with self.storage._connect() as db:
            return _events(db, limit)

    def plan_homebound_route(self, character_id, current_place_id=None):
        self._check(character_id)
        city = self.storage.load_city_map()
        pois = city.pois if city else []
        home = next((p for p in pois if p.category == "home"), None)
        with self.storage._connect() as db:
            links = {r["poi_id"]: r["id"] for r in db.execute(
                "SELECT id,poi_id FROM places WHERE map_id='default' AND poi_id<>''")}
        start = next((p for p in pois if current_place_id and current_place_id in
                      (p.poi_id, links.get(p.poi_id))), None)

        def distance(a, b):
            return hypot(a.norm_x - b.norm_x, a.norm_y - b.norm_y) if a and b else 0

        gifts = {"cafe": "热饮", "restaurant": "夜宵", "bookstore": "书", "market": "蔬菜",
                 "shop": "小摆件", "supermarket": "食材", "bakery": "面包", "store": "牛奶"}
        candidates = [p for p in pois if p not in (home, start) and p.category in gifts]
        candidates.sort(key=lambda p: distance(start, p) + distance(p, home))
        stops = [dict(place_id=links.get(p.poi_id), poi_id=p.poi_id, name=p.name,
                      suggested_item=gifts[p.category]) for p in sorted(
                          candidates[:2], key=lambda p: -distance(p, home))]
        if not stops:
            stops = [dict(place_id=None, name="附近便利店", suggested_item="牛奶", hypothetical=True)]
        return dict(character_id=character_id, stops=stops, suggestion_only=True,
                    destination=dict(poi_id=home.poi_id if home else "home", name=home.name if home else "小窝"))
