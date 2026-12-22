"""本周回顾与行程文案的单元测试。"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.weekly import build_week_summary, weekly_self_check
from core.engine import CityLifeEngine
from core.planner import _build_deterministic_schedule, _outing_activity
from core.models import CharacterProfile, CityMap, CityPOI, WeatherSnapshot


def make_poi(poi_id: str, name: str, category: str, indoor: bool, x: float = 400, y: float = 400) -> CityPOI:
    return CityPOI(
        poi_id=poi_id,
        name=name,
        category=category,
        norm_x=x,
        norm_y=y,
        is_indoor=indoor,
        open_hours="00:00-24:00",
    )


def make_weather(severity: str = "clear", temp_max: float = 22.0) -> WeatherSnapshot:
    return WeatherSnapshot(
        date="2026-12-06",
        condition="多云",
        severity=severity,
        temp_min_c=14.0,
        temp_max_c=temp_max,
        precip_prob_max=5,
    )


def make_profile() -> CharacterProfile:
    return CharacterProfile(
        character_id="dafeiyu",
        display_name="大肥鱼",
        persona_summary="圆滚滚的城市伙伴",
        wake_hour=8,
        sleep_hour=23,
        outing_willingness=0.8,
        max_daily_outings=3,
    )


def make_city() -> CityMap:
    pois = [
        make_poi("home", "小窝", "home", True),
        make_poi("cafe1", "慢屿手冲", "cafe", True),
        make_poi("park1", "白蛇塘公园", "park", False),
        make_poi("book1", "旧书店", "bookstore", True),
    ]
    return CityMap(city_name="星月市", center_lat=28.6, center_lon=115.8, pois=pois)


class WeeklySummaryTest(unittest.TestCase):
    def test_self_check(self) -> None:
        self.assertEqual(weekly_self_check(), [])

    def test_stats_and_card(self) -> None:
        days = [
            {
                "date": "2026-12-01",
                "spend": 26.0,
                "blocks": [
                    {"poi_id": "cafe1", "poi_name": "慢屿手冲", "status": "completed"},
                    {"poi_id": "park1", "poi_name": "白蛇塘公园", "status": "completed"},
                    {"poi_id": "home", "poi_name": "小窝", "status": "completed"},
                ],
            },
            {
                "date": "2026-12-02",
                "spend": 18.5,
                "blocks": [{"poi_id": "cafe1", "poi_name": "慢屿手冲", "status": "completed"}],
            },
        ]
        memories = [
            {"category": "location", "summary": "【新探索】第一次来到白蛇塘公园"},
            {"category": "relation", "summary": "在湾悦天地碰见了哈基米"},
        ]
        result = build_week_summary(
            "dafeiyu", "大肥鱼", "2026-12-01", "2026-12-07", days, memories,
            ["哈基米"], {"home"}, {"metro"},
        )
        self.assertEqual(result["stats"]["places"], 2)
        self.assertAlmostEqual(result["stats"]["spend"], 44.5, places=2)
        self.assertEqual(result["stats"]["meetups"], 1)
        self.assertEqual(result["stats"]["new_spots"], 1)
        self.assertEqual(result["stats"]["top_poi"], "慢屿手冲")
        self.assertTrue(3 <= len(result["highlights"]) <= 5)
        self.assertIn("44.5", result["card_html"])
        self.assertNotIn("<script", result["card_html"].lower())

    def test_empty_week(self) -> None:
        result = build_week_summary("x", "小伴", "2026-12-01", "2026-12-07", [], [], [], set(), set())
        self.assertEqual(result["stats"]["places"], 0)
        self.assertEqual(result["stats"]["spend"], 0)


class OutingActivityTest(unittest.TestCase):
    def test_hot_cafe_uses_cold_drink_in_every_variant(self) -> None:
        cafe = make_poi("cafe1", "慢屿手冲", "cafe", True)
        for variant in (0, 1, 2):
            with self.subTest(variant=variant):
                self.assertIn("点杯冰饮", _outing_activity(cafe, make_weather(temp_max=30), False, None, variant))
                self.assertIn("点杯热的", _outing_activity(cafe, make_weather(temp_max=29), False, None, variant))

    def test_three_variants_have_different_openings(self) -> None:
        poi = make_poi("cafe1", "慢屿手冲", "cafe", True)
        texts = [
            _outing_activity(poi, make_weather(), False, None, variant)
            for variant in (0, 1, 2)
        ]
        self.assertEqual(len(set(texts)), 3, texts)
        for text in texts:
            self.assertTrue(6 <= len(text) <= 60, text)

    def test_rain_text_has_no_outdoor_words(self) -> None:
        cafe = make_poi("cafe1", "慢屿手冲", "cafe", True)
        text = _outing_activity(cafe, make_weather("rain"), False, 2, 0)
        for word in ("散步", "透气", "出去走走"):
            self.assertNotIn(word, text)


class ScheduleConstraintTest(unittest.TestCase):
    def test_engine_uses_routine_visits_for_avoidance_and_favorites(self) -> None:
        city = make_city()
        profile = make_profile()
        cid = profile.character_id
        with tempfile.TemporaryDirectory() as tmp:
            engine = CityLifeEngine(Path(tmp) / "data", Path(tmp) / "backups")
            engine.memory.record_poi_visit(cid, "park1", "白蛇塘公园", "2026-12-05")
            for date in ("2026-12-04", "2026-12-05"):
                engine.memory.record_poi_visit(cid, "cafe1", "慢屿手冲", date)
            with (
                patch.object(engine, "city_map_for_date", return_value=city),
                patch.object(engine, "get_or_create_profile", return_value=profile),
                patch.object(engine, "refresh_weather", return_value=make_weather()),
                patch.object(engine.memory, "retrieve_memories", return_value={}),
                patch("core.planner._outing_activity", wraps=_outing_activity) as outing,
            ):
                result = asyncio.run(engine.plan_for_date([cid], "2026-12-06", prepare_images=False))

        visited = {block["poi_id"] for block in result["plans"][cid]["blocks"]}
        self.assertNotIn("park1", visited)
        self.assertIn("cafe1", visited)
        self.assertTrue(any(
            call.args[0].poi_id == "cafe1" and call.args[2:4] == (True, 1)
            for call in outing.call_args_list
        ))

    def test_rainy_schedule_falls_back_if_every_indoor_outing_was_recent(self) -> None:
        blocks = _build_deterministic_schedule(
            make_profile(), make_city(), make_weather("rain"), "2026-12-06",
            memories=[
                {"poi_id": poi_id, "created_at": "2026-12-05"}
                for poi_id in ("cafe1", "book1")
            ],
        )
        self.assertTrue({block.poi_id for block in blocks} & {"cafe1", "book1"})
        self.assertTrue(all(block.is_indoor for block in blocks))

    def test_unsorted_memories_use_most_recent_nonnegative_age(self) -> None:
        city = make_city()
        city.pois = [poi for poi in city.pois if poi.poi_id in {"home", "cafe1"}]
        memories = [
            {"poi_id": "cafe1", "created_at": date}
            for date in ("2026-11-25", "2026-12-07", "2026-12-05")
        ]
        with patch("core.planner._outing_activity", wraps=_outing_activity) as outing:
            _build_deterministic_schedule(
                make_profile(), city, make_weather(), "2026-12-06", memories=memories,
            )
        self.assertTrue(outing.called)
        self.assertTrue(all(call.args[3] == 1 for call in outing.call_args_list))

    def test_avoids_places_visited_within_three_days(self) -> None:
        profile = make_profile()
        city = make_city()
        today = "2026-12-06"
        memories = [
            {
                "poi_id": "park1",
                "created_at": (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=1)).isoformat(),
                "summary": "去了公园",
            },
            {
                "poi_id": "cafe1",
                "created_at": (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=1)).isoformat(),
                "summary": "去了咖啡店",
            },
            {
                "poi_id": "cafe1",
                "created_at": (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=3)).isoformat(),
                "summary": "又去了咖啡店",
            },
        ]
        for seed in range(6):
            blocks = _build_deterministic_schedule(
                profile, city, make_weather(), today, seed_offset=seed, memories=memories
            )
            visited = {block.poi_id for block in blocks if block.poi_id != "home"}
            self.assertNotIn("park1", visited, f"seed={seed} 仍选了昨天去过的公园")
            # cafe1 是常去点（记忆里出现两次），允许保留
        self.assertGreater(len(blocks), 0)

    def test_rain_keeps_outings_indoor(self) -> None:
        profile = make_profile()
        city = make_city()
        blocks = _build_deterministic_schedule(
            profile, city, make_weather("rain"), "2026-12-06", seed_offset=1
        )
        for block in blocks:
            if block.poi_id != "home":
                self.assertTrue(block.is_indoor, block.poi_name)


if __name__ == "__main__":
    unittest.main()
