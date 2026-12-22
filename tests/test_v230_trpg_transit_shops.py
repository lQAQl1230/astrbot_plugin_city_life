"""v2.3.0 unit tests: generic hidden TRPG checks, realistic promoted shops, and in-transit interpolation."""

from __future__ import annotations

import random
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from core.engine import CityLifeEngine
from core.shop_registry import generate_realistic_shop_name, list_character_shops, record_shop_visit, shop_tier
from core.transit import compute_transit_state, roll_transit_incident
from core.trpg_check import (
    CharacterProgress,
    TRPGCheckEngine,
    cap_penalty,
    default_traits_for,
    public_trpg_summary,
)

SHANGHAI = timezone(timedelta(hours=8))


class _FixedRng(random.Random):
    def __init__(self, rolls: list[int]):
        super().__init__(0)
        self._rolls = list(rolls)

    def randint(self, a: int, b: int) -> int:
        return self._rolls.pop(0) if self._rolls else 50


class TestV230TRPGTransitShops(unittest.TestCase):
    def test_generic_traits_work_for_any_external_character(self):
        t1 = default_traits_for("random_user_bot_007")
        t2 = default_traits_for("random_user_bot_007")
        self.assertEqual(t1, t2)
        self.assertEqual(len(t1), 2)
        inferred = default_traits_for("custom_pet", "她是一个非常自律、细心又好奇的伙伴")
        self.assertEqual(set(inferred), {"disciplined", "meticulous", "curious"})

    def test_five_anti_softlock_guards(self):
        # Force 3 terrible rolls in a row (all raw=1) on the same day
        eng = TRPGCheckEngine(rng=_FixedRng([1, 1, 1]))
        day = date(2026, 12, 20)
        o1 = eng.check("external_pet", "rain", balance=45.0, raw_penalty=30.0, today=day, traits=["careless"])
        self.assertEqual(o1.tier, "crit_failure")
        self.assertTrue(o1.sick_trigger)
        self.assertIsNotNone(o1.lost_item)
        # Guard 3: reserve ¥30 -> max penalty from ¥45 is ¥15
        self.assertEqual(o1.cost_delta, 15.0)
        self.assertEqual(cap_penalty(25.0, 20.0, reserve=30.0), 0.0)
        # Guard 2: second bad roll same day cannot be crit_failure -> downgraded to setback
        o2 = eng.check("external_pet", "rain", balance=45.0, raw_penalty=30.0, today=day, traits=["careless"])
        self.assertEqual(o2.tier, "setback")
        # Lesson learned (+15 modifier) applied on the immediate next check after crit_failure
        self.assertGreaterEqual(o2.modifier, 10)
        # Guard 1: 2 consecutive failures -> 3rd roll guaranteed success pity (even in another domain!)
        o3 = eng.check("external_pet", "explore", balance=45.0, raw_penalty=30.0, today=day, traits=["careless"])
        self.assertEqual(o3.tier, "success")
        # Public summary never exposes raw percentages or internal dice
        pub = public_trpg_summary("external_pet", eng.progress["external_pet"], ["careless"])
        self.assertNotIn("%", str(pub))
        self.assertNotIn("roll", str(pub))
        self.assertNotIn("modifier", str(pub))

    def test_shop_naming_and_three_tier_promotion(self):
        n1 = generate_realistic_shop_name("成都", "cafe", "seed-a")
        n2 = generate_realistic_shop_name("杭州", "food_street", "seed-b")
        self.assertTrue(n1.startswith("成都·"))
        self.assertTrue(n2.startswith("杭州·"))
        self.assertEqual(shop_tier(2), "stranger")
        self.assertEqual(shop_tier(3), "familiar")
        self.assertEqual(shop_tier(7), "resident")
        self.assertEqual(shop_tier(1, crit_success=True), "resident")

        conn = sqlite3.connect(":memory:")
        for i in range(3):
            res = record_shop_visit(conn, "any_pet", "shop_1", n1, "cafe", 420, 380, 30.65, 104.06)
        self.assertEqual(res.tier, "familiar")
        res = record_shop_visit(conn, "any_pet", "shop_1", n1, "cafe", 420, 380, 30.65, 104.06, crit_success=True)
        self.assertEqual(res.tier, "resident")
        self.assertEqual(res.discount_rate, 0.85)
        rows = list_character_shops(conn, "any_pet")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["starred"])
        conn.close()

    def test_contiguous_block_transit_and_incident(self):
        city_map = {
            "pois": [
                {"poi_id": "home", "name": "小窝", "norm_x": 200, "norm_y": 200, "lat": 30.0, "lon": 120.0},
                {"poi_id": "cafe", "name": "树荫冰室", "norm_x": 600, "norm_y": 500, "lat": 30.1, "lon": 120.1},
            ]
        }
        blocks = [
            {"block_id": "b1", "poi_id": "home", "start_at": "2026-12-20T08:00:00+08:00", "end_at": "2026-12-20T09:00:00+08:00"},
            {"block_id": "b2", "poi_id": "cafe", "start_at": "2026-12-20T09:00:00+08:00", "end_at": "2026-12-20T10:30:00+08:00"},
        ]
        transports = [{"name": "自有自行车", "speed_kmh": 15.0, "enabled": True}]
        now = datetime(2026, 12, 20, 9, 5, tzinfo=SHANGHAI)
        tr = compute_transit_state(blocks, city_map, transports, now)
        self.assertIsNotNone(tr)
        assert tr is not None
        self.assertTrue(tr.in_transit)
        self.assertGreater(tr.interp_x, 200)
        self.assertLess(tr.interp_x, 600)
        self.assertIn("前往树荫冰室", tr.status_text)

        eng = TRPGCheckEngine(rng=_FixedRng([75]))
        inc = roll_transit_incident(
            "any_pet", tr, lambda c, d: eng.check(c, d, today=now.date()),
            weather_rain=True, force_trigger=True,
        )
        self.assertIsNotNone(inc)
        assert inc is not None
        self.assertEqual(inc["incident_type"], "shelter")
        self.assertEqual(inc["domain"], "rain")

    def test_engine_state_payload_exposes_v230_fields_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = CityLifeEngine(data_dir=Path(tmp), enable_desktop_toast=False)
            now = datetime(2026, 12, 20, 14, 0, tzinfo=SHANGHAI)
            first = eng.get_structured_widget_state("third_party_pet", now=now)
            bal_after_first = eng.storage.get_economy("third_party_pet")["wallet"]["balance"]
            self.assertIn("transit", first)
            self.assertIn("trpg", first)
            self.assertIn("shops", first)
            self.assertEqual(first["trpg"]["character_id"], "third_party_pet")
            # Refreshing 10 times must remain idempotent with zero double-charging
            for _ in range(10):
                again = eng.get_structured_widget_state("third_party_pet", now=now)
                self.assertEqual(again["transit"], first["transit"])
            self.assertEqual(eng.storage.get_economy("third_party_pet")["wallet"]["balance"], bal_after_first)

    def test_explicit_zero_penalty_and_empty_traits(self):
        eng = TRPGCheckEngine(rng=_FixedRng([1]))
        o = eng.check("pet_zero", "explore", balance=200.0, raw_penalty=0.0, today=date(2026, 12, 20), traits=[])
        self.assertEqual(o.tier, "crit_failure")
        self.assertEqual(o.cost_delta, 0.0)
        self.assertEqual(o.modifier, 0)


if __name__ == "__main__":
    unittest.main()
