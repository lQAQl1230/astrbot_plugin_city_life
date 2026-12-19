# -*- coding: utf-8 -*-
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from core import emotion_growth_bridge as bridge
from core.engine import CityLifeEngine
from core.home_service import HomeService
from core.models import CityMap, CityPOI, DailyPlan, PlanBlock, WeatherSnapshot
from core.wish_service import WishService


class Phase6EmotionGrowthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = CityLifeEngine(data_dir=Path(self.tmp.name) / "engine")
        self.home = HomeService(self.engine)
        self.wishes = WishService(self.engine.storage)

    def test_emit_and_daily_dedup(self):
        with patch.object(self.engine, "_push_emotion_life_event") as push:
            bridge.emit_homecoming_emotion(self.engine, "dafeiyu", first_home=True, brought_item="热饮")
            bridge.emit_homecoming_emotion(self.engine, "dafeiyu", first_home=True, brought_item="热饮")
            bridge.emit_owner_interaction_emotion(self.engine, "mang", owner_activity="写代码")
            bridge.emit_task_milestone_emotion(self.engine, "hajimi", task_name="编竹编")
            bridge.emit_item_or_wish_emotion(self.engine, "dafeiyu", kind="item", title="自行车", unlocked_vehicle="自有自行车")
            bridge.emit_career_emotion(self.engine, "gpt", job_title="展馆讲解", event_kind="promotion")

        self.assertEqual(push.call_count, 5)
        labels = [c.args[1] for c in push.call_args_list]
        self.assertEqual(labels, ["归家", "陪伴主人", "小事里程碑", "购入物品", "晋升"])
        with self.engine.storage._connect() as db:
            mems = [r["summary"] for r in db.execute("SELECT summary FROM long_term_memories WHERE character_id='dafeiyu'")]
        self.assertTrue(any("热饮" in s for s in mems))
        self.assertTrue(any("自有自行车" in s for s in mems))

    def test_wish_completion_emits_emotion(self):
        wish = self.wishes.create_wish("dafeiyu", "买机械键盘", target_amount=200, progress=100)
        with patch.object(self.engine, "_push_emotion_life_event") as push:
            self.wishes.update_wish(wish["id"], progress=200, status="completed")
        self.assertEqual(push.call_count, 1)
        self.assertEqual(push.call_args.args[1], "心愿达成")

    def test_live_mood_bucket_offline_and_mapping(self):
        self.assertIsNone(bridge.read_live_mood_bucket(self.engine, "hajimi"))
        self.assertEqual(bridge._bucket({"ok": True, "tendency": "indoor_rest"}), "low")
        self.assertEqual(bridge._bucket({"ok": True, "mood_tags": ["开心"]}), "high")
        self.assertEqual(bridge._bucket({"ok": True, "mood_tags": ["平静"]}), "calm")

    def test_reverse_mood_adapts_home_zone(self):
        day = "2026-12-19"
        self.engine.storage.save_city_map(CityMap(
            city_name="测试城",
            center_lat=28.62,
            center_lon=115.79,
            pois=[CityPOI("home", "小窝", "home", 500, 500, is_indoor=True)],
        ))
        self.engine.storage.save_weather(WeatherSnapshot(day, "晴", "clear", 12, 20, 0))
        plan = DailyPlan(
            character_id="hajimi",
            date=day,
            weather_summary="晴 12~20°C",
            blocks=[PlanBlock(block_id="b1", start_at=f"{day}T14:00:00+08:00", end_at=f"{day}T17:00:00+08:00", poi_id="home", poi_name="小窝", is_indoor=True, activity="在家待着")],
        )
        self.engine.storage.save_plan(plan)
        now = datetime.fromisoformat(f"{day}T15:00:00+08:00")

        with patch("core.home_service.read_live_mood_bucket", return_value="low"):
            self.home.sync_live_household(now)
            hub = self.home.get_home_hub()
            st = hub["members"]["hajimi"]
            self.assertEqual(st["scope"], "private")
            self.assertEqual(st["zone_id"], "bedroom:hajimi")
            self.assertIn(st["door_state"], ("ajar", "dnd"))

        plan2 = DailyPlan(
            character_id="dafeiyu",
            date=day,
            weather_summary="晴 12~20°C",
            blocks=[PlanBlock(block_id="b2", start_at=f"{day}T14:00:00+08:00", end_at=f"{day}T17:00:00+08:00", poi_id="home", poi_name="小窝", is_indoor=True, activity="在家待着")],
        )
        self.engine.storage.save_plan(plan2)
        with patch("core.home_service.read_live_mood_bucket", return_value="high"):
            self.home.sync_live_household(now)
            hub2 = self.home.get_home_hub()
            st2 = hub2["members"]["dafeiyu"]
            self.assertEqual(st2["scope"], "public")


if __name__ == "__main__":
    unittest.main()
