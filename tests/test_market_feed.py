"""Tests for self-replenishing market catalog (P0 discoveries, P1 roommates, P2 drops, JSON packs)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from astrbot_plugin_city_life.core import (
    daily_life,
    douyin_video,
    life_catalog,
    market_feed,
    memo,
    shop_registry,
    takeout_market,
)
from astrbot_plugin_city_life.core.api import phone as phone_api
from astrbot_plugin_city_life.core.engine import CityLifeEngine
from astrbot_plugin_city_life.core.models import CharacterProfile


def _make_engine(tmp, cids=("hajimi",)):
    eng = CityLifeEngine(data_dir=Path(tmp), tz_name="Asia/Shanghai")
    for cid in cids:
        eng.storage.save_profile(CharacterProfile(character_id=cid, display_name=f"宠_{cid}", persona_summary="温柔爱逛街"))
        with eng.storage._connect(immediate=True) as conn:
            eng.storage._ensure_wallet(conn, cid, "2026-12-24T10:00:00+08:00")
            conn.execute("UPDATE wallets SET balance=800 WHERE character_id=?", (cid,))
    return eng


class MarketFeedTests(unittest.TestCase):
    def test_p0_discoveries_incubate_dedup_and_never_auto_wishlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, ("hajimi",))
            with eng.storage._connect(immediate=True) as conn:
                shop_registry.record_shop_visit(conn, "hajimi", "shop_cafe_1", "街角手冲咖啡", "cafe", 400, 420, None, None)
                memo.add_note(conn, "hajimi", "今天下雨没带伞，想买把轻便折伞", tag="生活", now_iso="2026-12-24T11:00:00+08:00")
                vid = douyin_video.add_video(conn, "hajimi", "https://www.douyin.com/video/7312345678901234567",
                                             title="秋冬卡其风衣穿搭测评", author="穿搭酱", duration_sec=45,
                                             now_iso="2026-12-24T11:30:00+08:00")
                # Unwatched video must NOT fabricate a "watched" discovery
                douyin_video.add_video(conn, "hajimi", "https://www.douyin.com/video/7312345678901234568",
                                       title="未看过的耳机测评视频", author="数码君", duration_sec=45,
                                       now_iso="2026-12-24T11:32:00+08:00")
                douyin_video.record_watch(conn, "hajimi", vid["id"], 45, completed=True,
                                          now_iso="2026-12-24T11:35:00+08:00")
                res1 = market_feed.scan_discoveries(conn, "hajimi", now_iso="2026-12-24T12:00:00+08:00")
                res2 = market_feed.scan_discoveries(conn, "hajimi", now_iso="2026-12-24T12:05:00+08:00")
            self.assertGreaterEqual(len(res1), 3)
            self.assertFalse(any("耳机" in x["name"] for x in res1), "Unwatched video must not generate discovery")
            self.assertEqual(len(res2), 0, "Repeated scan must deduplicate")
            state = takeout_market.list_market(eng, "hajimi", "2026-12-24T12:05:00+08:00")
            self.assertEqual(state["wishlist"], [], "Discoveries must NEVER auto-add to wishlist")
            self.assertEqual(state["wallet_balance"], 800.0)
            for card in state["discoveries"]:
                self.assertTrue(card["source_label"])
                self.assertTrue(card["source_at"])
                self.assertTrue(card["reason"])
            # One-click种草 from discovery shelf
            first = state["discoveries"][0]
            added = takeout_market.add_wishlist_item(
                eng, "hajimi", name="placeholder", kind="item", ref_price=0,
                feed_item_id=first["item_id"], now_iso="2026-12-24T12:10:00+08:00",
            )
            self.assertEqual(added["name"], first["name"])
            self.assertEqual(added["source_label"], first["source_label"])

    def test_p1_roommate_isolation_and_single_pet_hidden(self):
        # Single-pet user: has_roommates must be False
        with tempfile.TemporaryDirectory() as tmp1:
            solo = _make_engine(tmp1, ("hajimi",))
            st = takeout_market.list_market(solo, "hajimi", "2026-12-24T12:00:00+08:00")
            self.assertFalse(st["has_roommates"])
            self.assertEqual(st["roommate_picks"], [])

        # Multi-pet users: share card on acquisition, zero wallet/wishlist coupling
        with tempfile.TemporaryDirectory() as tmp2:
            eng = _make_engine(tmp2, ("hajimi", "feiyu"))
            wish = takeout_market.add_wishlist_item(
                eng, "hajimi", name="海盐蓝针织围巾", kind="outfit", ref_price=88,
                prompt_tags="sea salt blue knit scarf", now_iso="2026-12-24T12:00:00+08:00",
            )
            takeout_market.acquire_wishlist_item(eng, "hajimi", wish["item_id"], now_iso="2026-12-24T12:05:00+08:00")
            st_a = takeout_market.list_market(eng, "hajimi", "2026-12-24T12:06:00+08:00")
            st_b = takeout_market.list_market(eng, "feiyu", "2026-12-24T12:06:00+08:00")
            self.assertTrue(st_b["has_roommates"])
            self.assertEqual(len(st_a["roommate_picks"]), 0, "Pet should not see its own share")
            self.assertEqual(len(st_b["roommate_picks"]), 1)
            self.assertEqual(st_b["roommate_picks"][0]["name"], "海盐蓝针织围巾")
            self.assertEqual(st_b["wallet_balance"], 800.0, "Roommate wallet must stay strictly isolated")
            self.assertEqual(st_b["wishlist"], [], "Roommate wishlist must stay strictly isolated")

    def test_p2_drops_ttl_price_anchor_and_30_day_simulation(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, ("hajimi",))
            base_before = [dict(x) for x in life_catalog.MARKET_CATALOG]
            start = datetime.fromisoformat("2026-12-01T10:00:00+08:00")
            # Inject an outlier price + Chinese prompt_tags to verify sanitization & price anchoring
            with eng.storage._connect(immediate=True) as conn:
                added = market_feed.ingest_drop_candidates(
                    conn, "hajimi",
                    [{
                        "name": "天价离谱毛衣", "kind": "outfit", "ref_price": 99999,
                        "prompt_tags": "红色毛衣 red knit sweater, 1girl, nsfw",
                        "reason": "测试异常价格与英文标签清洗", "source_label": "测试上新",
                    }],
                    now_iso=start.isoformat(timespec="seconds"),
                )
            self.assertEqual(len(added), 1)
            self.assertLessEqual(added[0]["ref_price"], 360.0, "Outlier price must clamp to category median")
            self.assertNotIn("nsfw", added[0]["prompt_tags"].lower())
            self.assertTrue(added[0]["prompt_tags"].isascii())

            # 30-day rolling simulation: verify 7-day TTL eviction, cap <= 30, zero dupes, 100% traceability
            for day in range(30):
                dt = (start + timedelta(days=day)).isoformat(timespec="seconds")
                with eng.storage._connect(immediate=True) as conn:
                    market_feed.ingest_drop_candidates(
                        conn, "hajimi",
                        [{
                            "name": f"日更限定小物_{day}", "kind": "item", "ref_price": 50 + day,
                            "reason": f"第 {day + 1} 天主题精选", "source_label": "日更主题",
                        }],
                        now_iso=dt,
                    )
                    market_feed.refresh_fresh_drops(conn, "hajimi", now_iso=dt)
            end_iso = (start + timedelta(days=29, hours=1)).isoformat(timespec="seconds")
            st = takeout_market.list_market(eng, "hajimi", end_iso)
            drops = st["fresh_drops"]
            self.assertLessEqual(len(drops), market_feed.MAX_FRESH_DROPS)
            names = [d["name"] for d in drops]
            self.assertEqual(len(names), len(set(names)), "No duplicate drop names")
            self.assertNotIn("天价离谱毛衣", names, "Items older than 7 days must auto-expire")
            self.assertNotIn("日更限定小物_0", names)
            self.assertIn("日更限定小物_29", names)
            for d in drops:
                self.assertTrue(d["source_label"] and d["reason"])
                self.assertGreaterEqual(d["ttl_days_left"], 1)
                self.assertLessEqual(d["ttl_days_left"], market_feed.DROP_TTL_DAYS)
            self.assertEqual(life_catalog.MARKET_CATALOG, base_before, "Base MARKET_CATALOG must never be mutated")

    def test_json_packs_unpriced_guard_api_and_forget(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, ("hajimi", "feiyu"))
            pack_v1 = {
                "pack_id": "cozy_autumn", "name": "秋日小屋图鉴包", "version": "1.0.0",
                "source": "社区精选 JSON",
                "items": [
                    {"name": "焦糖绒面拖鞋", "kind": "outfit", "ref_price": 76, "prompt_tags": "caramel suede slippers"},
                    {"name": "神秘未定价手办", "kind": "item", "ref_price": 0, "reason": "暂无标价，待手工填写"},
                ],
            }
            res = phone_api.handle(
                eng, "market", "POST", "/api/v2/phone/market",
                json.dumps({"character_id": "hajimi", "action": "import_pack",
                            "pack_json": json.dumps(pack_v1, ensure_ascii=False)}).encode("utf-8"),
            )
            self.assertEqual(len(res["catalog_packs"]), 1)
            self.assertEqual(res["catalog_packs"][0]["version"], "1.0.0")
            unpriced = next(x for x in res["catalog_packs"][0]["items"] if x["name"] == "神秘未定价手办")
            self.assertFalse(unpriced["price_known"])

            # Add unpriced pack item to wishlist -> acquiring must be forbidden until price is set
            wish = takeout_market.add_wishlist_item(
                eng, "hajimi", name="x", kind="item", ref_price=0,
                feed_item_id=unpriced["item_id"], now_iso="2026-12-24T12:00:00+08:00",
            )
            with self.assertRaises(ValueError):
                takeout_market.acquire_wishlist_item(eng, "hajimi", wish["item_id"], now_iso="2026-12-24T12:01:00+08:00")

            # Refresh feed + share via HTTP API + forget cleanup
            res2 = phone_api.handle(
                eng, "market", "POST", "/api/v2/phone/market",
                json.dumps({"character_id": "hajimi", "action": "refresh_feed"}).encode("utf-8"),
            )
            self.assertGreaterEqual(len(res2["fresh_drops"]), 4)

            # Remove pack via API
            res3 = phone_api.handle(
                eng, "market", "POST", "/api/v2/phone/market",
                json.dumps({"character_id": "hajimi", "action": "remove_pack", "pack_id": "cozy_autumn"}).encode("utf-8"),
            )
            self.assertEqual(res3["catalog_packs"], [])

            # Forget clears character's feed & outgoing roommate shares without hurting feiyu
            priced_wish = takeout_market.add_wishlist_item(
                eng, "hajimi", name="松果香薰", kind="item", ref_price=48, now_iso="2026-12-24T12:10:00+08:00"
            )
            takeout_market.acquire_wishlist_item(eng, "hajimi", priced_wish["item_id"], now_iso="2026-12-24T12:11:00+08:00")
            self.assertEqual(len(takeout_market.list_market(eng, "feiyu")["roommate_picks"]), 1)
            with eng.storage._connect(immediate=True) as conn:
                takeout_market.clear_all_db(conn, "hajimi")
            self.assertEqual(takeout_market.list_market(eng, "hajimi")["fresh_drops"], [])
            self.assertEqual(takeout_market.list_market(eng, "feiyu")["roommate_picks"], [])

    def test_codex_p1_p2_regressions(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, ("hajimi",))
            # P1 #1: Same 12-char pack_id prefix + same item name (priced vs unpriced) must NOT collide
            pk_a = {"pack_id": "shared_prefix_pack_alpha", "name": "包A", "version": "1.0",
                    "items": [{"name": "手工陶瓷杯", "kind": "item", "ref_price": 68}]}
            pk_b = {"pack_id": "shared_prefix_pack_beta", "name": "包B", "version": "1.0",
                    "items": [{"name": "手工陶瓷杯", "kind": "item", "ref_price": 0}]}
            with eng.storage._connect(immediate=True) as conn:
                res_a = market_feed.import_pack(conn, pk_a, now_iso="2026-12-24T12:00:00+08:00")
                res_b = market_feed.import_pack(conn, pk_b, now_iso="2026-12-24T12:01:00+08:00")
            id_a = res_a["items"][0]["item_id"]
            id_b = res_b["items"][0]["item_id"]
            self.assertNotEqual(id_a, id_b)
            # P2 #2: Idempotent feed_item_id add_wishlist_item
            w1 = takeout_market.add_wishlist_item(eng, "hajimi", name="x", kind="item", ref_price=0, feed_item_id=id_b)
            w2 = takeout_market.add_wishlist_item(eng, "hajimi", name="x", kind="item", ref_price=0, feed_item_id=id_b)
            self.assertEqual(w1["item_id"], w2["item_id"])
            self.assertFalse(w1["price_known"])
            self.assertEqual(len(takeout_market.list_market(eng, "hajimi")["wishlist"]), 1)

            # P1 #2: Strict category price band & missing price never fabricated
            p_low, _, known_low = market_feed.anchor_price("item", 5.0, "便宜小物")
            self.assertTrue(known_low and 12.0 <= p_low <= 360.0)
            p_unk, _, known_unk = market_feed.anchor_price("item", None, "无价小物", allow_unknown=False)
            self.assertFalse(known_unk)
            self.assertEqual(p_unk, 0.0)

            # P2 #1: Stale roommate picks from non-existent character stay hidden in single-pet mode
            with eng.storage._connect(immediate=True) as conn:
                market_feed.share_acquisition(conn, "ghost_pet", {"name": "旧室友杯子", "kind": "item", "ref_price": 45})
            st = takeout_market.list_market(eng, "hajimi")
            self.assertFalse(st["has_roommates"])
            self.assertEqual(st["roommate_picks"], [])


if __name__ == "__main__":
    unittest.main()
