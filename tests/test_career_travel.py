"""验证职业、贷款、梦想和长途旅行规则。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.career_travel import (
    BREAKTHROUGH_RATES, DREAM_TRACKS, JOB_CATALOG, TRAVEL_DESTINATIONS,
    BankLoan, CareerState, create_open_trip, create_trip, interview_probability,
    resolve_world_destination,
)
from core.client import EngineGateway
from core.engine import CityLifeEngine
from core.guards import validate_and_repair_plan
from core.models import (
    DEFAULT_DAILY_ALLOWANCE, HUB_CATEGORIES, TRANSIT_CATEGORIES,
    CharacterProfile, DailyPlan, PlanBlock, WeatherSnapshot,
)
from core.planner import schedule_travel_blocks
from core.comfy_bridge import ComfyLifeBridge
from core.server import CityLifeHTTPServer
from core.storage import CityLifeStorage
from astrbot_plugin_emotion_memory.core.engine import EmotionEngine
from astrbot_plugin_emotion_memory.core.server import EmotionHTTPServer


class CareerTravelTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.sqlite"
        self.storage = CityLifeStorage(self.path)
        self.monday = datetime.fromisoformat("2026-12-07T09:00:00+08:00")
        self.sunday = self.monday + timedelta(days=6, hours=11)

    def balance(self, character_id: str = "hajimi") -> float:
        """读取测试角色的钱包余额。"""
        return self.storage.get_economy(character_id)["wallet"]["balance"]

    def test_custom_jobs_and_interviews(self) -> None:
        state = CareerState(
            work_week="2026-12-07", worked_hours=8, pending_weekly_wage=192,
            last_shift_date="2026-12-07",
            custom_jobs={
                "street_artist": {"name": "街头画师", "hourly_rate": 2,
                                  "hours": 9, "weekly": False},
            },
        )
        rates = [interview_probability(rate) for rate in (20, 24, 35, 45, 55)]
        self.assertEqual(rates, sorted(set(rates), reverse=True))
        self.assertGreater(interview_probability(45, 80, 20), rates[3])
        gig = state.resolve_job("street_artist")
        self.assertEqual((gig.hourly_rate, gig.hours, gig.weekly), (10, 6, False))
        job = {"name": "灯塔维护员", "hourly_rate": 99, "hours": 3}
        refused, passed, interview = state.apply_for_job("lighthouse", 0.99, self.monday, job)
        self.assertFalse(passed)
        self.assertEqual(refused.job_id, "office")
        self.assertNotIn("lighthouse", refused.custom_jobs)
        self.assertIn("面试官", interview["reason"])
        hired, passed, interview = refused.apply_for_job("lighthouse", 0, self.monday, job)
        self.assertTrue(passed)
        self.assertEqual(hired.last_interview, interview)
        weekly = hired.resolve_job(hired.job_id)
        self.assertEqual((weekly.hourly_rate, weekly.hours, weekly.weekly), (55, 8, True))
        self.assertEqual((hired.worked_hours, hired.pending_weekly_wage), (8, 192))
        next_week, _, _ = hired.apply_for_job("lighthouse", 0, self.monday + timedelta(days=7))
        self.assertEqual((next_week.worked_hours, next_week.pending_weekly_wage), (0, 0))
        self.storage.save_career_state("hajimi", hired)
        self.assertEqual(self.storage.load_career_state("hajimi"), hired)
        before = self.balance()
        self.storage.record_career_shift(
            "hajimi", self.monday, self.monday + timedelta(hours=6), job_id="street_artist",
        )
        self.assertEqual(self.balance() - before, 60)
        tuesday = self.monday + timedelta(days=1)
        paid = self.storage.record_career_shift("hajimi", tuesday, tuesday + timedelta(hours=8))
        self.assertEqual(paid.pending_weekly_wage, 192 + 8 * 55)

    def test_custom_dream_persists_and_scales(self) -> None:
        state = CareerState(custom_dream_name="社区剧团导演", custom_dream_rate=1400)
        state = replace(state.switch_dream("custom"), dream_tier=3)
        self.storage.save_career_state("hajimi", state)
        restored = self.storage.load_career_state("hajimi")
        self.assertEqual(restored, state)
        self.assertEqual(restored.dream_info().name, "社区剧团导演")
        self.assertEqual(restored.dream_payout(), 2700)
        self.assertEqual(replace(restored, custom_dream_rate=10).dream_payout(), 750)

    def test_world_destinations_and_trip_storage(self) -> None:
        for query, lat, lon, country, code in (
            ("北京", 39.9042, 116.4074, "中国", "CN"),
            ("Oslo", 59.9139, 10.7522, "挪威", "no"),
            ("Reykjavik", 64.1466, -21.9426, "冰岛", "is"),
        ):
            with self.subTest(query=query):
                def http(url):
                    self.assertIn("nominatim.openstreetmap.org/search?", url)
                    self.assertIn("addressdetails=1", url)
                    return [{
                        "lat": str(lat), "lon": str(lon), "display_name": f"{query}, {country}",
                        "address": {"country": country, "country_code": code},
                    }]

                destination = resolve_world_destination(
                    query, 31.2304, 121.4737, http_fn=http,
                    weather_fn=lambda *_: "小雪 -6~1°C",
                )
                self.assertEqual(destination["name"], query)
                distance = destination["distance_km"]
                mode = "train" if code == "CN" else "flight"
                if mode == "train":
                    expected_hours = round(max(1.5, distance / 190 + 1), 2)
                else:
                    expected_hours = round(max(2, distance / 780 + 2.5), 2)
                    self.assertNotIn("train", destination["routes"])
                    with self.assertRaisesRegex(ValueError, "火车站仅限国内行程"):
                        create_open_trip("hajimi", destination, "train", self.monday)
                self.assertEqual(destination["routes"][mode]["real_hours"], expected_hours)
                trip = create_open_trip(
                    "hajimi", destination, mode, self.monday, companions=["gpt"],
                )
                self.assertEqual(trip.transit_hours, round(expected_hours / 3, 2))
                self.assertEqual(trip.destination_country, country)
                self.assertEqual(trip.local_weather, "小雪 -6~1°C")
                self.storage.save_travel_trip(trip)
                self.assertEqual(self.storage.load_travel_trip(trip.trip_id), trip)
                self.assertIn(trip, self.storage.list_travel_trips("gpt"))
        preset = resolve_world_destination("杭州", 31.2304, 121.4737)
        self.assertEqual(preset["destination_id"], "hangzhou")
        trip = create_open_trip("hajimi", TRAVEL_DESTINATIONS["hangzhou"], "train", self.monday)
        self.assertEqual(trip.destination_name, "杭州")
        self.assertEqual(trip.transit_hours, 2)

    def test_legacy_career_and_trip_rows(self) -> None:
        trip = create_trip("hajimi", "hangzhou", "train", self.monday)
        self.storage.save_travel_trip(trip)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(
                "INSERT INTO career_states VALUES (?, ?)",
                ("hajimi", json.dumps({"job_id": "office", "dream_track": "writer"})),
            )
            payload = json.loads(conn.execute(
                "SELECT data_json FROM travel_trips WHERE trip_id=?", (trip.trip_id,),
            ).fetchone()[0])
            del payload["destination_name"]
            del payload["destination_country"]
            conn.execute(
                "UPDATE travel_trips SET data_json=? WHERE trip_id=?",
                (json.dumps(payload, ensure_ascii=False), trip.trip_id),
            )
        self.assertEqual(self.storage.load_career_state("hajimi"), CareerState())
        self.assertEqual(self.storage.load_travel_trip(trip.trip_id), trip)
        self.assertEqual(self.storage.list_travel_trips("hajimi"), [trip])

    def test_job_and_dream_catalogs(self) -> None:
        weekly_rates = {
            "bookseller": 20, "barista": 22, "florist": 23, "office": 24,
            "vet_nurse": 26, "museum_guide": 27, "baker": 28, "chef_assist": 29,
            "media_editor": 31, "designer": 34, "programmer": 45,
        }
        self.assertEqual(
            {key: job.hourly_rate for key, job in JOB_CATALOG.items() if job.weekly},
            weekly_rates,
        )
        for key in weekly_rates:
            with self.subTest(job=key):
                job = JOB_CATALOG[key]
                self.assertEqual(job.hours, 8)
                self.assertTrue(job.activity_hint)
                self.assertTrue(job.scene_hint_en)
        self.assertEqual(
            {key: (job.hourly_rate, job.hours)
             for key, job in JOB_CATALOG.items() if not job.weekly},
            {"shop": (14, 3), "delivery": (16, 2), "market": (18, 4),
             "photo_assist": (21, 3), "street_busker": (22, 3), "tutor": (25, 2)},
        )
        self.assertEqual(
            {key: track.weekly_rate for key, track in DREAM_TRACKS.items()},
            {"writer": 380, "artisan": 420, "singer": 450, "illustrator": 460,
             "streamer": 480, "cafe_owner": 500, "idol": 520, "entrepreneur": 700},
        )
        self.assertEqual(BREAKTHROUGH_RATES, (0.55, 0.28, 0.12, 0.05))

    def test_destination_fares_and_transit(self) -> None:
        routes = {
            "jingdezhen": {"train": (120, 2)},
            "hangzhou": {"train": (260, 6)},
            "chengdu": {"train": (480, 12), "flight": (950, 3)},
            "harbin": {"train": (560, 18), "flight": (1400, 4.5)},
            "urumqi": {"train": (680, 21), "flight": (1850, 6)},
            "bangkok": {"flight": (1600, 4.5)},
            "tokyo": {"flight": (2400, 4)},
            "paris": {"flight": (4600, 13)},
            "new_york": {"flight": (6200, 24)},
        }
        self.assertEqual(
            {key: {mode: (route.cost, route.real_hours)
                   for mode, route in destination.routes.items()}
             for key, destination in TRAVEL_DESTINATIONS.items()},
            routes,
        )
        for key, modes in routes.items():
            for mode, (fare, hours) in modes.items():
                with self.subTest(destination=key, mode=mode):
                    trip = create_trip("hajimi", key, mode, self.monday)
                    self.assertEqual(trip.total_fare, fare * 2)
                    self.assertEqual(trip.transit_hours, round(hours / 3, 2))

    def test_travel_blocks_have_english_scenes_for_train_and_flight(self) -> None:
        city_map = CityLifeEngine(tempfile.mkdtemp(), enable_desktop_toast=False).ensure_default_city_map()
        for destination_id, mode in (("hangzhou", "train"), ("chengdu", "flight")):
            trip = create_trip("hajimi", destination_id, mode, self.monday, local_weather="大雨")
            day = datetime.fromisoformat(trip.departure_at).date()
            completed_day = datetime.fromisoformat(trip.completed_at).date()
            by_phase = {}
            while day <= completed_day:
                plan = DailyPlan("hajimi", day.isoformat(), "晴")
                for block in schedule_travel_blocks(plan, city_map, trip, "Asia/Shanghai"):
                    phase = block.block_id.rsplit(":", 1)[-1]
                    by_phase[phase] = block
                day += timedelta(days=1)
            for phase in ("outbound", "visit", "return"):
                self.assertTrue(by_phase[phase].scene_hint_en)
                self.assertTrue(by_phase[phase].scene_hint_en.isascii())
            self.assertTrue(by_phase["visit"].is_highlight)
            self.assertIn("rainy", by_phase["visit"].scene_hint_en)
            transit_tag = by_phase["outbound"].scene_hint_en
            self.assertIn("train" if mode == "train" else "airplane", transit_tag)

    def test_legacy_trip_dict_defaults_scene_hint(self) -> None:
        trip = create_trip("hajimi", "hangzhou", "train", self.monday)
        payload = trip.__dict__.copy()
        payload.pop("scene_hint_en", None)
        restored = type(trip)(**payload)
        self.assertEqual(restored.scene_hint_en, "")

    def test_comfy_travel_prompt_uses_local_weather_and_clean_fallback(self) -> None:
        bridge = object.__new__(ComfyLifeBridge)
        prompt = bridge._compose_prompt("hajimi", {
            "block_kind": "travel", "scene_hint_en": "coastal historic city",
            "activity": "游览海岸，当地天气：大雪",
        }, "晴朗", "sd15")
        self.assertIn("coastal historic city", prompt)
        self.assertIn("snowy sky", prompt)
        fallback = bridge._compose_prompt("hajimi", {
            "block_kind": "travel", "poi_name": "泉州", "activity": "当地天气：晴朗",
        }, "雨天", "sd15")
        self.assertIn("outdoor urban scenery", fallback)
        self.assertNotIn("泉州", fallback)
        self.assertNotIn("晴朗", fallback)

    def test_negative_wallet_and_bank_loan(self) -> None:
        self.assertFalse(self.storage.transact("hajimi", -150, "consumption", "food"))
        self.assertTrue(self.storage.transact(
            "hajimi", -150, "venture", "stake", allow_negative=True,
        ))
        self.assertEqual(self.balance(), -50)
        self.assertTrue(self.storage.transact("hajimi", 20, "allowance", "allowance"))
        self.assertEqual(self.balance(), -30)
        self.assertTrue(self.storage.transact_loan("hajimi", 200, "loan", self.monday))
        self.assertTrue(self.storage.transact_loan("hajimi", 200, "loan", self.monday))
        loan = self.storage.load_bank_loan("hajimi")
        self.assertEqual((loan.daily_rate, loan.credit_limit), (0.0005, 8000.0))
        tomorrow = self.monday + timedelta(days=1)
        accrued = loan.accrue_interest(tomorrow)
        self.assertEqual(accrued.debt, 200.1)
        self.assertEqual(accrued.accrue_interest(tomorrow), accrued)
        self.assertEqual(len(accrued.summary(-50, tomorrow)["hints"]), 2)
        with self.assertRaises(ValueError):
            loan.borrow(7800, tomorrow)
        self.assertFalse(self.storage.transact_loan(
            "hajimi", 201, "unaffordable", tomorrow, repay=True,
        ))
        self.assertEqual(self.storage.load_bank_loan("hajimi"), loan)
        self.assertTrue(self.storage.transact_loan(
            "hajimi", 100, "repay", tomorrow, repay=True,
        ))
        self.assertEqual(self.storage.load_bank_loan("hajimi").debt, 100.1)
        self.assertEqual(self.balance(), 70)

    def test_allowance_migration_is_one_time(self) -> None:
        legacy = self.path.with_name("legacy.sqlite")
        with sqlite3.connect(legacy) as conn:
            conn.execute(
                "CREATE TABLE wallets (character_id TEXT PRIMARY KEY, "
                "balance REAL NOT NULL DEFAULT 100, "
                "allowance_daily REAL NOT NULL DEFAULT 50, updated_at TEXT NOT NULL)"
            )
            conn.executemany(
                "INSERT INTO wallets VALUES (?,100,?,'')",
                (("old_default", 50), ("custom", 35)),
            )
        conn.close()
        storage = CityLifeStorage(legacy)
        for character_id, expected in (
            ("old_default", DEFAULT_DAILY_ALLOWANCE),
            ("new", DEFAULT_DAILY_ALLOWANCE),
            ("custom", 35),
        ):
            self.assertEqual(
                storage.get_economy(character_id)["wallet"]["allowance_daily"], expected,
            )
        storage.set_allowance("old_default", 50)
        reopened = CityLifeStorage(legacy)
        wallet = reopened.get_economy("old_default")["wallet"]
        self.assertEqual(wallet["allowance_daily"], 50)
        self.assertIs(reopened.get_setting("migrated_allowance_20"), True)

    def test_weekday_shift_and_atomic_weekly_stay(self) -> None:
        for day in range(5):
            start = self.monday + timedelta(days=day)
            end = start + timedelta(hours=8)
            state = self.storage.record_career_shift("hajimi", start, end)
            self.assertEqual(state.worked_hours, 8 * (day + 1))
            self.assertEqual(state.pending_weekly_wage, 192 * (day + 1))
            self.assertEqual(self.storage.record_career_shift("hajimi", start, end), state)
        self.assertEqual(self.balance(), 100)
        with self.assertRaises(ValueError):
            self.storage.record_career_shift(
                "hajimi", start + timedelta(days=1), end + timedelta(days=1),
            )
        self.assertIsNone(self.storage.settle_career_week(
            "hajimi", self.sunday - timedelta(minutes=1),
        ))

        def settle(_: int) -> CareerState | None:
            return self.storage.settle_career_week("hajimi", self.sunday)

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = [state for state in pool.map(settle, range(4)) if state is not None]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].last_weekly_decision, "stay")
        self.assertEqual(results[0].last_weekly_wage, 960)
        self.assertEqual(results[0].last_weekly_hours, 40)
        self.assertEqual(results[0].pending_weekly_wage, 0)
        self.assertEqual(self.balance(), 1060)

    def test_rollover_switch_repayment_and_part_time(self) -> None:
        state = replace(CareerState.for_character("hajimi"), fatigue=0.9)
        state, payout = state.record_shift(self.monday, self.monday + timedelta(hours=8))
        self.assertEqual(payout, 0)
        self.storage.save_career_state("hajimi", state)
        loan, _ = BankLoan().borrow(200, self.monday - timedelta(days=8))
        self.storage.save_bank_loan("hajimi", loan)
        rollover = self.monday + timedelta(days=7)
        result = self.storage.settle_career_week("hajimi", rollover)
        self.assertEqual(result.last_weekly_decision, "switch")
        self.assertEqual(result.job_id, "vet_nurse")
        self.assertEqual(result.last_weekly_repayment, 48)
        self.assertEqual(self.balance(), 244)
        self.assertEqual(
            self.storage.load_bank_loan("hajimi").debt,
            round(loan.accrue_interest(rollover).debt - 48, 2),
        )
        for _ in range(2):
            self.storage.record_career_shift(
                "hajimi", rollover, rollover + timedelta(hours=2), job_id="delivery",
            )
        self.assertEqual(self.balance(), 276)

    def test_dream_probability_and_real_wallet_results(self) -> None:
        state = CareerState.for_character("hajimi")
        self.assertEqual(state.dream_track, "singer")
        self.assertEqual(state.switch_dream("entrepreneur").dream_track, "entrepreneur")
        rates = [replace(state, dream_tier=tier).breakthrough_probability() for tier in range(5)]
        self.assertTrue(all(a > b for a, b in zip(rates, rates[1:])))
        self.assertGreater(state.practice(20).breakthrough_probability(100), rates[0])
        self.assertFalse(self.storage.attempt_career_dream("hajimi", 120, 0.99, "a", self.monday))
        self.assertEqual(self.balance(), -20)
        self.assertTrue(self.storage.attempt_career_dream("hajimi", 20, 0.1, "b", self.monday))
        self.assertTrue(self.storage.attempt_career_dream("hajimi", 20, 0.9, "b", self.monday))
        state = self.storage.load_career_state("hajimi")
        self.assertEqual(state.dream_tier, 1)
        self.assertLess(state.dream_payout(), replace(state, dream_tier=2).dream_payout())
        self.storage.save_career_state("hajimi", replace(state, ambition=0.9))
        result = self.storage.settle_career_week("hajimi", self.monday, manual=True)
        self.assertEqual(result.last_weekly_decision, "focus_dream")
        self.assertEqual(result.last_weekly_dream_payout, 450)
        self.assertEqual(self.balance(), 410)

    def test_travel_modes_transitions_and_group_storage(self) -> None:
        self.assertEqual(TRANSIT_CATEGORIES, {"metro", "bus_stop"})
        self.assertEqual(HUB_CATEGORIES, {"train_station", "airport"})
        train = create_trip("hajimi", "urumqi", "train", self.monday)
        domestic_flight = create_trip("hajimi", "urumqi", "flight", self.monday)
        self.assertEqual(train.transit_hours, 7)
        self.assertEqual(domestic_flight.transit_hours, 2)
        self.assertLess(train.total_fare, domestic_flight.total_fare)
        with self.assertRaises(ValueError):
            create_trip("hajimi", "tokyo", "train", self.monday)
        group = create_trip(
            "hajimi", "new_york", "airport", self.monday,
            companions=["gpt", "dafeiyu", "gpt"], visit_days=3,
        )
        self.assertEqual(group.transit_hours, 8)
        paris = create_trip("hajimi", "paris", "flight", self.monday)
        self.assertEqual(paris.transit_hours, round(13 / 3.0, 2))
        for hours, status in ((0, "traveling"), (8, "visiting"),
                              (80, "returning"), (88, "completed")):
            self.assertEqual(group.advance(self.monday + timedelta(hours=hours)).status, status)
        self.assertTrue(group.local_weather and group.attraction and group.souvenir)
        self.storage.save_travel_trip(train)
        self.storage.save_travel_trip(group)
        self.assertEqual(self.storage.load_travel_trip(group.trip_id), group)
        self.assertEqual(self.storage.list_travel_trips("gpt"), [group])
        self.assertCountEqual(self.storage.list_travel_trips("hajimi"), [group, train])
        self.storage.delete_travel_trip(group.trip_id)
        self.assertEqual(self.storage.list_travel_trips("gpt"), [])


def save_unexpected_event_plan(
    engine: CityLifeEngine, now: datetime, character_id: str = "gpt"
) -> DailyPlan:
    """准备含工作、空闲和旅行的剧本，当前时间在工作中。"""
    date = now.date().isoformat()
    home = next(poi for poi in engine.city_map_for_date(date).pois if poi.category == "home")
    blocks = [
        PlanBlock(
            kind, (now + timedelta(hours=start)).isoformat(),
            (now + timedelta(hours=end)).isoformat(),
            home.poi_id, home.name, home.is_indoor, kind, block_kind=kind,
        )
        for kind, start, end in (("work", -1, 1), ("leisure", 2, 3), ("travel", 3, 4))
    ]
    plan = DailyPlan(character_id, date, "晴", blocks)
    engine.storage.save_plan(plan)
    return plan


class CareerTravelEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.engine = CityLifeEngine(folder.name, enable_desktop_toast=False)
        self.storage = self.engine.storage
        self.monday = datetime.fromisoformat("2026-12-07T09:00:00+08:00")

    def test_planning_runs_autonomy_before_building_script(self) -> None:
        cid = "gpt"
        day = self.monday.date().isoformat()
        weather = WeatherSnapshot(day, "晴", "clear", 10, 20, 0)
        llm = AsyncMock(side_effect=['{"action":"apply_job","job_id":"barista"}', "{}"])
        with patch.object(self.engine, "refresh_weather", AsyncMock(return_value=weather)), \
                patch("core.engine.now_in_tz", return_value=self.monday), \
                patch("core.engine.random.random", return_value=0.0):
            result = asyncio.run(self.engine.plan_for_date([cid], day, llm, allow_auto_review=False))
        self.assertTrue(result["autonomy"][cid]["acted"])
        self.assertIn("咖啡师", llm.await_args_list[1].args[0])
        self.assertEqual(self.storage.load_career_state(cid).job_id, "barista")
        work = next(block for block in result["plans"][cid]["blocks"] if block["block_kind"] == "work")
        self.assertEqual(work["job_id"], "barista")

    def test_offline_planning_leaves_wallet_and_career_unchanged(self) -> None:
        cid = "gpt"
        self.engine.borrow_bank(cid, 200, now=self.monday)
        before = self.engine.get_career_panel_state(cid, self.monday)
        day = self.monday.date().isoformat()
        weather = WeatherSnapshot(day, "晴", "clear", 10, 20, 0)
        with patch.object(self.engine, "refresh_weather", AsyncMock(return_value=weather)), \
                patch.object(self.engine, "run_autonomous_life_tick", wraps=self.engine.run_autonomous_life_tick) as tick:
            result = asyncio.run(self.engine.plan_for_date([cid], day, llm_fn=None))
        tick.assert_not_awaited()
        self.assertEqual(result["autonomy"], {})
        self.assertEqual(self.engine.get_career_panel_state(cid, self.monday), before)

    def test_unexpected_event_preserves_commitments_and_tracks_effects(self) -> None:
        original = save_unexpected_event_plan(self.engine, self.monday)
        cid, day = original.character_id, original.date
        self.engine.max_daily_replans = 1
        llm = AsyncMock(return_value=json.dumps({
            "should_happen": True, "poi_id": original.blocks[1].poi_id,
            "new_activity": "与朋友画速写", "reason": "朋友来访", "wallet_delta": 100,
        }))
        balance = self.storage.get_economy(cid)["wallet"]["balance"]
        result = asyncio.run(self.engine.trigger_unexpected_event(cid, llm, self.monday))
        self.assertTrue(result["triggered"], result)
        saved = self.storage.load_plan(cid, day)
        self.assertEqual(result["plan"], saved.to_dict())
        self.assertEqual(saved.blocks[0], original.blocks[0])
        self.assertEqual(saved.blocks[2], original.blocks[2])
        self.assertLessEqual(saved.blocks[1].end_at, saved.blocks[2].start_at)
        self.assertEqual(saved.blocks[1].activity, "与朋友画速写")
        self.assertEqual(saved.replan_reasons, ["朋友来访"])
        self.assertEqual(saved.replan_count, 1)
        self.assertEqual(result["wallet_delta"], 80)
        self.assertEqual(self.storage.get_economy(cid)["wallet"]["balance"], balance + 80)
        memory, = self.engine.memory.retrieve_memories(cid)["experience"]
        self.assertEqual(memory["event_type"], "unexpected_event")
        self.assertIn("与朋友画速写", memory["summary"])
        skipped = asyncio.run(self.engine.trigger_unexpected_event(cid, now=self.monday))
        self.assertEqual(skipped["reason"], "今日突发事件已处理")
        capped = asyncio.run(self.engine.trigger_unexpected_event(cid, now=self.monday, force=True))
        self.assertFalse(capped["triggered"])
        self.assertIn("上限", capped["reason"])

    def test_autonomy_daily_claim_and_disabled(self) -> None:
        llm = AsyncMock(return_value='{"action":"borrow_bank","amount":3000}')

        async def run():
            self.engine.update_panel_settings({"enable_ai_autonomy": False})
            self.assertEqual(await self.engine.run_autonomous_life_tick("gpt", llm, self.monday),
                             {"ok": True, "acted": False, "reason": "disabled"})
            llm.assert_not_awaited()
            self.engine.update_panel_settings({"enable_ai_autonomy": True})
            return await asyncio.gather(*(
                self.engine.run_autonomous_life_tick("gpt", llm, self.monday) for _ in range(2)
            ))

        outcomes = asyncio.run(run())
        action, = [item for item in outcomes if item["acted"]]
        skip, = [item for item in outcomes if not item["acted"]]
        self.assertEqual(skip["reason"], "already_ran")
        self.assertEqual(action["detail"]["amount"], 2000)
        panel = self.engine.get_career_panel_state("gpt", self.monday)
        self.assertEqual(panel["loan"]["debt"], 2000)
        self.assertEqual(panel["last_autonomous_action"], action)
        llm.assert_awaited_once()

    def test_autonomy_llm_can_apply_job_and_start_travel(self) -> None:
        self.storage.transact("hajimi", 1000, "test", "autonomy-travel-funds")
        llm = AsyncMock(side_effect=[
            '{"action":"apply_job","job_id":"barista"}',
            '{"action":"start_travel","destination_name":"杭州","mode":"train","visit_days":1}',
        ])
        with patch("core.engine.random.random", return_value=0.0), \
                patch("core.career_travel._destination_weather", return_value=""):
            interview = asyncio.run(self.engine.run_autonomous_life_tick("hajimi", llm, self.monday))
            trip = asyncio.run(self.engine.run_autonomous_life_tick(
                "hajimi", llm, self.monday + timedelta(days=1),
            ))
        self.assertEqual(interview["action"], "apply_job")
        self.assertEqual(interview["detail"]["interview"]["job_id"], "barista")
        self.assertEqual(trip["action"], "start_travel")
        self.assertEqual(trip["detail"]["trip"]["destination_name"], "杭州")
        self.assertEqual(llm.await_count, 2)

    def test_autonomy_interview_and_dream(self) -> None:
        cid = "hajimi"
        self.storage.transact(cid, 600, "test", "autonomy-funds")
        llm = AsyncMock(side_effect=[
            '{"action":"apply_job","job_id":"barista"}',
            '{"action":"attempt_dream","stake":700}',
        ])
        with patch("core.engine.random.random", return_value=0.0):
            interview = asyncio.run(self.engine.run_autonomous_life_tick(cid, llm, self.monday))
            attempt = asyncio.run(self.engine.run_autonomous_life_tick(
                cid, llm, self.monday + timedelta(days=1),
            ))
        self.assertTrue(interview["detail"]["passed"])
        self.assertEqual(interview["detail"]["interview"]["job_id"], "barista")
        self.assertTrue(attempt["detail"]["attempt"]["success"])
        self.assertEqual(attempt["detail"]["attempt"]["wallet"]["balance"], 200)

    def test_autonomy_offline_repayment_gig_and_noop(self) -> None:
        self.engine.borrow_bank("gpt", 200, self.monday)
        self.storage.transact("dafeiyu", -150, "test", "autonomy-deficit", allow_negative=True)
        for cid, action in (("gpt", "repay_bank"), ("dafeiyu", "part_time_gig"), ("hajimi", "none")):
            with self.subTest(cid=cid):
                result = asyncio.run(self.engine.run_autonomous_life_tick(cid, now=self.monday))
                self.assertTrue(result["ok"])
                self.assertEqual(result["action"], action)
        self.assertEqual(self.engine.get_career_panel_state("gpt", self.monday)["wallet"]["balance"], 200)

    def build_plan(self, character_id: str, now: datetime) -> dict:
        day = now.date().isoformat()
        weather = WeatherSnapshot(day, "晴", "clear", 10, 20, 0)
        with patch.object(self.engine, "refresh_weather", AsyncMock(return_value=weather)):
            result = asyncio.run(self.engine.plan_for_date(
                [character_id], day, prepare_images=False,
            ))
        return result["plans"][character_id]

    def test_tomorrow_plan_refresh_changes_blocks_and_invalidates_images(self) -> None:
        cid = "gpt"
        tomorrow = self.monday + timedelta(days=1)
        date = tomorrow.date().isoformat()
        key = f"plan_refresh:{cid}:{date}"

        first = self.build_plan(cid, tomorrow)
        self.assertIsNone(self.storage.get_setting(key))

        block = first["blocks"][1]
        cache = self.engine.comfy.cache_dir / date / cid
        cache.mkdir(parents=True, exist_ok=True)
        manifest = cache / "manifest.json"
        manifest.write_text(json.dumps([{
            "block_id": block["block_id"],
            "start_at": datetime.fromisoformat(block["start_at"]).replace(tzinfo=None).isoformat(),
            "valid": True,
        }]), encoding="utf-8")

        refreshed = self.build_plan(cid, tomorrow)
        self.assertEqual(self.storage.get_setting(key), 1)
        self.assertNotEqual(
            [(b["poi_id"], b["start_at"], b["activity"]) for b in first["blocks"]],
            [(b["poi_id"], b["start_at"], b["activity"]) for b in refreshed["blocks"]],
        )
        self.assertFalse(json.loads(manifest.read_text(encoding="utf-8"))[0]["valid"])

    def test_script_pois_persist_with_owner_priority_and_career_context(self) -> None:
        character_id = "gpt"
        self.engine.upsert_poi(poi_id="owner_roof", name="老板的观星台", category="other")
        self.engine.apply_for_long_term_job(
            character_id, "lighthouse", now=self.monday, roll=0,
            custom_job={"name": "灯塔维护员", "hourly_rate": 30, "activity_hint": "检查灯镜",
                        "scene_hint_en": "lighthouse lantern room"},
        )
        self.engine.set_custom_dream(character_id, "海图绘制师", 500)
        day = self.monday.date().isoformat()
        weather = WeatherSnapshot(day, "晴", "clear", 10, 20, 0)
        llm = AsyncMock(return_value=json.dumps({
            "new_pois": [
                {"poi_id": "owner_roof", "name": "试图覆盖的地点"},
                {"poi_id": "print_studio", "name": "版画工坊", "norm_x": 40, "norm_y": 990,
                 "is_indoor": True},
                {"poi_id": "duplicate", "name": "版画工坊"},
                {"poi_id": "model_shop", "name": "模型小店", "is_indoor": True},
                {"poi_id": "extra", "name": "超额地点"},
            ],
            "blocks": [
                {"start_hhmm": "17:40", "end_hhmm": "18:50", "poi_name": "版画工坊"},
                {"start_hhmm": "19:30", "end_hhmm": "20:40", "poi_id": "model_shop"},
            ],
        }, ensure_ascii=False))
        with patch.object(self.engine, "refresh_weather", AsyncMock(return_value=weather)):
            result = asyncio.run(self.engine.plan_for_date(
                [character_id], day, llm_fn=llm, allow_auto_review=False, prepare_images=False,
            ))
        prompt = llm.call_args.args[0]
        self.assertIn("用户创建或编辑", prompt)
        self.assertLess(prompt.index("老板的观星台"), prompt.index("小窝"))
        self.assertIn("灯塔维护员", prompt)
        self.assertIn("海图绘制师", prompt)
        saved = self.engine.ensure_default_city_map()
        self.assertEqual(saved.get_poi("owner_roof").name, "老板的观星台")
        studio = saved.get_poi("print_studio")
        self.assertEqual((studio.norm_x, studio.norm_y, studio.note), (120, 880, "剧本动态生成"))
        self.assertIsNotNone(saved.get_poi("model_shop"))
        self.assertIsNone(saved.get_poi("duplicate"))
        self.assertIsNone(saved.get_poi("extra"))
        blocks = result["plans"][character_id]["blocks"]
        self.assertTrue({"print_studio", "model_shop"} <= {block["poi_id"] for block in blocks})
        shift = next(block for block in blocks if block["block_kind"] == "work")
        self.assertIn("检查灯镜", shift["activity"])
        self.assertEqual(shift["scene_hint_en"], "lighthouse lantern room")
        self.engine.settle_plan(character_id, self.monday + timedelta(hours=9))
        self.assertEqual(self.storage.load_career_state(character_id).pending_weekly_wage, 240)

    def test_career_imagination_accepts_sync_and_async_callbacks(self) -> None:
        response = '{"name": "博物馆修复师", "hourly_rate": 34}'
        for callback in (lambda prompt: response, AsyncMock(return_value=response)):
            with self.subTest(callback=callback):
                suggestion = asyncio.run(self.engine.imagine_career_suggestion(
                    "gpt", "job", "修复旧物", llm_fn=callback,
                ))
                self.assertEqual(suggestion["name"], "博物馆修复师")
                self.assertEqual(suggestion["hours"], 8)

    def test_weekday_work_under_debt_and_sunday_switch(self) -> None:
        cid = "worker"
        self.engine.set_long_term_job(cid, "office")
        self.engine.borrow_bank(cid, 2000, now=self.monday)
        self.engine.attempt_dream_breakthrough(cid, 2200, now=self.monday, roll=0.99)
        self.storage.save_profile(CharacterProfile(
            cid, cid, "", wake_hour=12, sleep_hour=20,
        ))
        for offset in range(5):
            day = self.monday + timedelta(days=offset)
            with self.subTest(day=day):
                self.build_plan(cid, day)
                plan = self.storage.load_plan(cid, day.date().isoformat())
                work = next(block for block in plan.blocks if block.block_kind == "work")
                validate_and_repair_plan(
                    plan, self.storage.load_profile(cid), self.engine.city_map_for_date(plan.date),
                )
                self.assertEqual((work.start_at[11:16], work.end_at[11:16]), ("12:00", "20:00"))
                self.assertEqual(work.activity_cost, 0)
                self.assertEqual(work.job_id, "office")
                job = JOB_CATALOG[work.job_id]
                self.assertIn(job.activity_hint, work.activity)
                self.assertEqual(work.scene_hint_en, job.scene_hint_en)
                end = datetime.fromisoformat(work.end_at)
                self.engine.settle_plan(cid, end - timedelta(seconds=1))
                self.assertEqual(self.storage.load_career_state(cid).worked_hours, offset * 8)
                self.engine.settle_plan(cid, end)
                self.engine.settle_plan(cid, end)
        career = self.storage.load_career_state(cid)
        self.assertEqual((career.worked_hours, career.pending_weekly_wage), (40, 960))
        sunday = self.monday + timedelta(days=6, hours=11)
        self.assertFalse(any(
            block["block_kind"] == "work" for block in self.build_plan(cid, sunday)["blocks"]
        ))
        self.engine.settle_plan(cid, sunday - timedelta(seconds=1))
        self.assertEqual(self.storage.load_career_state(cid).pending_weekly_wage, 960)
        self.engine.settle_plan(cid, sunday)
        self.engine.settle_plan(cid, sunday)
        career = self.storage.load_career_state(cid)
        self.assertEqual((career.last_weekly_decision, career.job_id), ("switch", "programmer"))
        self.assertEqual((career.last_weekly_wage, career.pending_weekly_wage), (960, 0))
        ledger = self.storage.get_economy(cid)["ledger_entries"]
        self.assertEqual([item["amount"] for item in ledger if item["kind"] == "weekly_wage"], [960])

    def test_dream_loss_loan_interest_gig_and_widget(self) -> None:
        cid = "hajimi"
        self.engine.switch_dream_track(cid, "idol")
        self.assertEqual(self.engine.practice_dream(cid)["effort"], 2)
        result = self.engine.attempt_dream_breakthrough(cid, 150, self.monday, roll=0.99)
        self.assertFalse(result["success"])
        self.assertEqual(result["wallet"]["balance"], -50)
        self.assertTrue(self.engine.borrow_bank(cid, 200, self.monday, "borrow-once"))
        self.assertTrue(self.engine.borrow_bank(cid, 200, self.monday, "borrow-once"))
        tomorrow = self.monday + timedelta(days=1)
        self.engine.settle_plan(cid, tomorrow)
        self.assertEqual(self.storage.load_bank_loan(cid).debt, 200.1)
        self.assertFalse(self.engine.repay_bank(cid, 201, tomorrow))
        self.assertTrue(self.engine.repay_bank(cid, 50, tomorrow, "repay-once"))
        self.assertTrue(self.engine.repay_bank(cid, 50, tomorrow, "repay-once"))
        self.assertEqual(self.engine.run_part_time_gig(cid, now=tomorrow)["wage"], 32)
        state = self.engine.get_structured_widget_state(cid, tomorrow)
        self.assertEqual(state["wallet"]["balance"], 132)
        self.assertEqual(state["career_state"]["loan"]["debt"], 150.1)
        self.assertEqual(state["career_state"]["career"]["dream_track"], "idol")
        self.assertIn("还款压力", state["context_note"])
        self.assertIn("偶像", state["context_note"])
        self.assertEqual(state["blocks"], [])
        self.assertIsNotNone(self.engine.settle_week_now(cid, tomorrow))
        self.assertIsNone(self.engine.settle_week_now(cid, tomorrow))

    def test_solo_train_and_joint_flight(self) -> None:
        cid = "hajimi"
        self.storage.transact(cid, 1000, "test", "fund-solo")
        train = self.engine.start_travel(cid, "hangzhou", "train", now=self.monday)
        self.assertEqual((train["transit_hours"], train["remaining_seconds"]), (2, 7200))
        self.assertEqual(self.storage.get_economy(cid)["wallet"]["balance"], 580)
        train_state = self.engine.get_structured_widget_state(cid, self.monday)
        self.assertEqual(train_state["active_block"]["trip_id"], train["trip_id"])
        self.assertEqual(train_state["active_block"]["transport_mode"], "train")
        visit = self.engine.get_structured_widget_state(cid, self.monday + timedelta(hours=2))
        self.assertEqual(visit["active_block"]["poi_name"], "西湖")
        self.assertIn("当地天气", visit["context_note"])

        start = self.monday + timedelta(days=3, hours=14, minutes=30)
        with self.assertRaises(ValueError):
            self.engine.start_travel("gpt", "chengdu", "flight", [cid], now=start)
        self.assertEqual(self.storage.get_economy("gpt")["wallet"]["balance"], 100)
        self.assertEqual(self.storage.list_travel_trips("gpt"), [])
        flight = self.engine.start_travel(
            "gpt", "chengdu", "airport", [cid], visit_days=1, now=start, allow_debt=True,
        )
        self.assertEqual((flight["transit_hours"], flight["total_fare"]), (1, 3800))
        for participant in ("gpt", cid):
            state = self.engine.get_structured_widget_state(participant, start + timedelta(minutes=45))
            active_trip = state["career_state"]["travel"]["active_trip"]
            self.assertEqual((active_trip["trip_id"], active_trip["remaining_seconds"]),
                             (flight["trip_id"], 900))
            self.assertEqual(state["active_block"]["transport_mode"], "flight")
            self.assertEqual(state["active_block"]["activity_cost"], 0)
            self.assertLess(state["wallet"]["balance"], 0)
        self.assertFalse(any(
            block["block_kind"] == "work" for block in
            self.build_plan(cid, start + timedelta(days=1))["blocks"]
        ))
        returning = datetime.fromisoformat(flight["return_at"])
        state = self.engine.get_structured_widget_state(cid, returning)
        self.assertEqual(state["career_state"]["travel"]["active_trip"]["status"], "returning")
        completed = datetime.fromisoformat(flight["completed_at"])
        self.engine.settle_plan(cid, completed)
        self.assertEqual(self.storage.load_travel_trip(flight["trip_id"]).status, "completed")
        self.assertIsNone(self.engine.get_career_panel_state("gpt", completed)["travel"]["active_trip"])

    def test_legacy_block_defaults_round_trip(self) -> None:
        block = PlanBlock.from_dict({
            "block_id": "old", "start_at": self.monday.isoformat(),
            "end_at": (self.monday + timedelta(hours=1)).isoformat(),
            "poi_id": "home", "poi_name": "家",
        })
        self.assertEqual((block.block_kind, block.job_id, block.trip_id), ("leisure", "", ""))
        self.assertEqual(PlanBlock.from_dict(block.to_dict()), block)


class CityLifeEmotionIntegrationTests(unittest.TestCase):
    def test_sunday_leisure_meetup_and_weather_push_emotion(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        emotion = EmotionEngine(root / "emotion.json", character_id="owner")
        server = EmotionHTTPServer(emotion, port=0)
        server.start()
        self.addCleanup(server.stop)
        engine = CityLifeEngine(
            root / "city", enable_desktop_toast=False,
            emotion_engine_url=f"http://127.0.0.1:{server.port}",
        )
        cid = "owner"
        now = datetime.fromisoformat("2026-12-06T13:00:00+08:00")
        date = now.date().isoformat()
        city_map = engine.city_map_for_date(date)
        cafe = next(poi for poi in city_map.pois if poi.category == "cafe")
        park = next(poi for poi in city_map.pois if poi.category == "park")
        cafe_block = PlanBlock(
            "sunday-cafe", now.isoformat(), (now + timedelta(hours=1)).isoformat(),
            cafe.poi_id, cafe.name, True, f"在{cafe.name}喝咖啡歇了会儿", mood="惬意",
        )
        meetup_block = PlanBlock(
            "sunday-meetup", (now + timedelta(hours=2)).isoformat(),
            (now + timedelta(hours=3)).isoformat(),
            park.poi_id, park.name, False, "在公园偶遇伙伴",
        )
        engine.storage.save_plan(DailyPlan(cid, date, "晴", [cafe_block, meetup_block]))
        baseline = dict(emotion.axes)
        count = len(emotion.judge_logs)

        with patch.object(engine, "_push_emotion_life_event", return_value=False):
            self.assertFalse(engine.sync_active_block_emotion(cid, now))
        self.assertTrue(engine.sync_active_block_emotion(cid, now))
        self.assertGreater(emotion.axes["calmness"], baseline["calmness"])
        self.assertGreater(emotion.axes["valence"], baseline["valence"])
        self.assertIn("喝咖啡", str(emotion.judge_logs[-1]))
        self.assertFalse(engine.sync_active_block_emotion(cid, now))
        self.assertEqual(len(emotion.judge_logs), count + 1)

        meetup_time = now + timedelta(hours=2)
        self.assertTrue(engine.sync_active_block_emotion(cid, meetup_time))
        self.assertGreater(emotion.axes["social_drive"], baseline["social_drive"])
        self.assertIn("碰了面", str(emotion.judge_logs[-1]))

        engine.storage.save_weather(WeatherSnapshot(date, "小雨", "rain", 12, 19, 90))
        ok, message = engine.auto_adapt_weather_shift(cid, meetup_time)
        self.assertTrue(ok, message)
        self.assertIn("户外行程改在室内", str(emotion.judge_logs[-1]))
        self.assertFalse(engine.auto_adapt_weather_shift(cid, meetup_time)[0])
        self.assertEqual(len(emotion.judge_logs), count + 3)

        settlement_time = now + timedelta(hours=4)
        # 模拟剧本已生成、但实际结算时费用已超出钱包余额。
        plan = engine.storage.load_plan(cid, date)
        plan.blocks.append(replace(
            cafe_block, block_id="sunday-costly", start_at=settlement_time.isoformat(),
            end_at=(settlement_time + timedelta(hours=1)).isoformat(), activity_cost=10_000,
        ))
        engine.storage.save_plan(plan)
        engine.settle_plan(cid, settlement_time)
        self.assertIn("预算紧张只好取消", str(emotion.judge_logs[-1]))
        self.assertEqual(engine.storage.load_plan(cid, date).blocks[-1].status, "cancelled")
        engine.settle_plan(cid, settlement_time)
        self.assertEqual(len(emotion.judge_logs), count + 4)

    def test_city_life_pushes_events_to_real_emotion_server(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            emotion = EmotionEngine(root / "emotion.json", character_id="owner")
            server = EmotionHTTPServer(emotion, port=0)
            server.start()
            self.addCleanup(server.stop)
            engine = CityLifeEngine(
                root / "city", enable_desktop_toast=False,
                emotion_engine_url=f"http://127.0.0.1:{server.port}",
            )
            cid = "owner"
            baseline = dict(emotion.axes)
            now = datetime.fromisoformat("2026-12-07T09:00:00+08:00")
            engine.storage.transact(cid, 5000, "test", "emotion-travel-funds")
            engine.start_travel(cid, "hangzhou", "train", now=now)
            with patch("core.engine.random.random", return_value=0):
                engine.execute_life_action(cid, "apply_job", {"job_id": "designer"}, now=now)
            plan = save_unexpected_event_plan(engine, now, cid)
            async def trigger() -> dict:
                return await engine.trigger_unexpected_event(
                    cid, now=now, force=True,
                )
            event = asyncio.run(trigger())
            self.assertTrue(event["triggered"], event)
            self.assertNotEqual(emotion.axes, baseline)
            self.assertTrue(any("城市生活" in str(entry) for entry in emotion.judge_logs))
            self.assertNotIn("__city_life__", emotion.speakers)
            injection = emotion.compose_injection("owner")
            self.assertTrue(injection)
            self.assertTrue(any(
                item.speaker_id == "__city_life__" and item.note in injection
                for item in emotion.memories
            ))


class CareerTravelHTTPTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.engine = CityLifeEngine(folder.name, enable_desktop_toast=False)
        self.now = datetime.fromisoformat("2026-12-07T09:00:00+08:00")
        clock = patch("core.engine.now_in_tz", return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.start_server()

    def start_server(self, career_llm_fn=None) -> None:
        server = CityLifeHTTPServer(self.engine, port=0, career_llm_fn=career_llm_fn)
        self.addCleanup(server.stop)
        server.start()
        assert server._httpd is not None
        self.port = server._httpd.server_port

    def request(
        self, path: str, body: dict | None = None, *, status: int = 200,
    ) -> dict:
        """通过本地 HTTP 检查状态码和 UTF-8 JSON 响应。"""
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            if body is None:
                conn.request("GET", path)
            else:
                conn.request(
                    "POST", path, json.dumps(body, ensure_ascii=False).encode("utf-8"),
                    {"Content-Type": "application/json; charset=utf-8"},
                )
            with conn.getresponse() as response:
                self.assertEqual(response.status, status)
                self.assertEqual(
                    response.getheader("Content-Type"), "application/json; charset=utf-8",
                )
                payload = json.loads(response.read().decode("utf-8"))
        self.assertIs(payload["ok"], status == 200)
        return payload

    def test_gateway_life_actions_round_trip(self) -> None:
        gateway = EngineGateway(remote_url=f"http://127.0.0.1:{self.port}")
        cid = "gpt"
        self.engine.storage.transact(cid, 1000, "test", "autonomy-gateway-funds")

        async def run() -> None:
            borrowed = await gateway.bank_action(cid, "borrow", 200)
            self.assertEqual(borrowed["loan"]["debt"], 200)
            repaid = await gateway.bank_action(cid, "repay", 200, autonomous=True)
            self.assertEqual(repaid["loan"]["debt"], 0)
            gig = await gateway.career_action(cid, "gig", {"job_id": "delivery"})
            self.assertGreater(gig["gig"]["wage"], 0)
            practiced = await gateway.career_action(cid, "dream", {"action": "practice", "hours": 2})
            self.assertGreater(practiced["career"]["effort"], 0)
            booked = await gateway.travel_action(cid, "杭州", "train", visit_days=1)
            self.assertEqual(booked["trip"]["destination_name"], "杭州")
            self.assertEqual(booked["travel"]["active_trip"]["participants"], [cid])

        with patch("core.career_travel._destination_weather", return_value=""):
            asyncio.run(run())
        result = self.request("/career/autonomy_tick", {"character_id": cid})
        self.assertEqual(result["result"]["reason"], "traveling")
        self.engine.update_panel_settings({"enable_ai_autonomy": False})
        result = self.request("/career/autonomy_tick", {"character_id": cid})
        self.assertEqual(result["result"]["reason"], "disabled")
        self.request("/bank/borrow", {"character_id": cid, "amount": 100, "autonomous": True}, status=400)

    def test_career_http_endpoints_use_configured_llm(self) -> None:
        llm = AsyncMock(side_effect=[
            '{"action": "practice_dream", "hours": 2}',
            '{"name": "Archive curator"}',
            "   ",
            "invalid JSON",
        ])
        self.start_server(career_llm_fn=llm)

        result = self.request("/career/autonomy_tick", {"character_id": "gpt"})
        self.assertTrue(result["result"]["acted"])
        self.assertEqual(result["result"]["action"], "practice_dream")

        body = {"character_id": "gpt", "kind": "job"}
        result = self.request("/career/imagine", body)
        self.assertEqual(result["suggestion"]["name"], "Archive curator")
        self.assertEqual(llm.await_count, 2)

        self.engine.storage.transact("hajimi", 500, "test", "offline-autonomy-funds")
        self.engine.borrow_bank("hajimi", 100, self.now)
        result = self.request("/career/autonomy_tick", {"character_id": "hajimi"})
        self.assertEqual(result["result"]["action"], "repay_bank")
        result = self.request("/career/imagine", {**body, "idea": "Bookbinder"})
        self.assertEqual(result["suggestion"]["name"], "Bookbinder")
        self.assertEqual(llm.await_count, 4)

    def test_unexpected_event_http_endpoint(self) -> None:
        plan = save_unexpected_event_plan(self.engine, self.now)
        llm = AsyncMock(return_value=json.dumps({
            "should_happen": True, "poi_id": plan.blocks[1].poi_id,
            "reason": "朋友路过", "new_activity": "喝奶茶",
        }))
        self.start_server(career_llm_fn=llm)
        self.engine.update_panel_settings({"enable_ai_autonomy": False})
        result = self.request("/plan/unexpected_event", {"character_id": "gpt", "force": True})
        self.assertTrue(result["triggered"], result)
        self.assertEqual(result["new_activity"], "喝奶茶")
        llm.assert_awaited_once()

    def test_autonomy_tick_http_endpoint(self) -> None:
        self.engine.storage.transact("hajimi", 500, "test", "http-autonomy-funds")
        self.engine.borrow_bank("hajimi", 100, self.now)
        result = self.request("/career/autonomy_tick", {"character_id": "hajimi"})
        self.assertTrue(result["result"]["ok"])
        self.assertTrue(result["result"]["acted"])
        self.assertEqual(result["last_autonomous_action"], result["result"])
        repeated = self.request("/career/autonomy_tick", {"character_id": "hajimi"})
        self.assertFalse(repeated["result"]["acted"])
        self.assertEqual(repeated["result"]["reason"], "already_ran")

    def test_gateway_remote_bank_career_and_travel_actions(self) -> None:
        gateway = EngineGateway(remote_url=f"http://127.0.0.1:{self.port}")
        cid = "gpt"
        self.engine.storage.transact(cid, 2000, "test", "remote-actions-funds")

        async def run() -> None:
            borrowed = await gateway.bank_action(cid, "borrow", 200)
            self.assertEqual(borrowed["loan"]["debt"], 200)
            gig = await gateway.career_action(cid, "gig", {"job_id": "delivery"})
            self.assertGreater(gig["gig"]["wage"], 0)
            booked = await gateway.travel_action(cid, "杭州", "train", visit_days=1)
            self.assertEqual(booked["trip"]["destination_name"], "杭州")
            self.assertEqual(booked["travel"]["active_trip"]["participants"], [cid])

        with patch("core.career_travel._destination_weather", return_value=""):
            asyncio.run(run())

    def test_career_and_economy_summaries(self) -> None:
        career = self.request("/career?character_id=gpt")
        expected = self.engine.get_career_panel_state("gpt")
        self.assertEqual(career, {"ok": True, **expected})
        economy = self.request("/economy?character_id=gpt")
        self.assertTrue({
            "ok", "wallet", "ledger_entries", "gifts", "economy", "loan", "career",
        } <= economy.keys())
        for key in ("wallet", "loan", "career"):
            self.assertEqual(economy[key], career[key])

    def test_job_gig_and_weekly_settlement(self) -> None:
        cid = "hajimi"
        body = {"character_id": cid}
        job = self.request("/career/job", {**body, "job_id": "designer"})
        self.assertEqual(job["career"]["job_id"], "designer")
        gig = self.request("/career/gig", {**body, "job_id": "delivery"})
        self.assertEqual(gig["gig"]["wage"], 32)
        self.assertEqual(gig["wallet"]["balance"], job["wallet"]["balance"] + 32)
        self.engine.storage.record_career_shift(cid, self.now, self.now + timedelta(hours=8))
        settled = self.request("/career/settle_week", body)
        wage = settled["settled"]["last_weekly_wage"]
        self.assertGreater(wage, 0)
        self.assertEqual(settled["wallet"]["balance"], gig["wallet"]["balance"] + wage)
        self.assertEqual(settled["career"]["pending_weekly_wage"], 0)
        repeated = self.request("/career/settle_week", body)
        self.assertIsNone(repeated["settled"])
        self.assertEqual(repeated["wallet"], settled["wallet"])

    def test_interview_and_custom_career_routes(self) -> None:
        body = {"character_id": "gpt"}
        application = {
            **body, "job_id": "archivist", "custom": {"name": "档案修复师", "hourly_rate": 35},
        }
        with patch("core.engine.random.random", side_effect=[0.99, 0]):
            failed = self.request("/career/apply", application)
            hired = self.request("/career/apply", application)
        self.assertFalse(failed["passed"])
        self.assertEqual(failed["career"]["job_id"], "office")
        self.assertEqual(failed["career"]["last_interview"], failed["interview"])
        self.assertTrue(hired["passed"])
        self.assertEqual(hired["career"]["job_name"], "档案修复师")
        balance = hired["wallet"]["balance"]
        gig = self.request("/career/gig", {
            **body, "job_id": "poster", "custom": {"name": "手绘海报", "hourly_rate": 25, "hours": 2},
        })
        self.assertEqual(gig["gig"]["wage"], 50)
        self.assertEqual(gig["wallet"]["balance"], balance + 50)
        dream = self.request("/career/dream", {
            **body, "action": "custom", "custom": {"name": "独立纪录片导演", "weekly_rate": 600},
        })
        self.assertEqual(dream["career"]["dream_name"], "独立纪录片导演")
        self.assertEqual(dream["career"]["dream_weekly_rate"], 600)
        suggestion = self.request("/career/imagine", {**body, "kind": "dream", "idea": "纸艺展策划"})
        self.assertEqual(suggestion["suggestion"]["name"], "纸艺展策划")
        self.assertEqual(self.request("/career?character_id=gpt")["career"]["dream_name"], "独立纪录片导演")

    def test_dream_switch_practice_and_attempt(self) -> None:
        body = {"character_id": "hajimi"}
        switched = self.request("/career/dream", {**body, "action": "switch", "track_id": "idol"})
        self.assertEqual(switched["career"]["dream_track"], "idol")
        practiced = self.request("/career/dream", {**body, "action": "practice", "hours": 3})
        self.assertEqual(practiced["career"]["effort"], 3)
        with patch("core.engine.random.random", return_value=0.99):
            attempted = self.request("/career/dream", {**body, "action": "attempt", "stake": 50})
        self.assertIs(attempted["attempt"]["success"], False)
        self.assertEqual(attempted["wallet"]["balance"], practiced["wallet"]["balance"] - 50)
        invalid = self.request("/career/dream", {**body, "action": "unknown"}, status=400)
        self.assertEqual(invalid["error"], "未知梦想操作")

    def test_bank_borrow_and_repay(self) -> None:
        body = {"character_id": "hajimi"}
        borrowed = self.request("/bank/borrow", {**body, "amount": 200})
        self.assertEqual(borrowed["loan"]["debt"], 200)
        self.assertEqual(borrowed["wallet"]["balance"], 300)
        repaid = self.request("/bank/repay", {**body, "amount": 50})
        self.assertEqual(repaid["loan"]["debt"], 150)
        self.assertEqual(repaid["wallet"]["balance"], 250)

    def test_resolve_and_book_open_destination(self) -> None:
        def fetch(url: str):
            if "nominatim.openstreetmap.org" in url:
                return [{"name": "泉州", "lat": "24.8741", "lon": "118.6757",
                         "address": {"country": "中国", "country_code": "cn"}}]
            self.assertIn("api.open-meteo.com", url)
            return {"current": {"weather_code": 0},
                    "daily": {"temperature_2m_min": [10], "temperature_2m_max": [20]}}

        body = {"character_id": "gpt", "mode": "train", "visit_days": 1, "allow_debt": True}
        with patch("core.career_travel._travel_json", side_effect=fetch) as mock_fetch:
            resolved = self.request("/travel/resolve?" + urlencode({"q": "泉州"}, encoding="utf-8"))
            destination = resolved["destination"]
            booked = self.request("/travel/start", {**body, "destination_name": "泉州"})
            self.assertEqual(mock_fetch.call_count, 4)
        self.assertEqual(destination["destination_id"], "world:24.874100,118.675700")
        self.assertIn("10~20°C", destination["weather"])
        self.assertEqual(booked["trip"]["destination_name"], "泉州")
        self.assertEqual(booked["travel"]["active_trip"]["destination_id"], destination["destination_id"])
        self.assertIn("泉州", self.engine.build_silent_context_note("gpt", self.now))
        plan = self.engine.storage.load_plan("gpt", self.now.date().isoformat())
        self.assertTrue(any(block.block_kind == "travel" and "泉州" in block.activity for block in plan.blocks))
        booked_from_data = self.request("/travel/start", {
            **body, "character_id": "hajimi", "destination_data": destination,
        })
        self.assertEqual(booked_from_data["trip"]["destination_id"], destination["destination_id"])
        self.request("/travel/resolve", status=400)

    def test_solo_travel(self) -> None:
        self.engine.storage.transact("hajimi", 1000, "test", "fund-solo")
        result = self.request("/travel/start", {
            "character_id": "hajimi", "destination_id": "hangzhou", "mode": "train",
        })
        trip = result["trip"]
        self.assertEqual(trip["participants"], ["hajimi"])
        self.assertEqual(trip["transit_hours"], 2)
        self.assertEqual(result["travel"]["active_trip"], trip)
        self.assertEqual(result["wallet"]["balance"], 580)

    def test_joint_travel(self) -> None:
        result = self.request("/travel/start", {
            "character_id": "hajimi", "destination_id": "chengdu", "mode": "flight",
            "companions": ["gpt", "dafeiyu"], "visit_days": 1, "allow_debt": True,
        })
        trip = result["trip"]
        self.assertCountEqual(trip["participants"], ["hajimi", "gpt", "dafeiyu"])
        self.assertEqual(trip["visit_days"], 1)
        for cid in trip["participants"]:
            with self.subTest(character_id=cid):
                state = self.request(f"/career?character_id={cid}")
                self.assertEqual(state["travel"]["active_trip"], trip)
                self.assertEqual(state["wallet"]["balance"], 100 - trip["total_fare"] / 3)

class Life330Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.e=CityLifeEngine(folder.name,enable_desktop_toast=False)
        self.now=datetime.fromisoformat("2026-12-07T14:00:00+08:00")
        self.s=self.e.storage
        self.p=save_unexpected_event_plan(self.e,self.now,"mang")
        self.p.blocks[1].activity="自由休息"
        self.s.save_plan(self.p)
        self.s.set_setting("unexpected_event_day:mang",self.p.date)
        self.s.set_setting("unexpected_at:mang",self.now.timestamp()-10800)

    def test_extra_once(self):
        old=self.s.get_economy("mang")["wallet"]["balance"]
        self.assertTrue(self.e.extra_encounter("mang",self.now))
        self.assertFalse(self.e.extra_encounter("mang",self.now))
        plan=self.s.load_plan("mang",self.p.date)
        self.assertEqual(plan.blocks[0],self.p.blocks[0])
        self.assertEqual(plan.blocks[2],self.p.blocks[2])
        self.assertTrue(plan.blocks[1].activity.startswith("自由休息。"))
        self.assertEqual(plan.blocks[1].end_at,self.p.blocks[1].end_at)
        self.assertEqual(old,self.s.get_economy("mang")["wallet"]["balance"])

    def test_protected(self):
        self.assertFalse(self.e.extra_encounter("mang",self.now-timedelta(minutes=1)))
        for label in ["午休","养病休息","上班","练习后休息","关灯睡觉"]:
            self.p.blocks[1].activity=label
            self.s.save_plan(self.p)
            self.assertFalse(self.e.extra_encounter("mang",self.now))
        self.p.blocks[1].activity="自由休息"
        self.p.replan_count=3
        self.s.save_plan(self.p)
        self.assertFalse(self.e.extra_encounter("mang",self.now))

    def test_practice(self):
        self.e.practice_dream("mang",2)
        def message():
            return self.e.get_career_panel_state("mang")["career"]["last_practice"]["text"]
        self.assertIn("0.08 个百分点",message())
        self.assertIsNone(self.e.get_career_panel_state("gpt")["career"]["last_practice"])
        self.e.practice_dream("mang",48)
        self.e.practice_dream("mang",1)
        self.assertIn("加成已满",message())
