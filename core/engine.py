"""High-level CityLifeEngine facade shared by AstrBot plugin and Coopanion clients."""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import random
import threading
import uuid
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlencode
from urllib.request import Request, urlopen

try:
    from astrbot.api import logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
    logger = _NullLogger()

from .emotion_growth_bridge import emit_career_emotion
from .career_travel import (
    default_job_for_character, DREAM_TRACKS, JOB_CATALOG, TRAVEL_DESTINATIONS, BankLoan, CareerState,
    TravelTrip, create_open_trip, create_trip, resolve_world_destination, week_start,
)
from .guards import check_replan_allowed, precheck_meetup_before_start
from .geo_importer import auto_import_city_map, HTTPFn
from .map_importer import VisionLLMFn, ensure_home_poi, extract_json_block, import_gaode_screenshot
from .memory import MemoryManager
from .models import (
    COMMITMENT_BLOCK_KINDS,
    TRANSIT_CATEGORIES,
    get_tz,
    DEFAULT_MAX_DAILY_REPLANS,
    DEFAULT_MAX_REJECT_ROUNDS,
    DEFAULT_TEA_HOUSE_COOLDOWN_MINUTES,
    DEFAULT_TEA_HOUSE_MAX_DAILY,
    CharacterProfile,
    CityMap,
    CityPOI,
    DailyPlan,
    DailyShop,
    PlanBlock,
    OwnerSchedule,
    WeatherSnapshot,
    now_in_tz,
    parse_iso_dt,
)
from .notifier import AlertCallback, IncidentNotifier
from .planner import (
    OWNER_POI_TAG,
    TextLLMFn,
    adjust_remaining_plan,
    adapt_plan_to_weather,
    bootstrap_character_profile,
    generate_daily_plan,
    generate_daily_shops,
    overlay_commitments,
    resolve_workplace_poi,
    review_and_maybe_rewrite_plan,
    schedule_joint_meetup,
    schedule_travel_blocks,
    planning_weather,
    schedule_work_shift,
)
from .comfy_bridge import ComfyLifeBridge, manifest_image_map
from .city_calendar import calendar_for, festival_settings, festival_context, statutory_holiday_for
from . import events, growth
from .storage import CityLifeStorage
from .tea_house import TeaHouseCoordinator
from .transport import DEFAULT_MODES, TransportMode, effective_modes_for_assets
from .weather import detect_weather_shift, fetch_open_meteo_forecast


LIFE_DEFAULTS = {"send_dual_real_place_photo": True, "enable_owner_observation": True}
MAP_DEFAULTS = {
    "amap_js_key": "", "amap_js_security_code": "", "baidu_ak": "",
    "home_radius_m": 500, "blur_public_coords": True,
    "allow_cloud_ref_photo": False, "onboarding_done": False,
}


def validate_map_settings(values):
    for key, value in values.items():
        if type(value) is not type(MAP_DEFAULTS[key]) or (key == "home_radius_m" and value <= 0):
            raise ValueError(f"无效地图设置 {key}")


def media_preferences(hint):
    if not isinstance(hint, dict) or hint.get("enabled", True) is not True or hint.get("ok", True) is not True:
        return []
    values = hint.get("media_preferences")
    if not isinstance(values, list):
        return []
    allowed = {"音乐同听", "自主阅读", "观影", "专栏创作"}
    return list(dict.fromkeys(v for v in values if isinstance(v, str) and v in allowed))[:2]


class CityLifeEngine:
    """Framework-agnostic orchestration engine for City Life simulation."""

    mind_api_version = 1

    def __init__(
        self,
        data_dir: str | Path,
        backup_dir: str | Path | None = None,
        tz_name: str = "Asia/Shanghai",
        max_daily_replans: int = DEFAULT_MAX_DAILY_REPLANS,
        max_reject_rounds: int = DEFAULT_MAX_REJECT_ROUNDS,
        tea_house_max_daily: int = DEFAULT_TEA_HOUSE_MAX_DAILY,
        tea_house_cooldown_min: int = DEFAULT_TEA_HOUSE_COOLDOWN_MINUTES,
        enable_desktop_toast: bool = True,
        emotion_engine_url: str = "",
    ) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.backup_dir = Path(backup_dir) if backup_dir else (self.data_dir / "backups")
        self.tz_name = tz_name
        self.max_daily_replans = max_daily_replans
        self.max_reject_rounds = max_reject_rounds
        self.emotion_engine_url = str(emotion_engine_url or "").strip().rstrip("/")
        self.daily_enabled = False
        self.health_enabled = False
        self.social_enabled = False
        self.social_board_path = ""
        self.social_peers: list[str] = []
        self.social_city = ""
        self.social_name = ""
        self.social_cid = ""
        self.mind_bridge = None
        self.social_autonomy_enabled = False
        from uuid import uuid4
        from .reading import Reader
        self.reader = Reader()
        self.digital_session = uuid4().hex
        self._local_peer_views = {}
        self._shutdown_event = threading.Event()
        self._mutation_thread_lock = threading.RLock()
        self._emotion_blocks_pending: set[str] = set()
        self._reject_locks: dict[tuple[str, str], asyncio.Lock] = {}

        from .song_engine import SongEngineConfig
        self.song_engine_config = SongEngineConfig()

        self.storage = CityLifeStorage(self.data_dir / "city_life.sqlite", tz_name=tz_name)
        self.memory = MemoryManager(self.storage, tz_name=tz_name)
        self.storage.growth_engine = self
        self.tea_house = TeaHouseCoordinator(
            self.storage,
            max_daily=tea_house_max_daily,
            cooldown_minutes=tea_house_cooldown_min,
            tz_name=tz_name,
        )
        self.notifier = IncidentNotifier(self.storage, enable_desktop_toast=enable_desktop_toast)
        from .scene_cache import SceneCache
        self.scenes = SceneCache(self.storage)
        self.comfy = ComfyLifeBridge(self.data_dir)
        self.comfy.scene_lookup = self.scenes.lookup
        self.comfy.outfit_lookup = self.get_comfy_outfit_for_block
        self.comfy.secret_settings_lookup = self._private_panel_settings
        from . import draw_studio as _draw_studio
        self.comfy.daily_style_lookup = lambda cid, fam, seed: _draw_studio.resolve_daily_lora_override(self, cid, fam, seed)

    def shutdown(self, timeout: float = 3.0) -> None:
        import time
        from . import creator_studio, digital_echo, draw_studio, real_game

        self._shutdown_event.set()
        real_game.stop_overlay(self)
        deadline = time.monotonic() + timeout
        for module in (draw_studio, creator_studio, digital_echo):
            module.shutdown(self, max(0, deadline - time.monotonic()))

    def configure_song_engine(self, acestep_url="", acestep_model="acestep-v15-turbo",
                              applio_python="", applio_dir="", voice_models=None):
        from .song_engine import SongEngineConfig, validate_loopback_url
        safe_url = validate_loopback_url(acestep_url) if acestep_url else ""
        self.song_engine_config = SongEngineConfig(
            acestep_url=safe_url,
            acestep_model=acestep_model or "acestep-v15-turbo",
            applio_python=applio_python or "", applio_dir=applio_dir or "",
            voice_models=voice_models if isinstance(voice_models, dict) else {},
            min_free_vram_mb=max(5500, int(getattr(self.comfy, "min_free_mb", 5500))),
            vram_lock_path=str(self.comfy.cache_dir / "city_life_vram.lock"),
        )

    def _fetch_emotion_mood_hint(self, character_id: str) -> dict[str, Any]:
        """只读拉取情绪中枢心情倾向；离线或停用时安静返回空字典，不影响行程。"""
        base = self.emotion_engine_url
        if not base or not base.startswith(("http://", "https://")):
            return {}
        try:
            url = f"{base}/mood_prompt_hint?{urlencode({'character_id': character_id})}"
            req = Request(url, headers={"Accept": "application/json"}, method="GET")
            with urlopen(req, timeout=1.5) as resp:
                data = json.load(resp)
            if isinstance(data, dict) and data.get("ok"):
                if data.get("enabled", True) is False:
                    return {"enabled": False}
                if data.get("character_id", character_id) != character_id:
                    return {}
                data["media_preferences"] = media_preferences(data)
                return data
        except Exception:
            return {}
        return {}

    def _push_emotion_life_event(
        self, character_id: str, event_type: str, reason: str,
        deltas: list[dict[str, str]], memory_note: str = "",
        soothing: bool = False, excerpt: str = "", life_tag: str = "",
    ) -> bool:
        """尽力向情绪中枢发送生活事件，服务离线时不影响城市生活。"""
        base = self.emotion_engine_url
        if not base or not base.startswith(("http://", "https://")):
            return False
        payload = {
            "character_id": character_id,
            "event_type": str(event_type)[:40],
            "reason": str(reason)[:40],
            "deltas": deltas,
            "memory_note": str(memory_note)[:120],
            "soothing": bool(soothing),
            "excerpt": str(excerpt)[:160],
        }
        if life_tag:
            payload["life_tag"] = str(life_tag)[:32]
        try:
            url = f"{base.rstrip('/')}/actions/life_event?{urlencode({'character_id': character_id})}"
            request = Request(
                url,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json; charset=utf-8", "Accept": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=1.5) as response:
                return 200 <= response.status < 300
        except Exception:
            return False

    def emit_life_emotion(
        self, character_id: str, event_type: str, reason: str,
        deltas: list[dict[str, str]], memory_note: str = "",
        soothing: bool = False, life_tag: str = "",
    ) -> bool:
        """Non-blocking post-commit emotion event routed to target character's emotion engine."""
        try:
            view = getattr(self, "_local_peer_views", {}).get(character_id, self)
            base = getattr(view, "emotion_engine_url", "")
            if not base or not base.startswith(("http://", "https://")):
                return False
            sem = getattr(self, "_emotion_push_sem", None)
            if sem is None:
                sem = threading.Semaphore(4)
                self._emotion_push_sem = sem
            if not sem.acquire(blocking=False):
                return False

            def _send():
                try:
                    view._push_emotion_life_event(
                        character_id, event_type, reason, deltas,
                        memory_note=memory_note, soothing=soothing, life_tag=life_tag,
                    )
                finally:
                    sem.release()

            threading.Thread(target=_send, name="city-emo-push", daemon=True).start()
            return True
        except Exception:
            return False

    def get_owner_schedule(self) -> OwnerSchedule:
        return self.storage.load_owner_schedule()

    def save_owner_schedule(self, schedule: OwnerSchedule | dict[str, Any]) -> OwnerSchedule:
        if isinstance(schedule, dict):
            schedule = OwnerSchedule.from_dict(schedule)
        self.storage.save_owner_schedule(schedule)
        return schedule

    def get_owner_status_at(self, dt: datetime) -> dict[str, Any]:
        """临时日程优先，未安排时段自由活动。"""
        from dataclasses import asdict
        curr = parse_iso_dt(dt.isoformat(), self.tz_name).astimezone(get_tz(self.tz_name))
        schedule = self.get_owner_schedule()
        result = {"state": "free", "poi_id": "", "note": "", "override_date": ""}
        today_key = curr.strftime("%Y-%m-%d")
        days = (curr,) if today_key in schedule.overrides else (curr - timedelta(days=1), curr)
        for day in days:
            key = day.strftime("%Y-%m-%d")
            slots = schedule.overrides.get(key, schedule.weekend if day.weekday() >= 5 else schedule.weekday)
            for slot in slots:
                if slot.override_date and slot.override_date != key:
                    continue
                start = parse_iso_dt(f"{key}T{slot.start_hhmm}:00", self.tz_name)
                end = parse_iso_dt(f"{key}T{slot.end_hhmm}:00", self.tz_name)
                if end <= start:
                    end += timedelta(days=1)
                if start <= curr < end:
                    result = asdict(slot)
        city = self.ensure_default_city_map().city_name
        result["same_city"] = not schedule.city_name or schedule.city_name == city
        result["interaction_hint"] = {
            "busy": "老板在工作学习，先不打扰，可以路过你那片或期待下班",
            "sleep": "老板在休息，轻声安排自己的生活",
            "free": "老板有空且同城，可以自然提议约饭或送礼" if result["same_city"] else "老板有空，可以聊聊近况",
        }[result["state"]]
        return result

    def get_transport_modes(self) -> list[TransportMode]:
        data = self.storage.get_setting("transport_modes")
        return [TransportMode(**m) for m in data] if data is not None else [TransportMode(**m.to_dict()) for m in DEFAULT_MODES]

    def character_modes(self, cid, *, unlocked_only=False):
        names = self._owned_asset_names(cid)
        return effective_modes_for_assets([] if unlocked_only else self.get_transport_modes(), names)

    def _owned_asset_names(self, cid):
        from .daily_life import _read
        with self.storage._connect() as conn:
            choices = _read(conn, cid).get("choices")
        assets = choices.get("assets") if isinstance(choices, dict) else None
        if not isinstance(assets, list):
            assets = []
        return [a["name"] for a in assets if isinstance(a, dict) and isinstance(a.get("name"), str)]

    def save_transport_modes(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        current = {m.mode_id: m for m in self.get_transport_modes()}
        if "modes" in data:
            current = {m.mode_id: m for m in [TransportMode(**v) for v in data["modes"]]}
        elif data.get("action") == "delete":
            current.pop(str(data["mode_id"]), None)
        else:
            value = data.get("mode", data)
            previous = current.get(str(value.get("mode_id", "")))
            if previous:
                value = {**previous.to_dict(), **value}
            mode = TransportMode(**value)
            current[mode.mode_id] = mode
        self.storage.set_setting("transport_modes", [m.to_dict() for m in current.values()])
        return [m.to_dict() for m in current.values()]

    def update_economy(self, character_id: str, data: dict[str, Any], *, return_history=True) -> dict[str, Any]:
        if "allowance_daily" in data:
            self.storage.set_allowance(character_id, float(data["allowance_daily"]))
        if "amount" in data:
            amount = float(data["amount"])
            if amount <= 0:
                raise ValueError("零花钱须大于零")
            self.storage.transact(character_id, amount, "allowance", "allowance:" + character_id + ":" + str(data.get("operation_key") or uuid.uuid4()), "老板发的零花钱")
        return self.storage.get_economy(character_id) if return_history else {}

    def buy_gift(self, character_id: str, poi_id: str, name: str, note: str = "", operation_key: str = "") -> dict[str, Any]:
        poi = self.city_map_for_date(now_in_tz(self.tz_name).strftime("%Y-%m-%d")).get_poi(poi_id)
        if not poi or name not in poi.gift_candidates:
            raise ValueError("这栋建筑没有这件礼物")
        gift_id = str(uuid.uuid5(uuid.NAMESPACE_URL, character_id + ":" + operation_key)) if operation_key else str(uuid.uuid4())
        ok = self.storage.transact(character_id, -float(poi.price_min), "gift", "gift:" + character_id + ":" + gift_id, note,
                                   gift={"gift_id": gift_id, "name": name, "poi_id": poi_id})
        if not ok:
            raise ValueError("余额不足，先挑个负担得起的小礼物吧")
        return next(g for g in self.storage.wallet_snapshot(character_id)["gifts"] if g["gift_id"] == gift_id)

    def deliver_gift(self, character_id: str, gift_id: str) -> dict[str, Any]:
        return self.storage.deliver_gift(character_id, gift_id)

    def _career_now(self, now: datetime | None) -> datetime:
        return (parse_iso_dt(now.isoformat(), self.tz_name).astimezone(get_tz(self.tz_name))
                if now else now_in_tz(self.tz_name))

    def _career_snapshot(self, conn, character_id):
        data = self.storage._load_game_data(conn, "career_states", character_id)
        career = CareerState(**data) if data is not None else CareerState.for_character(character_id)
        return self._default_job(character_id, career)

    @staticmethod
    def _default_job(character_id, career):
        job = default_job_for_character(character_id)
        if (job != "office" and career.job_id == "office" and not career.job_selected
                and not career.custom_jobs and not (career.last_interview or {}).get("passed")
                and career.last_weekly_decision != "switch"):
            return replace(career, job_id=job)
        return career

    def _career(self, character_id: str) -> CareerState:
        with self._mutation_thread_lock:
            career = self.storage.load_career_state(character_id) or CareerState.for_character(character_id)
            updated = self._default_job(character_id, career)
            if updated is not career:
                career = updated
                self.storage.save_career_state(character_id, career)
            return career

    def _career_summary(self, character_id: str, date: str) -> str:
        career = self._career(character_id)
        job = career.resolve_job(career.job_id)
        dream = career.dream_info()
        summary = f"长工：{job.name}（{job.activity_hint or '按时上班'}），梦想：{dream.name}（第 {career.dream_tier} 级）"
        start = parse_iso_dt(f"{date}T00:00:00", self.tz_name)
        for trip in self.storage.list_travel_trips(character_id):
            departure = parse_iso_dt(trip.departure_at, self.tz_name)
            end = parse_iso_dt(trip.completed_at, self.tz_name)
            if departure < start + timedelta(days=1) and end > start:
                details = self._trip_details(trip, start)
                summary += f"。当天已有旅行：{details['destination_name']}，{details['local_weather']}"
        return summary

    def _trip_details(self, trip: TravelTrip, now: datetime) -> dict:
        cutoff = {
            "traveling": trip.arrival_at, "visiting": trip.return_at,
            "returning": trip.completed_at,
        }.get(trip.status)
        preset = TRAVEL_DESTINATIONS.get(trip.destination_id)
        name = trip.destination_name or (preset.name if preset else trip.destination_id)
        return {
            **asdict(trip),
            "companions": list(trip.companions),
            "participants": list(trip.participants),
            "destination_name": name,
            "attraction": trip.attraction or (preset.attraction if preset else "") or name,
            "souvenir": trip.souvenir or (preset.souvenir if preset else ""),
            "total_fare": trip.total_fare,
            "fare_per_participant": round(2 * trip.fare_per_leg, 2),
            "remaining_seconds": max(0, math.ceil(
                (parse_iso_dt(cutoff, self.tz_name) - now).total_seconds(),
            )) if cutoff else 0,
        }

    def _sync_pair_plans(self, members, curr):
        """Re-read events and cards under one write lock. A failed sync is retryable."""
        from . import journey

        def relevant(card):
            return (card.get("status") == "accepted"
                    and (card.get("fulfillment") or {}).get("outcome") not in ("done", "partial")
                    and (card["sender"] in members or card["to"] in members))

        def inspect(conn, persist):
            cards = journey.records(conn)
            changed = False
            for card in filter(relevant, cards):
                before = card.get("fulfillment")
                trips, meetups = [], []
                if card.get("city"):
                    ref = (before or {}).get("ref_id")
                    if ref:
                        rows = conn.execute("SELECT data_json FROM travel_trips WHERE trip_id=?", (ref,))
                    else:
                        rows = conn.execute(
                            "SELECT data_json FROM travel_trips WHERE trip_id IN "
                            "(SELECT trip_id FROM travel_trip_members WHERE character_id IN (?,?))",
                            (card["sender"], card["to"]))
                    for row in rows:
                        trip = self.storage._decode_trip(row[0])
                        if trip.status in ("traveling", "visiting", "returning"):
                            trip = trip.advance(curr)
                        trips.append(self._trip_details(trip, curr))
                else:
                    meetups = list(journey.meetup_events(conn, card, curr))
                proof = journey._evidence(card, trips, meetups, curr.timestamp())
                if proof and proof != before:
                    if not persist:
                        return True
                    journey.sync(conn, card, trips, meetups, curr.timestamp())
                    changed = True
            if changed:
                journey.save_records(conn, cards)
            return changed

        try:
            with self.storage._connect() as conn:
                if not inspect(conn, False):
                    return
            with self.storage._connect(immediate=True) as conn:
                inspect(conn, True)
        except Exception:
            # Booking already committed. Never report a failed purchase or retry the fare.
            logger.warning("双人约定同步失败，稍后重试", exc_info=True)

    def get_career_panel_state(self, character_id: str, now: datetime | None = None, *, wallet=None) -> dict:
        """汇总钱包、贷款、职业梦想以及当前旅行阶段。"""
        curr = self._career_now(now)
        with self._mutation_thread_lock:
            loan = self.storage.load_bank_loan(character_id) or BankLoan()
            trips = [
                trip.advance(curr) if trip.status in ("traveling", "visiting", "returning") else trip
                for trip in reversed(self.storage.list_travel_trips(character_id))
                if parse_iso_dt(trip.departure_at, self.tz_name) <= curr
            ]
        self._sync_pair_plans((character_id,), curr)
        with self.storage._connect() as conn:
            last = conn.execute(
                "SELECT value FROM meta WHERE key=?", (f"auto_life_last:{character_id}",),
            ).fetchone()
            from . import journey
            history = conn.execute("SELECT value FROM meta WHERE key=?", ("journey:1:"+character_id,)).fetchone()
            pairs = journey.view(conn, character_id, curr, (), engine=self)
            if wallet is None:
                wallet = self.storage.peek_wallet(conn, character_id)
            career = self._career_snapshot(conn, character_id)
            growth_view = growth.view(conn, character_id, curr.date())
            event_view = events.view(conn, character_id, curr.date())
            receipt = conn.execute("SELECT value FROM meta WHERE key=?", ("practice_last:"+character_id,)).fetchone()
        active = next((trip for trip in trips if trip.status in ("traveling", "visiting", "returning")), None)
        dream = career.dream_info()
        job = {"job_id": career.job_id, **asdict(career.resolve_job(career.job_id))}
        destinations = {}
        for key, destination in TRAVEL_DESTINATIONS.items():
            details = asdict(destination)
            details["routes"] = {
                mode: {**asdict(route), "transit_hours": route.transit_hours}
                for mode, route in destination.routes.items()
            }
            destinations[key] = details
        return {
            "wallet": wallet,
            "last_autonomous_action": json.loads(last["value"]) if last else None,
            "journeys": json.loads(history[0]) if history else [],
            "pair_plans": pairs,
            "growth": growth_view,
            "events": event_view,
            "loan": {
                **loan.summary(wallet["balance"], curr),
                "daily_rate": loan.daily_rate, "credit_limit": loan.credit_limit,
            },
            "career": {
                **asdict(career), "job": job, "job_name": job["name"],
                "dream_name": dream.name, "dream_weekly_rate": dream.weekly_rate,
                "last_practice": json.loads(receipt[0]) if receipt else None,
                "breakthrough_probability": career.breakthrough_probability(),
                "jobs": {**{key: asdict(item) for key, item in JOB_CATALOG.items()}, **career.custom_jobs},
                "dream_tracks": {key: asdict(item) for key, item in DREAM_TRACKS.items()},
            },
            "travel": {
                "destinations": destinations,
                "active_trip": self._trip_details(active, curr) if active else None,
                "recent_trips": [self._trip_details(trip, curr) for trip in trips[:10]],
            },
        }

    @staticmethod
    def _bounded_number(value: Any, low: float, high: float) -> float:
        if isinstance(value, bool) or not math.isfinite(float(value)):
            raise ValueError("请填写有效数字")
        return min(high, max(low, float(value)))

    def execute_life_action(
        self, cid: str, action: str, data: dict[str, Any], *,
        autonomous: bool = False, now: datetime | None = None, quote=None,
    ) -> dict[str, Any]:
        """按需应用 AI 限额，再调用现有生活操作。"""
        curr = self._career_now(now)
        if autonomous and not self.get_panel_settings()["enable_ai_autonomy"]:
            raise ValueError("AI 自主行动已关闭")
        destination = (
            self.resolve_destination(str(data["destination_name"])[:120])
            if action == "start_travel" else None
        )
        event = None
        result = None
        job_id = data.get("job_id")
        custom = data.get("custom_job", data.get("custom"))
        if action in {"apply_job", "part_time_gig"} and autonomous and custom is not None:
            if not isinstance(custom, dict):
                raise ValueError("自定义岗位须为 JSON 对象")
            weekly = action == "apply_job"
            custom = {
                "name": str(custom["name"]).strip()[:60],
                "hourly_rate": self._bounded_number(custom.get("hourly_rate", 24), 18 if weekly else 10,
                                                    55 if weekly else 35),
                "hours": 8 if weekly else int(self._bounded_number(custom.get("hours", 3), 1, 6)),
            }
            job_id = None
        with self._mutation_thread_lock:
            if autonomous:
                if not self.get_panel_settings()["enable_ai_autonomy"]:
                    raise ValueError("AI 自主行动已关闭")
                balance = self.storage.get_wallet(cid)["balance"]
                loan = (self.storage.load_bank_loan(cid) or BankLoan()).summary(balance, curr)
                if any(trip.advance(curr).status in {"traveling", "returning"}
                       for trip in self.storage.list_travel_trips(cid)):
                    raise ValueError("正在乘车或乘机，暂缓自主行动")
            bounded = self._bounded_number
            if action in {"borrow_bank", "repay_bank"}:
                amount = data["amount"]
                if autonomous:
                    if action == "borrow_bank":
                        if loan["overdue"]:
                            raise ValueError("有逾期贷款，暂缓借款")
                        limit = loan["available_credit"]
                    else:
                        limit = min(balance, loan["debt"])
                    amount = round(bounded(amount, 0, max(0, min(2000, limit))), 2)
                operation = self.borrow_bank if action == "borrow_bank" else self.repay_bank
                if not operation(cid, float(amount), now=curr):
                    raise ValueError("银行操作未完成，请检查余额或贷款状态")
                result = {"amount": amount}
                if action == "borrow_bank":
                    event = ("借款", "向银行借了一笔钱周转", [{"axis": "calmness", "dir": "down", "tier": "low"}, {"axis": "hurt", "dir": "up", "tier": "low"}])
                else:
                    loan_after = self.storage.load_bank_loan(cid) or BankLoan()
                    if loan_after.debt <= 0:
                        event = ("还清贷款", "终于把银行欠款还清啦", [{"axis": "calmness", "dir": "up", "tier": "mid"}, {"axis": "valence", "dir": "up", "tier": "low"}], True)
                    else:
                        event = ("偿还贷款", "还掉了一部分银行欠款", [{"axis": "calmness", "dir": "up", "tier": "low"}])
            elif action in {"apply_job", "part_time_gig"}:
                if action == "apply_job":
                    result = self.apply_for_long_term_job(cid, job_id, now=curr, custom_job=custom)
                    job_name = result["interview"].get("name", "新工作")
                    if not result["passed"]:
                        event = ("面试未通过", f"「{job_name}」面试没过有点失落"[:40], [{"axis": "valence", "dir": "down", "tier": "low"}, {"axis": "hurt", "dir": "up", "tier": "low"}])
                else:
                    result = {"gig": self.run_part_time_gig(cid, job_id, now=curr, custom_job=custom)}
            elif action == "switch_dream":
                self.switch_dream_track(cid, str(data["track_id"]))
            elif action == "custom_dream":
                custom = data.get("custom", data)
                rate = bounded(custom["weekly_rate"], 0, 1000) if autonomous else float(custom["weekly_rate"])
                self.set_custom_dream(cid, custom["name"], rate)
            elif action == "practice_dream":
                hours = data.get("hours", 2)
                self.practice_dream(cid, bounded(hours, 0.5, 6) if autonomous else float(hours), now=curr)
            elif action == "attempt_dream":
                stake = float(data.get("stake", 100))
                if autonomous:
                    stake = bounded(data.get("stake", 100), 1, 500)
                    if getattr(self._local_peer_views.get(cid,self),"daily_enabled",False):
                        from .funds import protected
                        with self.storage._connect() as conn:
                            if round(balance-protected(conn,cid,balance),2) < stake:
                                raise ValueError("自由余额不足，暂缓梦想挑战")
                    if balance < stake or loan["overdue"]:
                        raise ValueError("余额不足或有逾期贷款，暂缓梦想挑战")
                result = {"attempt": self.attempt_dream_breakthrough(cid, stake, now=curr)}
                dream_name = self._career(cid).dream_info().name
                if result["attempt"]["success"]:
                    event = ("梦想突破", f"追梦「{dream_name}」取得大突破！"[:40], [{"axis": "valence", "dir": "up", "tier": "high"}, {"axis": "energy", "dir": "up", "tier": "mid"}, {"axis": "social_drive", "dir": "up", "tier": "mid"}])
                else:
                    event = ("梦想受挫", f"追梦「{dream_name}」受挫有点肉疼"[:40], [{"axis": "valence", "dir": "down", "tier": "mid"}, {"axis": "hurt", "dir": "up", "tier": "low"}])
            elif action == "start_travel":
                mode = str(data["mode"])
                days = data.get("visit_days", 2)
                companions = data.get("companions")
                allow_debt = bool(data.get("allow_debt", False))
                if autonomous:
                    route = destination["routes"].get(mode)
                    if destination.get("is_domestic") is not True or mode not in {"train", "flight"} or not route:
                        raise ValueError("自主远行只支持境内可用的火车或飞机路线")
                    if quote is not None:
                        quote.update(mode=mode, fare=round(2*route["cost"],2))
                    if allow_debt or loan["debt"]:
                        raise ValueError("自主远行须先还清贷款并用现金购票")
                    days = bounded(days, 1, 7)
                    if getattr(self._local_peer_views.get(cid,self),"daily_enabled",False):
                        from .funds import check_window
                        check_window(self,cid,curr,int(days),route)
                    for member in dict.fromkeys([cid, *(companions or [])]):
                        funds = self.storage.get_wallet(member)["balance"]
                        member_loan = self.storage.load_bank_loan(member) or BankLoan()
                        if funds - 150 < 2 * route["cost"] or member_loan.debt:
                            raise ValueError("同行者购票后须保留 150 元且无银行贷款")
                result = {"trip": self.start_travel(
                    cid, mode=mode, companions=companions, visit_days=int(days),
                    now=curr, allow_debt=allow_debt, destination_data=destination,
                    emit_emotion=False, autonomous=autonomous,
                )}
                event = ("旅行", f"出发去{result['trip']['destination_name']}旅游啦"[:40], [{"axis": "valence", "dir": "up", "tier": "mid"}, {"axis": "calmness", "dir": "up", "tier": "mid"}, {"axis": "social_drive", "dir": "up", "tier": "low"}])
            else:
                raise ValueError("未知生活操作")
        if event:
            event_type, reason, deltas, *soothing = event
            self._push_emotion_life_event(cid, event_type, reason, deltas, soothing=bool(soothing and soothing[0]))
        return result or {}

    @staticmethod
    async def _career_llm_json(
        llm_fn: Callable[[str], str | Awaitable[str]], prompt: str,
    ) -> dict[str, Any] | None:
        if inspect.iscoroutinefunction(llm_fn):
            result = await llm_fn(prompt)
        else:
            result = await asyncio.to_thread(llm_fn, prompt)
            if inspect.isawaitable(result):
                result = await result
        if not isinstance(result, str) or not result.strip():
            return None
        try:
            parsed = extract_json_block(result)
        except ValueError as exc:
            logger.error("CityLife career response could not be parsed: %s", exc)
            return None
        return parsed if isinstance(parsed, dict) else None

    async def run_autonomous_life_tick(
        self, character_id: str,
        llm_fn: Callable[[str], str | Awaitable[str]] | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """每日认领一个决策名额，执行并记录操作结果。"""
        cid = character_id
        curr = self._career_now(now)
        today = curr.date().isoformat()
        day_key, last_key = f"auto_life_day:{cid}", f"auto_life_last:{cid}"
        result: dict[str, Any] = {"ok": True, "acted": False, "date": today, "action": "none"}
        claimed = False
        from . import journey
        snapshot, quote, selection = {}, {}, None
        try:
            try:
                if not self.get_sleep_state(cid, curr).get("is_sleeping"):
                    from .starpost_board import idle_check_owner_posts
                    await idle_check_owner_posts(self, cid, llm_fn=llm_fn)
            except Exception:
                pass
            if not self.get_panel_settings()["enable_ai_autonomy"]:
                return {"ok": True, "acted": False, "reason": "disabled"}
            with self.storage._connect() as conn:
                row = conn.execute("SELECT value FROM meta WHERE key=?", (day_key,)).fetchone()
            if row and row["value"] >= today:
                return {"ok": True, "acted": False, "reason": "already_ran"}
            panel = self.get_career_panel_state(cid, curr)
            active = panel["travel"]["active_trip"]
            if active and active["status"] in {"traveling", "returning"}:
                return {"ok": True, "acted": False, "reason": active["status"]}
            with self.storage._connect(immediate=True) as conn:
                claim = conn.execute(
                    "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE "
                    "SET value=excluded.value WHERE meta.value < excluded.value", (day_key, today),
                )
                if not claim.rowcount:
                    return {"ok": True, "acted": False, "reason": "already_ran"}
                conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (
                    last_key, json.dumps({**result, "reason": "pending"}),
                ))
            claimed = True
            loan, career = panel["loan"], panel["career"]
            balance = panel["wallet"]["balance"]
            from . import funds
            saving = getattr(self._local_peer_views.get(cid,self), "daily_enabled", False)
            decision = None
            if llm_fn is not None:
                profile = self.get_or_create_profile(cid)
                plan, active_block, _ = self.get_current_block(cid, curr)
                status = {
                    "character": profile.display_name, "persona": profile.persona_summary[:300],
                    "mood": active_block.mood if active_block else "",
                    "financial_stress": loan["hints"], "balance": balance, "debt": loan["debt"],
                    "overdue": loan["overdue"], "pending_wage": career["pending_weekly_wage"],
                    "job": career["job_id"], "last_interview": career["last_interview"],
                    "dream": career["dream_name"], "dream_tier": career["dream_tier"],
                    "breakthrough_probability": career["breakthrough_probability"],
                    "active_trip": active and active["status"],
                    "recent_trips": [
                        {"destination": trip["destination_id"], "status": trip["status"]}
                        for trip in panel["travel"]["recent_trips"][:3]
                    ],
                    "jobs": {key: job.get("weekly", True) for key, job in career["jobs"].items()},
                    "destinations": list(panel["travel"]["destinations"]),
                }
                feedback = panel.get("growth", {})
                if feedback.get("current_blocker") or feedback.get("next_try"):
                    status["growth_readonly"] = {k: feedback[k] for k in ("current_blocker", "next_try")}
                active_event = panel.get("events", {}).get("active")
                if active_event:
                    status["continuous_event"] = {key: active_event[key] for key in
                        ("title", "blocker", "next_try", "status")}
                if saving:
                    status["savings"] = funds.decision(self,cid,curr)
                    try:
                        snapshot = journey.opportunity(self,cid,curr,status["savings"],loan["debt"])
                        status["travel_window"] = snapshot
                    except Exception:
                        logger.debug("城市旅行预估暂不可用",exc_info=True)
                    status["local_time"] = curr.strftime("%a %Y-%m-%d %H:%M")
                    status["weekday"] = curr.isoweekday()
                    status["busy_now"] = bool(active_block and (active_block.job_id or active_block.meetup_id))
                    status["weather"] = plan.weather_summary if plan else ""
                prompt = (
                    ("灵感类别只供参考，可以忽略，不能据此直接消费、借钱或更改日程。" if
                     status.get("savings", {}).get("optional_inspiration") else "") +
                    ("结合自己的性格、近期旅行和工作安排分配预算。savings.candidates 仅是候选名称及价格。"
                     "savings.week 是过去七天现金流，gifts 是主人赠予，borrowed 是借款，不能当成固定收入。"
                     "net_without_gifts_or_loans 为扣除这两项的净流量。若持续吃紧，考虑推迟非必需品或量力兼职，不强制节食。"
                     "可在 savings 内用 plan=start 设一项跨日心愿，focus 指定类别并填该类别候选名。"
                     "已有 priority 时，未到 review 日先保留计划，到期按实际情况用 plan=continue、pause、abandon 或 start 换愿望。"
                     "review_days 填1至7天，next_step 选 save、compare、schedule、consider 或 rest。"
                     "暂停或放弃只取消优先分配，不自动花钱。尚未到期或已暂停的旅行目标不要直接订票。"
                     "可附加 savings 对象，travel、goods、outfit 各填对应候选名称，focus 填优先类别英文键，"
                     "buy 填 goods、outfit 或 wait。focus 默认只改变新收入分配，明确想重新分配旧存款才同时填 rebalance=true。"
                     "只在 action=none 时购买一件已攒够的心愿，想等待就不买。"
                     "旅行金额为往返火车票，够钱且日程合适时可主动选 start_travel，destination_name 填城市名，"
                     "mode=train。工作日有班，周五下班后或周六优先考虑一天短途，避开已约好的日程。不要把心愿说成已成行，也可以继续存钱。" if saving else "") +
                    "travel_window 仅为一天短途的预算和未来七天可选空档，不代表预约或已出发。start_travel 会立即出发，想等到未来请选 none。"
                    "根据角色近况只输出一个 JSON 对象，使用 action 选择一项："
                    "none、borrow_bank、repay_bank、part_time_gig、apply_job、"
                    "practice_dream、attempt_dream、start_travel。"
                    "借还款传 amount（最多 2000）；面试或兼职传 job_id 或 "
                    "custom_job（name、hourly_rate、hours）；练习传 hours；"
                    "挑战传 stake（最多 500）；旅行传 destination_name、mode（train/flight）"
                    "和 visit_days（1–7），仅境内、无贷款、购票后至少留 150 元。"
                    "角色数据：" + json.dumps(status, ensure_ascii=False)
                )
                decision = await asyncio.wait_for(
                    self._career_llm_json(llm_fn, prompt), timeout=60,
                )
            selection = decision
            if decision is None:
                decision = {"action": "none"}
                if loan["debt"] and balance >= 150.01:
                    decision = {
                        "action": "repay_bank",
                        "amount": min(100, loan["debt"], round(balance - 150, 2)),
                    }
                elif balance < 0:
                    decision = {"action": "part_time_gig", "job_id": "delivery"}
            action = decision.get("action", "none")
            if action not in (
                "none", "borrow_bank", "repay_bank", "part_time_gig", "apply_job",
                "practice_dream", "attempt_dream", "start_travel",
            ):
                raise ValueError("未知自主行动")
            result["action"] = action
            if saving and isinstance(decision.get("savings"), dict) and self.get_panel_settings()["enable_ai_autonomy"]:
                status["savings"] = funds.decision(self,cid,curr,decision)
            if saving and action == "start_travel" and llm_fn is not None:
                priority = status["savings"].get("priority", {})
                if priority.get("key") == "travel" and priority.get("name") == decision.get("destination_name"):
                    if priority["status"] in ("paused","abandoned") or (
                            priority["status"] == "active" and not priority["due"] and
                            priority["updated"] != today):
                        result.update(action="none", reason="wish_deferred")
                        action = "none"
            if action != "none":
                # 每日购票只使用当前角色的钱包。
                if action == "start_travel":
                    decision = {**decision, "companions": None, "allow_debt": False}
                detail = await asyncio.to_thread(
                    self.execute_life_action, cid, action, decision, autonomous=True, now=curr,
                    **({"quote":quote} if action=="start_travel" else {}),
                )
                result.update(acted=True, detail=detail)
        except Exception as exc:
            logger.error("CityLife 自主行动失败 (%s): %s", cid, exc)
            result.update(ok=False, reason="action_failed",
                          error=str(exc) if isinstance(exc, ValueError) else "自主行动未完成")
        if claimed:
            try:
                with self.storage._connect(immediate=True) as conn:
                    saved = conn.execute(
                        "UPDATE meta SET value=? WHERE key=? AND "
                        "(SELECT value FROM meta WHERE key=?)=?",
                        (json.dumps(result, ensure_ascii=False), last_key, day_key, today),
                    )
                    if saved.rowcount and (snapshot or quote or result["action"]=="start_travel"):
                        record = journey.outcome(result,selection or {},snapshot,quote)
                        if record:
                            journey.log(conn,cid,record)
            except Exception as exc:
                logger.error("CityLife 保存自主行动结果失败 (%s): %s", cid, exc)
                result.update(ok=False, reason="record_failed")
        return result

    def borrow_bank(
        self, character_id: str, amount: float, now: datetime | None = None,
        operation_key: str = "",
    ) -> bool:
        """借款入账，操作键用于安全重试。"""
        return self.storage.transact_loan(
            character_id, amount, operation_key or uuid.uuid4().hex, self._career_now(now),
        )

    def repay_bank(
        self, character_id: str, amount: float, now: datetime | None = None,
        operation_key: str = "",
    ) -> bool:
        """按钱包可用余额偿还贷款。"""
        return self.storage.transact_loan(
            character_id, amount, operation_key or uuid.uuid4().hex,
            self._career_now(now), repay=True,
        )

    def set_long_term_job(self, character_id: str, job_id: str) -> dict:
        """选择长工岗位，保留本周已累计的工资。"""
        if job_id not in JOB_CATALOG or not JOB_CATALOG[job_id].weekly:
            raise ValueError("请选择有效的长工岗位")
        with self._mutation_thread_lock:
            previous = self._career(character_id)
            career = replace(previous, job_id=job_id, job_selected=True)
            self.storage.save_career_state(character_id, career)
        if previous.job_id != job_id or not previous.job_selected:
            emit_career_emotion(self, character_id, job_title=JOB_CATALOG[job_id].name,
                                event_kind="switch" if previous.job_selected else "new")
        return asdict(career)

    def apply_for_long_term_job(
        self, character_id: str, job_id: str | None = None,
        now: datetime | None = None, roll: float | None = None,
        custom_job: dict | None = None,
    ) -> dict:
        """保存面试结果，录取后才更新当前长工。"""
        curr = self._career_now(now)
        if custom_job is not None:
            if not isinstance(custom_job, dict):
                raise ValueError("自定义岗位须为 JSON 对象")
            custom_job = {**custom_job, "weekly": True}
            job_id = job_id or f"custom:{uuid.uuid4().hex}"
        with self._mutation_thread_lock:
            state, passed, interview = self._career(character_id).apply_for_job(
                job_id or "", random.random() if roll is None else roll, curr, custom_job,
            )
            self.storage.save_career_state(character_id, state)
        if passed:
            emit_career_emotion(self, character_id, job_title=interview.get("name", job_id),
                                event_kind="interview")
        return {"passed": passed, "interview": interview, "career": asdict(state)}

    def run_part_time_gig(
        self, character_id: str, job_id: str | None = None, now: datetime | None = None,
        custom_job: dict | None = None,
    ) -> dict:
        """登记一份刚结束的短工，工资即时到账。"""
        curr = self._career_now(now)
        with self._mutation_thread_lock:
            career = self._career(character_id)
            if custom_job is not None:
                if not isinstance(custom_job, dict):
                    raise ValueError("自定义兼职须为 JSON 对象")
                job_id = job_id or f"custom:{uuid.uuid4().hex}"
                if job_id in JOB_CATALOG or (
                    job_id in career.custom_jobs and career.resolve_job(job_id).weekly
                ):
                    raise ValueError("自定义兼职须使用独立标识")
                career = replace(career, custom_jobs={
                    **career.custom_jobs, job_id: {**custom_job, "weekly": False},
                })
            job_id = job_id if job_id is not None else "delivery"
            try:
                job = career.resolve_job(job_id)
            except KeyError as exc:
                raise ValueError("请选择有效的兼职") from exc
            if job.weekly:
                raise ValueError("请选择有效的兼职")
            if custom_job is not None:
                self.storage.save_career_state(character_id, career)
            self.storage.record_career_shift(
                character_id, curr - timedelta(hours=job.hours), curr, job_id=job_id,
            )
            emit_career_emotion(self, character_id, job_title=job.name, event_kind="gig")
            return {"job_id": job_id, "wage": round(job.hours * job.hourly_rate, 2),
                    "wallet": self.storage.get_wallet(character_id)}

    def settle_week_now(
        self, character_id: str, now: datetime | None = None, manual: bool = True,
    ) -> dict | None:
        """先登记已经下班的班次，再结算本周工资与梦想收入。"""
        credited: list[tuple[str, str]] = []
        cancelled: list[PlanBlock] = []
        with self._mutation_thread_lock:
            curr = self._career_now(now)
            before = self._career(character_id)
            self._settle_plan(character_id, curr, credited, cancelled)
            state = self._career(character_id)
            if state.last_settled_week == before.last_settled_week or (
                manual and state.last_settled_week < week_start(curr)
            ):
                state = self.storage.settle_career_week(character_id, curr, manual=manual) or state
        self._push_settlement_emotions(character_id, credited, cancelled)
        if before.job_id != state.job_id:
            emit_career_emotion(self, character_id, job_title=state.resolve_job(state.job_id).name,
                                event_kind="switch")
        return asdict(state) if state.last_settled_week != before.last_settled_week else None

    def switch_dream_track(self, character_id: str, track_id: str) -> dict:
        """切换梦想赛道并从新赛道的初始等级开始。"""
        with self._mutation_thread_lock, self.storage._connect(immediate=True) as conn:
            before = self._career_snapshot(conn, character_id)
            state = before.switch_dream(track_id)
            if (state.dream_track, state.custom_dream_name) != (before.dream_track, before.custom_dream_name):
                growth.switch_track(conn, character_id)
            self.storage._save_game_data(conn, "career_states", character_id, state)
            return asdict(state)

    def set_custom_dream(self, character_id: str, name: str, weekly_rate: float) -> dict:
        """保存自定义梦想，改换梦想时从初级开始。"""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("请填写梦想名称")
        name = name.strip()
        with self._mutation_thread_lock, self.storage._connect(immediate=True) as conn:
            before = self._career_snapshot(conn, character_id)
            state = before
            if state.dream_track == "custom" and state.custom_dream_name != name:
                state = replace(state, dream_tier=0, effort=0.0)
            state = replace(state, custom_dream_name=name, custom_dream_rate=weekly_rate)
            state = state.switch_dream("custom")
            if (state.dream_track, state.custom_dream_name) != (before.dream_track, before.custom_dream_name):
                growth.switch_track(conn, character_id)
            self.storage._save_game_data(conn, "career_states", character_id, state)
            return asdict(state)

    async def imagine_career_suggestion(
        self, character_id: str, kind: str, idea: str = "", llm_fn=None,
    ) -> dict:
        """按角色近况生成可编辑的职业建议。"""
        suggestions = {
            "job": {"name": "社区档案管理员", "hourly_rate": 25, "hours": 8, "weekly": True,
                    "activity_hint": "整理老照片和街坊口述记录",
                    "scene_hint_en": "community archive with labeled photo boxes"},
            "gig": {"name": "旧书市集帮工", "hourly_rate": 18, "hours": 3, "weekly": False,
                    "activity_hint": "按主题把摊位上的旧书摆好",
                    "scene_hint_en": "outdoor used book stall with folding tables"},
            "dream": {"name": "城市故事采集者", "weekly_rate": 420},
            "travel": {"name": "泉州", "scene_hint_en": "coastal historic city with stone lanes and maritime landmarks"},
        }
        if kind not in suggestions:
            raise ValueError("请指定长工、兼职、梦想或远行")
        suggestion = suggestions[kind]
        fallback = {**suggestion, "name": idea.strip() or suggestion["name"]}
        if llm_fn is None:
            return fallback
        profile = self.get_or_create_profile(character_id)
        career = self._career(character_id)
        task = "推荐一个可在地图上查询的真实城市或景点" if kind == "travel" else f"构思一个{kind}"
        prompt = (
            f"为【{profile.display_name}】（{profile.persona_summary}）{task}。"
            f"当前岗位和梦想：{career.resolve_job(career.job_id).name}、{career.dream_info().name}。"
            f"用户想法：{idea}。只输出以下结构的 JSON：{json.dumps(suggestion, ensure_ascii=False)}"
        )
        parsed = await self._career_llm_json(llm_fn, prompt)
        if parsed is None:
            return fallback
        result = {key: parsed.get(key, value) for key, value in suggestion.items()}
        if kind == "travel" and parsed.get("scene_hint_en"):
            result["scene_hint_en"] = parsed["scene_hint_en"]
        return result

    def practice_dream(self, character_id: str, hours: float = 2.0, *, now: datetime | None = None) -> dict:
        """累计梦想练习时间。"""
        if type(hours) not in (int, float):
            raise ValueError("练习时数须为数字")
        with self._mutation_thread_lock, self.storage._connect(immediate=True) as conn:
            before = self._career_snapshot(conn, character_id)
            state = before.practice(hours)
            if not math.isfinite(state.effort) or state.effort <= before.effort:
                raise ValueError("累计练习时数无效")
            gain = (state.breakthrough_probability()-before.breakthrough_probability())*100
            message = f"「{state.dream_info().name}」练习 {hours:g} 小时，累计 {state.effort:g} 小时"
            if not state.breakthrough_probability():
                message += "，已达最高等级"
            elif gain > 0:
                message += f"，突破概率提升 {gain:.2f} 个百分点"
            else:
                message += "，练习加成已满"
            receipt = dict(at=self._career_now(now).isoformat(), text=message)
            growth.record_dream_practice(conn, character_id, state, hours, receipt["at"])
            self.storage._save_game_data(conn,"career_states",character_id,state)
            conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                         ("practice_last:"+character_id,json.dumps(receipt,ensure_ascii=False)))
            return asdict(state)

    def attempt_dream_breakthrough(
        self, character_id: str, stake: float = 100.0, now: datetime | None = None,
        roll: float | None = None,
    ) -> dict:
        """扣除梦想投入并返回突破结果，投入可以造成赤字。"""
        curr = self._career_now(now)
        with self._mutation_thread_lock:
            success = self.storage.attempt_career_dream(
                character_id, stake, random.random() if roll is None else roll,
                uuid.uuid4().hex, curr,
            )
            return {"success": success, "career": asdict(self._career(character_id)),
                    "wallet": self.storage.get_wallet(character_id)}

    def resolve_destination(self, query: str, *, http_fn=None, weather_fn=None) -> dict:
        """从城市地图中心估算路线，查询可选的远行目的地。"""
        city_map = self.ensure_default_city_map()
        return resolve_world_destination(
            query, city_map.center_lat, city_map.center_lon,
            http_fn=http_fn, weather_fn=weather_fn, live_preset_weather=True,
        )

    def start_travel(
        self, character_id: str, destination_id: str = "", mode: str = "",
        companions: list[str] | None = None, visit_days: int = 2,
        now: datetime | None = None, allow_debt: bool = False,
        destination_name: str = "", destination_data: dict | None = None,
        scene_hint_en: str = "", *, emit_emotion: bool = True, autonomous: bool = False,
    ) -> dict:
        """预订往返行程，让每位同行者承担自己的车费。"""
        curr = self._career_now(now)
        if destination_data is None and destination_name.strip():
            destination_data = self.resolve_destination(destination_name)
        if destination_data is None:
            trip = create_trip(
                character_id, destination_id, mode, curr,
                companions=companions, visit_days=visit_days,
            )
        else:
            if not isinstance(destination_data, dict):
                raise ValueError("目的地资料须为 JSON 对象")
            routes = destination_data.get("routes")
            if not isinstance(routes, dict) or not routes or not all(
                isinstance(route, dict)
                and all(
                    type(route.get(key)) in {int, float}
                    and math.isfinite(route[key]) and route[key] > 0
                    for key in ("cost", "real_hours")
                )
                and route["real_hours"] <= 168
                for route in routes.values()
            ):
                raise ValueError("路线费用须大于零，单程时长须在 168 小时以内")
            trip = create_open_trip(
                character_id, destination_data, mode, curr,
                companions=companions, visit_days=visit_days,
                scene_hint_en=scene_hint_en,
            )
        with self._mutation_thread_lock:
            self.storage.book_travel_trip(trip, allow_negative=allow_debt, autonomous=autonomous)
            self._sync_pair_plans(trip.participants, curr)
            day = curr.date()
            last_day = parse_iso_dt(trip.completed_at, self.tz_name).date()
            while day <= last_day:
                for member in trip.participants:
                    self._sync_travel_plan(member, day.isoformat(), [trip])
                day += timedelta(days=1)
        if emit_emotion:
            self._push_emotion_life_event(
                character_id, "旅行", f"出发去{trip.destination_name}旅游啦"[:40],
                [{"axis": "valence", "dir": "up", "tier": "mid"},
                 {"axis": "calmness", "dir": "up", "tier": "mid"},
                 {"axis": "social_drive", "dir": "up", "tier": "low"}],
            )
        return self._trip_details(trip, curr)

    def _plan_commitments(self, plan: DailyPlan, profile: CharacterProfile, city_map: CityMap) -> None:
        career = self.storage.load_career_state(plan.character_id)
        if career or plan.character_id in self.DEFAULT_COMPANION_PROFILES:
            career = self._career(plan.character_id)
        occ = festival_settings(self.storage.get_setting("festival_calendar", {}))
        holiday_off = bool(occ.get("enabled", True) and occ.get("builtins", True) and occ.get("holiday_day_off", True))
        work = schedule_work_shift(
            plan, profile, career.job_id, self.tz_name,
            job=career.resolve_job(career.job_id), city_map=city_map,
            holiday_day_off=holiday_off,
        ) if career else None
        travel = [
            block
            for trip in self.storage.list_travel_trips(plan.character_id)
            for block in schedule_travel_blocks(plan, city_map, trip, self.tz_name)
        ]
        if work:
            from .workplace import arrange
            arrange(self,plan,work,city_map)
            overlay_commitments(plan, [work], self.tz_name)
            if self.storage.load_career_state(plan.character_id) is None:
                self.storage.save_career_state(plan.character_id, career)
        overlay_commitments(plan, travel, self.tz_name)

    def _sync_travel_plan(
        self, character_id: str, date: str, trips: list[TravelTrip],
    ) -> None:
        """补齐旅途中当天的行程，保留出发前发生的安排。"""
        if not trips:
            return
        plan = self.storage.load_plan(character_id, date) or DailyPlan(character_id, date, "")
        before = plan.to_dict()
        city_map = self.city_map_for_date(date)
        for trip in trips:
            overlay_commitments(
                plan, schedule_travel_blocks(plan, city_map, trip, self.tz_name), self.tz_name,
            )
        if plan.to_dict() != before:
            self.storage.save_plan(plan)

    def _social_snapshot(self, character_id: str, now: datetime) -> dict[str, Any]:
        """只读取本机本人社交面板。"""
        from .social import snapshot

        view = self._local_peer_views.get(character_id, self)
        return snapshot(view, character_id, now)

    def _social_context_note(self, character_id: str, now: datetime) -> str:
        """只读取当前活动和已完成互动。"""
        from .social import context_note

        view = self._local_peer_views.get(character_id, self)
        return context_note(view, character_id, now)

    def _daily_life_snapshot(self, character_id: str, now: datetime) -> dict[str, Any]:
        """读取生活面板，不推进结算。"""
        view = self._local_peer_views.get(character_id, self)
        if not view.daily_enabled:
            return {}
        from .daily_life import snapshot
        return snapshot(view, character_id, now)

    def _daily_life_hint(self, character_id: str, now: datetime) -> str:
        """读取供聊天和计划参考的生活提示。"""
        view = self._local_peer_views.get(character_id, self)
        if not view.daily_enabled:
            return ""
        from .daily_life import hint
        return hint(view, character_id, now)

    def run_daily_life_tick(
        self,
        character_id: str,
        now: datetime,
        care: bool = False,
    ) -> list[dict]:
        """由定时任务或真实关怀推进生活，并复核已有计划。"""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("生活结算时间必须包含时区")
        if not care:
            try:
                from .digital import device
                device(self, character_id, now.astimezone(get_tz(self.tz_name)), "tick")
            except Exception as exc:
                logger.warning("数字生活本轮已跳过 %s", type(exc).__name__)
        if not self.daily_enabled:
            return []
        if not self.get_panel_settings().get("enable_ai_autonomy", True):
            return []

        from .daily_life import adapt, tick
        if not care:
            self.settle_plan(character_id, now)

        curr = now.astimezone(now_in_tz(self.tz_name).tzinfo)
        results = tick(self, character_id, curr, care=care)
        if not care:
            from .autonomous_lifestyle import advance
            from .daily_journal import evening
            for action in (advance, evening):
                try:
                    action(self, character_id, curr)
                except Exception as exc:
                    logger.warning("生活扩展 %s 运行失败：%s", action.__name__, type(exc).__name__)
        acquired = any(e["kind"] == "purchase" for e in results)
        for offset in (0, 1):
            d_str = (curr + timedelta(days=offset)).strftime("%Y-%m-%d")
            with self._mutation_thread_lock:
                plan = self.storage.load_plan(character_id, d_str)
                if plan is None or not (adapt(self, plan, now=curr) or acquired):
                    continue
                self._prepare_life_plan(plan, curr, adapt_daily=False)
                self.storage.save_plan(plan)
                self.comfy.invalidate_after(
                    character_id, d_str, curr.isoformat(),
                )
        try:
            from .home_service import HomeService
            HomeService(self).sync_live_household(curr)
        except Exception as exc:
            logger.warning("CityLife 合租小窝同步失败: %s", exc)
        return results

    def _prepare_life_plan(
        self,
        plan: DailyPlan,
        now: datetime | None = None,
        *,
        adapt_daily: bool = True,
        protected: set[str] | None = None,
    ) -> DailyPlan:
        from .planner import apply_life_constraints
        if (
            adapt_daily
            and self.daily_enabled
            and self.get_panel_settings().get("enable_ai_autonomy", True)
        ):
            from .daily_life import adapt
            adapt(self, plan, now=now)
        wallet = self.storage.get_wallet(plan.character_id)
        weather = self.storage.load_weather(plan.date)
        return apply_life_constraints(plan, self.city_map_for_date(plan.date), wallet["balance"],
                                      self.character_modes(plan.character_id), weather.severity if weather else "clear",
                                      self.get_owner_status_at if now is None or protected else None, now=now, protected=protected)

    def settle_plan(self, character_id: str, now: datetime, *, simulate: bool = True) -> None:
        """推进旅行、记录完成的工作，并结算到期的生活费用。"""
        credited: list[tuple[str, str]] = []
        cancelled: list[PlanBlock] = []
        with self._mutation_thread_lock:
            self._settle_plan(character_id, self._career_now(now), credited, cancelled)
        self._push_settlement_emotions(character_id, credited, cancelled)
        if not simulate:
            return
        curr = self._career_now(now)
        plan, active, _ = self.get_current_block(character_id, curr)
        if plan and plan.blocks:
            weather = self.storage.load_weather(curr.strftime("%Y-%m-%d"))
            self._v230_runtime_bundle(character_id, curr, plan, active, weather, mutate=True)

    def _push_settlement_emotions(
        self, character_id: str, credited: list[tuple[str, str]], cancelled: list[PlanBlock],
    ) -> None:
        for _, title in credited:
            emit_career_emotion(self, character_id, job_title=title)

        if not self.emotion_engine_url.startswith(("http://", "https://")):
            return
        for block in cancelled:
            key = f"emo_block_cancelled:{character_id}:{block.block_id}"
            with self._mutation_thread_lock:
                if self.storage.get_setting(key):
                    continue
                self.storage.set_setting(key, True)
            self._push_emotion_life_event(
                character_id, "日程取消", f"预算紧张只好取消：{block.poi_name}"[:40],
                [{"axis": "valence", "dir": "down", "tier": "low"},
                 {"axis": "hurt", "dir": "up", "tier": "low"}],
            )

    def _settle_plan(
        self, character_id: str, now: datetime,
        credited: list[tuple[str, str]], cancelled: list[PlanBlock],
    ) -> None:
        self.storage.accrue_bank_interest(character_id, now)
        trips = self.storage.list_travel_trips(character_id)
        overseas = []
        for trip in trips:
            if parse_iso_dt(trip.departure_at, self.tz_name) > now:
                continue
            if trip.status not in ("traveling", "visiting", "returning", "completed"):
                continue
            updated = trip.advance(now)
            if updated != trip:
                self.storage.save_travel_trip(updated)
            if parse_iso_dt(trip.completed_at, self.tz_name).date() >= now.date():
                overseas.append(updated)
        date = now.date().isoformat()
        self._sync_pair_plans((character_id,), now)
        self._sync_travel_plan(character_id, date, overseas)
        plan = self.storage.load_plan(character_id, date)
        career = self.storage.load_career_state(character_id)
        if career is None and plan and any(block.block_kind == "work" for block in plan.blocks):
            career = self._career(character_id)
            self.storage.save_career_state(character_id, career)
        if career is not None:
            period = career.work_week or week_start(now - timedelta(days=7))
            if career.last_settled_week and period <= career.last_settled_week:
                period = week_start(now)
            day = parse_iso_dt(period, self.tz_name)
            while day.date() <= now.date():
                if day.weekday() == 0 and day.date().isoformat() != period:
                    state = self._career(character_id)
                    if state.work_week and state.work_week < day.date().isoformat():
                        weekly = self.storage.settle_career_week(character_id, now)
                        if weekly and weekly.job_id != state.job_id:
                            emit_career_emotion(self, character_id,
                                                job_title=weekly.resolve_job(weekly.job_id).name,
                                                event_kind="switch")
                self._credit_work_blocks(character_id, day.date().isoformat(), now, credited)
                day += timedelta(days=1)
            settled = self.storage.settle_career_week(character_id, now)
            if settled and settled.job_id != career.job_id:
                emit_career_emotion(self, character_id, job_title=settled.resolve_job(settled.job_id).name,
                                    event_kind="switch")

        if not plan:
            return
        wallet = self.storage.get_wallet(character_id)
        self.storage.transact(character_id, wallet["allowance_daily"], "allowance",
                              f"daily:{character_id}:{plan.date}", "每日零花钱", at=now.isoformat())
        changed = False
        for block in plan.blocks:
            if (block.status == "cancelled" or block.block_kind in COMMITMENT_BLOCK_KINDS
                    or parse_iso_dt(block.start_at, self.tz_name) > now):
                continue
            settlement_block = block
            if (
                self.daily_enabled
                and self.get_panel_settings().get("enable_ai_autonomy", True)
            ):
                poi = self.city_map_for_date(plan.date).get_poi(block.poi_id)
                if poi is not None and poi.category == "food_street":
                    settlement_block = replace(block, activity_cost=0)
            if not self.storage.settle_block(
                character_id, plan.date, settlement_block, now.isoformat()
            ):
                block.status = "cancelled"
                block.meetup_id = None
                cancelled.append(block)
                changed = True
        if changed:
            self._prepare_life_plan(plan, now)
            self.storage.save_plan(plan)

    def _credit_work_blocks(
        self, character_id: str, date: str, now: datetime, credited: list | None = None,
    ) -> None:
        plan = self.storage.load_plan(character_id, date)
        if plan is None:
            return
        state = self._career(character_id)
        for block in plan.blocks:
            if block.block_kind != "work" or block.status == "cancelled":
                continue
            start = parse_iso_dt(block.start_at, self.tz_name)
            end = parse_iso_dt(block.end_at, self.tz_name)
            try:
                job = state.resolve_job(block.job_id)
            except KeyError:
                continue
            if (job and job.weekly and date > state.last_shift_date
                    and week_start(start) > state.last_settled_week
                    and start.weekday() < 5 and start.hour <= 15
                    and start == start.replace(minute=0, second=0, microsecond=0)
                    and end - start >= timedelta(hours=job.hours) and end <= now):
                self.storage.record_career_shift(
                    character_id, start, end, job_id=block.job_id, wake_hour=start.hour,
                    scheduled=True,
                )
                if credited is not None:
                    credited.append((date, job.name))

    def refresh_block_statuses(self, character_id: str, now: datetime | None = None) -> bool:
        """把今天的时段状态刷成实际状态：过去的标完成、正在进行的标进行中。

        面板和聊天工具都读这里的状态；以前没人写回数据库，
        所以 08:00 的时段到了下午还显示"待开始"。
        """
        curr = parse_iso_dt(now.isoformat(), self.tz_name) if now else now_in_tz(self.tz_name)
        plan = self.storage.load_plan(character_id, curr.strftime("%Y-%m-%d"))
        if not plan or not plan.blocks:
            return False
        changed = False
        for block in plan.blocks:
            if block.status == "cancelled":
                continue
            try:
                start = parse_iso_dt(block.start_at, self.tz_name)
                end = parse_iso_dt(block.end_at, self.tz_name)
            except (TypeError, ValueError):
                continue
            if end <= curr:
                if block.status in {"planned", "active", "modified"}:
                    block.status = "completed"
                    changed = True
            elif start <= curr < end:
                if block.status in {"planned", "modified"}:
                    block.status = "active"
                    changed = True
            elif block.status == "active":
                block.status = "planned"
                changed = True
        if changed:
            self.storage.save_plan(plan)
            if any(block.meetup_id for block in plan.blocks):
                self._sync_pair_plans((character_id,), curr)
        return changed

    def week_summary(self, character_id: str, week_start: str | None = None) -> dict[str, Any]:
        """本周回顾：7 天的计划、消费和记忆，汇总成一张卡片。"""
        from .weekly import build_week_summary

        now = now_in_tz(self.tz_name)
        today = now.strftime("%Y-%m-%d")
        start = week_start or self._monday_of(today)
        dates = [
            (datetime.strptime(start, "%Y-%m-%d") + timedelta(days=offset)).strftime("%Y-%m-%d")
            for offset in range(7)
        ]
        end = dates[-1]
        if start <= today <= end:
            self.refresh_block_statuses(character_id, now)

        home_ids: set[str] = set()
        transit_ids: set[str] = set()
        days: list[dict[str, Any]] = []
        for date in dates:
            plan = self.storage.load_plan(character_id, date)
            blocks = [block.to_dict() for block in plan.blocks] if plan else []
            days.append({"date": date, "blocks": blocks})
            for poi in self.city_map_for_date(date).pois:
                if poi.category == "home":
                    home_ids.add(poi.poi_id)
                elif poi.category in ("metro", "bus_stop"):
                    transit_ids.add(poi.poi_id)

        memories: list[dict[str, Any]] = []
        with self.storage._connect() as conn:
            rows = conn.execute(
                """
                SELECT category, summary, created_at FROM long_term_memories
                WHERE character_id = ? AND substr(created_at, 1, 10) BETWEEN ? AND ?
                ORDER BY id DESC LIMIT 60
                """,
                (character_id, start, end),
            ).fetchall()
        for row in rows:
            memories.append(
                {
                    "date": str(row["created_at"])[:10],
                    "category": row["category"],
                    "summary": row["summary"],
                }
            )

        profile = self.get_or_create_profile(character_id)
        companions = [
            item.display_name
            for item in self.storage.list_profiles()
            if item.character_id != character_id
        ]
        return build_week_summary(
            character_id=character_id,
            character_name=profile.display_name,
            week_start=start,
            week_end=end,
            days=days,
            memories=memories,
            companion_names=companions,
            home_poi_ids=home_ids,
            transit_poi_ids=transit_ids,
            now=now,
            tz_name=self.tz_name,
        )

    @staticmethod
    def _monday_of(date: str) -> str:
        """取某天所在的周一。"""
        day = datetime.strptime(date, "%Y-%m-%d")
        return (day - timedelta(days=day.weekday())).strftime("%Y-%m-%d")

    def register_alert_callback(self, cb: AlertCallback) -> None:
        self.notifier.register_callback(cb)

    DEFAULT_COMPANION_PROFILES: dict[str, dict[str, str]] = {
        "hajimi": {"name": "哈基米", "sprite": "coo_pet"},
        "dafeiyu": {"name": "大肥鱼", "sprite": "whale_pet"},
        "gpt": {"name": "GPT", "sprite": "dragon_pet"},
        "mang": {"name": "芒", "sprite": "mang_pet"},
    }
    ALLOWED_PET_SPRITES: set[str] = {"coo_pet", "whale_pet", "dragon_pet", "mang_pet"}

    @classmethod
    def _normalize_companion_profiles(
        cls,
        raw_profiles: Any,
        *,
        strict: bool = False,
        fallback: dict[str, dict[str, str]] | None = None,
    ) -> dict[str, dict[str, str]]:
        """规范化多伙伴显示名称与桌宠形象选择。"""
        if strict and not isinstance(raw_profiles, dict):
            raise ValueError("伙伴形象设置格式无效")
        base_map = fallback or cls.DEFAULT_COMPANION_PROFILES
        source = raw_profiles if isinstance(raw_profiles, dict) else {}
        normalized: dict[str, dict[str, str]] = {}
        for cid, df in cls.DEFAULT_COMPANION_PROFILES.items():
            prev = base_map.get(cid) or df
            entry = source.get(cid) if cid in source else prev
            if strict and cid in source and entry is not None and not isinstance(entry, dict):
                raise ValueError("伙伴配置格式无效")
            item = entry if isinstance(entry, dict) else {}
            def_name = prev.get("name", df["name"])
            def_sprite = prev.get("sprite", df["sprite"])
            name = str(item.get("name", def_name)).strip()[:24] or def_name
            sprite = str(item.get("sprite", def_sprite))
            if sprite not in cls.ALLOWED_PET_SPRITES:
                if strict:
                    raise ValueError("桌宠形象预设不受支持")
                sprite = def_sprite
            normalized[cid] = {"name": name, "sprite": sprite}
        return normalized

    # --- Map setup ---
    def _private_panel_settings(self, *, runtime=True):
        from .api_center import panel_settings
        with self.storage._connect() as conn:
            settings = panel_settings(self, conn, runtime=runtime)
        return {**MAP_DEFAULTS, **LIFE_DEFAULTS, **settings}

    def get_panel_settings(self) -> dict[str, Any]:
        """Public preferences never include secrets or URL query values."""
        from .api_center import masked
        settings = self._private_panel_settings(runtime=False)
        settings["cloud_image_api_base"] = masked(settings.get("cloud_image_api_base", ""))
        settings["has_amap_js"] = bool(settings.pop("amap_js_key"))
        settings.pop("amap_js_security_code")
        settings["has_baidu_ak"] = bool(settings.pop("baidu_ak"))
        settings.setdefault("model_family", "anima")
        settings.setdefault("enable_comfy_render", False)
        settings.setdefault("enable_ai_autonomy", True)
        settings.setdefault("tool_mount_mode", "slim")
        settings.setdefault("rain_to_indoor", True)
        settings.setdefault("image_window_start", "07:00")
        settings.setdefault("image_window_end", "22:00")
        settings.setdefault("auto_fill_images", False)
        settings.setdefault("prepare_images_with_plan", False)
        settings["companion_profiles"] = self._normalize_companion_profiles(settings.get("companion_profiles"))
        settings["has_amap_key"] = bool(settings.pop("amap_web_key", ""))
        settings["has_cloud_image_key"] = bool(settings.pop("cloud_image_api_key", ""))
        settings.setdefault("image_backend", "comfy")
        settings.setdefault("cloud_image_api_base", "")
        settings.setdefault("cloud_image_model", "gpt-image-1")
        settings.setdefault("cloud_image_size", "1024x1024")
        settings.setdefault("cloud_image_use_ref", False)
        settings.setdefault("enable_composition_diversity", True)
        raw_dq = settings.get("character_daily_image_quotas") if isinstance(settings.get("character_daily_image_quotas"), dict) else {}
        raw_cq = settings.get("character_weekly_comic_quotas") if isinstance(settings.get("character_weekly_comic_quotas"), dict) else {}
        settings["character_daily_image_quotas"] = {
            cid: max(0, min(6, int(raw_dq.get(cid, 2))))
            for cid in settings["companion_profiles"]
        }
        settings["character_weekly_comic_quotas"] = {
            cid: max(0, min(7, int(raw_cq.get(cid, 2))))
            for cid in settings["companion_profiles"]
        }
        return settings

    def is_comfy_enabled(self) -> bool:
        """使用者可在面板自由决定是否启用 ComfyUI 渲染调用。"""
        return bool(self.get_panel_settings().get("enable_comfy_render", False))

    def _merge_panel_settings(self, conn, clean_patch, initial=False):
        from .api_center import panel_settings, release_panel_fields, masked
        from .video_backends import _origin, urlsplit
        if not initial:
            clean_patch = dict(clean_patch)
            current = panel_settings(self, conn)
            base, key = "cloud_image_api_base", "cloud_image_api_key"
            if base in clean_patch:
                previous = current.get(base, "")
                value = clean_patch[base]
                if "***" in value.partition("?")[2]:
                    if value != masked(previous):
                        raise ValueError("请重新填写查询参数")
                    clean_patch.pop(base)
                elif value == previous:
                    clean_patch.pop(base)
                elif _origin(urlsplit(previous)) != _origin(urlsplit(value)):
                    clean_patch.setdefault(key, "")
            if key in clean_patch:
                clean_patch.setdefault(base, current.get(base, ""))
            release_panel_fields(conn, clean_patch)
        row = conn.execute("SELECT value FROM meta WHERE key='panel_settings'").fetchone()
        settings = json.loads(row["value"]) if row else {}
        for key, value in clean_patch.items():
            if not initial or key not in settings:
                settings[key] = value
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('panel_settings',?)",
                     (json.dumps(settings, ensure_ascii=False),))
        return settings

    def update_panel_settings(self, patch: dict[str, Any], *, initial: bool = False) -> dict[str, Any]:
        """事务合并设置；启动初值仅补齐尚未持久化的字段。"""
        allowed = {
            *MAP_DEFAULTS, *LIFE_DEFAULTS, "amap_web_key", "model_family", "address_or_city", "radius_km",
            "city_name", "character_id", "joint_character_ids", "tool_mount_mode",
            "enable_comfy_render", "enable_ai_autonomy", "rain_to_indoor", "image_window_start",
            "image_window_end", "auto_fill_images", "prepare_images_with_plan", "companion_profiles",
            "image_backend", "cloud_image_api_base", "cloud_image_api_key", "clear_cloud_image_key",
            "cloud_image_model", "cloud_image_size", "cloud_image_use_ref",
            "enable_composition_diversity", "character_daily_image_quotas", "character_weekly_comic_quotas",
        }
        if not isinstance(patch, dict) or set(patch) - allowed:
            raise ValueError("设置中包含不支持的字段")
        validate_map_settings({k: patch[k] for k in patch.keys() & MAP_DEFAULTS.keys()})
        clean_patch = dict(patch)
        if "tool_mount_mode" in clean_patch and clean_patch["tool_mount_mode"] not in ("slim", "all"):
            raise ValueError("工具挂载模式须为 slim 或 all")
        if "model_family" in clean_patch:
            fam = str(clean_patch["model_family"]).strip().lower()
            if fam not in {"anima", "sdxl"}:
                raise ValueError("模型类型须为 anima 或 sdxl")
            clean_patch["model_family"] = fam
        for bool_key in (
            *LIFE_DEFAULTS,
            "enable_comfy_render", "enable_ai_autonomy", "rain_to_indoor",
            "auto_fill_images", "prepare_images_with_plan",
            "cloud_image_use_ref", "enable_composition_diversity",
        ):
            if bool_key in clean_patch and not isinstance(clean_patch[bool_key], bool):
                raise ValueError(f"{bool_key} 须为布尔值")
        if "image_backend" in clean_patch:
            bk = str(clean_patch["image_backend"]).strip().lower()
            if bk not in {"comfy", "cloud"}:
                raise ValueError("生图后端须为 comfy 或 cloud")
            clean_patch["image_backend"] = bk
        if "cloud_image_api_base" in clean_patch:
            cb = str(clean_patch["cloud_image_api_base"] or "").strip().rstrip("/")
            if cb and not (cb.startswith("http://") or cb.startswith("https://")):
                raise ValueError("云端生图接口须以 http:// 或 https:// 开头")
            clean_patch["cloud_image_api_base"] = cb
        if clean_patch.pop("clear_cloud_image_key", False):
            clean_patch["cloud_image_api_key"] = ""
        elif "cloud_image_api_key" in clean_patch:
            if not isinstance(clean_patch["cloud_image_api_key"], str):
                raise ValueError("云端生图 API Key 须为字符串")
            if not clean_patch["cloud_image_api_key"].strip():
                clean_patch.pop("cloud_image_api_key")
            else:
                clean_patch["cloud_image_api_key"] = clean_patch["cloud_image_api_key"].strip()
        if "cloud_image_model" in clean_patch:
            cm = str(clean_patch["cloud_image_model"] or "").strip()
            clean_patch["cloud_image_model"] = cm[:64] or "gpt-image-1"
        if "cloud_image_size" in clean_patch:
            cs = str(clean_patch["cloud_image_size"] or "").strip()
            if cs not in {"1024x1024", "1024x1536", "1536x1024"}:
                raise ValueError("云端生图尺寸须为 1024x1024、1024x1536 或 1536x1024")
            clean_patch["cloud_image_size"] = cs
        if "character_daily_image_quotas" in clean_patch:
            dq = clean_patch["character_daily_image_quotas"]
            if not isinstance(dq, dict):
                raise ValueError("分角色每日配图张数须为对象")
            clean_patch["character_daily_image_quotas"] = {
                str(k).strip(): max(0, min(6, int(v))) for k, v in dq.items() if str(k).strip()
            }
        if "character_weekly_comic_quotas" in clean_patch:
            cq = clean_patch["character_weekly_comic_quotas"]
            if not isinstance(cq, dict):
                raise ValueError("分角色每周漫画额度须为对象")
            clean_patch["character_weekly_comic_quotas"] = {
                str(k).strip(): max(0, min(7, int(v))) for k, v in cq.items() if str(k).strip()
            }
        for time_key in ("image_window_start", "image_window_end"):
            if time_key in clean_patch:
                t_val = str(clean_patch[time_key]).strip()
                datetime.strptime(t_val, "%H:%M")
                clean_patch[time_key] = t_val
        if "companion_profiles" in clean_patch:
            existing_cp = self.get_panel_settings().get("companion_profiles")
            clean_patch["companion_profiles"] = self._normalize_companion_profiles(
                clean_patch["companion_profiles"],
                strict=True,
                fallback=existing_cp,
            )
        if "amap_web_key" in clean_patch and not isinstance(clean_patch["amap_web_key"], str):
            raise ValueError("地图 Key 须为字符串")
        if "radius_km" in clean_patch:
            radius = float(clean_patch["radius_km"])
            if not math.isfinite(radius) or not 0 < radius <= 50:
                raise ValueError("半径须大于 0 且不超过 50 公里")
        with self.storage._connect(immediate=True) as conn:
            self._merge_panel_settings(conn, clean_patch, initial)
        if "companion_profiles" in clean_patch and not initial:
            for cid, item in clean_patch["companion_profiles"].items():
                prof = self.get_or_create_profile(cid, display_name=item["name"])
                if prof.display_name != item["name"]:
                    prof.display_name = item["name"]
                    self.storage.save_profile(prof)
        return self.get_panel_settings()

    async def auto_import_map_by_address(
        self, address_or_city: str, radius_km: float = 4.0,
        amap_web_key: str | None = None, http_fn: HTTPFn | None = None,
    ) -> CityMap:
        """后台线程查询地图，成功后才替换现有地图。"""
        if amap_web_key is None:
            amap_web_key = self._private_panel_settings().get("amap_web_key", "")
        try:
            city_map = await asyncio.to_thread(
                auto_import_city_map, address_or_city, radius_km, amap_web_key, http_fn
            )
        except Exception:
            await self.notifier.report_error("geo_importer", "地图导入失败，请检查地址、网络或地图服务配置")
            raise
        return self.save_city_map(city_map)

    def upsert_poi(self, poi: dict[str, Any] | CityPOI | None = None,
                   set_home: bool = False, **fields: Any) -> CityPOI:
        """新增或局部修改地点，保留未提交的原字段。"""
        data = poi.to_dict() if isinstance(poi, CityPOI) else dict(poi or {})
        data.update(fields)
        set_home = bool(data.pop("set_home", set_home))
        with self._mutation_thread_lock:
            city_map = self.ensure_default_city_map()
            poi_id = str(data.get("poi_id") or uuid.uuid4().hex)
            previous = city_map.get_poi(poi_id)
            merged = previous.to_dict() if previous else {}
            merged.update(data, poi_id=poi_id)
            if not str(merged.get("name", "")).strip():
                raise ValueError("请填写地点名称")
            updated = CityPOI.from_dict(merged)
            if OWNER_POI_TAG not in updated.tags:
                updated.tags.append(OWNER_POI_TAG)
            if not all(math.isfinite(v) and 0 <= v <= 1000 for v in (updated.norm_x, updated.norm_y)):
                raise ValueError("地点坐标须在 0 到 1000 之间")
            if updated.category in {"bus_stop", "metro"}:
                updated.is_indoor = False
            if set_home or updated.category == "home":
                for item in city_map.pois:
                    if item.category == "home" and item.poi_id != poi_id:
                        item.category = "other"
                updated.category, updated.is_indoor = "home", True
                updated.open_hours = "00:00-24:00"
            city_map.pois = [updated if p.poi_id == poi_id else p for p in city_map.pois]
            if previous is None:
                city_map.pois.append(updated)
            self.save_city_map(city_map)
            return updated

    def set_home_poi(self, poi_id: str) -> CityPOI:
        """将已有地点设为唯一住宅。"""
        with self._mutation_thread_lock:
            if self.ensure_default_city_map().get_poi(poi_id) is None:
                raise ValueError("地点不存在")
            return self.upsert_poi(poi_id=poi_id, set_home=True)

    def delete_poi(self, poi_id: str) -> bool:
        """删除地点，必要时补上住宅兜底。"""
        with self._mutation_thread_lock:
            city_map = self.ensure_default_city_map()
            exists = city_map.get_poi(poi_id) is not None
            city_map.pois = [p for p in city_map.pois if p.poi_id != poi_id]
            self.save_city_map(city_map)
            return exists

    async def import_map_from_screenshot(
        self,
        vision_llm_fn: VisionLLMFn,
        image_paths: list[str],
        city_name: str,
        center_lat: float,
        center_lon: float,
        map_width_km: float = 6.0,
    ) -> CityMap:
        try:
            city_map = await import_gaode_screenshot(
                vision_llm_fn=vision_llm_fn,
                image_paths=image_paths,
                city_name=city_name,
                center_lat=center_lat,
                center_lon=center_lon,
                map_width_km=map_width_km,
            )
            self.storage.save_city_map(city_map)
            return city_map
        except Exception as exc:
            await self.notifier.report_error("map_importer", f"高德截图导入失败: {exc}")
            raise

    def save_city_map(self, city_map: CityMap, *, owner_edit: bool = False) -> CityMap:
        with self._mutation_thread_lock:
            if owner_edit:
                previous = self.storage.load_city_map()
                for poi in city_map.pois:
                    old = previous.get_poi(poi.poi_id) if previous else None
                    if poi != old and OWNER_POI_TAG not in poi.tags:
                        poi.tags.append(OWNER_POI_TAG)
            city_map = ensure_home_poi(city_map)
            self.storage.save_city_map(city_map)
        return city_map

    def ensure_default_city_map(
        self, city_name: str = "上海", center_lat: float = 31.2304, center_lon: float = 121.4737
    ) -> CityMap:
        existing = self.storage.load_city_map()
        if existing:
            return existing
        starter = CityMap(
            city_name=city_name,
            center_lat=center_lat,
            center_lon=center_lon,
            map_width_km=6.0,
            source="starter_template",
            pois=[
                CityPOI(
                    poi_id="home",
                    name="小窝",
                    category="home",
                    norm_x=500,
                    norm_y=500,
                    open_hours="00:00-24:00",
                    is_indoor=True,
                    scene_anchor_en="cozy desk by window, warm table lamp, soft throw blanket",
                    note="默认起点住宅（请尽快通过高德截图导入替换）",
                ),
                CityPOI(
                    poi_id="nearby_cafe",
                    name="街角咖啡馆",
                    category="cafe",
                    norm_x=610,
                    norm_y=460,
                    open_hours="08:30-21:30",
                    is_indoor=True,
                    scene_anchor_en="quiet corner cafe, wooden counter, warm ambient lights",
                ),
                CityPOI(
                    poi_id="city_park",
                    name="林荫公园",
                    category="park",
                    norm_x=380,
                    norm_y=420,
                    open_hours="06:00-22:00",
                    is_indoor=False,
                    scene_anchor_en="shady park bench under trees, dappled afternoon sunlight",
                ),
            ],
        )
        self.storage.save_city_map(starter)
        return starter

    def get_daily_shops(self, target_date: str) -> list[DailyShop]:
        """持久化当天小店（自动混合约 50% 真实世界真店 + 50% AI 烟火随机店），保证重启和多角色访问时地点一致。"""
        with self.storage._connect() as conn:
            row = conn.execute("SELECT shops FROM daily_shops WHERE date=?", (target_date,)).fetchone()
            if row:
                return [DailyShop(**item) for item in json.loads(row["shops"])]
        city_map = self.ensure_default_city_map()
        amap_web_key = str(self._private_panel_settings().get("amap_web_key", self.storage.get_setting("amap_web_key")) or "")
        with self.storage._connect(immediate=True) as conn:
            row = conn.execute("SELECT shops FROM daily_shops WHERE date = ?", (target_date,)).fetchone()
            if row:
                return [DailyShop(**item) for item in json.loads(row["shops"])]
            shops = generate_daily_shops(city_map, target_date)
            if shops:
                try:
                    from .realworld_bridge import blend_realworld_and_ai_shops
                    shops = blend_realworld_and_ai_shops(
                        conn, city_map, target_date, shops,
                        amap_web_key=amap_web_key, real_ratio=0.5,
                    )
                except Exception as exc:
                    logger.debug("realworld shop blend skipped: %s", exc)
            conn.execute("INSERT INTO daily_shops (date, shops) VALUES (?, ?)",
                         (target_date, json.dumps([shop.to_dict() for shop in shops], ensure_ascii=False)))
            return shops

    def sync_realworld_place_to_map(self, place: dict[str, Any]) -> dict[str, Any]:
        """将「真实世界」板块地点投影并同步到主地图 POI 列表（仅按稳定 poi_id 去重，不误覆盖异地同名点）。"""
        from .models import CityPOI
        from .realworld_bridge import sync_place_to_main_poi
        if not isinstance(place, dict) or not str(place.get("name") or "").strip():
            raise ValueError("需要包含有效名称的真实世界地点")
        city_map = self.ensure_default_city_map()
        poi_dict = sync_place_to_main_poi(city_map, place)
        poi = CityPOI.from_dict(poi_dict)
        replaced = False
        for idx, existing in enumerate(city_map.pois):
            if existing.poi_id == poi.poi_id:
                city_map.pois[idx] = poi
                replaced = True
                break
        if not replaced:
            city_map.pois.append(poi)
        self.storage.save_city_map(city_map)
        return poi.to_dict()

    def _is_home_poi_id(self, poi_id: str) -> bool:
        pid = str(poi_id or "").strip()
        if not pid:
            return False
        if pid == "home":
            return True
        try:
            city_map = self.storage.load_city_map()
            if city_map:
                if getattr(city_map, "home_poi_id", "") == pid:
                    return True
                poi = city_map.get_poi(pid) if hasattr(city_map, "get_poi") else None
                if poi is not None and getattr(poi, "category", "") == "home":
                    return True
                if any(p.poi_id == pid and getattr(p, "category", "") == "home"
                       for p in (getattr(city_map, "pois", None) or ())):
                    return True
        except Exception:
            pass
        return False

    def get_character_ootd(
        self, character_id: str, curr: datetime | None = None, *,
        active=None, weather=None, mutate: bool = False,
    ) -> dict[str, Any]:
        """获取角色今日穿搭（含四槽位配饰与 ComfyUI 提示词信息）。"""
        from .wardrobe import ensure_starter_wardrobe, list_wardrobe, select_daily_ootd

        now_dt = curr or now_in_tz(self.tz_name)
        day_str = now_dt.strftime("%Y-%m-%d")
        prof = self.storage.load_profile(character_id)
        ptext = str(getattr(prof, "persona_summary", "") or getattr(prof, "display_name", "") or "")
        raw_temp = getattr(weather, "temp_c", None) if weather else None
        temp_c = 20.0 if raw_temp is None else float(raw_temp)
        weather_rain = bool(
            weather and (
                getattr(weather, "severity", "") == "rain"
                or any(w in str(getattr(weather, "condition", "")) for w in ("雨", "雷暴"))
            )
        )
        occasion = "casual"
        if active is not None:
            pid = str(getattr(active, "poi_id", "") or "")
            act = str(getattr(active, "activity", "") or "")
            bkind = str(getattr(active, "block_kind", "") or "")
            if self._is_home_poi_id(pid) or bkind == "home":
                occasion = "home"
            elif getattr(active, "job_id", "") or bkind in {"work", "job"}:
                occasion = "work"
            elif any(k in act for k in ("运动", "跑步", "健身", "瑜伽")):
                occasion = "sport"
        if not mutate:
            with self.storage._connect(immediate=False) as conn:
                try:
                    w = list_wardrobe(conn, character_id, day_str)
                    return w.get("ootd") or {}
                except Exception as exc:
                    logger.debug("read-only ootd lookup failed for %s: %s", character_id, exc)
                    return {}
        with self.storage._connect(immediate=True) as conn:
            ensure_starter_wardrobe(conn, character_id, ptext)
            calendar = calendar_for(day_str)
            if calendar["festival"]:
                accessory = calendar["popups"][0]
                from .wardrobe import acquire_wardrobe_item
                acquire_wardrobe_item(conn, character_id, "limited_" + day_str[5:], "accessory",
                    dict(name=accessory["accessory"], slot="handheld", prompt_en={
                        "草编小提篮":"woven flower basket","针织围巾":"knitted scarf",
                        "透明吸管杯":"clear tumbler","手持小风扇":"portable fan",
                        "牛皮纸袋":"kraft bag","帆布书袋":"canvas book bag",
                        "毛线手套":"knitted mittens","保温提盒":"insulated lunch bag"
                    }[accessory["accessory"]]))
            return select_daily_ootd(
                conn, character_id, target_date=day_str,
                temp_c=temp_c, weather_rain=weather_rain,
                occasion=occasion, persona_text=ptext,
            )

    def get_comfy_outfit_for_block(self, character_id: str, block: dict[str, Any]) -> tuple[str, str]:
        """为 ComfyUI 出图提供清洗后的纯服饰/配饰英文提示词与缓存签名。"""
        try:
            from .wardrobe import compose_comfy_outfit_prompt
            start_raw = str(block.get("start_at") or "")
            curr = parse_iso_dt(start_raw, self.tz_name) if start_raw else now_in_tz(self.tz_name)
            weather = self.storage.load_weather(curr.strftime("%Y-%m-%d"))
            ootd = self.get_character_ootd(character_id, curr, active=None, weather=weather, mutate=False)
            return compose_comfy_outfit_prompt(ootd)
        except Exception:
            return "", ""

    def city_map_for_date(self, target_date: str, *, shops=None) -> CityMap:
        """将每日小店加入临时地图，供规划和通勤校验使用。"""
        city_map = self.ensure_default_city_map()
        daily_map = CityMap.from_dict(city_map.to_dict())
        if shops is None:
            shops = self.get_daily_shops(target_date)
        daily_map.pois.extend(shop.to_poi() for shop in shops)
        if city_map.pois:
            for i, stall in enumerate(calendar_for(target_date)["popups"]):
                anchor = city_map.pois[i % len(city_map.pois)]
                daily_map.pois.append(DailyShop(
                    f"daily_shop_popup_{target_date}_{i}", target_date, stall["name"], "food_street",
                    anchor.poi_id, min(1000, anchor.norm_x+6), min(1000, anchor.norm_y+6),
                    note=stall["item"] + " · " + stall["accessory"]).to_poi())
        return daily_map

    def _persist_script_pois(self, city_map: CityMap, initial_ids: set[str]) -> None:
        """将新地点合并到当前地图，保留生成期间用户的地图修改。"""
        added = [poi for poi in city_map.pois if poi.poi_id not in initial_ids]
        if not added:
            return
        saved_map = self.ensure_default_city_map()
        fresh = [poi for poi in added if saved_map.get_poi(poi.poi_id) is None]
        if fresh:
            saved_map.pois.extend(fresh)
            self.save_city_map(saved_map)

    # --- Weather ---
    async def refresh_weather(
        self, target_date: str | None = None, calibrate: bool = False
    ) -> WeatherSnapshot:
        city_map = self.ensure_default_city_map()
        d_str = target_date or now_in_tz(self.tz_name).strftime("%Y-%m-%d")
        prev = self.storage.load_weather(d_str)
        try:
            fresh = await asyncio.to_thread(
                fetch_open_meteo_forecast,
                city_map.center_lat,
                city_map.center_lon,
                d_str,
                self.tz_name,
            )
            if calibrate and detect_weather_shift(prev, fresh):
                fresh.weather_changed = True
            self.storage.save_weather(fresh)
            return fresh
        except Exception as exc:
            await self.notifier.report_error("weather", f"天气拉取失败({d_str}): {exc}")
            if prev is not None:
                return prev
            fallback = WeatherSnapshot(
                date=d_str,
                condition="多云",
                severity="cloudy",
                temp_min_c=16.0,
                temp_max_c=23.0,
                precip_prob_max=10,
                fetched_at=now_in_tz(self.tz_name).isoformat(),
            )
            self.storage.save_weather(fallback)
            return fallback

    # --- Character profile ---
    async def init_character_profile(
        self,
        character_id: str,
        display_name: str,
        persona_summary: str,
        llm_fn: TextLLMFn | None = None,
    ) -> CharacterProfile:
        profile = await bootstrap_character_profile(
            character_id=character_id,
            display_name=display_name,
            persona_summary=persona_summary,
            llm_fn=llm_fn,
            tz_name=self.tz_name,
        )
        self.storage.save_profile(profile)
        return profile

    def get_or_create_profile(
        self, character_id: str, display_name: str = "", persona_summary: str = ""
    ) -> CharacterProfile:
        prof = self.storage.load_profile(character_id)
        if prof:
            return prof
        prof = CharacterProfile(
            character_id=character_id,
            display_name=display_name or character_id,
            persona_summary=persona_summary or "真实感城市生活伙伴",
        )
        self.storage.save_profile(prof)
        return prof

    # --- Planning & joint meetup ---
    from .plan_budget import exclusive_plans

    @exclusive_plans
    async def plan_for_date(
        self,
        character_ids: list[str],
        target_date: str | None = None,
        llm_fn: TextLLMFn | None = None,
        allow_auto_review: bool = True,
        primary_poster: str = "",
        prepare_images: bool | None = None,
        run_autonomy: bool | None = None,
        progress: Callable[[str, str], None] | None = None,
        review_only: bool = False,
    ) -> dict[str, Any]:
        if review_only and (len(character_ids) != 1 or not allow_auto_review or llm_fn is None):
            raise ValueError("重审需要指定一位伙伴和模型")
        rewritten = False
        from .plan_budget import PlanBudget
        from .planner import DraftUnavailable
        budget = PlanBudget()
        report = progress or (lambda cid, stage: None)
        issues = {}

        def failed(cid, stage, exc):
            reason = "超时" if isinstance(exc, TimeoutError) else type(exc).__name__
            if stage == "审阅" and isinstance(exc, ValueError):
                reason = "模型未返回有效审阅结果"
            issues[cid] = {"stage": stage, "reason": reason}
            logger.warning("CityLife plan %s %s %s %s", d_str, cid, stage, type(exc).__name__)

        curr_now = now_in_tz(self.tz_name)
        d_str = target_date or curr_now.strftime("%Y-%m-%d")
        today_refresh = d_str == curr_now.date().isoformat()
        preserved = {}
        autonomy_results: dict[str, Any] = {}
        should_run_autonomy = llm_fn is not None if run_autonomy is None else bool(run_autonomy)
        if should_run_autonomy and self.get_panel_settings().get("enable_ai_autonomy", True):
            for cid in character_ids:
                try:
                    if today_refresh and self.storage.load_plan(cid,d_str):
                        continue
                    report(cid, "生活巡检")
                    autonomy_results[cid] = await self.run_autonomous_life_tick(
                        cid, llm_fn=budget.bind(cid, "巡检", llm_fn), now=curr_now,
                    )
                except Exception as exc:
                    logger.warning("CityLife 每日自主巡检失败 (%s): %s", cid, exc)
                    autonomy_results[cid] = {"ok": False, "acted": False, "reason": "自主巡检失败"}
        city_map = self.city_map_for_date(d_str)
        initial_poi_ids = {poi.poi_id for poi in city_map.pois}
        report("", "天气")
        weather = await self.refresh_weather(d_str, calibrate=False)
        plans: dict[str, DailyPlan] = {}
        all_warnings: dict[str, list[str]] = {}

        occasions = festival_settings(self.storage.get_setting("festival_calendar", {}))
        festival_hint = festival_context(d_str, occasions)
        seasonal = calendar_for(d_str, include_festivals=occasions["enabled"] and occasions["builtins"])
        mood_hints: dict[str, dict[str, Any]] = {}
        for cid in character_ids:
            stage = "准备"
            report(cid, stage)
            try:
                prof = self.get_or_create_profile(cid)
                memories = self.memory.retrieve_memories(cid, limit_per_category=2)
                visit_history = self.memory.planning_visit_history(cid, d_str)
                mood_ctx = await asyncio.to_thread(self._fetch_emotion_mood_hint, cid)
                mood_hints[cid] = mood_ctx
                career_summary = self._career_summary(cid, d_str) + "\n可选灵感：" + seasonal["hint"]
                daily_hint = self._daily_life_hint(cid, curr_now)
                if daily_hint:
                    career_summary = f"{career_summary}\n\n{daily_hint}"
                try:
                    from . import takeout_market
                    tm_summary = takeout_market.prompt_summary(self, cid, d_str)
                    if tm_summary:
                        career_summary = f"{career_summary}\n\n【近期真实餐饮与市集心愿】\n{tm_summary}"
                except Exception:
                    pass
                if llm_fn is not None and not review_only:
                    from .day_ideas import next_plan_hint
                    idea_hint = next_plan_hint(self,cid,curr_now,d_str)
                    if idea_hint:
                        career_summary += "\n" + idea_hint
                if today_refresh:
                    current, active, _ = self.get_current_block(cid,curr_now)
                    if current:
                        edge = active.end_at if active else curr_now.isoformat()
                        career_summary += f"\n今日刷新，仅重新安排 {edge} 之后的空闲时段，保留既有约定。"
                draft_map = replace(city_map, pois=list(city_map.pois))
                stage = "生成"
                report(cid, stage)
                if review_only:
                    plan = self.storage.load_plan(cid, d_str)
                    if not plan or plan.locked or not plan.review_feedback.startswith("待审"):
                        raise ValueError("没有可重审的草稿")
                    warns = []
                else:
                    with self._mutation_thread_lock:
                        had_existing = self.storage.load_plan(cid, d_str) is not None
                        key = f"plan_refresh:{cid}:{d_str}"
                        seed_offset = 0
                        if had_existing:
                            seed_offset = int(self.storage.get_setting(key) or 0) + 1
                            self.storage.set_setting(key, seed_offset)
                    plan, warns = await generate_daily_plan(
                        profile=prof,
                        city_map=draft_map,
                        weather=weather,
                        target_date=d_str,
                        memories=memories,
                        visit_history=visit_history,
                        llm_fn=budget.bind(cid, "生成", llm_fn),
                        keep_existing_on_failure=had_existing and llm_fn is not None,
                        seed_offset=seed_offset,
                        tz_name=self.tz_name,
                        mood_context=mood_ctx,
                        career_summary=career_summary, festival_hint=festival_hint,
                    )
                used_local = "模型未返回有效剧本，已采用本地安排" in warns
                if used_local:
                    issues[cid] = {"stage": "生成", "reason": "已采用本地安排"}
                    plan.locked = False
                    plan.review_feedback = "待审 · 已采用本地安排"
                if allow_auto_review and llm_fn is not None and not used_local:
                    stage = "审阅"
                    report(cid, stage)
                    try:
                        plan, rewritten, _ = await review_and_maybe_rewrite_plan(
                            plan=plan,
                            profile=prof,
                            city_map=city_map,
                            strict_review=progress is not None,
                            weather=weather,
                            memories=memories,
                            visit_history=visit_history,
                            llm_fn=budget.bind(cid, "审阅", llm_fn),
                            max_reject_rounds=self.max_reject_rounds,
                            tz_name=self.tz_name,
                            mood_context=mood_ctx,
                            career_summary=career_summary, festival_hint=festival_hint,
                        )
                    except Exception as exc:
                        failed(cid, stage, exc)
                        plan.locked = False
                        plan.review_feedback = "待审 · " + issues[cid]["reason"]
                        warns.append(plan.review_feedback)
                        rewritten = False
                    if not rewritten:
                        city_map = draft_map
                else:
                    city_map = draft_map
                plans[cid] = plan
                all_warnings[cid] = warns
            except Exception as exc:
                if progress is None and not isinstance(exc, DraftUnavailable):
                    raise
                failed(cid, stage, exc)
                if isinstance(exc, DraftUnavailable):
                    issues[cid]["reason"] = "模型未返回有效剧本，已保留原安排"


        with self._mutation_thread_lock:
            commit_time = now_in_tz(self.tz_name)
            if today_refresh and d_str != commit_time.date().isoformat():
                raise ValueError("已跨日，保留昨日剧本，请刷新面板")
            self._persist_script_pois(city_map, initial_poi_ids)
            for cid, plan in list(plans.items()):
                try:
                    if not review_only or rewritten:
                        self._plan_commitments(plan, self.get_or_create_profile(cid), city_map)
                except Exception as exc:
                    if progress is None:
                        raise
                    failed(cid, "日程安排", exc)
                    del plans[cid]
            existing = {cid:self.storage.load_plan(cid,d_str) for cid in plans} if d_str==commit_time.date().isoformat() else {}
            meetup = None if any(existing.values()) else schedule_joint_meetup(
                plans=plans,
                city_map=city_map,
                weather=weather,
                target_date=d_str,
                primary_poster=primary_poster or character_ids[0],
                tz_name=self.tz_name,
            )
            if meetup:
                self.storage.save_meetup(meetup)
            for cid, plan in list(plans.items()):
                report(cid, "保存")
                try:
                    old = existing.get(cid)
                    if old and old.blocks:
                        from .refresh_today import preserve
                        boundary, protected = preserve(self,old,plan,commit_time,city_map)
                        preserved[cid]=boundary.isoformat()
                        if not review_only or rewritten:
                            self._prepare_life_plan(plan,commit_time,protected=protected)
                    elif not review_only or rewritten:
                        self._prepare_life_plan(plan)
                    self.storage.save_plan(plan)
                except Exception as exc:
                    if progress is None:
                        raise
                    failed(cid, "保存", exc)
                    del plans[cid]
                    continue
                if not review_only or rewritten:
                    try:
                        self.comfy.invalidate_after(cid, plan.date, preserved.get(cid,f"{plan.date}T00:00:00"))
                    except Exception as exc:
                        logger.warning("CityLife cache %s %s", cid, type(exc).__name__)

        rendered_images = 0
        first_image_error: str | None = None
        settings = self.get_panel_settings()
        master_on = bool(settings.get("enable_comfy_render", False))
        should_prepare = master_on and (
            bool(prepare_images)
            if prepare_images is not None
            else bool(settings.get("prepare_images_with_plan", False))
        )
        if should_prepare:
            render_settings = (
                {**settings, "auto_fill_images": True}
                if prepare_images is True
                else settings
            )
            w_desc = weather.summary_text()
            curr_naive = now_in_tz(self.tz_name).replace(tzinfo=None)
            for cid, plan in plans.items():
                try:
                    report(cid, "配图")
                    rendered_images += await asyncio.to_thread(
                        self.comfy.render_plan_blocks,
                        cid,
                        d_str,
                        [b.to_dict() for b in plan.blocks if cid not in preserved or
                         parse_iso_dt(b.start_at,self.tz_name)>=parse_iso_dt(preserved[cid],self.tz_name)],
                        w_desc,
                        settings=render_settings,
                        now_dt=curr_naive,
                        max_blocks=None,
                        mood_context=mood_hints.get(cid),
                    )
                except Exception as exc:
                    logger.warning("CityLife 配图生成失败 (%s): %s", cid, exc)
                    warning = f"配图生成暂未完成：{exc}"
                    all_warnings[cid].append(warning)
                    if first_image_error is None:
                        first_image_error = warning

        return {
            "issues": issues,
            "model_timings": budget.stats,
            "date": d_str,
            "weather": weather.to_dict(),
            "plans": {cid: p.to_dict() for cid, p in plans.items()},
            "meetup": meetup.to_dict() if meetup else None,
            "warnings": all_warnings,
            "rendered_images": rendered_images,
            **({"image_error": first_image_error} if first_image_error is not None else {}),
            "autonomy": autonomy_results,
            "preserved_until": preserved,
        }

    def get_sleep_state(
        self, character_id: str, now: datetime | None = None, *, active_block: PlanBlock | None = None
    ) -> dict[str, Any]:
        """Compute explicit sleeping / nap / awake state respecting profile wake_hour & sleep_hour."""
        curr = now or now_in_tz(self.tz_name)
        prof = self.storage.load_profile(character_id)
        wake_h = max(5, min(12, int(getattr(prof, "wake_hour", 7) or 7)))
        sleep_h = max(19, min(24, int(getattr(prof, "sleep_hour", 23) or 23)))
        wake_at = f"{wake_h:02d}:00"
        bedtime = "23:59" if sleep_h >= 24 else f"{sleep_h:02d}:30"
        blk = active_block
        if blk is None:
            _, blk, _ = self.get_current_block(character_id, now=curr)
        if blk is not None:
            act = str(getattr(blk, "activity", "") or "")
            if any(w in act for w in ("睡觉", "入睡", "熟睡", "就寝", "午休", "午睡", "打盹", "补觉")):
                is_nap = any(w in act for w in ("午休", "午睡", "打盹", "补觉"))
                nap_wake = wake_at
                if is_nap and getattr(blk, "end_at", ""):
                    try:
                        nap_wake = parse_iso_dt(blk.end_at, self.tz_name).strftime("%H:%M")
                    except Exception:
                        nap_wake = wake_at
                return {
                    "is_sleeping": True,
                    "phase": "nap" if is_nap else "night_sleep",
                    "label": "正在午休" if is_nap else "正在睡觉",
                    "detail": act or f"在卧室休息中（预计 {nap_wake} 醒来）",
                    "wake_at": nap_wake,
                    "bedtime": bedtime,
                }
            return {
                "is_sleeping": False,
                "phase": "awake",
                "label": "清醒中",
                "detail": act,
                "wake_at": wake_at,
                "bedtime": bedtime,
            }
        # No active block: check nighttime sleep window [sleep_h:30 .. 24:00) U [00:00 .. wake_h:00)
        night_sleep = (
            curr.hour < wake_h
            or (sleep_h < 24 and (curr.hour > sleep_h or (curr.hour == sleep_h and curr.minute >= 30)))
        )
        if night_sleep:
            return {
                "is_sleeping": True,
                "phase": "night_sleep",
                "label": "正在睡觉",
                "detail": f"在卧室熟睡中，预计 {wake_at} 左右起床",
                "wake_at": wake_at,
                "bedtime": bedtime,
            }
        return {
            "is_sleeping": False,
            "phase": "awake",
            "label": "清醒中",
            "detail": "",
            "wake_at": wake_at,
            "bedtime": bedtime,
        }

    def is_character_sleeping(self, character_id: str, now: datetime | None = None) -> bool:
        return bool(self.get_sleep_state(character_id, now=now).get("is_sleeping"))

    def get_current_block(
        self, character_id: str, now: datetime | None = None
    ) -> tuple[DailyPlan | None, PlanBlock | None, PlanBlock | None]:
        curr = now or now_in_tz(self.tz_name)
        d_str = curr.strftime("%Y-%m-%d")
        plan = self.storage.load_plan(character_id, d_str)
        if not plan or not plan.blocks:
            return plan, None, None
        active_blk: PlanBlock | None = None
        next_blk: PlanBlock | None = None
        for blk in plan.blocks:
            if blk.status in {"cancelled", "completed"}:
                continue
            b_start = parse_iso_dt(blk.start_at, self.tz_name)
            b_end = parse_iso_dt(blk.end_at, self.tz_name)
            if b_start <= curr < b_end:
                active_blk = blk
            elif b_start > curr and next_blk is None:
                next_blk = blk
        return plan, active_blk, next_blk

    def sync_active_block_emotion(self, character_id: str, now: datetime | None = None) -> bool:
        """同步当前白天的休闲日程，成功后记录时段以防重复推送。"""
        curr = self._career_now(now)
        if not self.emotion_engine_url.startswith(("http://", "https://")) or not 7 <= curr.hour < 23:
            return False
        key = f"emo_block_last:{character_id}"
        with self._mutation_thread_lock:
            if character_id in self._emotion_blocks_pending:
                return False
            _, active, _ = self.get_current_block(character_id, now=curr)
            if (
                not active or active.status not in {"active", "planned", "modified"}
                or active.block_kind != "leisure"
                or any(word in active.activity for word in ("入睡", "睡觉"))
                or self.storage.get_setting(key) == active.block_id
            ):
                return False
            self._emotion_blocks_pending.add(character_id)

        try:
            activity = active.activity
            mood_text = f"{active.mood} {activity}"
            event_type = "日常休闲"
            reason = activity.strip() or f"在{active.poi_name}歇了会儿"
            if active.meetup_id or any(word in activity for word in ("撞见", "偶遇", "碰面")):
                event_type = "同城碰面"
                reason = f"在{active.poi_name}和伙伴碰了面"
                changes = [("social_drive", "up", "mid"), ("valence", "up", "low")]
            elif self._is_home_poi_id(active.poi_id) or any(word in activity for word in ("午休", "小窝", "休息", "补觉")):
                changes = [("calmness", "up", "low"), ("energy", "up", "low")]
            elif any(word in mood_text for word in ("疲惫", "忙碌", "奔波")):
                changes = [("energy", "down", "low"), ("calmness", "up", "low")]
            elif any(word in mood_text for word in ("平静", "惬意", "安稳", "放松", "满足", "慵懒")):
                changes = [("calmness", "up", "low"), ("valence", "up", "low")]
            elif any(word in mood_text for word in ("开心", "愉悦", "明快", "轻快", "好奇", "舒展", "惊喜")):
                changes = [("valence", "up", "low"), ("social_drive", "up", "low")]
            else:
                changes = [("valence", "up", "low")]
            deltas = [{"axis": axis, "dir": direction, "tier": tier} for axis, direction, tier in changes]
            sent = self._push_emotion_life_event(character_id, event_type, reason[:40], deltas, activity[:120])
            if sent:
                self.storage.set_setting(key, active.block_id)
            return sent
        finally:
            with self._mutation_thread_lock:
                self._emotion_blocks_pending.discard(character_id)

    def extra_encounter(self, cid: str, now: datetime) -> bool:
        """Add a free local detail to a future leisure block, once per day."""
        from .digital import legacy_leisure
        day = now.date().isoformat()
        with self._mutation_thread_lock:
            if (not self.get_panel_settings().get("enable_ai_autonomy", True)
                    or self.storage.get_setting(f"unexpected_event_day:{cid}") != day
                    or self.storage.get_setting(f"extra_day:{cid}") == day):
                return False
            first = self.storage.get_setting(f"unexpected_at:{cid}", 0)
            if not first or now.timestamp()-first < 3*3600:
                return False
            plan = self.storage.load_plan(cid, day)
            if not plan or not check_replan_allowed(plan,self.max_daily_replans)[0]:
                return False
            if any(b.meetup_note == "日常小插曲" for b in plan.blocks):
                return False
            for b in self._unexpected_event_slots(plan, now):
                start=parse_iso_dt(b.start_at,self.tz_name)
                end=parse_iso_dt(b.end_at,self.tz_name)
                if (start <= now or end-start < timedelta(minutes=15)
                        or end.hour >= 23 or end.date()!=now.date()
                        or b.status=="modified" or b.meetup_note or b.free_time or not legacy_leisure(b,start)
                        or any(w in b.activity for w in ("生病","养病","照顾","会议","练习","复习"))):
                    continue
                ideas=("发现一道奇妙的光影，试着画下它的轮廓","听见一段熟悉的旋律，哼了几句",
                       "发现一张旧照片，想起当时的小事","灵光一闪，记下一个短篇故事的开头",
                       "看到一朵形状奇特的云，给它起了名字","随手折了只纸船，写下今天的小愿望")
                detail=ideas[(now.toordinal()+sum(map(ord,cid)))%len(ideas)]
                b.activity += "。"+detail
                b.meetup_note="日常小插曲"
                b.status="modified"
                plan.replan_count+=1
                plan.replan_reasons.append("日常小插曲："+detail)
                self.storage.save_plan(plan)
                self.storage.set_setting(f"extra_day:{cid}",day)
                self.comfy.invalidate_after(cid,day,now.isoformat())
                return True
            return False

    def _unexpected_event_slots(
        self, plan: DailyPlan, curr: datetime,
    ) -> list[PlanBlock]:
        """只选尚未结束且不与固定安排重叠的空闲时段。"""
        def times(block: PlanBlock) -> tuple[datetime, datetime]:
            return (
                parse_iso_dt(block.start_at, self.tz_name),
                parse_iso_dt(block.end_at, self.tz_name),
            )

        protected = [
            times(block) for block in plan.blocks
            if (block.block_kind in COMMITMENT_BLOCK_KINDS or block.meetup_id or block.job_id) and block.status != "cancelled"
        ]
        slots = []
        for block in plan.blocks:
            if block.status in {"completed", "cancelled"} or (block.block_kind in COMMITMENT_BLOCK_KINDS or block.meetup_id or block.job_id):
                continue
            start, end = times(block)
            if end > curr and not any(start < finish and end > begin for begin, finish in protected):
                slots.append(block)
        return sorted(slots, key=lambda block: parse_iso_dt(block.start_at, self.tz_name))

    async def _suggest_unexpected_event(
        self, plan: DailyPlan, slots: list[PlanBlock], city_map: CityMap,
        llm_fn: TextLLMFn | None,
    ) -> dict[str, Any]:
        """在写锁之外收集角色近况并请求事件提案。"""
        if llm_fn is None:
            return {}
        profile = self.get_or_create_profile(plan.character_id)
        weather = self.storage.load_weather(plan.date)
        wallet = self.storage.get_wallet(plan.character_id)
        context = {
            "character": profile.display_name, "persona": profile.persona_summary,
            "pois": [{"poi_id": poi.poi_id, "poi_name": poi.name, "indoor": poi.is_indoor}
                     for poi in city_map.pois],
            "remaining": [{"start": block.start_at, "end": block.end_at,
                           "poi": block.poi_name, "activity": block.activity} for block in slots],
            "weather": weather.summary_text() if weather else "暂无天气信息",
            "balance": wallet["balance"],
        }
        prompt = (
            "为角色提议一次自然的小插曲，只能使用地图中的现有地点及剩余空闲时段。"
            "只输出 JSON，字段为 should_happen（布尔值）、poi_id、poi_name、"
            "new_activity、reason、wallet_delta（数字，限 -35 到 80）。\n"
            + json.dumps(context, ensure_ascii=False)
        )
        try:
            return await self._career_llm_json(llm_fn, prompt) or {}
        except Exception as exc:
            logger.warning("CityLife 突发事件提案失败 (%s): %s", plan.character_id, exc)
            return {}

    def _unexpected_event_plan(
        self, character_id: str, date: str, curr: datetime, force: bool,
    ) -> tuple[DailyPlan | None, list[PlanBlock], str]:
        """生成提案前和提交前使用同一套检查。"""
        plan = self.storage.load_plan(character_id, date)
        if plan is None:
            return None, [], "今日尚未生成剧本"
        if not force:
            if not self.get_panel_settings().get("enable_ai_autonomy", True):
                return None, [], "AI自主决策未开启"
            if self.storage.get_setting(f"unexpected_event_day:{character_id}") == date:
                return None, [], "今日突发事件已处理"
        allowed, reason = check_replan_allowed(plan, max_replans=self.max_daily_replans)
        if not allowed:
            return None, [], reason
        slots = self._unexpected_event_slots(plan, curr)
        if not slots:
            return None, [], "剩余时段均为工作或行程安排，无法插入突发事件"
        return plan, slots, ""

    async def trigger_unexpected_event(
        self, character_id: str, llm_fn: TextLLMFn | None = None,
        now: datetime | None = None, force: bool = False,
    ) -> dict[str, Any]:
        """在当天的空闲时段安排突发事件，并同步账本与记忆。"""
        curr = parse_iso_dt(now.isoformat(), self.tz_name) if now else now_in_tz(self.tz_name)
        date = curr.date().isoformat()
        plan, slots, reason = self._unexpected_event_plan(character_id, date, curr, force)
        if plan is None:
            return {"triggered": False, "reason": reason}
        city_map = self.city_map_for_date(date)
        proposal = await self._suggest_unexpected_event(plan, slots, city_map, llm_fn)

        result = await asyncio.to_thread(
            self._apply_unexpected_event, character_id, date, curr, force, proposal,
        )
        if result.get("triggered"):
            reason = str(result.get("reason") or "")
            if result.get("wallet_delta", 0) < 0:
                event_type = "突发状况"
                emotion_reason = f"路上突发：{reason}"[:40]
                deltas = [{"axis": "calmness", "dir": "down", "tier": "low"},
                          {"axis": "social_drive", "dir": "up", "tier": "low"}]
            else:
                event_type = "路上惊喜"
                emotion_reason = f"路上小惊喜：{reason}"[:40]
                deltas = [{"axis": "valence", "dir": "up", "tier": "low"},
                          {"axis": "social_drive", "dir": "up", "tier": "low"}]
            await asyncio.to_thread(
                self._push_emotion_life_event, character_id, event_type,
                emotion_reason, deltas, "", False, reason[:160],
            )
        return result

    def _apply_unexpected_event(
        self, character_id: str, date: str, curr: datetime, force: bool,
        proposal: dict[str, Any],
    ) -> dict[str, Any]:
        with self._mutation_thread_lock:
            return self._apply_unexpected_event_unlocked(character_id, date, curr, force, proposal)

    def _apply_unexpected_event_unlocked(
        self, character_id: str, date: str, curr: datetime, force: bool,
        proposal: dict[str, Any],
    ) -> dict[str, Any]:
        plan, slots, reason = self._unexpected_event_plan(character_id, date, curr, force)
        if plan is None:
            return {"triggered": False, "reason": reason}
        day_key = f"unexpected_event_day:{character_id}"
        if proposal.get("should_happen") is False:
            if not force:
                self.storage.set_setting(f"unexpected_at:{character_id}", curr.timestamp())
                self.storage.set_setting(day_key, date)
                return {"triggered": False, "reason": "今日暂无特别突发状况"}
            proposal = {}

        city_map = self.city_map_for_date(date)
        slot = slots[0]
        target = city_map.get_poi(str(proposal.get("poi_id") or ""))
        target = target or city_map.find_poi_by_name(str(proposal.get("poi_name") or ""))
        if target is None:
            current_poi = city_map.get_poi(slot.poi_id)
            candidates = [poi for poi in city_map.pois if poi.category not in TRANSIT_CATEGORIES]
            if not candidates:
                return {"triggered": False, "reason": "地图上暂无适合突发事件的地点"}
            target = min(candidates, key=lambda poi: (
                poi.poi_id == slot.poi_id, not poi.is_indoor, poi.category == "home",
                math.hypot(poi.norm_x - current_poi.norm_x, poi.norm_y - current_poi.norm_y)
                if current_poi else 0.0,
            ))
        activity = proposal.get("new_activity")
        reason = proposal.get("reason")
        activity = (activity.strip() if isinstance(activity, str) else "") or "赴朋友临时发来的见面邀约"
        reason = (reason.strip() if isinstance(reason, str) else "") or "朋友刚好路过，临时约见"
        amount = proposal.get("wallet_delta")
        delta = 0.0
        if type(amount) in (int, float) and amount == amount:
            delta = round(max(-35.0, min(80.0, amount)), 2)
        return self._save_unexpected_event(plan, slot, target, curr, activity, reason, delta)

    def _save_unexpected_event(
        self, plan: DailyPlan, slot: PlanBlock, target: CityPOI, curr: datetime,
        activity: str, reason: str, delta: float,
    ) -> dict[str, Any]:
        """复用原时段，限制交通校验后的事件结束时间，并保留固定安排原值。"""
        cid, date = plan.character_id, plan.date
        if slot not in self._unexpected_event_slots(plan, curr):
            return {"triggered": False, "reason": "时段已被占用"}
        original = plan.to_dict()
        plan = DailyPlan.from_dict(original)
        slot_end = parse_iso_dt(slot.end_at, self.tz_name)
        index = plan.blocks.index(slot)
        protected = {i: block for i, block in enumerate(plan.blocks)
                     if (block.block_kind in COMMITMENT_BLOCK_KINDS or block.meetup_id or block.job_id)}
        # 交通和预算校验会就地更新时段，因此传入固定安排的副本。
        for i, block in protected.items():
            plan.blocks[i] = replace(block)
        event = replace(
            slot, poi_id=target.poi_id, poi_name=target.name, is_indoor=target.is_indoor,
            activity=activity, scene_hint_en=target.scene_anchor_en, meetup_id=None,
            meetup_note=reason, status="modified",
        )
        started = parse_iso_dt(slot.start_at, self.tz_name) < curr
        plan.blocks[index] = event
        if started:
            # 保留已发生的活动，并让新时段使用独立的结算编号。
            event.block_id = f"b_event_{uuid.uuid4().hex[:12]}"
            plan.blocks.insert(index, replace(slot, end_at=curr.isoformat(), status="completed"))
        event.start_at = max(
            parse_iso_dt(slot.start_at, self.tz_name), curr + timedelta(seconds=1),
        ).isoformat()
        self._prepare_life_plan(plan, curr)
        for i, block in protected.items():
            plan.blocks[i + int(started and i > index)] = block
        if (event.status != "modified" or event.poi_id != target.poi_id
                or parse_iso_dt(event.start_at, self.tz_name) >= slot_end):
            return {"triggered": False, "reason": "空闲时段无法满足突发事件的交通或预算要求"}
        if parse_iso_dt(event.end_at, self.tz_name) > slot_end:
            event.end_at = slot.end_at
        plan.replan_count += 1
        plan.replan_reasons.append(reason)
        stamp = curr.isoformat()
        with self.storage._connect(immediate=True) as conn:
            live = conn.execute("SELECT payload_json FROM daily_plans WHERE character_id=? AND date=?",
                                (cid, date)).fetchone()
            if not live or DailyPlan.from_dict(json.loads(live[0])).to_dict() != original:
                return {"triggered": False, "reason": "日程已更新，请重新安排"}
            if events.find_event(conn, cid, date, target, activity):
                return {"triggered": False, "reason": "今日突发事件已处理"}
            continuous = events.on_unexpected_event(conn, cid, date, stamp, target, activity, reason, delta)
            self.storage.save_plan(plan, transaction=conn)
            if abs(delta) >= 0.01:
                self.storage.transact(
                    cid, delta, "unexpected_event", f"unexpected:{cid}:{date}:{continuous['id']}",
                    note=reason, at=stamp, allow_negative=True, transaction=conn,
                )
            self.memory.record_long_term_memory(
                character_id=cid, category="experience", event_type="unexpected_event",
                poi_id=target.poi_id, summary=f"中途突发事件（{reason}）：改去{target.name}{activity}",
                dedup_key=f"unexpected_{date}_{target.poi_id}", transaction=conn,
            )
            until = max(curr.timestamp(), parse_iso_dt(event.end_at, self.tz_name).timestamp())
            self.storage.set_setting(f"unexpected_at:{cid}", until, transaction=conn)
            self.storage.set_setting(f"unexpected_event_day:{cid}", date, transaction=conn)
        self.comfy.invalidate_after(cid, date, curr.isoformat())
        self.run_pre_meetup_checks(now=curr)
        return {
            "triggered": True, "reason": reason, "poi_id": target.poi_id, "poi_name": target.name,
            "new_activity": activity, "wallet_delta": delta, "plan": plan.to_dict(),
            "continuous_event": continuous,
        }

    def auto_adapt_weather_shift(
        self, character_id: str, now: datetime | None = None
    ) -> tuple[bool, str]:
        """将当天未完成的室外安排改至室内，并同步受影响的同城约定。"""
        curr = parse_iso_dt(now.isoformat(), self.tz_name) if now else now_in_tz(self.tz_name)
        with self._mutation_thread_lock:
            date = curr.strftime("%Y-%m-%d")
            weather = self.storage.load_weather(date)
            plan = self.storage.load_plan(character_id, date)
            if not weather or not plan:
                return False, "今日天气或行程尚未准备好"
            ok, message, updated, affected = adapt_plan_to_weather(
                plan, self.get_or_create_profile(character_id), self.city_map_for_date(date),
                weather, curr, self.max_daily_replans, self.tz_name,
            )
            if not ok:
                return False, message
            self._prepare_life_plan(updated, curr)
            self.storage.save_plan(updated)
            self.comfy.invalidate_after(character_id, updated.date, curr.isoformat())
            for meetup in self.storage.list_meetups_for_date(date):
                if meetup.meetup_id not in affected:
                    continue
                note = f"天气转为{weather.condition}，原定在{meetup.poi_name}的碰面改天再约，今天各自在室内歇歇。"
                meetup.status = "cancelled"
                meetup.cancel_reason = note
                self.storage.save_meetup(meetup)
                for cid in meetup.participants:
                    partner = self.storage.load_plan(cid, date)
                    if not partner:
                        continue
                    for block in partner.blocks:
                        if block.meetup_id == meetup.meetup_id and block.status not in {"completed", "cancelled"}:
                            block.meetup_id = None
                            block.meetup_note = note
                            block.activity = f"在{block.poi_name}自在安排，原来的碰面改天再约"
                    self.storage.save_plan(partner)
                    self.comfy.invalidate_after(cid, partner.date, curr.isoformat())
        self._push_emotion_life_event(
            character_id, "天气改排", "下雨啦，户外行程改在室内歇歇",
            [{"axis": "valence", "dir": "down", "tier": "low"},
             {"axis": "calmness", "dir": "down", "tier": "low"}],
        )
        return True, message

    def _tool_context(self, character_id, settings):
        """随现有状态传送开关和角色标记，远程实例无需再请求面板或游戏数据。"""
        from . import tavern, trpg, voice_hub

        flags = {key: settings[key] for key in (
            "tool_mount_mode", "enable_owner_observation", "enable_ai_autonomy",
        )}
        try:
            flags.update(voice_hub.tool_context(self))
            with self.storage._connect() as conn:
                flags["trpg_active"] = trpg.has_active_session(conn, character_id)
                flags["tavern_pending"] = tavern.has_pending_invite(conn, character_id)
        except Exception:
            logger.debug("跳过本轮跑团与酒馆工具状态")
        return flags

    def get_structured_widget_state(
        self, character_id: str, now: datetime | None = None
    ) -> dict[str, Any]:
        """统一小窗和聊天使用的状态；缺数据时仍提供稳定的四块结构。"""
        curr = parse_iso_dt(now.isoformat(), self.tz_name) if now else now_in_tz(self.tz_name)
        self.settle_plan(character_id, curr, simulate=False)
        with self._mutation_thread_lock:
            self.refresh_block_statuses(character_id, curr)
            plan, active, next_block = self.get_current_block(character_id, now=curr)
            snap = self.storage.load_weather(curr.strftime("%Y-%m-%d"))
            weather = snap.to_dict() if snap else {}
            hour = next((h for h in snap.hourly if h.get("hour") == curr.hour), {}) if snap else {}
            condition = hour.get("condition", snap.condition if snap else "天气待更新")
            severity = hour.get("severity", snap.severity if snap else "unknown")
            weather.update({
                "condition": condition, "severity": severity,
                "temp_c": hour.get("temp_c"),
                "temp_min_c": snap.temp_min_c if snap else None,
                "temp_max_c": snap.temp_max_c if snap else None,
                "has_rain": (severity == "rain" or any(x in condition for x in ("雨", "雷暴"))) if snap else None,
                "precip_prob": hour.get("precip_prob", snap.precip_prob_max if snap else None),
            })
            memories = self.memory.retrieve_memories(character_id, limit_per_category=5)
            notes = [b.meetup_note for b in (plan.blocks if plan else []) if b.meetup_note]
            for meetup in self.storage.list_meetups_for_date(curr.strftime("%Y-%m-%d")):
                if character_id in meetup.participants:
                    notes.append(meetup.cancel_reason or meetup.description)
            profile = self.storage.load_profile(character_id)
            panel_cfg = self.get_panel_settings()
            cp_map = panel_cfg.get("companion_profiles") or {}
            today_str = curr.strftime("%Y-%m-%d")
            shops = self.get_daily_shops(today_str)
            city_map = self.city_map_for_date(today_str, shops=shops)
            assets = self._owned_asset_names(character_id)
            modes = effective_modes_for_assets(self.get_transport_modes(), assets)

            def _resolve_display_poi(poi_id: str, poi_name: str, job_id: str = "") -> tuple[str, str]:
                pid = str(poi_id or "")
                pname = str(poi_name or "")
                if pid.startswith("workplace:"):
                    wp_id, wp_name = resolve_workplace_poi(city_map, job_id or pid, pname)
                    label = wp_name if (not pname or wp_name == pname) else f"{wp_name}（{pname}）"
                    return wp_id, label
                return pid, pname

            companion_ids = list(dict.fromkeys(["hajimi", "dafeiyu", "gpt", "mang", character_id]))
            companions = []
            for comp_id in companion_ids:
                comp_prof = profile if comp_id == character_id else self.storage.load_profile(comp_id)
                df_comp = self.DEFAULT_COMPANION_PROFILES.get(comp_id, {"name": comp_id, "sprite": "coo_pet"})
                comp_name = (cp_map.get(comp_id) or {}).get("name") or (comp_prof.display_name if comp_prof else df_comp["name"])
                comp_plan, comp_active, comp_next = (
                    (plan, active, next_block) if comp_id == character_id
                    else self.get_current_block(comp_id, now=curr)
                )
                blocks = comp_plan.blocks if comp_plan else []
                following = parse_iso_dt(comp_next.start_at, self.tz_name).strftime("%H:%M") if comp_next else ""
                if comp_active:
                    phase, label = "active", comp_active.activity
                    c_pid, c_pname = _resolve_display_poi(comp_active.poi_id, comp_active.poi_name, comp_active.job_id)
                else:
                    if not comp_plan:
                        phase, label = "missing", "待生成今日剧本"
                    elif not blocks:
                        phase, label = "empty", "今日暂无安排"
                    elif comp_next:
                        started = any(b.status != "cancelled" and parse_iso_dt(b.start_at, self.tz_name) <= curr for b in blocks)
                        phase, label = ("between", f"行程间歇 · {following} 下一段") if started else ("upcoming", f"今日行程 {following} 开始")
                    elif all(b.status == "cancelled" for b in blocks):
                        phase, label = "cancelled", "今日行程已取消"
                    else:
                        phase, label = "finished", "今日行程已结束"
                    c_pid, c_pname = "home", "小窝（" + label + "）"
                companions.append({
                    "character_id": comp_id,
                    "display_name": comp_name,
                    "sprite": (cp_map.get(comp_id) or {}).get("sprite", df_comp["sprite"]),
                    "poi_id": c_pid,
                    "poi_name": c_pname,
                    "activity": label,
                    "mood": comp_active.mood if comp_active else "悠闲",
                    "has_plan": comp_plan is not None,
                    "plan_phase": phase,
                    "next_start": following,
                    "is_current": comp_id == character_id,
                })
            tomorrow_str = (curr + timedelta(days=1)).strftime("%Y-%m-%d")
            tomorrow_plan = self.storage.load_plan(character_id, tomorrow_str)
            tomorrow_notes = [
                m.description for m in self.storage.list_meetups_for_date(tomorrow_str)
                if character_id in m.participants
            ]
            route = None
            if active and plan:
                blocks_list = plan.blocks
                idx = next((i for i, b in enumerate(blocks_list) if b.block_id == active.block_id), -1)
                raw_from = blocks_list[idx - 1].poi_id if idx > 0 else "home"
                raw_from_name = blocks_list[idx - 1].poi_name if idx > 0 else ""
                raw_from_job = blocks_list[idx - 1].job_id if idx > 0 else ""
                from_poi_id, _ = _resolve_display_poi(raw_from, raw_from_name, raw_from_job)
                to_poi_id, _ = _resolve_display_poi(active.poi_id, active.poi_name, active.job_id)
                mode_names = {m.mode_id: m.name for m in modes}
                if active.transport_mode or from_poi_id != to_poi_id:
                    route = {
                        "from_poi_id": from_poi_id,
                        "to_poi_id": to_poi_id,
                        "transport_id": active.transport_mode or "walk",
                        "transport_name": mode_names.get(active.transport_mode, active.transport_mode or "步行"),
                        "minutes": int(active.travel_minutes),
                        "cost": float(active.travel_cost),
                        "transit_stops": list(active.transit_stops),
                    }
            today_images = manifest_image_map(self.data_dir, today_str, character_id)
            tomorrow_images = manifest_image_map(self.data_dir, tomorrow_str, character_id)

            def _with_image(block_dict: dict[str, Any] | None, date_val: str, img_map: dict[str, str]) -> dict[str, Any] | None:
                if not isinstance(block_dict, dict):
                    return block_dict
                out = dict(block_dict)
                r_pid, r_pname = _resolve_display_poi(
                    str(out.get("poi_id") or ""),
                    str(out.get("poi_name") or ""),
                    str(out.get("job_id") or ""),
                )
                out["poi_id"] = r_pid
                out["poi_name"] = r_pname
                fname = img_map.get(str(out.get("block_id") or ""))
                out["image_url"] = (
                    f"/media?date={date_val}&character_id={character_id}&file={fname}"
                    if fname
                    else ""
                )
                return out

            today_blocks = [_with_image(b.to_dict(), today_str, today_images) for b in plan.blocks] if plan else []
            plan_dict = plan.to_dict() if plan else None
            if isinstance(plan_dict, dict):
                plan_dict["blocks"] = list(today_blocks)
            tomorrow_dict = tomorrow_plan.to_dict() if tomorrow_plan else None
            if isinstance(tomorrow_dict, dict):
                tomorrow_dict["blocks"] = [
                    _with_image(b, tomorrow_str, tomorrow_images)
                    for b in list(tomorrow_dict.get("blocks") or [])
                ]
            from .day_ideas import annotate
            annotate(self,character_id,curr,[(plan,today_blocks),(tomorrow_plan,(tomorrow_dict or {}).get("blocks",[]))])
            v230 = self._v230_runtime_bundle(character_id, curr, plan, active, snap,
                mutate=False, resources=(city_map, modes, profile))
            # Share only inside this request, after settlement, never across roles or ticks.
            daily = self._daily_life_snapshot(character_id, curr)
            social = self._social_snapshot(character_id, curr)
            economy = self.storage.wallet_snapshot(character_id)
            career = self.get_career_panel_state(character_id, curr, wallet=economy["wallet"])
            note = self._build_silent_context_note(character_id, curr, economy=economy, panel=career,
                context=(snap, plan, active, next_block, daily, v230))
            return {
                "owner_status": self.get_owner_status_at(curr),
                "daily_life": daily,
                "social": social,
                "wallet": economy["wallet"],
                "ledger_latest_id": economy["latest_id"],
                "career_state": career,
                "gifts": economy["gifts"],
                "transport_modes": [m.to_dict() for m in modes],
                "unlocked_transports": [m.to_dict() for m in effective_modes_for_assets([], assets)],
                "route": route,
                "ok": True, "character_id": character_id,
                "display_name": profile.display_name if profile else character_id,
                "context_note": note,
                "tool_context": self._tool_context(character_id, panel_cfg),
                "weather": weather,
                "daily_shops": [shop.to_dict() for shop in shops],
                "active_block": _with_image(active.to_dict(), today_str, today_images) if active else None,
                "sleep_state": (sleep_st := self.get_sleep_state(character_id, now=curr, active_block=active)),
                "is_sleeping": bool(sleep_st["is_sleeping"]),
                "next_block": _with_image(next_block.to_dict(), today_str, today_images) if next_block else None,
                "blocks": today_blocks,
                "plan": plan_dict,
                "tomorrow_date": tomorrow_str,
                "tomorrow_plan": tomorrow_dict,
                "tomorrow_meetup": "；".join(dict.fromkeys(tomorrow_notes)),
                "transit": v230["transit"],
                "trpg": v230["trpg"],
                "shops": v230["shops"],
                "ootd": v230.get("ootd"),
                "wardrobe": v230.get("wardrobe"),
                "calendar": calendar_for(today_str),
                "journal": self.storage.get_setting(f"journal:{character_id}:{today_str}"),
                "memories": memories,
                "companions": companions,
                "meetup_summary": "；".join(dict.fromkeys(notes)) or "今天各自慢慢逛，暂时没有新的同城约定。",
            }

    def _v230_runtime_bundle(
        self, character_id: str, curr: datetime, plan, active, weather, *, mutate: bool = False,
        resources=None,
    ) -> dict[str, Any]:
        """Compute v2.3.0 in-transit state, hidden TRPG checks (one-shot per block/trip), and promoted shops."""
        try:
            from .shop_registry import list_character_shops, record_shop_visit
            from .transit import compute_transit_state, roll_transit_incident
            from .trpg_check import (
                TRPGCheckEngine, default_traits_for, get_settlement, load_character_progress,
                public_trpg_summary, record_settlement, save_character_progress,
            )

            if resources is None or mutate:
                city_map = self.city_map_for_date(curr.strftime("%Y-%m-%d"))
                modes = self.character_modes(character_id)
                profile = self.storage.load_profile(character_id)
            else:
                city_map, modes, profile = resources
            persona_text = str(getattr(profile, "persona_summary", "") or getattr(profile, "display_name", "") or "")
            active_traits = default_traits_for(character_id, persona_text)

            transit_obj = compute_transit_state(plan.blocks, city_map, modes, curr) if plan and plan.blocks else None
            transit_dict = transit_obj.to_dict() if transit_obj else None

            if not mutate:
                with self.storage._connect(immediate=False) as conn:
                    prog = load_character_progress(conn, character_id)
                    if transit_obj and transit_dict is not None:
                        tkey = f"transit:{transit_obj.incident_id}"
                        already, cached_payload = get_settlement(conn, character_id, tkey)
                        if already and isinstance(cached_payload, dict) and cached_payload.get("trip_id"):
                            transit_dict["incident"] = cached_payload
                    shops = list_character_shops(conn, character_id)
                    trpg_view = public_trpg_summary(character_id, prog, active_traits)
                ootd = None
                wardrobe_view = None
                try:
                    from .wardrobe import ACCESSORY_CATALOG, OUTFIT_CATALOG, list_wardrobe
                    day_str = curr.strftime("%Y-%m-%d")
                    with self.storage._connect(immediate=False) as rconn:
                        w = list_wardrobe(rconn, character_id, day_str)
                    ootd = w.get("ootd") or None
                    wardrobe_view = {
                        **w,
                        "outfit_catalog": OUTFIT_CATALOG,
                        "accessory_catalog": ACCESSORY_CATALOG,
                    }
                except Exception:
                    ootd = None
                    wardrobe_view = None
                return {"transit": transit_dict, "trpg": trpg_view, "shops": shops, "ootd": ootd, "wardrobe": wardrobe_view}

            weather_rain = bool(
                weather and (
                    getattr(weather, "severity", "") == "rain"
                    or any(w in str(getattr(weather, "condition", "")) for w in ("雨", "雷暴"))
                )
            )
            online_peers: list[str] = []
            try:
                for peer in (p.to_dict() for p in self.storage.list_profiles()):
                    pid = str(peer.get("character_id") or "")
                    if pid and pid != character_id:
                        online_peers.append(str(peer.get("display_name") or pid))
            except Exception:
                online_peers = []

            ootd = None
            try:
                ootd = self.get_character_ootd(character_id, curr, active=active, weather=weather, mutate=True)
            except Exception:
                ootd = None
            rain_shield_bonus = -12 if (isinstance(ootd, dict) and ootd.get("rain_shield")) else 0
            pending_emotion_events: list[tuple[str, str, str, list[dict[str, str]], str]] = []
            with self._mutation_thread_lock:
                with self.storage._connect(immediate=True) as conn:
                    self.storage._ensure_wallet(conn, character_id, curr.isoformat())
                    wrow = conn.execute("SELECT balance FROM wallets WHERE character_id=?", (character_id,)).fetchone()
                    bal = float(wrow[0]) if wrow else 100.0
                    prog = load_character_progress(conn, character_id)
                    trpg_eng = TRPGCheckEngine(progress={character_id: prog})
                    dirty = False

                    # 1. Persistent one-shot road incident if currently in_transit
                    if transit_obj and transit_dict is not None:
                        tkey = f"transit:{transit_obj.incident_id}"
                        already, cached_payload = get_settlement(conn, character_id, tkey)
                        if already:
                            if isinstance(cached_payload, dict) and cached_payload.get("trip_id"):
                                transit_dict["incident"] = cached_payload
                        else:
                            inc = roll_transit_incident(
                                character_id,
                                transit_obj,
                                lambda cid, dom: trpg_eng.check(
                                    cid, dom, persona_text=persona_text, balance=bal,
                                    raw_penalty=14.0, today=curr.date(), traits=active_traits,
                                ),
                                weather_rain=weather_rain,
                                online_peers=online_peers or None,
                            )
                            record_settlement(conn, character_id, tkey, inc or {})
                            dirty = True
                            if inc:
                                transit_dict["incident"] = inc
                                road_key = f"road:{character_id}:{curr.date().isoformat()}"
                                row = conn.execute("SELECT value FROM meta WHERE key=?", (road_key,)).fetchone()
                                notes = json.loads(row[0]) if row else []
                                notes.append(inc.get("causal_text", ""))
                                conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)", (road_key,json.dumps(notes[-5:])))
                                if inc["cost_delta"] > 0:
                                    self.storage._post_wallet_entry(
                                        conn, character_id, -inc["cost_delta"], "trpg_transit",
                                        f"v230:{tkey}", curr.isoformat(), inc["causal_text"][:120],
                                    )
                                    bal = max(0.0, bal - inc["cost_delta"])
                                if inc.get("outcome", {}).get("tier") in {"crit_success", "crit_failure"}:
                                    pending_emotion_events.append((
                                        character_id, "trpg_transit", inc["tier"],
                                        inc["outcome"].get("emotion_deltas") or (
                                            [{"axis": "valence", "dir": "down", "tier": "mid"}]
                                            if inc["tier"] == "crit_failure"
                                            else [{"axis": "valence", "dir": "up", "tier": "mid"}]
                                        ),
                                        inc["causal_text"][:160],
                                    ))

                    # 2. Persistent one-shot block TRPG check + shop visit promotion (only when arrived at non-home POI)
                    if active and not transit_obj:
                        home_ids = {"home", str(getattr(city_map, "home_poi_id", "") or "")}
                        poi_obj = next((p for p in city_map.pois if p.poi_id == active.poi_id), None)
                        is_home = (
                            not active.poi_id
                            or str(active.poi_id) in home_ids
                            or (poi_obj is not None and getattr(poi_obj, "category", "") == "home")
                        )
                        if not is_home:
                            plan_day = str(getattr(plan, "date", "") or str(getattr(active, "start_at", ""))[:10] or curr.strftime("%Y-%m-%d"))
                            bkey = f"block:{plan_day}:{active.block_id}"
                            already, _ = get_settlement(conn, character_id, bkey)
                            if not already:
                                domain = (
                                    "work" if getattr(active, "job_id", "") or getattr(active, "block_kind", "") in {"work", "job"}
                                    else "rain" if weather_rain and not getattr(active, "is_indoor", True)
                                    else "food" if any(k in str(active.activity) for k in ("吃", "餐", "奶茶", "咖啡", "甜品", "夜宵"))
                                    else "explore"
                                )
                                outcome = trpg_eng.check(
                                    character_id, domain, persona_text=persona_text, balance=bal,
                                    difficulty=(rain_shield_bonus if domain == "rain" else 0),
                                    raw_penalty=18.0, today=curr.date(), traits=active_traits,
                                )
                                record_settlement(conn, character_id, bkey, outcome.to_public_dict())
                                dirty = True
                                if outcome.cost_delta > 0:
                                    self.storage._post_wallet_entry(
                                        conn, character_id, -outcome.cost_delta, "trpg_event",
                                        f"v230:{bkey}", curr.isoformat(), outcome.causal_text[:120],
                                    )
                                if outcome.tier in {"crit_success", "crit_failure"} and outcome.emotion_deltas:
                                    pending_emotion_events.append((
                                        character_id, "trpg_event", outcome.tier,
                                        outcome.emotion_deltas, outcome.causal_text[:160],
                                    ))
                                if poi_obj and getattr(poi_obj, "category", "") != "home":
                                    record_shop_visit(
                                        conn, character_id, poi_obj.poi_id, poi_obj.name,
                                        getattr(poi_obj, "category", "other"),
                                        float(getattr(poi_obj, "norm_x", 500)),
                                        float(getattr(poi_obj, "norm_y", 500)),
                                        getattr(poi_obj, "lat", None), getattr(poi_obj, "lon", None),
                                        crit_success=(outcome.tier == "crit_success"),
                                    )

                    if dirty:
                        save_character_progress(conn, character_id, prog)
                    shops = list_character_shops(conn, character_id)
                    trpg_view = public_trpg_summary(character_id, prog, active_traits)
            for cid, kind, tier, deltas, excerpt in pending_emotion_events:
                try:
                    self._push_emotion_life_event(cid, kind, tier, deltas, excerpt=excerpt)
                except Exception:
                    pass
            return {"transit": transit_dict, "trpg": trpg_view, "shops": shops, "ootd": ootd}
        except Exception as exc:
            logger.debug("v2.3.0 runtime bundle skipped: %s", exc)
            return {"transit": None, "trpg": None, "shops": [], "ootd": None}

    def _v230_context_note(self, character_id: str, curr: datetime, plan, active, weather, *, bundle=None) -> str:
        if bundle is None:
            bundle = self._v230_runtime_bundle(character_id, curr, plan, active, weather, mutate=False)
        parts: list[str] = []
        day = curr.date().isoformat()
        parts.append(calendar_for(day)["hint"])
        if curr.hour >= 22:
            card = self.storage.get_setting(f"journal:{character_id}:{day}") or {}
            if card.get("lines"):
                parts.append("睡前手账：" + "；".join(card["lines"])[:160])
        ootd = bundle.get("ootd")
        if isinstance(ootd, dict) and ootd.get("outfit_name"):
            acc = ootd.get("accessories") or []
            acc_names = [a.get("name") for a in (acc.values() if isinstance(acc,dict) else acc) if isinstance(a, dict) and a.get("name")]
            acc_txt = f"（搭配{'、'.join(acc_names)}）" if acc_names else ""
            parts.append(f"今日穿搭：{ootd['outfit_name']}{acc_txt}")
        tr = bundle.get("transit")
        if isinstance(tr, dict) and tr.get("in_transit"):
            line = f"正在路上：{tr['status_text']}"
            inc = tr.get("incident")
            if isinstance(inc, dict) and inc.get("causal_text"):
                line += f"（{inc['causal_text']}）"
            parts.append(line)
        trpg = bundle.get("trpg") or {}
        stories = trpg.get("recent_stories") or []
        if stories and stories[0].get("date") == curr.strftime("%Y-%m-%d"):
            parts.append(f"今日小插曲：{stories[0].get('causal_text', '')}")
        resident_shops = [s["name"] for s in (bundle.get("shops") or []) if s.get("tier") == "resident"][:2]
        if resident_shops:
            parts.append(f"常去熟客店：{'、'.join(resident_shops)}")
        return ("- " + "；".join(parts)) if parts else ""

    def build_silent_context_note(
        self, character_id: str, now: datetime | None = None
    ) -> str:
        """Build lightweight non-mandatory subconscious note for on_llm_request injection."""
        curr = self._career_now(now)
        self.settle_plan(character_id, curr, simulate=False)
        return self._build_silent_context_note(character_id, curr)

    def _build_silent_context_note(self, character_id: str, curr: datetime, *,
                                   economy=None, panel=None, context=None) -> str:
        d_str = curr.strftime("%Y-%m-%d")
        if context is None:
            weather = self.storage.load_weather(d_str)
            plan, active_blk, next_blk = self.get_current_block(character_id, now=curr)
            daily_hint = self._daily_life_hint(character_id, curr)
            bundle = None
        else:
            from .daily_life import format_hint
            weather, plan, active_blk, next_blk, daily, bundle = context
            daily_hint = format_hint(daily)

        lines = [
            "【生活近况便签（仅供自然参考，聊天时由你决定是否提起，切勿生硬报坐标或打卡）】",
            f"- 当前时间：{curr.strftime('%Y-%m-%d %H:%M')}（{['周一','周二','周三','周四','周五','周六','周日'][curr.weekday()]}）",
        ]
        lines.append("- " + self.get_owner_status_at(curr)["interaction_hint"])
        if daily_hint:
            lines.append(daily_hint)
        social_hint = self._social_context_note(character_id, curr)
        if social_hint:
            lines.append(social_hint)
        v230_hint = self._v230_context_note(character_id, curr, plan, active_blk, weather, bundle=bundle)
        if v230_hint:
            lines.append(v230_hint)
        try:
            from . import takeout_market, pc_autonomy
            tm_summary = takeout_market.prompt_summary(self, character_id, d_str)
            if tm_summary:
                for tm_line in tm_summary.splitlines()[:4]:
                    if tm_line.strip():
                        lines.append("- " + tm_line.strip())
            pc_summary = pc_autonomy.prompt_summary(self, character_id, d_str)
            if pc_summary:
                lines.append("- " + pc_summary)
        except Exception:
            pass
        if economy is None:
            economy = self.storage.wallet_snapshot(character_id)
        lines.append(f"- 钱包余额：{economy['wallet']['balance']:.2f} 元，消费可以量力而行")
        if panel is None:
            panel = self.get_career_panel_state(character_id, curr, wallet=economy["wallet"])
        for hint in panel["loan"]["hints"]:
            lines.append(f"- {hint}")
        career = panel["career"]
        decision = {"stay": "留任", "switch": "换岗", "focus_dream": "专注梦想"}.get(
            career["last_weekly_decision"],
        )
        occ = festival_settings(self.storage.get_setting("festival_calendar", {}))
        holiday_off = bool(occ.get("enabled", True) and occ.get("builtins", True) and occ.get("holiday_day_off", True))
        holiday_info = statutory_holiday_for(d_str) if holiday_off else None
        if holiday_info:
            lines.append(f"- 法定假期：今天是 {holiday_info['label']}，正常放假不用上班（待结周薪 {career['pending_weekly_wage']:.2f} 元）")
        elif curr.weekday() < 5:
            lines.append(f"- 工作日岗位：{career['job_name']}，待结周薪 {career['pending_weekly_wage']:.2f} 元")
        if decision:
            lines.append(f"- 上次周结选择：{decision}")
        lines.append(f"- 梦想「{career['dream_name']}」第 {career['dream_tier']} 级，"
                     f"累计练习 {career['effort']:g} 小时")
        practice = career.get("last_practice")
        if practice and practice["at"][:10] == curr.date().isoformat():
            lines.append("- 今天最近一次练习记录："+practice["text"])
        trip = panel["travel"]["active_trip"]
        if trip:
            mode = "火车" if trip["mode"] == "train" else "飞机"
            activity = {
                "traveling": f"乘{mode}前往{trip['destination_name']}",
                "visiting": f"正在游览{trip['attraction']}",
                "returning": f"从{trip['destination_name']}乘{mode}返程",
            }[trip["status"]]
            lines.append(f"- 旅行：{activity}，当地天气：{trip['local_weather']}")
        held_gifts = []
        overdue = False
        for gift in economy["gifts"]:
            if gift["status"] != "held":
                continue
            label = f"{gift['name']}（gift_id={gift['gift_id']}）"
            try:
                days = (curr - parse_iso_dt(gift.get("bought_at") or "", self.tz_name)).days
            except (TypeError, ValueError, OverflowError, AttributeError):
                days = 0
            if days >= 1:
                label += f"（已放 {days} 天）"
            overdue |= days >= 3
            held_gifts.append(label)
        if held_gifts:
            hint = "别忘了找机会送给主人" if overdue else "自然合适时可亲手送出"
            lines.append("- 准备送给老板的礼物：" + "、".join(held_gifts) + "，" + hint)
        if weather:
            lines.append(f"- 城市天气：{planning_weather(weather, hour=curr.hour)}")

        poi_id = ""
        sleep_st = self.get_sleep_state(character_id, now=curr, active_block=active_blk)
        if active_blk:
            poi_id = active_blk.poi_id
            lines.append(
                f"- 此刻所在：{active_blk.poi_name} | 正在做的事：{active_blk.activity}（心情：{active_blk.mood}）"
            )
            if active_blk.meetup_note:
                lines.append(f"- 同城动态：{active_blk.meetup_note}")
        elif sleep_st["is_sleeping"]:
            lines.append(f"- 此刻状态：{sleep_st['label']}（{sleep_st['detail']}）")
        elif plan and plan.blocks:
            lines.append(f"- 此刻状态：在家中自由活动或刚切入下一段安排")

        if next_blk:
            lines.append(f"- 接下来打算：{parse_iso_dt(next_blk.start_at, self.tz_name).strftime('%H:%M')} 左右去 {next_blk.poi_name}")

        memories = self.memory.retrieve_memories(character_id, poi_id=poi_id, limit_per_category=2)
        mem_bits: list[str] = []
        for cat_label, key in (("地点回忆", "location"), ("关系印象", "relation"), ("情绪痕迹", "mood")):
            for item in memories.get(key, []):
                mem_bits.append(f"[{cat_label}] {item['summary']}")
        if mem_bits:
            lines.append("- 相关过往记忆：" + "；".join(mem_bits[:4]))

        return "\n".join(lines)

    async def reject_tomorrow_plan(
        self,
        character_id: str,
        feedback: str,
        target_date: str | None = None,
        llm_fn: TextLLMFn | None = None,
    ) -> tuple[bool, str, DailyPlan | None]:
        d_str = target_date or (now_in_tz(self.tz_name) + timedelta(days=1)).strftime("%Y-%m-%d")
        key = (character_id, d_str)
        lock = self._reject_locks.setdefault(key, asyncio.Lock())
        async with lock:
            return await self._reject_tomorrow_plan_unlocked(character_id, feedback, d_str, llm_fn)

    async def _reject_tomorrow_plan_unlocked(
        self,
        character_id: str,
        feedback: str,
        target_date: str,
        llm_fn: TextLLMFn | None = None,
    ) -> tuple[bool, str, DailyPlan | None]:
        d_str = target_date
        plan = self.storage.load_plan(character_id, d_str)
        if not plan:
            return False, f"尚未生成 {d_str} 的剧本", None
        allowed, reason = (
            (False, "剧本已锁定，不能再驳回")
            if plan.locked
            else (
                (False, f"已达最大驳回次数（{self.max_reject_rounds} 轮）")
                if plan.reject_round >= self.max_reject_rounds
                else (True, "ok")
            )
        )
        if not allowed:
            plan.locked = True
            self._prepare_life_plan(plan)
            self.storage.save_plan(plan)
            return False, reason, plan

        prof = self.get_or_create_profile(character_id)
        city_map = self.city_map_for_date(d_str)
        initial_poi_ids = {poi.poi_id for poi in city_map.pois}
        weather = await self.refresh_weather(d_str)
        memories = self.memory.retrieve_memories(character_id, limit_per_category=2)
        visit_history = self.memory.planning_visit_history(character_id, d_str)
        mood_ctx = await asyncio.to_thread(self._fetch_emotion_mood_hint, character_id)
        new_plan, _ = await generate_daily_plan(
            profile=prof,
            city_map=city_map,
            weather=weather,
            target_date=d_str,
            memories=memories,
            visit_history=visit_history,
            llm_fn=llm_fn,
            feedback=feedback,
            reject_round=plan.reject_round + 1,
            tz_name=self.tz_name,
            mood_context=mood_ctx,
            career_summary=self._career_summary(character_id, d_str),
            festival_hint=festival_context(d_str, festival_settings(self.storage.get_setting("festival_calendar", {}))),
        )
        if new_plan.reject_round >= self.max_reject_rounds:
            new_plan.locked = True
        with self._mutation_thread_lock:
            self._persist_script_pois(city_map, initial_poi_ids)
            self._plan_commitments(new_plan, prof, city_map)
            self._prepare_life_plan(new_plan)
            self.storage.save_plan(new_plan)
        self.comfy.invalidate_after(character_id, d_str, f"{d_str}T00:00:00")
        return True, f"已按意见重排（第 {new_plan.reject_round}/{self.max_reject_rounds} 轮）", new_plan

    def adjust_today_from_chat(
        self,
        character_id: str,
        poi_name: str,
        new_activity: str,
        now: datetime | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        with self._mutation_thread_lock:
            return self._adjust_today_from_chat_unlocked(character_id, poi_name, new_activity, now)

    def _adjust_today_from_chat_unlocked(
        self,
        character_id: str,
        poi_name: str,
        new_activity: str,
        now: datetime | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        curr = now or now_in_tz(self.tz_name)
        d_str = curr.strftime("%Y-%m-%d")
        plan = self.storage.load_plan(character_id, d_str)
        if not plan:
            return False, "今日尚未生成剧本", {}
        city_map = self.city_map_for_date(d_str)
        poi = city_map.find_poi_by_name(poi_name)
        if not poi:
            available = "、".join(p.name for p in city_map.pois[:10])
            return False, f"地图里找不到地点『{poi_name}』，可选地点有：{available}", {}

        prof = self.get_or_create_profile(character_id)
        ok, msg, updated_plan, warnings = adjust_remaining_plan(
            plan=plan,
            profile=prof,
            city_map=city_map,
            target_poi=poi,
            new_activity=new_activity,
            now=curr,
            max_daily_replans=self.max_daily_replans,
            tz_name=self.tz_name,
        )
        if ok:
            self._prepare_life_plan(updated_plan, curr)
            self.storage.save_plan(updated_plan)
            self.memory.record_long_term_memory(
                character_id=character_id,
                category="relation",
                event_type="owner_interaction",
                poi_id=poi.poi_id,
                summary=f"聊天时应老板提议临时改去{poi.name}：{new_activity}",
                dedup_key=f"chat_adj_{d_str}_{poi.poi_id}",
            )
            # Trigger immediate precheck on today's meetups so partner side stays synced
            self.run_pre_meetup_checks(now=curr)
        return ok, msg, {"warnings": warnings, "plan": updated_plan.to_dict()}

    def run_pre_meetup_checks(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """Verify meetups starting within 15 minutes and update affected partner plans."""
        curr = now or now_in_tz(self.tz_name)
        d_str = curr.strftime("%Y-%m-%d")
        meetups = self.storage.list_meetups_for_date(d_str)
        results: list[dict[str, Any]] = []
        for meetup in meetups:
            plans = {
                cid: p
                for cid in meetup.participants
                if (p := self.storage.load_plan(cid, d_str)) is not None
            }
            updated, notes = precheck_meetup_before_start(
                meetup=meetup, plans_by_char=plans, now=curr, tz_name=self.tz_name
            )
            self.storage.save_meetup(updated)
            for p in plans.values():
                self.storage.save_plan(p)
            if notes:
                for cid, excuse in notes.items():
                    self.memory.record_long_term_memory(
                        character_id=cid,
                        category="relation",
                        event_type="meetup",
                        poi_id=updated.poi_id,
                        summary=f"同城偶遇变动：{excuse}",
                        dedup_key=f"meetup_change_{updated.meetup_id}_{cid}",
                    )
            results.append({"meetup": updated.to_dict(), "notes": notes})
        return results

    def run_backup(self) -> Path:
        return self.storage.backup_snapshot(self.backup_dir)
