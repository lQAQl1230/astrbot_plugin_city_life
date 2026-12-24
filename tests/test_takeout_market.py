"""Tests for curated takeout catalog, local-wallet orders, and reference-only market."""

from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path

from core import funds, life_catalog, takeout_market, wardrobe
from core.engine import CityLifeEngine
from core.models import now_in_tz

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aRX0AAAAASUVORK5CYII="
)


class TakeoutMarketTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.engine = CityLifeEngine(data_dir=Path(self.tmp.name), enable_desktop_toast=False)
        self.now = now_in_tz(self.engine.tz_name)
        self.now_iso = self.now.isoformat()
        self.cid = "hajimi"
        self.engine.get_or_create_profile(self.cid, "哈基米")
        self.engine.storage.transact(
            self.cid, 500, "allowance", "test:init:500", "初始零花", at=self.now_iso,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_whitelist_takeout_order_and_daily_meal_sync(self):
        with self.engine.storage._connect(immediate=True) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                (f"daily_life:{self.cid}", json.dumps({
                    "day": self.now_iso[:10],
                    "choices": {"fullness": 50, "meals_today": 1},
                    "events": [],
                }, ensure_ascii=False)),
            )
        snap = takeout_market.list_takeout(self.engine, self.cid, self.now_iso)
        self.assertTrue(snap["shops"])
        shop = snap["shops"][0]
        item = shop["items"][0]

        with self.assertRaises(ValueError):
            takeout_market.order_takeout(self.engine, self.cid, shop["shop_id"], "fake_dish_not_in_menu")

        res = takeout_market.order_takeout(
            self.engine, self.cid, shop["shop_id"], item["item_id"],
            note="加份冰块", now_iso=self.now_iso,
        )
        self.assertEqual(res["order"]["item_id"], item["item_id"])
        self.assertAlmostEqual(res["order"]["total_cost"], round(item["ref_price"] + item["delivery_fee"], 2))

        with self.engine.storage._connect() as conn:
            daily = json.loads(conn.execute(
                "SELECT value FROM meta WHERE key=?", (f"daily_life:{self.cid}",),
            ).fetchone()[0])
        self.assertEqual(daily["choices"]["meals_today"], 2)
        self.assertGreater(daily["choices"]["fullness"], 50)
        self.assertEqual(daily["events"][-1]["source"], "takeout_market")

        summary = takeout_market.prompt_summary(self.engine, self.cid, self.now_iso[:10])
        self.assertIn(item["name"], summary)
        self.assertLessEqual(len(summary), 260)

    def test_takeout_respects_protected_savings(self):
        # Set up a 4.6 savings plan that locks funds
        funds.decision(self.engine, self.cid, self.now, dict(
            action="none", savings=dict(plan="start", focus="travel", travel="杭州"),
        ))
        # Drain free balance down near protected threshold
        with self.engine.storage._connect() as conn:
            bal = takeout_market._balance(conn, self.cid)
            avail = takeout_market._available(conn, self.cid, bal)
        if avail > 5:
            self.engine.storage.transact(
                self.cid, -(avail - 5), "consumption", "test:drain:free", "测试扣减", at=self.now_iso,
            )
        snap = takeout_market.list_takeout(self.engine, self.cid, self.now_iso)
        expensive = next(
            (s, it) for s in snap["shops"] for it in s["items"]
            if it["ref_price"] + it["delivery_fee"] > 10
        )
        with self.assertRaises(ValueError):
            takeout_market.order_takeout(self.engine, self.cid, expensive[0]["shop_id"], expensive[1]["item_id"])

    def test_market_parse_wish_edit_save_acquire_outfit_to_wardrobe(self):
        draft = takeout_market.parse_draft("浅蓝棉麻连衣裙 https://shop.example/item?utm_source=x ¥188.00 夏日新款")
        self.assertEqual(draft["kind"], "outfit")
        self.assertEqual(draft["price_kind"], "reference")
        self.assertIn("cotton", draft["prompt_tags"])
        self.assertNotIn("http", draft["name"])

        before = self.engine.storage.wallet_snapshot(self.cid)["wallet"]["balance"]
        added = takeout_market.add_wishlist_item(
            self.engine, self.cid,
            name=draft["name"], kind="outfit", ref_price=160,
            color_material=draft["color_material"], prompt_tags=draft["prompt_tags"],
            image_base64=base64.b64encode(TINY_PNG).decode("ascii"),
            now_iso=self.now_iso,
        )
        # 种草 ≠ 消费
        after_wish = self.engine.storage.wallet_snapshot(self.cid)["wallet"]["balance"]
        self.assertEqual(before, after_wish)
        self.assertTrue(added["image_filename"].endswith(".png"))

        # Image retrieval + allowlist check
        raw, mime = life_catalog.get_product_image(self.engine.data_dir, self.cid, added["image_filename"])
        self.assertEqual(raw, TINY_PNG)
        self.assertEqual(mime, "image/png")
        with self.assertRaises(ValueError):
            life_catalog.get_product_image(self.engine.data_dir, self.cid, "../evil.png")

        updated = takeout_market.update_wishlist_item(self.engine, self.cid, added["item_id"], name="浅蓝夏日长裙", ref_price=150)
        self.assertEqual(updated["name"], "浅蓝夏日长裙")
        self.assertEqual(updated["ref_price"], 150)

        saving = takeout_market.set_saving_wish(self.engine, self.cid, added["item_id"], now_iso=self.now_iso)
        self.assertEqual(saving["status"], "saving")

        acquired = takeout_market.acquire_wishlist_item(self.engine, self.cid, added["item_id"], now_iso=self.now_iso)
        self.assertEqual(acquired["status"], "acquired")
        self.assertTrue(acquired.get("wardrobe_item_id"))
        after_buy = self.engine.storage.wallet_snapshot(self.cid)["wallet"]["balance"]
        self.assertAlmostEqual(after_buy, before - 150, places=2)

        with self.engine.storage._connect() as conn:
            w = wardrobe.list_wardrobe(conn, self.cid, self.now_iso[:10])
        self.assertTrue(any(o["item_id"] == acquired["wardrobe_item_id"] for o in w["outfits"]))

        # Idempotent acquire does not double-charge
        takeout_market.acquire_wishlist_item(self.engine, self.cid, added["item_id"], now_iso=self.now_iso)
        self.assertAlmostEqual(self.engine.storage.wallet_snapshot(self.cid)["wallet"]["balance"], before - 150, places=2)

        # Clear all wipes DB + product images
        takeout_market.clear_all(self.engine, self.cid)
        self.assertIsNone(life_catalog.get_product_image(self.engine.data_dir, self.cid, added["image_filename"]))

    def test_autonomous_takeout_and_market_browse(self):
        before = self.engine.storage.wallet_snapshot(self.cid)["wallet"]["balance"]
        m_res = takeout_market.auto_market_browse(self.engine, self.cid, self.now_iso)
        self.assertTrue(m_res["acted"])
        self.assertEqual(m_res["item"]["status"], "wishlist")
        # Autonomous browsing must NEVER spend money
        self.assertEqual(self.engine.storage.wallet_snapshot(self.cid)["wallet"]["balance"], before)

        t_res = takeout_market.auto_takeout_pick(self.engine, self.cid, self.now_iso)
        self.assertTrue(t_res["acted"])
        self.assertLess(self.engine.storage.wallet_snapshot(self.cid)["wallet"]["balance"], before)

    def test_http_api_image_autonomy_and_forget(self):
        import urllib.request
        import urllib.error
        from core import digital
        from core.server import CityLifeHTTPServer

        server = CityLifeHTTPServer(self.engine, port=0)
        server.start()
        base = f"http://127.0.0.1:{server.port}"
        headers = {
            "Content-Type": "application/json",
            "X-CityLife-Server-Id": server.server_id,
        }

        def req(method, path, body=None):
            data = json.dumps(body).encode("utf-8") if body is not None else None
            r = urllib.request.Request(base + path, data=data, method=method, headers=headers if body is not None else {})
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.headers.get("Content-Type", ""), resp.read()

        try:
            # GET takeout
            st, _, raw = req("GET", f"/api/v2/phone/takeout?character_id={self.cid}")
            self.assertEqual(st, 200)
            tk = json.loads(raw)["data"]
            shop = tk["shops"][0]
            item = shop["items"][0]

            # POST takeout order
            st, _, raw = req("POST", "/api/v2/phone/takeout", {
                "character_id": self.cid,
                "action": "order",
                "shop_id": shop["shop_id"],
                "item_id": item["item_id"],
                "note": "热乎一点",
            })
            self.assertEqual(st, 200)
            self.assertEqual(len(json.loads(raw)["data"]["orders"]), 1)

            # POST market parse_text + add_wish with image + GET image
            st, _, raw = req("POST", "/api/v2/phone/market", {
                "character_id": self.cid,
                "action": "parse_text",
                "raw_text": "米色帆布托特包 ¥68 轻便大容量",
            })
            self.assertEqual(st, 200)
            draft = json.loads(raw)["data"]["draft"]
            self.assertEqual(draft["kind"], "item")

            st, _, raw = req("POST", "/api/v2/phone/market", {
                "character_id": self.cid,
                "action": "add_wish",
                "name": draft["name"],
                "kind": draft["kind"],
                "ref_price": 68,
                "image_base64": base64.b64encode(TINY_PNG).decode("ascii"),
            })
            self.assertEqual(st, 200)
            added = json.loads(raw)["data"]["result"]
            img_file = added["image_filename"]

            st, ctype, img_bytes = req("GET", f"/api/v2/phone/market/image?character_id={self.cid}&file={img_file}")
            self.assertEqual(st, 200)
            self.assertEqual(ctype, "image/png")
            self.assertEqual(img_bytes, TINY_PNG)

            # Silent context note includes takeout & wish summary
            note = self.engine.build_silent_context_note(self.cid, now=self.now)
            self.assertIn(item["name"], note)
            self.assertIn(draft["name"], note)

            # Autonomy run_now for market + takeout
            st, _, raw = req("POST", "/api/v2/phone/autonomy", {
                "character_id": self.cid,
                "action": "run_now",
                "kind": "market",
            })
            self.assertEqual(st, 200)
            au = json.loads(raw)["data"]
            self.assertEqual(au["market_today"], 1)
            self.assertTrue(au["result"]["acted"])

            st, _, raw = req("POST", "/api/v2/phone/autonomy", {
                "character_id": self.cid,
                "action": "run_now",
                "kind": "takeout",
            })
            self.assertEqual(st, 200)
            au = json.loads(raw)["data"]
            self.assertEqual(au["takeout_today"], 1)
            self.assertTrue(au["result"]["acted"])

            # digital forget clears takeout, market, and product images
            d_state = digital.device(self.engine, self.cid, self.now, "enable")
            digital.device(self.engine, self.cid, self.now, "forget", expected=d_state["version"])
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                req("GET", f"/api/v2/phone/market/image?character_id={self.cid}&file={img_file}")
            self.assertEqual(ctx.exception.code, 404)
        finally:
            server.stop()

    def test_codex_p1_regressions_earmark_rollover_zeroprice_and_capacity(self):
        # P1-1: Saving wish earmark is protected from takeout spending
        # Balance is 600 (100 default + 500 init), funds.protected = 30 => free = 570
        wish = takeout_market.add_wishlist_item(
            self.engine, self.cid, name="心仪羊毛大衣", kind="outfit", ref_price=560, now_iso=self.now_iso,
        )
        takeout_market.set_saving_wish(self.engine, self.cid, wish["item_id"], now_iso=self.now_iso)
        mk = takeout_market.list_market(self.engine, self.cid)
        self.assertEqual(mk["saving_reserved"], 560.0)
        self.assertEqual(mk["available_balance"], 10.0)
        self.assertEqual(mk["wishlist"][0]["progress_pct"], 100)
        snap = takeout_market.list_takeout(self.engine, self.cid, self.now_iso)
        # Ordering a 19-yuan item must fail because 560 is earmarked for the saving wish!
        shop = snap["shops"][0]
        dish = next(it for it in shop["items"] if it["ref_price"] + it["delivery_fee"] > 10)
        with self.assertRaises(ValueError):
            takeout_market.order_takeout(self.engine, self.cid, shop["shop_id"], dish["item_id"], now_iso=self.now_iso)
        # Saving wish progress stays 100%
        self.assertEqual(takeout_market.list_market(self.engine, self.cid)["wishlist"][0]["progress_pct"], 100)

        # P1-2: Brand-new / cross-day rollover takeout initializes daily_life and records meal
        fresh_cid = "dafeiyu"
        self.engine.get_or_create_profile(fresh_cid, "大肥鱼")
        self.engine.storage.transact(fresh_cid, 200, "allowance", "test:dfy:200", "零花", at=self.now_iso)
        snap_dfy = takeout_market.list_takeout(self.engine, fresh_cid, self.now_iso)
        takeout_market.order_takeout(
            self.engine, fresh_cid, snap_dfy["shops"][0]["shop_id"], snap_dfy["shops"][0]["items"][0]["item_id"],
            now_iso=self.now_iso,
        )
        with self.engine.storage._connect() as conn:
            daily = json.loads(conn.execute(
                "SELECT value FROM meta WHERE key=?", (f"daily_life:{fresh_cid}",),
            ).fetchone()[0])
        self.assertEqual(daily["day"], self.now_iso[:10])
        self.assertEqual(daily["choices"]["meals_today"], 1)
        self.assertEqual(daily["events"][-1]["source"], "takeout_market")

        # P1-3: Unrecognized / zero reference price cannot be acquired for free
        draft_no_price = takeout_market.parse_draft("无标价手工陶瓷杯")
        self.assertFalse(draft_no_price["price_known"])
        self.assertEqual(draft_no_price["ref_price"], 0.0)
        free_item = takeout_market.add_wishlist_item(
            self.engine, fresh_cid, name="无标价手工陶瓷杯", kind="item", ref_price=0, now_iso=self.now_iso,
        )
        with self.assertRaises(ValueError):
            takeout_market.set_saving_wish(self.engine, fresh_cid, free_item["item_id"], now_iso=self.now_iso)
        with self.assertRaises(ValueError):
            takeout_market.acquire_wishlist_item(self.engine, fresh_cid, free_item["item_id"], now_iso=self.now_iso)
        takeout_market.remove_wishlist_item(self.engine, fresh_cid, free_item["item_id"])

        # P1-4: Acquiring 45 items never permanently blocks the 40-slot active wishlist
        self.engine.storage.transact(fresh_cid, 5000, "allowance", "test:dfy:5000", "测试金", at=self.now_iso)
        for i in range(42):
            w = takeout_market.add_wishlist_item(
                self.engine, fresh_cid, name=f"测试小物{i}", kind="item", ref_price=10, now_iso=self.now_iso,
            )
            takeout_market.acquire_wishlist_item(self.engine, fresh_cid, w["item_id"], now_iso=self.now_iso)
        mk_dfy = takeout_market.list_market(self.engine, fresh_cid)
        self.assertEqual(len(mk_dfy["wishlist"]), 0)
        self.assertEqual(len(mk_dfy["acquired_items"]), 40)
        extra = takeout_market.add_wishlist_item(
            self.engine, fresh_cid, name="第43件依然可种草", kind="item", ref_price=20, now_iso=self.now_iso,
        )
        self.assertEqual(extra["status"], "wishlist")


if __name__ == "__main__":
    unittest.main()
