"""Tests for virtual PC single-player game store, library, discounts, reviews & JSON packs."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from astrbot_plugin_city_life.core import game_store, takeout_market
from astrbot_plugin_city_life.core.api import phone as phone_api
from astrbot_plugin_city_life.core.engine import CityLifeEngine
from astrbot_plugin_city_life.core.models import CharacterProfile


def _make_engine(tmp, balance=400.0):
    eng = CityLifeEngine(data_dir=Path(tmp), tz_name="Asia/Shanghai")
    eng.storage.save_profile(CharacterProfile(character_id="hajimi", display_name="哈基米", persona_summary="喜欢种田和音游"))
    with eng.storage._connect(immediate=True) as conn:
        eng.storage._ensure_wallet(conn, "hajimi", "2026-12-24T10:00:00+08:00")
        conn.execute("UPDATE wallets SET balance=? WHERE character_id='hajimi'", (balance,))
    return eng


class GameStoreTests(unittest.TestCase):
    def test_builtin_library_unified_spendable_and_idempotent_buy(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Balance 180 -> protected reserve 30 -> free 150.
            # Add a 120-yuan market saving wish -> spendable becomes 30!
            eng = _make_engine(tmp, balance=180.0)
            snap0 = game_store.snapshot(eng, "hajimi", "2026-12-24T12:00:00+08:00")
            self.assertEqual({g["game_id"] for g in snap0["library"]}, {"garden", "beacon", "beat"})
            self.assertEqual(snap0["available_balance"], 150.0)

            wish = takeout_market.add_wishlist_item(
                eng, "hajimi", name="厚羊毛围巾", kind="outfit", ref_price=120,
                now_iso="2026-12-24T12:01:00+08:00",
            )
            takeout_market.set_saving_wish(eng, "hajimi", wish["item_id"], now_iso="2026-12-24T12:02:00+08:00")
            snap1 = game_store.snapshot(eng, "hajimi", "2026-12-24T12:03:00+08:00")
            self.assertEqual(snap1["available_balance"], 30.0)
            self.assertEqual(snap1["saving_reserved"], 120.0)

            # Buying an expensive game (128 yuan) must be blocked by reserve + saving wish earmark
            with self.assertRaises(ValueError):
                game_store.buy_game(eng, "hajimi", "starlight_aria", now_iso="2026-12-24T12:04:00+08:00")

            # Buying a 28-yuan game (<= 30 spendable) succeeds and is idempotent on repeat
            owned1 = game_store.buy_game(eng, "hajimi", "cat_cafe_tycoon", now_iso="2026-12-24T12:05:00+08:00")
            bal_after_1 = game_store.snapshot(eng, "hajimi", "2026-12-24T12:06:00+08:00")["wallet_balance"]
            owned2 = game_store.buy_game(eng, "hajimi", "cat_cafe_tycoon", now_iso="2026-12-24T12:07:00+08:00")
            bal_after_2 = game_store.snapshot(eng, "hajimi", "2026-12-24T12:08:00+08:00")["wallet_balance"]
            self.assertEqual(owned1["game_id"], owned2["game_id"])
            self.assertEqual(bal_after_1, bal_after_2, "Repeat buy must never double charge")
            self.assertLess(bal_after_1, 180.0)
            self.assertGreaterEqual(bal_after_1, 152.0)

    def test_wishlist_sale_alert_play_and_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, balance=600.0)
            snap = game_store.snapshot(eng, "hajimi", "2026-12-24T12:00:00+08:00")
            # Find a discounted game this week to verify sale alert
            discounted = next((g for g in snap["catalog"] if g["on_sale"]), None)
            target_id = discounted["game_id"] if discounted else "lantern_vale"
            res = game_store.toggle_wishlist(eng, "hajimi", target_id, now_iso="2026-12-24T12:05:00+08:00")
            self.assertTrue(res["wishlisted"])
            snap2 = game_store.snapshot(eng, "hajimi", "2026-12-24T12:06:00+08:00")
            self.assertTrue(any(w["game_id"] == target_id for w in snap2["wishlist"]))
            if discounted:
                self.assertTrue(any(a["game_id"] == target_id for a in snap2["sale_alerts"]))

            # Cannot play or review unowned game
            with self.assertRaises(ValueError):
                game_store.play_game(eng, "hajimi", target_id, minutes=30, now_iso="2026-12-24T12:07:00+08:00")
            with self.assertRaises(ValueError):
                game_store.review_game(eng, "hajimi", target_id, rating=5, review="还没买")

            # Buy removes from wishlist, then play & review succeed
            game_store.buy_game(eng, "hajimi", target_id, now_iso="2026-12-24T12:08:00+08:00")
            play_res = game_store.play_game(eng, "hajimi", target_id, minutes=45, now_iso="2026-12-24T12:15:00+08:00")
            self.assertEqual(play_res["game"]["playtime_min"], 45)
            self.assertGreater(play_res["game"]["progress_pct"], 0)
            rev = game_store.review_game(eng, "hajimi", target_id, rating=5, review="画风超治愈，配乐一流", now_iso="2026-12-24T12:20:00+08:00")
            self.assertEqual(rev["rating"], 5)
            self.assertEqual(rev["review"], "画风超治愈，配乐一流")
            snap3 = game_store.snapshot(eng, "hajimi", "2026-12-24T12:25:00+08:00")
            self.assertFalse(any(w["game_id"] == target_id for w in snap3["wishlist"]))
            self.assertEqual(len(snap3["recent_sessions"]), 1)

    def test_json_game_packs_unpriced_guard_api_and_forget(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, balance=500.0)
            pk_a = {
                "pack_id": "indie_shared_prefix_a", "name": "独立精选A", "version": "1.0.0",
                "games": [
                    {"title": "海边灯塔模拟器", "genre": "模拟", "price": 38, "summary": "守望海湾灯塔"},
                    {"title": "未定价试玩版", "genre": "实验", "summary": "缺少定价，不可直接购买"},
                ],
            }
            pk_b = {
                "pack_id": "indie_shared_prefix_b", "name": "独立精选B", "version": "1.0.0",
                "games": [{"title": "海边灯塔模拟器", "genre": "模拟", "price": 0}],
            }
            res_a = phone_api.handle(
                eng, "store", "POST", "/api/v2/pc/store",
                json.dumps({"character_id": "hajimi", "action": "import_pack",
                            "pack_json": json.dumps(pk_a, ensure_ascii=False)}).encode("utf-8"),
            )
            res_b = phone_api.handle(
                eng, "store", "POST", "/api/v2/pc/store",
                json.dumps({"character_id": "hajimi", "action": "import_pack",
                            "pack_json": json.dumps(pk_b, ensure_ascii=False)}).encode("utf-8"),
            )
            self.assertEqual(len(res_b["game_packs"]), 2)
            pa_games = next(p["games"] for p in res_b["game_packs"] if p["pack_id"] == "indie_shared_prefix_a")
            pb_games = next(p["games"] for p in res_b["game_packs"] if p["pack_id"] == "indie_shared_prefix_b")
            priced_id = next(g["game_id"] for g in pa_games if g["title"] == "海边灯塔模拟器")
            unpriced_a_id = next(g["game_id"] for g in pa_games if g["title"] == "未定价试玩版")
            unpriced_b_id = pb_games[0]["game_id"]
            self.assertNotEqual(priced_id, unpriced_b_id, "Full pack_id must prevent ID collision")

            # Unpriced pack games cannot be bought
            with self.assertRaises(ValueError):
                game_store.buy_game(eng, "hajimi", unpriced_a_id)
            with self.assertRaises(ValueError):
                game_store.buy_game(eng, "hajimi", unpriced_b_id)

            # Buy priced pack game via HTTP API, then remove pack -> ownership must remain in library!
            bought = phone_api.handle(
                eng, "store", "POST", "/api/v2/pc/store",
                json.dumps({"character_id": "hajimi", "action": "buy", "game_id": priced_id}).encode("utf-8"),
            )
            self.assertTrue(any(g["game_id"] == priced_id for g in bought["library"]))
            removed = phone_api.handle(
                eng, "store", "POST", "/api/v2/pc/store",
                json.dumps({"character_id": "hajimi", "action": "remove_pack", "pack_id": "indie_shared_prefix_a"}).encode("utf-8"),
            )
            self.assertTrue(any(g["game_id"] == priced_id for g in removed["library"]), "Owned entitlement survives pack removal")

            # Add wishlist + play session, then run forget cleanup -> wishlist & sessions cleared, owned preserved!
            game_store.toggle_wishlist(eng, "hajimi", "lantern_vale")
            game_store.play_game(eng, "hajimi", priced_id, minutes=30)
            with eng.storage._connect(immediate=True) as conn:
                game_store.clear_preferences_db(conn, "hajimi")
            after = game_store.snapshot(eng, "hajimi")
            self.assertEqual(after["wishlist"], [])
            self.assertEqual(after["recent_sessions"], [])
            self.assertTrue(any(g["game_id"] == priced_id for g in after["library"]), "forget preserves paid entitlements")

    def test_codex_p1_p2_price_guard_cents_and_wishlist_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, balance=500.0)
            # P1 #2: Price drift guard rejects mismatched expected_price
            with self.assertRaises(ValueError):
                game_store.buy_game(eng, "hajimi", "lantern_vale", expected_price=1.0, now_iso="2026-12-24T12:00:00+08:00")

            # P2 #1: Sub-cent pack price rejected as unpriced, and 0.50 discount never rises above 0.50
            pk = {"pack_id": "cent_pack", "name": "分角包", "version": "1.0",
                  "games": [
                      {"title": "极小正价游戏", "genre": "测试", "price": 0.001},
                      {"title": "五毛小游戏", "genre": "测试", "price": 0.50},
                  ]}
            with eng.storage._connect(immediate=True) as conn:
                res = game_store.import_pack(conn, pk, now_iso="2026-12-24T12:00:00+08:00")
            g_tiny = next(g for g in res["games"] if g["title"] == "极小正价游戏")
            g_half = next(g for g in res["games"] if g["title"] == "五毛小游戏")
            self.assertFalse(g_tiny["price_known"])
            for wk_day in ("2026-12-01", "2026-12-08", "2026-12-15", "2026-12-22", "2026-12-29"):
                info = game_store._sale_info(g_half, wk_day)
                self.assertLessEqual(info["final_price"], 0.50)

            # P2 #2: Removing a pack frees its wishlist quota when toggling new wishlist items
            game_store.toggle_wishlist(eng, "hajimi", g_half["game_id"], now_iso="2026-12-24T12:01:00+08:00")
            game_store.remove_game_pack(eng, "hajimi", "cent_pack")
            game_store.toggle_wishlist(eng, "hajimi", "lantern_vale", now_iso="2026-12-24T12:02:00+08:00")
            with eng.storage._connect() as conn:
                raw_wish = game_store._read_state(conn, "hajimi")["wishlist"]
            self.assertEqual([w["game_id"] for w in raw_wish], ["lantern_vale"])


if __name__ == "__main__":
    unittest.main()
