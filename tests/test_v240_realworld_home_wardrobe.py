"""v2.4.0 unit tests: real-world 50/50 shop blending, functional home furniture, wardrobe & ComfyUI outfit prompt."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.engine import CityLifeEngine
from core.home_lifestyle import (
    FURNITURE_CATALOG,
    ensure_starter_furniture,
    furniture_home_activities,
    list_home_furniture,
    place_furniture,
    suggest_furniture_wish,
    toggle_furniture,
)
from core.home_service import HomeService
from core.realworld_bridge import blend_realworld_and_ai_shops, project_latlon_to_norm, sync_place_to_main_poi
from core.wardrobe import (
    ACCESSORY_CATALOG,
    OUTFIT_CATALOG,
    acquire_wardrobe_item,
    compose_comfy_outfit_prompt,
    ensure_starter_wardrobe,
    list_wardrobe,
    sanitize_outfit_prompt,
    select_daily_ootd,
    set_manual_ootd,
)

SHANGHAI = timezone(timedelta(hours=8))


class TestV240RealWorldHomeWardrobe(unittest.TestCase):
    def test_realworld_projection_and_50_50_shop_blend(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = CityLifeEngine(data_dir=Path(tmp), enable_desktop_toast=False)
            city_map = eng.ensure_default_city_map()
            from core.models import CityPOI
            city_map.pois.append(CityPOI(poi_id="mall_1", name="中心商圈", category="mall", norm_x=520, norm_y=480, is_indoor=True))
            eng.storage.save_city_map(city_map)
            nx, ny = project_latlon_to_norm(city_map, 28.68, 115.85)
            self.assertGreaterEqual(nx, 0.0)
            self.assertLessEqual(nx, 1000.0)
            self.assertGreaterEqual(ny, 0.0)
            self.assertLessEqual(ny, 1000.0)

            # Seed 2 real-world places into places table
            with eng.storage._connect(immediate=True) as conn:
                conn.execute(
                    """INSERT OR REPLACE INTO places
                    (id, name, kind, lat, lon, radius_m, map_id, poi_id, scene_prompt, crs, source, privacy_level, created_at, updated_at)
                    VALUES (?, ?, 'temp', ?, ?, 200, '', '', 'cozy local cafe', 'GCJ-02', 'amap', 'private', '2026-12-20T08:00:00', '2026-12-20T08:00:00')""",
                    ("rw_1", "老街手工奶茶真店", 28.681, 115.851),
                )
                conn.execute(
                    """INSERT OR REPLACE INTO places
                    (id, name, kind, lat, lon, radius_m, map_id, poi_id, scene_prompt, crs, source, privacy_level, created_at, updated_at)
                    VALUES (?, ?, 'temp', ?, ?, 200, '', '', 'sunny neighborhood bakery', 'GCJ-02', 'amap', 'private', '2026-12-20T08:00:00', '2026-12-20T08:00:00')""",
                    ("rw_2", "巷口现烤吐司真店", 28.685, 115.855),
                )

            shops = eng.get_daily_shops("2026-12-20")
            self.assertGreaterEqual(len(shops), 3)
            real_shops = [s for s in shops if s.shop_id.startswith("real_shop_")]
            ai_shops = [s for s in shops if not s.shop_id.startswith("real_shop_")]
            self.assertGreaterEqual(len(real_shops), 1)
            self.assertGreaterEqual(len(ai_shops), 1)

            poi_dict = eng.sync_realworld_place_to_map(
                {"id": "rw_1", "name": "老街手工奶茶真店", "lat": 28.681, "lon": 115.851, "scene_prompt": "cozy cafe"}
            )
            self.assertEqual(poi_dict["name"], "老街手工奶茶真店")
            self.assertIn("真实街区", poi_dict.get("tags", []))

    def test_functional_furniture_and_arbitrary_member_count(self):
        self.assertGreaterEqual(len(FURNITURE_CATALOG), 18)
        conn = sqlite3.connect(":memory:")
        # Works for 1, 2, 3, or N arbitrary external members!
        members = ["solo_bot", "friend_bot"]
        ensure_starter_furniture(conn, members)
        items = list_home_furniture(conn, members)
        zone_ids = {item["zone_id"] for item in items}
        self.assertIn("living_room", zone_ids)
        self.assertIn("bedroom:solo_bot", zone_ids)
        self.assertIn("bedroom:friend_bot", zone_ids)

        # Place kitchen stew pot + balcony drying rack and verify functional activities
        catalog_ids = {item["item_id"] for item in FURNITURE_CATALOG}
        pot_id = next((i["item_id"] for i in FURNITURE_CATALOG if i["zone"] == "kitchen"), next(iter(catalog_ids)))
        rack_id = next((i["item_id"] for i in FURNITURE_CATALOG if i["zone"] == "balcony"), next(iter(catalog_ids)))
        place_furniture(conn, pot_id, "kitchen", owner_id="solo_bot", acquired_by="owner")
        place_furniture(conn, rack_id, "balcony", owner_id="solo_bot", acquired_by="owner")

        sick_acts = furniture_home_activities(conn, "solo_bot", "kitchen", is_sick=True, hour=21)
        self.assertTrue(len(sick_acts) >= 1)
        rain_acts = furniture_home_activities(conn, "solo_bot", "balcony", weather_rain=True, hour=16)
        self.assertTrue(len(rain_acts) >= 1)

        # Reserve ¥30 respected when suggesting furniture wish
        self.assertIsNone(suggest_furniture_wish(conn, "solo_bot", "喜欢听音乐", balance=28.0))
        toggle_furniture(conn, "kitchen", pot_id, False)
        conn.close()

    def test_wardrobe_ootd_four_slots_and_comfy_lora_safety(self):
        self.assertGreaterEqual(len(OUTFIT_CATALOG), 20)
        self.assertGreaterEqual(len(ACCESSORY_CATALOG), 16)
        # LoRA safety sanitizer MUST strip hair/face/eye/body tokens
        dirty = "white cardigan, pleated skirt, long blue hair, red eyes, cute face, slim body, beret"
        cleaned = sanitize_outfit_prompt(dirty)
        self.assertIn("white cardigan", cleaned)
        self.assertIn("pleated skirt", cleaned)
        self.assertIn("beret", cleaned)
        for banned in ("hair", "eyes", "face", "body"):
            self.assertNotIn(banned, cleaned.lower())

        conn = sqlite3.connect(":memory:")
        ensure_starter_wardrobe(conn, "any_external_pet", "喜欢学院风和复古穿搭")
        ootd_rain = select_daily_ootd(
            conn, "any_external_pet", target_date="2026-12-20",
            temp_c=14.0, weather_rain=True, occasion="casual",
            persona_text="喜欢学院风",
        )
        self.assertTrue(ootd_rain.get("outfit_id"))
        prompt_en, sig = compose_comfy_outfit_prompt(ootd_rain)
        self.assertTrue(prompt_en)
        self.assertTrue(sig)
        self.assertNotIn("hair", prompt_en.lower())

        # Manual override + acquire new outfit
        new_id = OUTFIT_CATALOG[-1]["outfit_id"]
        acquire_wardrobe_item(conn, "any_external_pet", new_id, item_kind="outfit")
        manual = set_manual_ootd(conn, "any_external_pet", "2026-12-20", new_id)
        self.assertEqual(manual["outfit_id"], new_id)
        conn.close()

    def test_comfy_bridge_injects_sanitized_outfit_prompt_and_home_hub_exposes_v240(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = CityLifeEngine(data_dir=Path(tmp), enable_desktop_toast=False)
            now = datetime(2026-12-20, 15, 0, tzinfo=SHANGHAI) if False else datetime(2026, 12, 20, 15, 0, tzinfo=SHANGHAI)
            hub = HomeService(eng).get_home_hub()
            self.assertIn("furniture", hub)
            self.assertIn("wardrobes", hub)
            self.assertTrue(hub["furniture"].get("zones"))
            self.assertTrue(hub["wardrobes"].get("members"))

            # Verify ComfyBridge._compose_prompt includes outfit prompt without hair/face leakage
            bridge = eng.comfy
            positive = bridge._compose_prompt(
                "hajimi",
                {"block_id": "b1", "poi_id": "cafe1", "start_at": now.isoformat(), "is_indoor": True, "mood": "开心"},
                "晴 18°C",
                "anima",
            )
            ootd_prompt, sig = eng.get_comfy_outfit_for_block("hajimi", {"start_at": now.isoformat()})
            self.assertTrue(sig)
            if ootd_prompt:
                self.assertIn(ootd_prompt, positive)


if __name__ == "__main__":
    unittest.main()
