"""Shared household. Each transition and its consequences commit together."""
import json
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
    emit_task_milestone_emotion, read_live_mood_bucket,
)
from .owner_observer import OwnerObserverService

from .models import HomeItem, HomeZoneState, TimelineEvent, parse_iso_dt
from .wish_service import WishService

logger = _plugin_logger

PUBLIC = {"living_room": "客厅沙发", "kitchen": "厨房餐桌", "balcony": "阳台窗台"}
CORNERS = {"dafeiyu": "书桌代码角", "hajimi": "窗边手作桌", "gpt": "阅读角", "mang": "暖橙台灯书桌"}
PERSONA_HABITS = {
    "dafeiyu": ("kitchen", "dnd", ("给插件修个顺手的小补丁", "整理今天的代码笔记", "泡杯热茶复盘")),
    "hajimi": ("living_room", "open", ("给星邮乐队憋新歌词", "接着编做到一半的竹编", "刷 B 站找剪辑灵感")),
    "gpt": ("balcony", "open", ("给主人插件整理新思路", "读完手头这本随笔", "整理窗台绿植")),
    "mang": ("balcony", "ajar", ("在暖橙台灯下读完这一章", "把今天琢磨的想法记成笔记", "温半杯热茶发会儿呆")),
}


def _corner(cid, activity, weather, now):
    room = "bedroom:" + cid
    favorite, door, tasks = PERSONA_HABITS.get(cid, ("living_room", "open", ("整理书桌", "写日记")))
    slot = now.hour * 2 + now.minute // 30
    if slot < 14 or slot >= 47:
        return room, "sleeping", tasks
    text = activity.replace(" ", "").lower()
    for zone, words in (
        ("kitchen", ("做饭", "煮面", "吃", "宵夜", "茶", "咖啡")),
        ("balcony", ("雨", "雪", "窗", "晒", "风", "绿植")),
        (room, ("代码", "书", "读", "写", "学习", "手作", "休息")),
        ("living_room", ("视频", "b站", "歌", "聊", "沙发")),
    ):
        if any(word in text for word in words):
            break
    else:
        wet = weather.get("has_rain") or any(w in str(weather.get("condition")) for w in "雨雪")
        choices = (room, room, favorite)
        if wet:
            choices = (room, "balcony", "balcony" if favorite == "balcony" else room)
        zone = choices[(slot + now.toordinal() + sum(map(ord, cid))) % len(choices)]
    return zone, door if zone == room else "open", tasks


def _events(db, limit, place_id=None, home=False):
    where, args = "", []
    if place_id is not None:
        where, args = "WHERE place_id=?", [place_id]
    elif home:
        where = "WHERE event_type IN ('homecoming','departure','home_activity','owner_interaction')"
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


class HomeService:
    def __init__(self, engine):
        self.engine = engine
        self.storage = engine.storage

    def _members(self):
        return self.engine.get_panel_settings()["companion_profiles"]

    def _check(self, cid):
        if cid not in self._members():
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
                    updates.append((True, cid, block, widget.get("weather") or {}, sleep_st))
                elif block.get("poi_id"):
                    updates.append((block["poi_id"] in homes, cid, block, widget.get("weather") or {}, sleep_st))
                wallet = widget.get("wallet") or self.storage.get_wallet(cid)
                wishes.sync_wallet_progress(cid, max(0, wallet["balance"]))
            except Exception:
                logger.exception("读取行程或同步心愿失败 (%s)", cid)
        owner = OwnerObserverService(self.storage).get_owner_state(now=now)
        awake_home = [cid for home, cid, _b, _w, slp in updates if home and not slp.get("is_sleeping")]
        scene = _owner_scene(owner, now, awake_home)
        # Process departures before arrivals so a simultaneous swap leaves the light on.
        for home, cid, block, weather, sleep_st in sorted(updates, key=lambda entry: entry[0]):
            try:
                activity = block.get("activity") or ""
                interaction = None
                if sleep_st.get("is_sleeping"):
                    _, _, tasks = _corner(cid, activity, weather, now)
                    home = True
                    scope = "private"
                    zone = "bedroom:" + cid
                    door = "sleeping"
                    default_sleep = "在卧室午休" if sleep_st.get("phase") == "nap" else "在卧室熟睡中"
                    activity = str(sleep_st.get("detail") or default_sleep)
                elif home:
                    zone, door, tasks = _corner(cid, activity, weather, now)
                    mood = None if door == "sleeping" else read_live_mood_bucket(self.engine, cid)
                    if mood == "low":
                        zone, door = "bedroom:" + cid, "ajar"
                        activity = "在卧室虚掩着门，听一会儿轻音乐，独自缓缓"
                    elif mood == "high":
                        zone, door = "living_room", "open"
                        activity = "在客厅等室友来聊聊今天的趣事"
                    elif scene and scene[0] == cid and door != "sleeping":
                        _, zone, activity, interaction = scene
                        door = "ajar" if zone not in PUBLIC else "open"
                    scope = "public" if zone in PUBLIC else "private"
                    if door == "sleeping":
                        activity = "在卧室睡觉"
                else:
                    scope, zone, door, tasks = "outside", "", "open", ()
                    activity = " · ".join(filter(None, (block.get("poi_name"), activity)))
                self._transition(cid, home, scope, zone, activity, door, None, None,
                                 live_at=now, tasks=tasks, live_weather=weather, interaction=interaction)
            except Exception:
                logger.exception("同步居家状态失败 (%s)", cid)

    def get_home_hub(self):
        try:
            self.sync_live_household()
        except Exception:
            logger.exception("刷新合租小窝失败")
        members = self._members()
        today_str = self.engine._career_now(None).strftime("%Y-%m-%d")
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
        with self.storage._connect() as db:
            states, light = self._house(db)
            from .party import overlay
            overlay(db, states, self.engine._career_now(None).timestamp())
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
            rooms = {**zones, **bedrooms}
            for item in db.execute("SELECT * FROM home_items WHERE status='kept' ORDER BY created_at DESC"):
                if item["zone_id"] in rooms:
                    rooms[item["zone_id"]]["items"].append(dict(item))
            return dict(owner=OwnerObserverService(self.storage).get_owner_state(),
                        light=light, members=states, public_zones=zones, bedrooms=bedrooms,
                        furniture=furniture_payload, wardrobes=wardrobes_payload,
                        timeline=_events(db, 10, home=True))

    def set_member_zone(self, character_id, scope="public", zone_id="living_room", activity="",
                        door_state="open", ongoing_task=None, ongoing_progress=None, is_home=True):
        if type(is_home) is not bool:
            raise ValueError("Invalid presence")
        if is_home:
            _location(character_id, scope, zone_id)
        else:
            scope, zone_id = "outside", ""
        return self._transition(character_id, is_home, scope, zone_id, activity, door_state,
                                ongoing_task, ongoing_progress)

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
                    live_at=None, tasks=(), live_weather=None, interaction=None):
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
            returning = home and not state["is_home"]
            changed_presence = home != state["is_home"]
            completed = ""
            manual_key = "home_manual:" + cid
            if live_at:
                previous = parse_iso_dt(state["updated_at"], self.engine.tz_name) if state["updated_at"] else None
                manual = db.execute("SELECT value FROM meta WHERE key=?", (manual_key,)).fetchone()
                if previous and not changed_presence and manual and (live_at - previous).total_seconds() < 900:
                    return
                if home and door != "sleeping":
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
                if (not changed_presence and (zone, activity, door) ==
                        (state["zone_id"], state["activity"], state["door_state"])
                        and (task is None or (task, progress) == (state["ongoing_task"], state["ongoing_progress"]))):
                    return
            else:
                db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (manual_key, now))
            if not live_at and progress == 100 and (
                    state["ongoing_progress"] < 100 or (task and task != state["ongoing_task"])):
                completed = task or state["ongoing_task"]
            if task is not None and task != state["ongoing_task"]:
                state.update(ongoing_task=task, ongoing_progress=0)
            if progress is not None:
                state["ongoing_progress"] = progress
            state.update(is_home=home, scope=scope, zone_id=zone, activity=activity,
                         door_state=door, updated_at=now)
            db.execute("""INSERT OR REPLACE INTO home_zone_states
                (character_id,is_home,scope,zone_id,door_state,activity,ongoing_task,ongoing_progress,updated_at)
                VALUES (:character_id,:is_home,:scope,:zone_id,:door_state,:activity,:ongoing_task,:ongoing_progress,:updated_at)""", state)
            if interaction and not db.execute("SELECT 1 FROM timeline_events WHERE id=?", (interaction,)).fetchone():
                pending.append((emit_owner_interaction_emotion, dict(summary=activity)))
                _record(db, TimelineEvent(interaction, None, cid, "owner_interaction", now,
                                          self._members()[cid]["name"] + activity, payload={"zone_id": zone}))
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
            name = self._members()[cid]["name"]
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
                payload=dict(first=first, last=last, item=item, note=note, zone_id=zone)))
            return dict(member=state, light=light, item=item, event=event)

    def _add(self, db, name, category="misc", scope="public", zone_id="living_room",
             owner_character_id="", source_place_id="", note=""):
        if not all(isinstance(v, str) for v in (name, category, owner_character_id, source_place_id, note)) or not name.strip():
            raise ValueError("Invalid item")
        if owner_character_id:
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
