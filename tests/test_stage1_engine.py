"""Automated Stage 1 verification suite covering all finalized rules and acceptance gates."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from unittest.mock import patch, AsyncMock
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.client import EngineGateway
from core.engine import CityLifeEngine
from core.geo_importer import auto_import_city_map
from core.guards import precheck_meetup_before_start, validate_and_repair_plan
from core.map_importer import estimate_travel_minutes
from core.models import (
    CityMap,
    CityPOI,
    DailyPlan,
    PlanBlock,
    CharacterProfile,
    SharedMeetup,
    WeatherSnapshot,
    get_tz,
)
from core.server import CityLifeHTTPServer
from core.weather import detect_weather_shift, parse_open_meteo_payload


class Stage1EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "data"
        self.backup_dir = Path(self.tmp.name) / "backups"
        self.engine = CityLifeEngine(
            data_dir=self.data_dir,
            backup_dir=self.backup_dir,
            enable_desktop_toast=False,
        )
        self.tz = get_tz("Asia/Shanghai")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_week_summary_excludes_unstarted_blocks_and_refreshes_today(self) -> None:
        today = "2026-12-02"
        tomorrow = "2026-12-03"
        cid = "hajimi"
        now = datetime(2026, 12, 2, 12, 30, tzinfo=self.tz)

        def block(date: str, hour: int, name: str, status: str = "planned") -> PlanBlock:
            return PlanBlock(
                block_id=f"{date}-{hour}", start_at=f"{date}T{hour:02d}:00:00",
                end_at=f"{date}T{hour + 1:02d}:00:00", poi_id=name, poi_name=name,
                is_indoor=True, activity="休息", status=status, activity_cost=10, travel_cost=2,
            )

        self.engine.storage.save_plan(DailyPlan(cid, today, "晴", [
            block(today, 10, "咖啡馆"),
            block(today, 12, "咖啡馆", "modified"),
            block(today, 17, "商场"),
            block(today, 18, "商场", "modified"),
            block(today, 9, "取消的行程", "cancelled"),
        ]))
        self.engine.storage.save_plan(DailyPlan(cid, tomorrow, "晴", [
            block(tomorrow, 10, "商场"), block(tomorrow, 11, "商场"),
        ]))
        with patch("core.engine.now_in_tz", return_value=now):
            summary = self.engine.week_summary(cid)

        self.assertEqual(summary["places"], ["咖啡馆"])
        self.assertEqual(summary["stats"]["places"], 1)
        self.assertEqual(summary["stats"]["top_poi"], "咖啡馆")
        self.assertEqual(summary["stats"]["spend"], 24)
        self.assertEqual(
            [item.status for item in self.engine.storage.load_plan(cid, today).blocks],
            ["completed", "active", "planned", "modified", "cancelled"],
        )

    def test_01_gaode_screenshot_import_and_anti_teleport(self) -> None:
        async def fake_vision(prompt: str, images: list[str]) -> str:
            return json.dumps(
                {
                    "pois": [
                        {
                            "poi_id": "west_park",
                            "name": "城西湿地公园",
                            "category": "park",
                            "norm_x": 120,
                            "norm_y": 220,
                            "is_indoor": False,
                            "scene_anchor_en": "wetland boardwalk, willow trees",
                        },
                        {
                            "poi_id": "east_mall",
                            "name": "城东漫游广场",
                            "category": "mall",
                            "norm_x": 880,
                            "norm_y": 760,
                            "is_indoor": True,
                            "scene_anchor_en": "modern shopping atrium, warm ceiling lights",
                        },
                    ]
                },
                ensure_ascii=False,
            )

        cmap = asyncio.run(
            self.engine.import_map_from_screenshot(
                vision_llm_fn=fake_vision,
                image_paths=["dummy_gaode.png"],
                city_name="测试市",
                center_lat=31.23,
                center_lon=121.47,
                map_width_km=8.0,
            )
        )
        # Home anchor automatically guaranteed
        self.assertIsNotNone(cmap.get_poi("home"))
        west = cmap.get_poi("west_park")
        east = cmap.get_poi("east_mall")
        self.assertIsNotNone(west)
        self.assertIsNotNone(east)
        travel = estimate_travel_minutes(cmap, west, east)  # type: ignore[arg-type]
        self.assertGreaterEqual(travel, 15)

    def test_02_weather_sync_and_shift_detection(self) -> None:
        target = "2026-12-04"
        raw_clear = {
            "hourly": {
                "time": [f"{target}T{h:02d}:00" for h in range(24)],
                "temperature_2m": [15.0 + (h % 6) for h in range(24)],
                "weather_code": [0 for _ in range(24)],
                "precipitation_probability": [5 for _ in range(24)],
            }
        }
        raw_rain = {
            "hourly": {
                "time": [f"{target}T{h:02d}:00" for h in range(24)],
                "temperature_2m": [11.0 for _ in range(24)],
                "weather_code": [63 for _ in range(24)],
                "precipitation_probability": [90 for _ in range(24)],
            }
        }
        prev = parse_open_meteo_payload(raw_clear, target)
        fresh = parse_open_meteo_payload(raw_rain, target)
        self.assertEqual(prev.severity, "clear")
        self.assertEqual(fresh.severity, "rain")
        self.assertTrue(detect_weather_shift(prev, fresh))

    def test_03_self_profile_and_four_hard_guards(self) -> None:
        async def fake_profile_llm(prompt: str) -> str:
            # Deliberately extreme values to confirm Hard Guard #1 clamps them
            return json.dumps(
                {
                    "wake_hour": 3,
                    "sleep_hour": 25,
                    "outing_willingness": 0.7,
                    "max_daily_outings": 9,
                    "preferred_categories": ["cafe", "park"],
                    "disliked_weather": ["rain", "severe"],
                    "daily_habits": ["早起喝温水"],
                }
            )

        prof = asyncio.run(
            self.engine.init_character_profile(
                character_id="hajimi",
                display_name="哈基米",
                persona_summary="爱踩点的懒散猫猫",
                llm_fn=fake_profile_llm,
            )
        )
        self.assertEqual(prof.wake_hour, 5)
        self.assertEqual(prof.sleep_hour, 24)
        self.assertEqual(prof.max_daily_outings, 4)

        # Save weather so plan_for_date doesn't need network
        today = "2026-12-03"
        self.engine.storage.save_weather(
            WeatherSnapshot(
                date=today,
                condition="晴",
                severity="clear",
                temp_min_c=14,
                temp_max_c=21,
                precip_prob_max=0,
            )
        )
        # Seed a mock plan for rejection round limits (max 2 rounds)
        sample_plan = DailyPlan(
            character_id="hajimi",
            date=today,
            weather_summary="晴 14~21°C",
            blocks=[
                PlanBlock(
                    block_id="b1",
                    start_at=f"{today}T09:00:00+08:00",
                    end_at=f"{today}T10:00:00+08:00",
                    poi_id="home",
                    poi_name="小窝",
                    is_indoor=True,
                    activity="起床吃早饭",
                )
            ],
        )
        self.engine.storage.save_plan(sample_plan)

        # Inject offline weather in refresh_weather fallback via saved cache
        self.engine.storage.save_weather(
            WeatherSnapshot(
                date="2026-12-05",
                condition="多云",
                severity="cloudy",
                temp_min_c=12,
                temp_max_c=19,
                precip_prob_max=10,
            )
        )
        p0 = DailyPlan(
            character_id="hajimi",
            date="2026-12-05",
            weather_summary="多云",
            blocks=sample_plan.blocks,
        )
        self.engine.storage.save_plan(p0)

        with patch("core.engine.fetch_open_meteo_forecast", return_value=self.engine.storage.load_weather("2026-12-05")):
            ok1, _, p1 = asyncio.run(
                self.engine.reject_tomorrow_plan("hajimi", "再晚点出门", target_date="2026-12-05")
            )
            ok2, _, p2 = asyncio.run(
                self.engine.reject_tomorrow_plan("hajimi", "多加一段咖啡馆", target_date="2026-12-05")
            )
            ok3, msg3, _ = asyncio.run(
                self.engine.reject_tomorrow_plan("hajimi", "还想改", target_date="2026-12-05")
            )
        self.assertTrue(ok1)
        self.assertTrue(ok2)
        self.assertFalse(ok3)
        self.assertIn("锁定", msg3)
        self.assertTrue(p2 is not None and p2.locked)

        # Daytime replan limit (<= 3 times)
        now_dt = datetime(2026, 12, 3, 9, 30, tzinfo=self.tz)
        for i in range(3):
            ok, _, _ = self.engine.adjust_today_from_chat(
                "hajimi", "街角咖啡馆", f"第{i+1}次改去喝咖啡", now=now_dt
            )
            self.assertTrue(ok)
        ok_over, msg_over, _ = self.engine.adjust_today_from_chat(
            "hajimi", "林荫公园", "第4次硬改", now=now_dt
        )
        self.assertFalse(ok_over)
        self.assertIn("上限", msg_over)

    def test_04_five_class_memory_gate_dedup_and_habit_promotion(self) -> None:
        # Routine event outside 5 classes must be rejected
        ok_routine, msg_routine = self.engine.memory.record_long_term_memory(
            character_id="hajimi",
            category="location",
            event_type="routine_errand",
            poi_id="nearby_cafe",
            summary="路过买了一杯冰美式",
        )
        self.assertFalse(ok_routine)
        self.assertIn("拦截", msg_routine)

        # Deduplicate repeated identical highlight
        ok_a, _ = self.engine.memory.record_long_term_memory(
            character_id="hajimi",
            category="mood",
            event_type="mood_spike",
            poi_id="city_park",
            summary="看到彩虹特别开心",
            dedup_key="rainbow_park",
        )
        ok_b, _ = self.engine.memory.record_long_term_memory(
            character_id="hajimi",
            category="mood",
            event_type="mood_spike",
            poi_id="city_park",
            summary="看到彩虹特别开心",
            dedup_key="rainbow_park",
        )
        self.assertTrue(ok_a)
        self.assertFalse(ok_b)

        # Visit 3 times within 14 days -> promotes new_exploration (on #1) and habit_preference (on #3)
        r1 = self.engine.memory.record_poi_visit(
            "hajimi", "nearby_cafe", "街角咖啡馆", visit_date="2026-12-01", summary="第一次来"
        )
        r2 = self.engine.memory.record_poi_visit(
            "hajimi", "nearby_cafe", "街角咖啡馆", visit_date="2026-12-02", summary="又来坐坐"
        )
        r3 = self.engine.memory.record_poi_visit(
            "hajimi", "nearby_cafe", "街角咖啡馆", visit_date="2026-12-03", summary="第三次来了"
        )
        self.assertIn("new_exploration", r1["promoted_memories"])
        self.assertEqual(r2["promoted_memories"], [])
        self.assertIn("habit_preference", r3["promoted_memories"])

        # Off-site backup export works cleanly
        bak = self.engine.run_backup()
        self.assertTrue(bak.exists())

    def test_05_tea_house_hard_cooldown_and_single_poster_lock(self) -> None:
        t0 = datetime(2026, 12, 3, 10, 0, tzinfo=self.tz)
        # First instance claims morning slot
        ok1, _, _ = self.engine.tea_house.acquire_post_slot(
            "qq_group_1", "hajimi", "slot_am", "早上好呀", now=t0
        )
        # Second instance tries the same slot -> blocked by single poster lock
        ok_peer, msg_peer, _ = self.engine.tea_house.acquire_post_slot(
            "qq_group_1", "dafeiyu", "slot_am", "我也发", now=t0 + timedelta(minutes=1)
        )
        # Try posting again after 45 min -> blocked by 90-min hard cooldown
        ok_cool, msg_cool, _ = self.engine.tea_house.acquire_post_slot(
            "qq_group_1", "hajimi", "slot_noon", "中午到了", now=t0 + timedelta(minutes=45)
        )
        # Post after 95 min -> succeeds (#2 of day)
        ok2, _, _ = self.engine.tea_house.acquire_post_slot(
            "qq_group_1", "dafeiyu", "slot_pm", "下午茶时间", now=t0 + timedelta(minutes=95)
        )
        # Third post same day after another 120 min -> blocked by daily cap 2
        ok3, msg_cap, _ = self.engine.tea_house.acquire_post_slot(
            "qq_group_1", "hajimi", "slot_eve", "晚上散步", now=t0 + timedelta(minutes=215)
        )
        self.assertTrue(ok1)
        self.assertFalse(ok_peer)
        self.assertIn("静默", msg_peer)
        self.assertFalse(ok_cool)
        self.assertIn("冷却", msg_cool)
        self.assertTrue(ok2)
        self.assertFalse(ok3)
        self.assertIn("上限", msg_cap)

    def test_06_joint_meetup_15min_precheck_and_http_bridge(self) -> None:
        today = "2026-12-03"
        cmap = self.engine.ensure_default_city_map()
        self.engine.get_or_create_profile("hajimi", "哈基米")
        self.engine.get_or_create_profile("dafeiyu", "大肥鱼")

        # Create joint plans directly with 15:10 meetup at city_park
        from core.planner import schedule_joint_meetup

        base_weather = WeatherSnapshot(
            date=today, condition="晴", severity="clear", temp_min_c=15, temp_max_c=22, precip_prob_max=0
        )
        self.engine.storage.save_weather(base_weather)
        plans = {
            "hajimi": DailyPlan(
                character_id="hajimi",
                date=today,
                weather_summary="晴",
                blocks=[
                    PlanBlock(
                        block_id="h1",
                        start_at=f"{today}T15:00:00+08:00",
                        end_at=f"{today}T16:10:00+08:00",
                        poi_id="city_park",
                        poi_name="林荫公园",
                        is_indoor=False,
                        activity="逛公园",
                    )
                ],
            ),
            "dafeiyu": DailyPlan(
                character_id="dafeiyu",
                date=today,
                weather_summary="晴",
                blocks=[
                    PlanBlock(
                        block_id="d1",
                        start_at=f"{today}T15:00:00+08:00",
                        end_at=f"{today}T16:10:00+08:00",
                        poi_id="city_park",
                        poi_name="林荫公园",
                        is_indoor=False,
                        activity="逛公园",
                    )
                ],
            ),
        }
        meetup = schedule_joint_meetup(plans, cmap, base_weather, today, primary_poster="hajimi")
        self.assertIsNotNone(meetup)
        self.engine.storage.save_meetup(meetup)  # type: ignore[arg-type]
        for p in plans.values():
            self.engine.storage.save_plan(p)

        # User tells dafeiyu to go home at 14:40 -> breaks meetup
        self.engine.adjust_today_from_chat(
            "dafeiyu", "小窝", "老板叫我回家待着", now=datetime(2026, 12, 3, 14, 40, tzinfo=self.tz)
        )
        # Run 15-min precheck at 14:58 (12 min before 15:10 meetup)
        res = self.engine.run_pre_meetup_checks(now=datetime(2026, 12, 3, 14, 58, tzinfo=self.tz))
        self.assertEqual(res[0]["meetup"]["status"], "cancelled")
        self.assertIn("hajimi", res[0]["notes"])
        note = self.engine.build_silent_context_note(
            "hajimi", now=datetime(2026, 12, 3, 15, 20, tzinfo=self.tz)
        )
        self.assertIn(meetup.poi_name, note)  # type: ignore[union-attr]
        self.assertIn("dafeiyu", note)
        self.assertNotIn("刚好撞见了", note)

        # Verify standalone HTTP Server + remote EngineGateway works for Coopanion / instance #2
        srv = CityLifeHTTPServer(self.engine, host="127.0.0.1", port=0)
        srv.start()
        try:
            assert srv._httpd is not None
            port = srv._httpd.server_address[1]
            gw = EngineGateway(remote_url=f"http://127.0.0.1:{port}")
            remote_state = asyncio.run(gw.get_state("hajimi"))
            self.assertTrue(remote_state["ok"])
            self.assertEqual(remote_state["character_id"], "hajimi")
        finally:
            srv.stop()

    def test_07_cross_midnight_cooldown_and_release(self) -> None:
        t0 = datetime(2026, 12, 3, 23, 55, tzinfo=self.tz)
        ok, _, _ = self.engine.tea_house.acquire_post_slot("g", "hajimi", "late", "x", now=t0)
        blocked, msg, _ = self.engine.tea_house.acquire_post_slot(
            "g", "hajimi", "early", "y", now=datetime(2026, 12, 4, 0, 5, tzinfo=self.tz)
        )
        self.assertTrue(ok)
        self.assertFalse(blocked)
        self.assertIn("冷却", msg)
        self.assertTrue(self.engine.tea_house.release_post_slot("g", "late"))

    def test_08_fourteen_day_window_boundary_and_full_summary_fingerprint(self) -> None:
        for day in ("2026-12-01", "2026-12-02", "2026-12-15"):
            result = self.engine.memory.record_poi_visit("hajimi", "cafe", "咖啡馆", visit_date=day)
        self.assertEqual(result["recent_visits"], 2)
        a = self.engine.memory.record_long_term_memory("hajimi", "mood", "mood_spike", "完整摘要 A")
        b = self.engine.memory.record_long_term_memory("hajimi", "mood", "mood_spike", "完整摘要 B")
        self.assertTrue(a[0])
        self.assertTrue(b[0])

    def test_09_meetup_requires_common_window_and_ignores_completed(self) -> None:
        meetup = SharedMeetup("m", "2026-12-03", "2026-12-03T15:00:00+08:00", "2026-12-03T16:00:00+08:00", "p", "公园", ["a", "b"], "a", "偶遇")
        plans = {
            "a": DailyPlan("a", "2026-12-03", "", [PlanBlock("a1", "2026-12-03T15:00:00+08:00", "2026-12-03T16:00:00+08:00", "p", "公园", False, "", meetup_id="m")]),
            "b": DailyPlan("b", "2026-12-03", "", [PlanBlock("b1", "2026-12-03T15:00:00+08:00", "2026-12-03T16:00:00+08:00", "p", "公园", False, "", status="completed", meetup_id="m")]),
        }
        updated, _ = precheck_meetup_before_start(meetup, plans, datetime(2026, 12, 3, 14, 50, tzinfo=self.tz))
        self.assertEqual(updated.status, "cancelled")

    def test_10_cross_day_plan_does_not_teleport_past_sleep(self) -> None:
        cmap = self.engine.ensure_default_city_map()
        plan = DailyPlan("hajimi", "2026-12-03", "", [
            PlanBlock("x", "2026-12-03T22:00:00+08:00", "2026-12-03T23:00:00+08:00", "city_park", "公园", False, "散步"),
            PlanBlock("y", "2026-12-04T00:10:00+08:00", "2026-12-04T01:00:00+08:00", "nearby_cafe", "咖啡馆", False, "继续出门"),
        ])
        repaired, _ = validate_and_repair_plan(plan, CharacterProfile("hajimi", "h", "", sleep_hour=23), cmap)
        self.assertTrue(all(not (b.poi_id == "nearby_cafe" and b.start_at.startswith("2026-12-04")) for b in repaired.blocks))

    def seed_weather_shift_plan(self, active: bool = False) -> datetime:
        self.engine.ensure_default_city_map()
        self.engine.get_or_create_profile("hajimi", "哈基米")
        day = "2026-12-03"
        blocks = [
            PlanBlock("past", f"{day}T08:00:00+08:00", f"{day}T09:00:00+08:00", "home", "小窝", True, "吃早餐", status="completed"),
            PlanBlock("park", f"{day}T10:00:00+08:00", f"{day}T11:00:00+08:00", "city_park", "林荫公园", False, "散步"),
            PlanBlock("home", f"{day}T12:00:00+08:00", f"{day}T13:00:00+08:00", "home", "小窝", True, "午饭"),
            PlanBlock("park2", f"{day}T15:00:00+08:00", f"{day}T16:00:00+08:00", "city_park", "林荫公园", False, "看树"),
        ]
        self.engine.storage.save_plan(DailyPlan("hajimi", day, "晴", blocks))
        self.engine.storage.save_weather(WeatherSnapshot(day, "晴", "clear", 14, 23, 0))
        return datetime(2026, 12, 3, 10 if active else 7, 30, tzinfo=self.tz)

    def test_11_morning_rain_adaptation_preserves_rhythm_and_is_idempotent(self) -> None:
        now = self.seed_weather_shift_plan()
        before = self.engine.storage.load_plan("hajimi", "2026-12-03").to_dict()
        fresh = WeatherSnapshot("2026-12-03", "中雨", "rain", 12, 19, 90)
        with patch("core.engine.fetch_open_meteo_forecast", return_value=fresh):
            calibrated = asyncio.run(self.engine.refresh_weather("2026-12-03", calibrate=True))
        self.assertTrue(calibrated.weather_changed)
        ok, message = self.engine.auto_adapt_weather_shift("hajimi", now)
        self.assertTrue(ok)
        self.assertIn("今天改室内了", message)
        self.assertIn("林荫公园", message)
        self.assertIn("街角咖啡馆", message)
        self.assertIn("聊天里直接让我改", message)
        after = self.engine.storage.load_plan("hajimi", "2026-12-03")
        self.assertEqual(after.replan_count, 1)
        self.assertEqual(before["blocks"][0], after.blocks[0].to_dict())
        for old, block in zip(before["blocks"], after.blocks):
            self.assertEqual(old["start_at"], block.start_at)
            self.assertEqual(old["end_at"], block.end_at)
            self.assertTrue(block.is_indoor)
        self.assertFalse(self.engine.auto_adapt_weather_shift("hajimi", now)[0])
        self.assertEqual(self.engine.storage.load_plan("hajimi", "2026-12-03").replan_count, 1)

    def test_12_active_outdoor_adaptation_has_travel_and_retains_history(self) -> None:
        now = self.seed_weather_shift_plan(active=True)
        self.engine.storage.save_weather(WeatherSnapshot("2026-12-03", "雷雨", "severe", 12, 19, 90))
        self.assertTrue(self.engine.auto_adapt_weather_shift("hajimi", now)[0])
        plan = self.engine.storage.load_plan("hajimi", "2026-12-03")
        history = next(b for b in plan.blocks if b.block_id == "park")
        replacement = next(b for b in plan.blocks if b.block_id == "park_rain")
        self.assertEqual(history.status, "completed")
        self.assertEqual(history.end_at, now.isoformat())
        self.assertTrue(replacement.is_indoor)
        cmap = self.engine.ensure_default_city_map()
        needed = estimate_travel_minutes(cmap, cmap.get_poi(history.poi_id), cmap.get_poi(replacement.poi_id))
        self.assertGreaterEqual((datetime.fromisoformat(replacement.start_at) - now).total_seconds(), needed * 60)
        self.assertEqual(replacement.end_at, "2026-12-03T11:00:00+08:00")
        self.assertIsNone(self.engine.get_current_block("hajimi", now)[1])

    def test_13_weather_adaptation_limit_and_no_change_in_clear_weather(self) -> None:
        now = self.seed_weather_shift_plan()
        self.assertFalse(self.engine.auto_adapt_weather_shift("hajimi", now)[0])
        self.engine.storage.save_weather(WeatherSnapshot("2026-12-03", "中雨", "rain", 12, 19, 90))
        plan = self.engine.storage.load_plan("hajimi", "2026-12-03")
        plan.replan_count = self.engine.max_daily_replans
        self.engine.storage.save_plan(plan)
        ok, reason = self.engine.auto_adapt_weather_shift("hajimi", now)
        self.assertFalse(ok)
        self.assertIn("上限", reason)
        self.assertEqual(self.engine.storage.load_plan("hajimi", "2026-12-03").to_dict(), plan.to_dict())

    def test_14_structured_state_weather_memories_and_http(self) -> None:
        now = self.seed_weather_shift_plan()
        self.engine.storage.save_weather(WeatherSnapshot(
            "2026-12-03", "中雨", "rain", 12, 19, 90,
            hourly=[{"hour": 7, "temp_c": 15.5, "severity": "rain", "condition": "小雨", "precip_prob": 70}],
        ))
        for category, event in (("location", "new_exploration"), ("relation", "meetup"), ("mood", "mood_spike")):
            self.engine.memory.record_long_term_memory("hajimi", category, event, f"测试{category}记忆")
        state = self.engine.get_structured_widget_state("hajimi", now)
        self.assertEqual(state["weather"]["temp_c"], 15.5)
        self.assertEqual(state["weather"]["precip_prob"], 70)
        self.assertTrue(state["weather"]["has_rain"])
        self.assertEqual(state["blocks"], state["plan"]["blocks"])
        self.assertTrue(state["meetup_summary"])
        for category in ("location", "relation", "mood"):
            self.assertEqual(len(state["memories"][category]), 1)
        empty = self.engine.get_structured_widget_state("unknown", now + timedelta(days=1))
        self.assertIsNone(empty["weather"]["temp_c"])
        self.assertEqual(empty["blocks"], [])
        server = CityLifeHTTPServer(self.engine, port=0)
        server.start()
        try:
            with patch("core.engine.now_in_tz", return_value=now):
                remote = asyncio.run(EngineGateway(remote_url=f"http://127.0.0.1:{server._httpd.server_address[1]}").get_state("hajimi"))
                embedded = asyncio.run(EngineGateway(engine=self.engine).get_state("hajimi"))
            self.assertEqual(remote, state)
            self.assertEqual(embedded, state)
            self.assertTrue({"condition", "severity", "temp_c", "temp_min_c", "temp_max_c", "has_rain", "precip_prob"} <= remote["weather"].keys())
        finally:
            server.stop()

    def test_15_weather_adaptation_cancels_stale_meetup_for_both_partners(self) -> None:
        now = self.seed_weather_shift_plan()
        plan = self.engine.storage.load_plan("hajimi", "2026-12-03")
        plan.blocks[-1].meetup_id = "rain_meetup"
        plan.blocks[-1].meetup_note = "刚好在公园撞见伙伴"
        self.engine.storage.save_plan(plan)
        partner = DailyPlan.from_dict(plan.to_dict())
        partner.character_id = "dafeiyu"
        self.engine.storage.save_plan(partner)
        self.engine.storage.save_meetup(SharedMeetup("rain_meetup", plan.date,
            plan.blocks[-1].start_at, plan.blocks[-1].end_at, "city_park", "林荫公园",
            ["hajimi", "dafeiyu"], "hajimi", "去公园碰面"))
        self.engine.storage.save_weather(WeatherSnapshot("2026-12-03", "中雨", "rain", 12, 19, 90))
        self.assertTrue(self.engine.auto_adapt_weather_shift("hajimi", now)[0])
        for cid in ("hajimi", "dafeiyu"):
            state = self.engine.get_structured_widget_state(cid, now)
            self.assertIn("改天再约", state["meetup_summary"])
            self.assertNotIn("刚好在公园撞见", state["meetup_summary"])
            self.assertTrue(all(not b["meetup_id"] for b in state["blocks"]))
        self.assertEqual(self.engine.storage.list_meetups_for_date(plan.date)[0].status, "cancelled")

    def test_16_scheduler_weather_notice_bypasses_tea_house(self) -> None:
        # 只载入适配器的这两个方法，避免标准库测试强制安装整个 AstrBot。
        import ast
        from types import SimpleNamespace
        from core import social
        try:
            from astrbot.api import logger as test_logger
        except Exception:
            test_logger = SimpleNamespace(
                info=lambda *a, **k: None,
                warning=lambda *a, **k: None,
                error=lambda *a, **k: None,
                debug=lambda *a, **k: None,
            )

        source = ast.parse((PLUGIN_ROOT / "main.py").read_text(encoding="utf-8"))
        cls = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == "CityLifePlugin")
        methods = [n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name in {"_scheduler_loop", "_send_weather_adaptation_notice"}]
        namespace = {"asyncio": asyncio, "now_in_tz": lambda tz: now, "timedelta": timedelta, "logger": test_logger, "social": social,
                     "local_peers": SimpleNamespace(pulse=lambda *_: None, board_path=lambda raw: raw.strip())}
        class Chain:
            def message(self, text):
                return text
        namespace["MessageChain"] = Chain
        exec(compile(ast.Module(body=methods, type_ignores=[]), "scheduler_methods", "exec"), namespace)
        now = self.seed_weather_shift_plan()
        fresh = WeatherSnapshot("2026-12-03", "中雨", "rain", 12, 19, 90, weather_changed=True)
        self.engine.storage.save_weather(fresh)
        config = {"character_id": "hajimi", "alert_session": "test-alert", "tea_house_group_session": "test-group"}
        adapter = SimpleNamespace(engine=self.engine, tz_name="Asia/Shanghai", auto_adapt_rain_to_indoor=True,
            _last_morning_cal_date="", _last_evening_plan_date="", _cfg=lambda k, d: config.get(k, d),
            _tick_active_block=AsyncMock(), context=SimpleNamespace(send_message=AsyncMock()))
        adapter._send_weather_adaptation_notice = lambda cid, msg: namespace["_send_weather_adaptation_notice"](adapter, cid, msg)
        async def run():
            with patch("asyncio.sleep", new=AsyncMock(side_effect=[None, asyncio.CancelledError()])), patch.object(self.engine, "refresh_weather", new=AsyncMock(return_value=fresh)):
                with self.assertRaises(asyncio.CancelledError):
                    await namespace["_scheduler_loop"](adapter)
        with patch.object(social, "tick", wraps=social.tick) as social_tick:
            asyncio.run(run())
        social_tick.assert_called_once()
        adapter.context.send_message.assert_awaited_once()
        target, message = adapter.context.send_message.call_args.args
        self.assertEqual(target, "test-alert")
        self.assertIn("今天改室内了", message)
        self.assertEqual(self.engine.tea_house.status("test-group")["today_count"], 0)

    def test_17_active_indoor_and_finished_outdoor_are_preserved(self) -> None:
        now = self.seed_weather_shift_plan(active=True)
        plan = self.engine.storage.load_plan("hajimi", "2026-12-03")
        plan.blocks[0].poi_id, plan.blocks[0].is_indoor = "city_park", False
        plan.blocks[1].poi_id, plan.blocks[1].poi_name, plan.blocks[1].is_indoor = "nearby_cafe", "街角咖啡馆", True
        self.engine.storage.save_plan(plan)
        self.engine.storage.save_weather(WeatherSnapshot("2026-12-03", "中雨", "rain", 12, 19, 90))
        self.assertTrue(self.engine.auto_adapt_weather_shift("hajimi", now)[0])
        after = self.engine.storage.load_plan("hajimi", "2026-12-03")
        self.assertEqual(after.blocks[0].to_dict(), plan.blocks[0].to_dict())
        self.assertEqual(after.blocks[1].to_dict(), plan.blocks[1].to_dict())
        self.assertTrue(after.blocks[-1].is_indoor)
        cmap = self.engine.ensure_default_city_map()
        for before, block in zip(after.blocks[1:], after.blocks[2:]):
            travel = estimate_travel_minutes(cmap, cmap.get_poi(before.poi_id), cmap.get_poi(block.poi_id))
            gap = datetime.fromisoformat(block.start_at) - datetime.fromisoformat(before.end_at)
            self.assertGreaterEqual(gap.total_seconds(), travel * 60)

    def test_18_closed_indoor_preference_falls_back_to_home(self) -> None:
        now = self.seed_weather_shift_plan()
        cmap = self.engine.ensure_default_city_map()
        cmap.get_poi("nearby_cafe").open_hours = "18:00-21:00"
        self.engine.save_city_map(cmap)
        self.engine.storage.save_weather(WeatherSnapshot("2026-12-03", "中雨", "rain", 12, 19, 90))
        self.assertTrue(self.engine.auto_adapt_weather_shift("hajimi", now)[0])
        after = self.engine.storage.load_plan("hajimi", "2026-12-03")
        self.assertTrue(all(b.poi_id == "home" for b in after.blocks))


    def test_19_daily_shops_planning_weather_and_memory(self) -> None:
        import json
        from core.planner import generate_daily_plan, adapt_plan_to_weather

        preset = json.loads((PLUGIN_ROOT / "presets/nanchang_jiulonghu_draft.json").read_text(encoding="utf-8"))
        from core.models import CityMap
        self.engine.save_city_map(CityMap.from_dict(preset))
        day = "2026-12-03"
        shops = self.engine.get_daily_shops(day)
        tomorrow = self.engine.get_daily_shops("2026-12-04")
        self.assertIn(len(shops), (3, 4))
        self.assertNotEqual([s.to_dict() for s in shops], [s.to_dict() for s in tomorrow])
        self.assertEqual([s.to_dict() for s in shops], [s.to_dict() for s in self.engine.get_daily_shops(day)])
        city_map = self.engine.city_map_for_date(day)
        for shop in shops:
            anchor = city_map.get_poi(shop.anchor_poi_id)
            self.assertLessEqual(abs(shop.norm_x - anchor.norm_x), 12)
            self.assertLessEqual(abs(shop.norm_y - anchor.norm_y), 12)
        profile = CharacterProfile("shopper", "shopper", "", preferred_categories=[shops[0].category])
        clear = WeatherSnapshot(day, "晴", "clear", 15, 22, 0)
        async def llm(prompt):
            self.assertIn(shops[0].shop_id, prompt)
            return json.dumps({"blocks": [{"start_hhmm": "12:00", "end_hhmm": "13:00", "poi_id": shops[0].shop_id, "activity": "喝茶"}]})
        plan, _ = asyncio.run(generate_daily_plan(profile, city_map, clear, day, {}, llm_fn=llm))
        self.assertTrue(any(block.poi_id == shops[0].shop_id for block in plan.blocks))
        outdoor = city_map.get_poi("nit_campus")
        rain_plan = DailyPlan("shopper", day, "晴", [PlanBlock("out", f"{day}T12:00:00+08:00", f"{day}T13:00:00+08:00", outdoor.poi_id, outdoor.name, False, "散步")])
        # 限定候选地点，检验每日小店可作为室内替代并保留通勤计算。
        shop_map = CityMap.from_dict(city_map.to_dict())
        shop_map.pois = [p for p in shop_map.pois if p.poi_id in {"home", outdoor.poi_id, shops[0].shop_id}]
        ok, _, adapted, _ = adapt_plan_to_weather(rain_plan, profile, shop_map, WeatherSnapshot(day, "雨", "rain", 12, 19, 90), datetime(2026, 12, 3, 9, tzinfo=self.tz))
        self.assertTrue(ok)
        self.assertEqual(adapted.blocks[0].poi_id, shops[0].shop_id)
        for _ in range(3):
            result = self.engine.memory.record_poi_visit("shopper", shops[0].shop_id, shops[0].name, visit_date=day)
        self.assertEqual(result["promoted_memories"], [])
        self.assertEqual(self.engine.memory.retrieve_memories("shopper")["location"], [])
        self.assertEqual(len(self.engine.memory.list_daily_snapshots("shopper", day)), 3)
        state = self.engine.get_structured_widget_state("shopper", datetime(2026, 12, 3, 9, tzinfo=self.tz))
        self.assertEqual(state["daily_shops"], [s.to_dict() for s in shops])


    def test_20_amap_web_import_projection_and_pagination(self) -> None:
        calls = []

        def http(url):
            parsed = urlparse(url)
            query = parse_qs(parsed.query)
            calls.append(parsed.path)
            self.assertEqual(query["key"], ["test-key"])
            if parsed.path.endswith("geocode/geo"):
                return {"status": "1", "geocodes": [{"location": "121.47,31.23"}]}
            category = query["types"][0]
            if query["page"] == ["2"]:
                return {"status": "1", "pois": []}
            count = 25 if category == "150500" else 1
            return {"status": "1", "pois": [
                {"id": f"{category}_{i}", "name": category, "location": "121.48,31.24"}
                for i in range(count)
            ]}

        city_map = auto_import_city_map("测试地址", amap_web_key="test-key", http_fn=http)
        self.assertEqual(city_map.source, "amap_web")
        self.assertEqual(len(calls), 9)
        categories = {poi.category for poi in city_map.pois}
        self.assertTrue({"home", "metro", "bus_stop", "museum", "campus", "park", "mall", "food_street"} <= categories)
        for poi in city_map.pois:
            self.assertTrue(50 <= poi.norm_x <= 950)
            self.assertTrue(50 <= poi.norm_y <= 950)
            if poi.category != "home":
                self.assertGreater(poi.norm_x, 500)
                self.assertLess(poi.norm_y, 500)
        metro = next(p for p in city_map.pois if p.category == "metro")
        self.assertFalse(metro.is_indoor)
        self.assertGreater(estimate_travel_minutes(city_map, city_map.get_poi("home"), metro), 0)

    def test_21_osm_import_without_key(self) -> None:
        def http(url):
            if "nominatim" in url:
                return [{"lat": "31.23", "lon": "121.47"}]
            query = parse_qs(urlparse(url).query)["data"][0]
            self.assertIn("around:4000", query)
            self.assertIn('"bus_stop"', query)
            tags = [{"station": "subway"}, {"highway": "bus_stop"},
                    {"leisure": "park"}, {"shop": "mall"},
                    {"amenity": "university"}, {"amenity": "food_court"},
                    {"tourism": "museum"}]
            return {"elements": [
                {"type": "way", "id": i, "center": {"lat": 31.22, "lon": 121.46},
                 "tags": {"name": f"地点{i}", **tag}}
                for i, tag in enumerate(tags)
            ]}

        city_map = asyncio.run(self.engine.auto_import_map_by_address("测试市", http_fn=http))
        self.assertEqual(city_map.source, "openstreetmap")
        self.assertEqual(len(city_map.pois), 8)
        self.assertEqual(self.engine.storage.load_city_map().to_dict(), city_map.to_dict())
        for poi in city_map.pois[1:]:
            self.assertLess(poi.norm_x, 500)
            self.assertGreater(poi.norm_y, 500)

    def test_22_poi_crud_home_and_settings_persistence(self) -> None:
        self.engine.upsert_poi(poi_id="stop", name="公交站", category="bus_stop", norm_x=600, norm_y=400, is_indoor=True)
        updated = self.engine.upsert_poi(poi_id="stop", name="新站名")
        self.assertEqual(updated.norm_x, 600)
        self.assertFalse(updated.is_indoor)
        self.engine.set_home_poi("stop")
        self.assertEqual([p.poi_id for p in self.engine.ensure_default_city_map().pois if p.category == "home"], ["stop"])
        self.assertTrue(self.engine.delete_poi("stop"))
        self.assertTrue(any(p.category == "home" for p in self.engine.ensure_default_city_map().pois))
        self.assertFalse(self.engine.delete_poi("missing"))
        with self.assertRaises(ValueError):
            self.engine.upsert_poi(name="无效", norm_x=float("nan"))
        result = self.engine.update_panel_settings({"amap_web_key": "secret-test", "model_family": "sdxl"})
        self.assertTrue(result["has_amap_key"])
        self.assertNotIn("secret-test", json.dumps(result))
        self.engine.update_panel_settings({"amap_web_key": "", "model_family": "anima"}, initial=True)
        reopened = CityLifeEngine(self.data_dir, enable_desktop_toast=False)
        self.assertEqual(reopened.get_panel_settings(), result)
        self.assertFalse(self.engine.update_panel_settings({"amap_web_key": ""})["has_amap_key"])

    def test_23_console_rest_cors_and_key_redaction(self) -> None:
        server = CityLifeHTTPServer(self.engine, port=0)
        server.start()
        base = f"http://127.0.0.1:{server._httpd.server_address[1]}"

        def request(path, body=None, method=None):
            raw = json.dumps(body).encode() if body is not None else None
            req = Request(base + path, raw, {"Content-Type": "application/json"}, method=method)
            try:
                response = urlopen(req, timeout=10)
            except HTTPError as exc:
                response = exc
            with response:
                self.assertEqual(response.headers["Access-Control-Allow-Origin"], "*")
                self.assertEqual(response.headers["Access-Control-Allow-Methods"], "GET, POST, OPTIONS")
                self.assertEqual(response.headers["Access-Control-Allow-Headers"], "Content-Type")
                payload = response.read()
                ctype = response.headers.get("Content-Type", "")
                if "application/json" in ctype or not payload:
                    return response.status, json.loads(payload) if payload else {}
                return response.status, {"html": payload.decode("utf-8", "replace")}

        try:
            self.assertEqual(request("/settings", method="OPTIONS")[0], 204)
            result = request("/settings", {"amap_web_key": "secret-test", "model_family": "sdxl"})[1]
            self.assertNotIn("secret-test", json.dumps(result))
            self.assertTrue(request("/settings")[1]["settings"]["has_amap_key"])
            result = request("/map/poi", {"poi_id": "station", "name": "地铁站", "category": "metro"})[1]
            self.assertFalse(result["poi"]["is_indoor"])
            result = request("/map/poi", {"poi": {"poi_id": "station"}, "set_home": True})[1]
            self.assertEqual(result["poi"]["category"], "home")
            self.assertTrue(request("/map/poi/delete", {"poi_id": "station"})[1]["deleted"])
            self.assertEqual(request("/settings", {"model_family": "bad"})[0], 400)
            self.assertEqual(request("/settings", ["invalid"])[0], 400)
            self.assertEqual(request("/missing")[0], 404)
            self.assertEqual(request("/panel/%2e%2e/%2e%2e/main.py")[0], 404)
            self.assertEqual(request("/panel/missing-asset.js")[0], 404)
            panel_status, panel_body = request("/panel")
            self.assertEqual(panel_status, 200)
            self.assertIn("城市生活", panel_body.get("html", ""))
            cmap = self.engine.ensure_default_city_map()
            with patch.object(self.engine, "auto_import_map_by_address", new=AsyncMock(return_value=cmap)) as importer:
                self.assertTrue(request("/map/auto_import", {"address_or_city": "上海"})[1]["ok"])
                importer.assert_awaited_once()
            weather = WeatherSnapshot("2026-12-04", "晴", "clear", 15, 22, 0)
            with patch.object(self.engine, "refresh_weather", new=AsyncMock(return_value=weather)):
                result = request("/plan/generate", {"character_ids": ["hajimi"], "date": weather.date})[1]
                self.assertTrue(request("/plan/reject", {"character_id": "hajimi", "date": weather.date, "feedback": "多休息"})[1]["ok"])
            self.assertIn("hajimi", result["plans"])
            self.assertTrue(Path(request("/backup", {})[1]["backup_path"]).is_file())
        finally:
            server.stop()

    def test_24_import_failure_preserves_map_and_hides_key(self) -> None:
        original = self.engine.ensure_default_city_map().to_dict()
        self.engine.update_panel_settings({"amap_web_key": "secret-test"})

        def failed(url):
            raise RuntimeError(url)

        with self.assertRaises(ValueError) as context:
            asyncio.run(self.engine.auto_import_map_by_address("测试地址", http_fn=failed))
        self.assertNotIn("secret-test", str(context.exception))
        self.assertEqual(original, self.engine.ensure_default_city_map().to_dict())
        for radius in (0, -1, float("nan"), 51):
            with self.assertRaises(ValueError):
                auto_import_city_map("地址", radius, http_fn=failed)

    def test_25_transit_points_in_planning_and_rain(self) -> None:
        from core.planner import generate_daily_plan, _select_candidate_pois

        self.engine.upsert_poi(poi_id="metro", name="地铁站", category="metro", norm_x=520, norm_y=510)
        self.engine.upsert_poi(poi_id="bus", name="公交站", category="bus_stop", norm_x=540, norm_y=510)
        city_map = self.engine.ensure_default_city_map()
        profile = CharacterProfile("traveller", "旅人", "喜欢坐车")
        weather = WeatherSnapshot("2026-12-04", "晴", "clear", 15, 22, 0)
        candidates = _select_candidate_pois(city_map, profile, weather)
        self.assertTrue({"metro", "bus"} <= {p.poi_id for p in candidates})

        async def llm(prompt):
            self.assertIn("bus_stop", prompt)
            self.assertIn("metro", prompt)
            return json.dumps({"blocks": [
                {"start_hhmm": "10:00", "end_hhmm": "11:00", "poi_id": "metro", "activity": "等车中转"},
                {"start_hhmm": "12:00", "end_hhmm": "13:00", "poi_id": "bus", "activity": "路过公交站"},
            ]})

        plan, _ = asyncio.run(generate_daily_plan(profile, city_map, weather, weather.date, {}, llm_fn=llm))
        self.assertTrue({"metro", "bus"} <= {b.poi_id for b in plan.blocks})
        self.assertTrue(all(not b.is_indoor for b in plan.blocks if b.poi_id in {"metro", "bus"}))
        rainy = WeatherSnapshot(weather.date, "雨", "rain", 15, 22, 90)
        self.assertFalse({"metro", "bus"} & {p.poi_id for p in _select_candidate_pois(city_map, profile, rainy)})

    def test_26_owner_schedule_override_midnight_and_context(self) -> None:
        self.engine.save_owner_schedule({
            "weekday": [{"start_hhmm": "09:00", "end_hhmm": "18:00", "state": "busy", "poi_id": "office"},
                        {"start_hhmm": "23:00", "end_hhmm": "07:00", "state": "sleep"}],
            "weekend": [{"start_hhmm": "10:00", "end_hhmm": "20:00", "state": "free"}],
            "overrides": {"2026-12-04": [{"start_hhmm": "22:00", "end_hhmm": "02:00", "state": "busy"}]},
        })
        at = lambda value: datetime.fromisoformat(value).replace(tzinfo=self.tz)
        self.assertEqual(self.engine.get_owner_status_at(at("2026-12-03T10:00"))["state"], "busy")
        self.assertEqual(self.engine.get_owner_status_at(at("2026-12-03T02:00"))["state"], "sleep")
        self.assertEqual(self.engine.get_owner_status_at(at("2026-12-04T10:00"))["state"], "free")
        self.assertEqual(self.engine.get_owner_status_at(at("2026-12-04T23:00"))["state"], "busy")
        self.assertEqual(self.engine.get_owner_status_at(at("2026-12-05T01:00"))["state"], "busy")
        self.assertIn("不打扰", self.engine.build_silent_context_note("a", at("2026-12-03T10:00")))
        self.assertIn("约饭", self.engine.build_silent_context_note("a", at("2026-12-05T12:00")))
        reloaded = CityLifeEngine(self.data_dir, enable_desktop_toast=False)
        self.assertEqual(reloaded.get_owner_schedule().to_dict(), self.engine.get_owner_schedule().to_dict())
        with self.assertRaises(ValueError):
            self.engine.save_owner_schedule({"weekday": [{"start_hhmm": "25:00", "end_hhmm": "10:00"}]})

    def test_27_building_defaults_custom_prices_and_gift_roundtrip(self) -> None:
        poi = self.engine.upsert_poi({"poi_id": "books", "name": "书店", "category": "bookstore"})
        self.assertEqual((poi.price_min, poi.price_max), (30, 65))
        poi = self.engine.upsert_poi({"poi_id": "books", "price_min": 8, "price_max": 15,
                                      "services": ["阅读"], "gift_candidates": ["手作书签"]})
        self.assertEqual(poi.price_min, 8)
        gift = self.engine.buy_gift("a", "books", "手作书签", operation_key="one")
        self.assertEqual(self.engine.buy_gift("a", "books", "手作书签", operation_key="one"), gift)
        self.assertEqual(self.engine.storage.get_economy("a")["wallet"]["balance"], 92)
        self.assertEqual(self.engine.deliver_gift("a", gift["gift_id"])["status"], "delivered")
        self.engine.deliver_gift("a", gift["gift_id"])
        with self.engine.storage._connect() as conn:
            memories = conn.execute("SELECT event_type FROM long_term_memories WHERE character_id='a'").fetchall()
        self.assertEqual([r[0] for r in memories], ["owner_interaction", "owner_interaction"])
        with self.assertRaises(ValueError):
            self.engine.deliver_gift("other", gift["gift_id"])
        with self.assertRaises(ValueError):
            self.engine.upsert_poi({"poi_id": "books", "price_min": -1})

    def test_28_consumption_ledger_snapshot_and_no_long_term_memory(self) -> None:
        cmap = self.engine.ensure_default_city_map()
        cafe = next(p for p in cmap.pois if p.category == "cafe")
        block = PlanBlock("drink", "2026-12-03T10:00:00+08:00", "2026-12-03T11:00:00+08:00",
                          cafe.poi_id, cafe.name, True, "买奶茶", transport_mode="bus",
                          travel_cost=2, activity_cost=15)
        self.engine.storage.save_plan(DailyPlan("a", "2026-12-03", "晴", [block]))
        now = datetime(2026, 12, 3, 10, 30, tzinfo=self.tz)
        self.engine.get_structured_widget_state("a", now)
        self.engine.get_structured_widget_state("a", now)
        economy = self.engine.storage.get_economy("a")
        self.assertEqual(economy["wallet"]["balance"], 103)
        self.assertEqual(len(economy["ledger_entries"]), 3)
        with self.engine.storage._connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM long_term_memories").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM daily_snapshots").fetchone()[0], 2)

    def test_29_real_distance_limits_budget_and_custom_transport(self) -> None:
        from core.transport import DEFAULT_MODES, TransportMode, plan_trip
        from core.planner import apply_life_constraints
        home = CityPOI("home", "家", "home", 0, 0, is_indoor=True)
        park = CityPOI("near", "附近公园", "park", 20, 0)
        far = CityPOI("far", "远处书店", "bookstore", 800, 0, is_indoor=True)
        stations = [CityPOI("s1", "起点公交站", "bus_stop", 10, 0),
                    CityPOI("s2", "终点公交站", "bus_stop", 790, 0)]
        cmap = CityMap("城", 0, 0, map_width_km=10, source="amap_web", pois=[home, park, far, *stations])
        walking = [DEFAULT_MODES[0]]
        self.assertIsNone(plan_trip(cmap, home, far, "clear", 100, walking))
        self.assertIsNone(plan_trip(cmap, home, far, "rain", 0, DEFAULT_MODES))
        trip = plan_trip(cmap, home, far, "clear", 2, DEFAULT_MODES)
        self.assertEqual(trip["transport_mode"], "bus")
        self.assertEqual(trip["travel_cost"], 2)
        self.assertEqual(trip["transit_stops"], ["起点公交站", "终点公交站"])
        block = PlanBlock("far", "2026-12-03T10:00:00+08:00", "2026-12-03T11:00:00+08:00", "far", far.name, True, "买书")
        plan = DailyPlan("a", "2026-12-03", "晴", [block])
        apply_life_constraints(plan, cmap, 0, walking)
        self.assertIn(block.poi_id, {"home", "near", "s1"})
        self.assertEqual(block.travel_cost, 0)
        scooter = TransportMode("scooter", "小电驴", 20, 20, 0)
        self.engine.save_transport_modes({"mode": scooter.to_dict()})
        self.assertEqual(plan_trip(cmap, home, far, "clear", 0, [scooter])["transport_mode"], "scooter")
        self.assertIn("scooter", [m.mode_id for m in self.engine.get_transport_modes()])
        self.engine.save_transport_modes({"action": "delete", "mode_id": "scooter"})
        self.assertNotIn("scooter", [m.mode_id for m in self.engine.get_transport_modes()])

    def test_30_new_rest_routes_and_legacy_state_fields(self) -> None:
        server = CityLifeHTTPServer(self.engine, port=0)
        server.start()
        base = f"http://127.0.0.1:{server._httpd.server_port}"

        def call(path, data=None):
            request = Request(base + path, data=json.dumps(data).encode() if data is not None else None,
                              headers={"Content-Type": "application/json"})
            with urlopen(request, timeout=10) as response:
                return json.loads(response.read())
        try:
            call("/owner_schedule", {"weekday": [{"start_hhmm": "09:00", "end_hhmm": "18:00", "state": "busy"}]})
            self.assertEqual(call("/owner_schedule")["owner_schedule"]["weekday"][0]["state"], "busy")
            call("/economy", {"character_id": "a", "amount": 20, "allowance_daily": 10})
            self.assertEqual(call("/economy?character_id=a")["wallet"]["balance"], 120)
            call("/transports", {"mode": {"mode_id": "scooter", "name": "小电驴", "speed_kmh": 20, "max_distance_km": 12}})
            self.assertIn("scooter", [m["mode_id"] for m in call("/transports")["transport_modes"]])
            poi = self.engine.upsert_poi({"poi_id": "gift", "name": "书店", "category": "bookstore"})
            gift = call("/economy", {"action": "buy_gift", "character_id": "a", "poi_id": poi.poi_id, "name": "书签"})["gift"]
            self.assertEqual(call("/gifts/deliver", {"character_id": "a", "gift_id": gift["gift_id"]})["gift"]["status"], "delivered")
            state = call("/state?character_id=a")
            self.assertTrue({"owner_status", "wallet", "gifts", "transport_modes", "plan", "weather", "active_block", "memories"} <= state.keys())
            with self.assertRaises(HTTPError) as error:
                call("/transports", {"mode": {"mode_id": "bad", "name": "错", "speed_kmh": 0, "max_distance_km": 2}})
            self.assertEqual(error.exception.code, 400)
        finally:
            server.stop()

    def test_31_planner_owner_and_bus_charge_through_engine(self) -> None:
        from core.transport import DEFAULT_MODES
        self.engine.save_city_map(CityMap("测试城", 0, 0, 10, "amap_web", [
            CityPOI("home", "家", "home", 0, 0, is_indoor=True),
            CityPOI("far", "远处公园", "park", 800, 0),
            CityPOI("start", "起点站", "bus_stop", 0, 0),
            CityPOI("end", "终点站", "bus_stop", 800, 0),
        ]))
        self.engine.save_transport_modes({"modes": [m.to_dict() for m in DEFAULT_MODES if m.mode_id in {"walk", "bus"}]})
        self.engine.save_owner_schedule({"weekday": [{"start_hhmm": "09:00", "end_hhmm": "18:00", "state": "busy"}]})
        weather = WeatherSnapshot("2026-12-03", "晴", "clear", 10, 20, 0)

        async def llm(prompt):
            return json.dumps({"blocks": [{"start_hhmm": "10:00", "end_hhmm": "11:00", "poi_id": "far", "activity": "逛公园"}]})

        with patch.object(self.engine, "refresh_weather", new=AsyncMock(return_value=weather)):
            result = asyncio.run(self.engine.plan_for_date(["a"], weather.date, llm_fn=llm, allow_auto_review=False))
        block = result["plans"]["a"]["blocks"][0]
        self.assertEqual(block["transport_mode"], "bus")
        self.assertIn("不打扰", block["activity"])
        state = self.engine.get_structured_widget_state("a", datetime(2026, 12, 3, 10, 30, tzinfo=self.tz))
        self.assertEqual(state["wallet"]["balance"], 118)
        self.assertEqual(state["active_block"]["travel_cost"], 2)

    def test_32_concurrent_settlement_and_insufficient_funds_are_atomic(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        block = PlanBlock("cost", "2026-12-03T10:00:00+08:00", "2026-12-03T11:00:00+08:00",
                          "cafe", "咖啡店", True, "喝茶", travel_cost=2, activity_cost=15)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.engine.storage.settle_block("a", "2026-12-03", block, block.start_at), range(8)))
        self.assertTrue(all(results))
        economy = self.engine.storage.get_economy("a")
        self.assertEqual(economy["wallet"]["balance"], 83)
        self.assertEqual(len(economy["ledger_entries"]), 2)
        block.block_id = "expensive"
        block.activity_cost = 100
        self.assertFalse(self.engine.storage.settle_block("a", "2026-12-03", block, block.start_at))
        self.assertEqual(self.engine.storage.get_economy("a"), economy)

    def test_33_metro_fares_rain_and_transport_persistence(self) -> None:
        from core.transport import DEFAULT_MODES, plan_trip
        origin = CityPOI("origin", "出发地", "home", 0, 0)
        target = CityPOI("target", "目的地", "park", 800, 0)
        cmap = CityMap("城", 0, 0, 10, "amap_web", [origin, target,
            CityPOI("m1", "西站", "metro", 0, 0),
            CityPOI("m2", "东站", "metro", 800, 0)])
        metro = [m for m in DEFAULT_MODES if m.mode_id == "metro"]
        trip = plan_trip(cmap, origin, target, "rain", 5, metro)
        self.assertEqual(trip["travel_cost"], 5)
        self.assertEqual(trip["travel_minutes"], 27)
        self.assertEqual(trip["transit_stops"], ["西站", "东站"])
        self.assertIsNone(plan_trip(cmap, origin, target, "rain", 4.99, metro))
        self.engine.save_transport_modes({"mode": {"mode_id": "bike", "enabled": False}})
        reloaded = CityLifeEngine(self.data_dir, enable_desktop_toast=False)
        self.assertFalse(next(m for m in reloaded.get_transport_modes() if m.mode_id == "bike").enabled)
        with self.assertRaises(ValueError):
            self.engine.update_economy("a", {"amount": float("nan")})

    def test_34_panel_contract_roundtrip(self) -> None:
        from urllib import request
        from core.server import CityLifeHTTPServer
        from core.models import now_in_tz

        srv = CityLifeHTTPServer(self.engine, host="127.0.0.1", port=0)
        srv.start()
        try:
            port = srv._httpd.server_address[1]
            def call(path: str, body: dict | None = None) -> dict:
                req = request.Request(f"http://127.0.0.1:{port}{path}", method="POST" if body is not None else "GET",
                                      data=json.dumps(body).encode() if body is not None else None,
                                      headers={"Content-Type": "application/json"})
                with request.urlopen(req, timeout=5) as resp:
                    return json.loads(resp.read().decode())

            # 1) /economy GET + POST daily_allowance & amount + /gifts/deliver
            econ = call("/economy?character_id=hajimi")
            self.assertIn("economy", econ)
            self.assertEqual(econ["economy"]["balance"], 100.0)
            self.assertEqual(econ["economy"]["daily_allowance"], 20.0)
            updated = call("/economy", {"character_id": "hajimi", "daily_allowance": 66.0, "amount": 25.0})
            self.assertEqual(updated["economy"]["balance"], 125.0)
            self.assertEqual(updated["economy"]["daily_allowance"], 66.0)
            self.assertEqual(updated["economy"]["transactions"][0]["amount"], 25.0)

            poi = self.engine.upsert_poi({"poi_id": "books", "name": "书店", "category": "bookstore",
                                          "price_min": 12, "price_max": 20, "gift_candidates": ["明信片"]})
            gift = call("/economy", {"action": "buy_gift", "character_id": "hajimi", "poi_id": poi.poi_id, "name": "明信片"})["gift"]
            delivered = call("/gifts/deliver", {"character_id": "hajimi", "gift_id": gift["gift_id"]})
            self.assertEqual(delivered["gift"]["status"], "delivered")
            self.assertTrue(delivered["economy"]["gifts"][0]["delivered"])

            # 2) /transports GET + POST widget transports list preserving advanced backend fields
            tr = call("/transports")
            self.assertIn("transports", tr)
            self.assertIn("transport_modes", tr)
            rows = list(tr["transports"])
            rows.append({"id": "scooter_ui", "name": "小电驴", "speed_kmh": 22, "max_walk_km": 6,
                         "cost": 1.5, "enabled": True, "rain_available": False})
            saved_tr = call("/transports", {"transports": rows})
            metro = next(m for m in saved_tr["transport_modes"] if m["mode_id"] == "metro")
            self.assertEqual(metro["cost_per_km"], 0.3)
            self.assertEqual(metro["preferred_station"], "metro")
            scooter = next(m for m in saved_tr["transports"] if m["id"] == "scooter_ui")
            self.assertEqual(scooter["name"], "小电驴")
            self.assertFalse(scooter["rain_available"])

            # 3) /owner_schedule UI payload with start/end/status/today/24:00
            saved_sched = call("/owner_schedule", {"owner_schedule": {
                "weekday": [{"start": "09:00", "end": "18:00", "status": "work", "poi_id": ""},
                            {"start": "18:00", "end": "24:00", "status": "free", "poi_id": ""}],
                "weekend": [{"start": "00:00", "end": "24:00", "status": "free", "poi_id": ""}],
                "today": [{"start": "20:00", "end": "24:00", "status": "rest", "poi_id": ""}],
            }})
            self.assertEqual(saved_sched["owner_schedule"]["weekday"][0]["state"], "busy")
            self.assertEqual(saved_sched["owner_schedule"]["weekday"][1]["end_hhmm"], "00:00")
            today_key = now_in_tz(self.engine.tz_name).strftime("%Y-%m-%d")
            self.assertEqual(saved_sched["owner_schedule"]["overrides"][today_key][0]["state"], "sleep")

            # 4) /state includes all three companions (hajimi, dafeiyu, gpt) for map Q-character rendering
            state_resp = call("/state?character_id=hajimi")
            comp_ids = [c["character_id"] for c in state_resp.get("companions", [])]
            self.assertIn("hajimi", comp_ids)
            self.assertIn("dafeiyu", comp_ids)
            self.assertIn("gpt", comp_ids)

            # 5) /settings supports enable_comfy_render, Anima/SDXL, custom companion names & 3-pick sprites + tomorrow plan card
            saved_cfg = call("/settings", {"patch": {
                "enable_comfy_render": True,
                "rain_to_indoor": False,
                "image_window_start": "08:00",
                "image_window_end": "21:30",
                "auto_fill_images": True,
                "model_family": "SDXL",
                "companion_profiles": {
                    "hajimi": {"name": "咪宝", "sprite": "whale_pet"},
                    "dafeiyu": {"name": "小蓝鲸", "sprite": "coo_pet"},
                    "gpt": {"name": "小龙", "sprite": "dragon_pet"},
                },
            }})["settings"]
            self.assertTrue(saved_cfg["enable_comfy_render"])
            self.assertTrue(self.engine.is_comfy_enabled())
            self.assertEqual(saved_cfg["model_family"], "sdxl")
            self.assertEqual(saved_cfg["companion_profiles"]["hajimi"]["name"], "咪宝")
            self.assertEqual(saved_cfg["companion_profiles"]["hajimi"]["sprite"], "whale_pet")
            self.assertEqual(saved_cfg["companion_profiles"]["gpt"]["name"], "小龙")
            self.assertEqual(saved_cfg["companion_profiles"]["gpt"]["sprite"], "dragon_pet")

            tomorrow_date = state_resp["tomorrow_date"]
            weather = WeatherSnapshot(tomorrow_date, "多云", "clear", 12, 22, 0)
            with patch.object(self.engine, "refresh_weather", new=AsyncMock(return_value=weather)):
                call("/plan/generate", {"character_ids": ["hajimi", "dafeiyu", "gpt"], "date": tomorrow_date})
            refreshed = call("/state?character_id=hajimi")
            self.assertEqual(refreshed["display_name"], "咪宝")
            self.assertIsNotNone(refreshed["tomorrow_plan"])
            self.assertEqual(refreshed["tomorrow_plan"]["date"], tomorrow_date)
            self.assertGreaterEqual(len(refreshed["tomorrow_plan"]["blocks"]), 1)
            refreshed_gpt = call("/state?character_id=gpt")
            self.assertEqual(refreshed_gpt["display_name"], "小龙")
            self.assertIsNotNone(refreshed_gpt["tomorrow_plan"])
            from core.comfy_bridge import CHARACTER_VISUAL_PRESETS
            self.assertIn("gpt", CHARACTER_VISUAL_PRESETS)
            self.assertEqual(CHARACTER_VISUAL_PRESETS["gpt"]["lora_name"], "角色。ai娘大合集。anima.safetensors")
        finally:
            srv.stop()

    def test_35_comfy_bridge_render_media_and_weather_invalidation(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        from core.models import now_in_tz

        tiny_png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\x0bIDATx\x9cc`\x00\x00\x00\x02\x00\x01"
            b"\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        captured_prompts: list[dict[str, Any]] = []
        fail_workflow = False

        class FakeComfy(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/system_stats":
                    raw = b'{"system": {"comfyui_version": "test"}}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                elif self.path == "/queue":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"queue_running": [], "queue_pending": []}')
                elif self.path.startswith("/history/"):
                    pid = self.path.split("/history/", 1)[1]
                    payload = {
                        pid: {
                            "status": {"status_str": "success", "completed": True},
                            "outputs": {
                                "99": {"images": [{"filename": "scene.png", "subfolder": "", "type": "output"}]}
                            },
                        }
                    }
                    if pid == "stale-prompt":
                        payload = {}
                    elif fail_workflow:
                        payload[pid]["status"] = {"status_str": "error", "completed": False}
                    raw = json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                elif self.path.startswith("/view"):
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(tiny_png)))
                    self.end_headers()
                    self.wfile.write(tiny_png)
                else:
                    self.send_error(404)

            def do_POST(self) -> None:
                if self.path == "/prompt":
                    length = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                    captured_prompts.append(body.get("prompt", {}))
                    raw = b'{"prompt_id": "pid-test-1"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                else:
                    self.send_error(404)

        fake_comfy = ThreadingHTTPServer(("127.0.0.1", 0), FakeComfy)
        fake_thread = threading.Thread(target=fake_comfy.serve_forever, daemon=True)
        fake_thread.start()
        srv = CityLifeHTTPServer(self.engine, host="127.0.0.1", port=0)
        srv.start()
        try:
            assert srv._httpd is not None
            base = f"http://127.0.0.1:{srv._httpd.server_port}"
            self.engine.comfy.comfy_url = f"http://127.0.0.1:{fake_comfy.server_port}"
            self.engine.comfy.ollama_url = ""
            self.engine.comfy.query_fn = lambda *a, **kw: "12000, 16384, 5\n"

            today_str = now_in_tz(self.engine.tz_name).strftime("%Y-%m-%d")
            self.engine.storage.save_weather(WeatherSnapshot(today_str, "晴天", "clear", 15, 25, 0))
            self.engine.storage.save_plan(DailyPlan(
                "hajimi",
                today_str,
                "晴朗好天气",
                [
                    PlanBlock("b1", f"{today_str}T14:00:00+08:00", f"{today_str}T16:00:00+08:00", "park1", "红谷滩湿地公园", False, "晒太阳散步", status="planned", is_highlight=True, mood="开心"),
                ],
            ))
            blk = self.engine.storage.load_plan("hajimi", today_str).blocks[0].to_dict()
            daytime = datetime.fromisoformat(f"{today_str}T14:30:00")

            # 1) Disabled switch never invokes ComfyUI
            self.engine.update_panel_settings({
                "enable_comfy_render": False,
                "auto_fill_images": True,
                "image_window_start": "01:00",
                "image_window_end": "03:00",
                "model_family": "anima",
            })
            self.assertIsNone(
                self.engine.comfy.ensure_block_image("hajimi", today_str, blk, settings=self.engine.get_panel_settings(), now_dt=daytime)
            )
            self.assertEqual(len(captured_prompts), 0)

            # 2) Enabled switch but outside window & auto_fill_images=False also skips daytime render
            self.engine.update_panel_settings({"enable_comfy_render": True, "auto_fill_images": False})
            self.assertIsNone(
                self.engine.comfy.ensure_block_image("hajimi", today_str, blk, settings=self.engine.get_panel_settings(), now_dt=daytime)
            )
            self.assertEqual(len(captured_prompts), 0)

            # 3) Daytime auto-fill enabled -> renders with Hajimi & Dafeiyu Anima LoRAs, serves /media & /media/ensure
            self.engine.update_panel_settings({"enable_comfy_render": True, "auto_fill_images": True})
            pending = self.engine.comfy.cache_dir / "city_life_vram.pending.json"
            pending.parent.mkdir(parents=True, exist_ok=True)
            pending.write_text(json.dumps({
                "base_url": self.engine.comfy.comfy_url, "prompt_id": "stale-prompt",
            }), encoding="utf-8")
            photo = self.engine.comfy.ensure_block_image("hajimi", today_str, blk, settings=self.engine.get_panel_settings(), now_dt=daytime)
            self.assertIsNotNone(photo)
            self.assertFalse(pending.exists())
            self.assertTrue(photo.is_file())
            self.assertEqual(len(captured_prompts), 1)
            self.assertIn("Gemini", captured_prompts[0]["90"]["inputs"]["lora_name"])

            self.engine.storage.save_plan(DailyPlan(
                "dafeiyu",
                today_str,
                "晴朗好天气",
                [PlanBlock("db1", f"{today_str}T14:00:00+08:00", f"{today_str}T16:00:00+08:00", "park1", "红谷滩湿地公园", False, "outdoor park stroll", status="planned", is_highlight=True, mood="开心")],
            ))
            d_blk = self.engine.storage.load_plan("dafeiyu", today_str).blocks[0].to_dict()
            d_photo = self.engine.comfy.ensure_block_image("dafeiyu", today_str, d_blk, settings=self.engine.get_panel_settings(), now_dt=daytime)
            self.assertIsNotNone(d_photo)
            self.assertTrue(d_photo.is_file())
            self.assertEqual(captured_prompts[1]["90"]["inputs"]["lora_name"], "角色_大肥鱼_Anima_e08.safetensors")
            self.assertEqual(captured_prompts[1]["90"]["inputs"]["strength_clip"], 0.0)
            self.assertIn("dafeiyu_whale", captured_prompts[1]["67"]["inputs"]["text"])

            state = self.engine.get_structured_widget_state("hajimi", now=datetime.fromisoformat(f"{today_str}T14:30:00+08:00"))
            img_url = state["active_block"]["image_url"]
            self.assertTrue(img_url.startswith("/media?"))
            with urlopen(base + img_url, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "image/png")
                self.assertEqual(resp.read(), tiny_png)

            with self.assertRaises(HTTPError) as err:
                urlopen(base + f"/media?date={today_str}&character_id=hajimi&file=../../evil.png", timeout=3)
            self.assertEqual(err.exception.code, 404)

            req = Request(base + "/media/ensure", data=json.dumps({"character_id": "hajimi", "date": today_str, "block": blk}).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
            with urlopen(req, timeout=3) as resp:
                ensured = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(ensured["ok"])
                self.assertEqual(ensured["image_url"], img_url)

            # 4) Weather shift to rain invalidates cached outdoor image & clears image_url
            self.engine.storage.save_weather(WeatherSnapshot(today_str, "大雨", "rain", 14, 18, 12.0))
            ok_adapt, _ = self.engine.auto_adapt_weather_shift("hajimi", now=datetime.fromisoformat(f"{today_str}T13:30:00+08:00"))
            self.assertTrue(ok_adapt)
            state_after = self.engine.get_structured_widget_state("hajimi", now=datetime.fromisoformat(f"{today_str}T14:30:00+08:00"))
            self.assertEqual(state_after["active_block"]["image_url"], "")

            # 5) /plan/generate respects per-action with_images checkbox (False skips Comfy, True prepares tomorrow images)
            from unittest.mock import AsyncMock, patch
            from core.models import now_in_tz as _now_tz
            tomorrow_str = (_now_tz(self.engine.tz_name) + timedelta(days=1)).strftime("%Y-%m-%d")
            tomorrow_weather = WeatherSnapshot(tomorrow_str, "晴天", "clear", 12, 23, 0)
            with patch.object(self.engine, "refresh_weather", new=AsyncMock(return_value=tomorrow_weather)):
                req_no_img = Request(base + "/plan/generate", data=json.dumps({"character_ids": ["hajimi"], "date": tomorrow_str, "with_images": False}).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
                with urlopen(req_no_img, timeout=5) as resp:
                    res_no_img = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(res_no_img["rendered_images"], 0)
                req_with_img = Request(base + "/plan/generate", data=json.dumps({"character_ids": ["hajimi"], "date": tomorrow_str, "with_images": True}).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
                with urlopen(req_with_img, timeout=8) as resp:
                    res_with_img = json.loads(resp.read().decode("utf-8"))
                    self.assertGreaterEqual(res_with_img["rendered_images"], 1)
            tm_state = self.engine.get_structured_widget_state("hajimi")
            self.assertTrue(any(b.get("image_url", "").startswith("/media?") for b in tm_state["tomorrow_plan"]["blocks"]))

            # 6) ComfyUI workflow failure keeps the saved plan and the HTTP response.
            # The successful render used both daily credits. Check the cap first,
            # then reserve a third test-only credit to actually reach the fake error.
            fail_workflow = True
            with patch.object(self.engine, "refresh_weather", new=AsyncMock(return_value=tomorrow_weather)):
                with urlopen(req_with_img, timeout=8) as resp:
                    exhausted = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(exhausted["rendered_images"], 0)
            self.assertNotIn("image_error", exhausted)
            self.engine.update_panel_settings({"character_daily_image_quotas":{"hajimi":3}})
            with patch.object(self.engine, "refresh_weather", new=AsyncMock(return_value=tomorrow_weather)):
                with urlopen(req_with_img, timeout=8) as resp:
                    self.assertEqual(resp.status, 200)
                    failed_images = json.loads(resp.read().decode("utf-8"))
            self.assertIn("hajimi", failed_images["plans"])
            self.assertEqual(failed_images["rendered_images"], 0)
            self.assertEqual(failed_images["image_error"], "配图生成暂未完成：ComfyUI 工作流执行失败")
            self.assertIn(failed_images["image_error"], failed_images["warnings"]["hajimi"])
            self.assertIsNotNone(self.engine.storage.load_plan("hajimi", tomorrow_str))
        finally:
            srv.stop()
            fake_comfy.shutdown()
            fake_comfy.server_close()
            fake_thread.join(timeout=2)

    def test_36_feedback_separator_and_empty_import_guard(self) -> None:
        from unittest.mock import AsyncMock, patch

        # 1) owner_status_at appends clean separator " · " without stray "?"
        cmap = self.engine.ensure_default_city_map()
        day = "2026-12-06"
        w = WeatherSnapshot(day, "晴", "clear", 14, 22, 0)
        self.engine.storage.save_weather(w)
        with patch.object(self.engine, "refresh_weather", new=AsyncMock(return_value=w)):
            asyncio.run(self.engine.plan_for_date(["hajimi"], target_date=day))
        loaded = self.engine.storage.load_plan("hajimi", day)
        self.assertIsNotNone(loaded)
        for blk in loaded.blocks:  # type: ignore[union-attr]
            self.assertNotIn("?这会儿", blk.activity)

        # 2) reject_tomorrow_plan honors deterministic feedback (e.g. stay home)
        with patch.object(self.engine, "refresh_weather", new=AsyncMock(return_value=w)):
            ok, _, updated = asyncio.run(
                self.engine.reject_tomorrow_plan("hajimi", "明天想不出门在家休息", target_date=day)
            )
        self.assertTrue(ok)
        self.assertIsNotNone(updated)
        self.assertTrue(all(b.poi_id == "home" for b in updated.blocks))  # type: ignore[union-attr]

        # 3) Empty OSM result raises ValueError and preserves existing city_map
        before_count = len(cmap.pois)
        def empty_http(url):
            if "nominatim" in url:
                return [{"lat": "31.23", "lon": "121.47"}]
            return {"elements": []}

        with self.assertRaises(ValueError):
            asyncio.run(self.engine.auto_import_map_by_address("空地点", http_fn=empty_http))
        self.assertEqual(len(self.engine.ensure_default_city_map().pois), before_count)

    def test_37_emotion_mood_bridge_for_planner_and_diary_comfy(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        from core.planner import generate_daily_plan

        # 1) Emotion HTTP read-only fetch succeeds and stays fault-tolerant when offline
        calls = []
        payload = {
            "ok": True,
            "enabled": True,
            "hint": "心里有点委屈",
            "mood_tags": ["委屈"],
            "tendency": "indoor_rest",
            "tendency_note": "今天精力偏低，明天适合宅家或找室内热食",
            "comfy_tags": "warm golden indoor glow, resting chin on hand, lazy gentle smile",
        }

        class MoodHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append((self.command, self.path))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

            def log_message(self, *_):
                return

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MoodHandler)
        t = Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            self.engine.emotion_engine_url = f"http://127.0.0.1:{srv.server_port}"
            fetched = self.engine._fetch_emotion_mood_hint("hajimi")
            self.assertEqual(fetched["tendency"], "indoor_rest")
            self.assertEqual(calls[0][0], "GET")
            self.assertTrue(calls[0][1].startswith("/mood_prompt_hint?character_id=hajimi"))
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

        # Unreachable URL quietly returns {}
        self.assertEqual(self.engine._fetch_emotion_mood_hint("hajimi"), {})

        # 2) LLM plan prompt gets mood line & deterministic plan adapts cleanly
        cmap = self.engine.ensure_default_city_map()
        prof = self.engine.get_or_create_profile("hajimi")
        w = WeatherSnapshot("2026-12-07", "多云", "cloudy", 12, 20, 0)
        seen_prompts = []

        async def fake_llm(prompt: str) -> str:
            seen_prompts.append(prompt)
            return json.dumps({"blocks": [{"start_hhmm": "10:00", "end_hhmm": "11:00", "poi_id": "home", "activity": "窝着吃热早饭", "mood": "慵懒", "is_highlight": False}]})

        asyncio.run(generate_daily_plan(prof, cmap, w, "2026-12-07", {}, llm_fn=fake_llm, mood_context=payload))
        self.assertTrue(any("心里有点委屈" in p and "明天适合宅家" in p for p in seen_prompts))

        # 3) Comfy daily diary prompt consumes comfy_tags; regular commissions never get polluted
        diary_prompt = self.engine.comfy._compose_prompt(
            "hajimi", {"poi_name": "小窝", "is_indoor": True, "mood": "惬意"}, "晴", "anima", mood_context=payload
        )
        self.assertIn("lazy gentle smile", diary_prompt)
        commission_prompt = self.engine.comfy._compose_prompt(
            "hajimi", {"poi_name": "约稿画室", "is_indoor": True, "mood": "平静", "is_commission": True}, "晴", "anima", mood_context=payload
        )
        self.assertNotIn("lazy gentle smile", commission_prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
