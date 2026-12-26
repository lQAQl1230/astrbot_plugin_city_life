"""Living-room integration tests against temporary City Life databases and loopback HTTP."""

import base64
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from core import game_store, pc_autonomy, phone_wallpaper, tv_hub
from core.engine import CityLifeEngine
from tests import test_phone_wallpaper as phone

NOW = "2026-12-26T15:00:00+08:00"


class TVHTTP(phone.WallpaperHTTP):
    def setUp(self):
        super().setUp()
        self.url = f"http://127.0.0.1:{self.server.port}/api/v2/tv/wallpaper"

    def test_three_isolated_devices(self):
        base = self.server.engine.data_dir
        for folder, image in (("wallpapers", phone.PNG), ("pc_wallpapers", phone.JPEG)):
            phone_wallpaper.save_wallpaper(base, "a", image, subdir=folder)
        self.assertFalse(self.meta("a")["has_wallpaper"])
        self.post("set", base64=base64.b64encode(phone.WEBP).decode())
        self.assertEqual(self.request("?character_id=a")[0], phone.WEBP)
        self.assertEqual(phone_wallpaper.get_wallpaper(base, "a", subdir="tv_wallpapers")[0], phone.WEBP)
        self.post("reset")
        self.assertEqual(phone_wallpaper.get_wallpaper(base, "a")[0], phone.PNG)
        self.assertEqual(phone_wallpaper.get_wallpaper(base, "a", subdir="pc_wallpapers")[0], phone.JPEG)

    def test_tv_endpoints(self):
        self.url = self.url.replace("wallpaper", "state")
        self.request("?character_id=unknown", status=400)
        self.request("?character_id=a&character_id=b", status=400)
        self.post("pet_watch_now", status=405)
        raw, _ = self.request("?character_id=a")
        self.assertEqual(len(json.loads(raw)["data"]["games"]), 24)
        self.url = self.url.replace("state", "action")
        self.request(status=405)
        self.request(data={"character_id": "a", "action": "pet_watch_now"}, status=409)
        self.post("invalid", status=400)
        self.post("import_movie", title="X", source_url="javascript:alert(1)", status=400)
        self.post("buy_console", platform="ps", status=400)
        self.request(data={"character_id": "missing", "action": "pet_watch_now"}, status=400,
                     **{"X-CityLife-Server-Id": self.server.server_id})
        data = self.post("pet_watch_now")
        self.assertEqual(data["state"]["watch_history"][0]["impression"], data["review"])


class TVHubTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.engine = CityLifeEngine(data_dir=Path(directory.name), enable_desktop_toast=False)
        for cid in ("a", "b"):
            self.engine.get_or_create_profile(cid, cid)
        self.engine.storage.transact("a", 14900, "gift_in", "test:funds", at=NOW)

    def act(self, op, cid="a", **fields):
        return tv_hub.action(self.engine, cid, dict(action=op, **fields), now_iso=NOW)

    def state(self, cid="a"):
        return tv_hub.snapshot(self.engine, cid)

    def test_full_prices_ledger_and_isolation(self):
        balance = 15000
        for platform, price in (("ns", 2199), ("ps", 3599), ("xbox", 3899)):
            with self.assertRaisesRegex(ValueError, "余额不足"):
                self.act("buy_console", "b", platform=platform)
            result = self.act("buy_console", platform=platform, price=0)
            balance -= price
            self.assertEqual(result["paid_price"], price)
            self.assertEqual(result["state"]["wallet_balance"], balance)
            with self.assertRaisesRegex(ValueError, "重复"):
                self.act("buy_console", platform=platform)
        self.assertFalse(any(c["owned"] for c in self.state("b")["consoles"]))
        with self.engine.storage._connect() as conn:
            ledger = conn.execute("SELECT amount FROM ledger_entries WHERE kind='game_purchase'").fetchall()
        self.assertCountEqual([r[0] for r in ledger], [-2199, -3599, -3899])

    def test_concurrent_buy_once(self):
        def buy(_):
            try:
                return self.act("buy_console", platform="ns")["paid_price"]
            except tv_hub.TVError:
                return 0
        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sum(executor.map(buy, range(2))), 2199)
        self.assertEqual(self.state()["wallet_balance"], 12801)

    def test_exclusive_catalog_and_gameplay(self):
        state = self.state()
        for item in state["consoles"] + state["games"]:
            self.assertFalse(item["on_sale"])
            self.assertEqual(item["discount_pct"], 0)
            self.assertEqual(item["original_price"], item["final_price"])
        for field in ("game_id", "title"):
            catalog = {g[field] for g in state["games"]}
            self.assertEqual(len(catalog), 24)
            self.assertTrue(catalog.isdisjoint(g[field] for g in game_store.STORE_CATALOG))
        for platform in ("ns", "ps", "xbox"):
            games = [g for g in state["games"] if g["platform"] == platform]
            self.assertEqual(len(games), 8)
            game = games[0]["game_id"]
            for action in ("buy_game", "play_game"):
                with self.assertRaisesRegex(ValueError, "请先购入对应主机"):
                    self.act(action, game_id=game)
            before = self.act("buy_console", platform=platform)["state"]["wallet_balance"]
            with self.assertRaisesRegex(ValueError, "先购买游戏"):
                self.act("play_game", game_id=game)
            bought = self.act("buy_game", game_id=game)
            self.assertEqual(bought["state"]["wallet_balance"], before - games[0]["price"])
            with self.assertRaisesRegex(ValueError, "重复"):
                self.act("buy_game", game_id=game)
            self.assertEqual(self.act("play_game", game_id=game)["session"]["mode"], "solo")
            result = self.act("play_game", game_id=game, mode="coop", partner_id="b")
            self.assertEqual(self.state("b")["play_history"][0], result["session"])
        self.assertFalse(any(g["owned"] for g in self.state("b")["games"]))

    def test_shared_movies_and_histories(self):
        self.assertEqual(len(self.state()["movies"]), 6)
        url = self.act("import_movie", title="远航", source_kind="url", source_url="https://example.org/m")
        first = url["movies"][0]["movie_id"]
        self.act("watch_movie", movie_id=first, mode="owner")
        self.assertEqual(self.state("b")["watch_history"], [])
        local = self.act("import_movie", source_kind="local_file", title="归途")["movies"][0]
        self.assertEqual(self.state("b")["movies"][0], local)
        solo = self.act("pet_watch_now")
        self.assertEqual(solo["screening"]["movie_id"], local["movie_id"])
        self.assertTrue(solo["review"])
        for ids in ([], ["a"], ["missing"], ["b", "b"]):
            with self.assertRaises(ValueError):
                self.act("watch_movie", movie_id=first, mode="friends", companion_ids=ids)
        result = self.act("watch_movie", movie_id=first, mode="friends", companion_ids=["b"])
        self.assertEqual(self.state("b")["watch_history"], [result["screening"]])
        self.act("delete_movie", movie_id=first)
        self.assertEqual(len(self.state("b")["movies"]), 7)
        with self.assertRaises(ValueError):
            self.act("delete_movie", movie_id="orbit")
        for _ in range(31):
            self.act("pet_watch_now")
        self.assertEqual(len(self.state()["watch_history"]), 30)

    def test_pack_limits_and_atomic_validation(self):
        for url in ("javascript:alert(1)", "file:///x", "data:text/plain,x", "http://", "//example.org",
                    "https://bad host", "https://a:bad", "https://x\\@y"):
            with self.assertRaises(ValueError):
                self.act("import_movie_pack", movies=[{"title": "ok"}, {"title": "bad", "source_url": url}])
        pack = [{"title": str(i)} for i in range(20)]
        with self.assertRaises(ValueError):
            self.act("import_movie_pack", movies=pack + pack[:1])
        self.assertEqual(len(self.state()["movies"]), 6)
        for form in (pack, {"movies": pack}, json.dumps(pack)):
            self.act("import_movie_pack", pack=form)
        with self.assertRaises(ValueError):
            self.act("import_movie", title="61")
        self.assertEqual(len(self.state()["movies"]), 66)
        picked = {self.act("pet_watch_now")["screening"]["movie_id"] for _ in range(60)}
        self.assertEqual(len(picked), 60)
        self.assertTrue(all(mid.startswith("film_") for mid in picked))

    def test_autonomous_opt_in_caps_and_idle_tick(self):
        def step(stamp=NOW, with_storage=False):
            with self.engine.storage._connect(immediate=True) as conn:
                return tv_hub.autonomous_tv_step(
                    conn, "a", now_iso=stamp,
                    profile=self.engine.storage.load_profile("a"),
                    storage=self.engine.storage if with_storage else None,
                )

        self.assertFalse(step()["acted"])
        self.act("save_settings", tv_auto_movie=True, tv_auto_console=True, tv_theme="warm")
        self.assertFalse(self.state("b")["settings"]["tv_auto_movie"])
        self.act("import_movie", title="心愿")
        self.assertEqual(step()["screening"]["title"], "心愿")
        # Next autonomous console tick on same day browses and wishlists a console!
        first_console = step()
        self.assertEqual(first_console["kind"], "tv_console")
        self.assertEqual(first_console["sub_action"], "auto_wish_console")
        self.assertFalse(step()["acted"])
        self.act("buy_console", platform="ns")
        self.act("buy_game", game_id="ns_fire_oath")
        tomorrow = datetime.fromisoformat(NOW.replace("-26T", "-27T"))
        def tick(when, enabled=True):
            return pc_autonomy.auto_tick(self.engine, "a", when, {"key": "idle"},
                                         {"enabled": enabled, "pc": {"enabled": False}})
        self.assertFalse(tick(tomorrow, False)["acted"])
        self.assertFalse(tick(tomorrow.replace(hour=2))["acted"])
        disabled_pc = {"enabled": True, "pc": {"enabled": False}}
        outside = {"key": "cafe", "revision": ["", "休息", "cafe"]}
        self.assertFalse(pc_autonomy.auto_tick(self.engine, "a", tomorrow, outside, disabled_pc)["acted"])
        queued = dict(disabled_pc, video_queue=["reserved"])
        self.assertFalse(pc_autonomy.auto_tick(self.engine, "a", tomorrow, {"key": "idle"}, queued)["acted"])
        self.assertEqual(tick(tomorrow)["kind"], "tv_movie")
        self.assertFalse(tick(tomorrow)["acted"])
        self.assertEqual(step(tomorrow.isoformat())["kind"], "tv_console")
        self.assertFalse(step(tomorrow.isoformat())["acted"])

    def test_console_wishlist_and_autonomous_buy(self):
        # Manual wishlist toggle + wish_goals sync
        added = self.act("toggle_wishlist", kind="console", platform="ps")
        self.assertTrue(added["wishlisted"])
        st = self.state()
        self.assertTrue(next(c for c in st["consoles"] if c["platform"] == "ps")["wishlisted"])
        self.assertEqual(len(st["wishlist"]), 1)
        with self.engine.storage._connect() as conn:
            row = conn.execute("SELECT title, target_amount, status FROM wish_goals WHERE character_id='a'").fetchone()
        self.assertEqual((row["title"], row["target_amount"], row["status"]), ("PlayStation 5（PS）", 3599.0, "active"))

        # Remove cancels synced wish_goal
        removed = self.act("toggle_wishlist", kind="console", platform="ps")
        self.assertFalse(removed["wishlisted"])
        with self.engine.storage._connect() as conn:
            row = conn.execute("SELECT status FROM wish_goals WHERE character_id='a'").fetchone()
        self.assertEqual(row["status"], "cancelled")

        # Autonomous browse -> wishlist when balance is low (no debit)
        self.act("save_settings", tv_auto_console=True)
        with self.engine.storage._connect(immediate=True) as conn:
            conn.execute("UPDATE wallets SET balance=600 WHERE character_id='a'")
            r1 = tv_hub.autonomous_tv_step(conn, "a", now_iso="2026-12-26T16:00:00+08:00",
                                           profile=self.engine.storage.load_profile("a"),
                                           storage=self.engine.storage)
        self.assertTrue(r1["acted"])
        self.assertEqual(r1["sub_action"], "auto_wish_console")
        self.assertEqual(self.state()["wallet_balance"], 600.0)
        wished_plat = self.state()["wishlist"][0]["platform"]
        wished_price = tv_hub.CONSOLES[wished_plat]["final_price"]

        # Next day with enough savings + safety cushion -> autonomously buys wishlisted console at full price!
        with self.engine.storage._connect(immediate=True) as conn:
            conn.execute("UPDATE wallets SET balance=? WHERE character_id='a'", (wished_price + 600.0,))
            r2 = tv_hub.autonomous_tv_step(conn, "a", now_iso="2026-12-27T16:00:00+08:00",
                                           profile=self.engine.storage.load_profile("a"),
                                           storage=self.engine.storage)
        self.assertTrue(r2["acted"])
        self.assertEqual(r2["sub_action"], "auto_buy_console")
        self.assertEqual(r2["paid_price"], wished_price)
        st2 = self.state()
        self.assertTrue(next(c for c in st2["consoles"] if c["platform"] == wished_plat)["owned"])
        self.assertEqual(st2["wishlist"], [])
        with self.engine.storage._connect() as conn:
            done_row = conn.execute(
                "SELECT status FROM wish_goals WHERE character_id='a' AND status='completed'"
            ).fetchone()
        self.assertIsNotNone(done_row)

        # Day 3: pet wishlists an exclusive game on owned console; Day 4: autonomously buys it!
        with self.engine.storage._connect(immediate=True) as conn:
            r3 = tv_hub.autonomous_tv_step(conn, "a", now_iso="2026-12-28T16:00:00+08:00",
                                           profile=self.engine.storage.load_profile("a"),
                                           storage=self.engine.storage)
        self.assertEqual(r3["sub_action"], "auto_wish_game")
        wished_gid = self.state()["wishlist"][0]["id"]
        with self.engine.storage._connect(immediate=True) as conn:
            conn.execute("UPDATE wallets SET balance=1500 WHERE character_id='a'")
            r4 = tv_hub.autonomous_tv_step(conn, "a", now_iso="2026-12-29T16:00:00+08:00",
                                           profile=self.engine.storage.load_profile("a"),
                                           storage=self.engine.storage)
        self.assertEqual(r4["sub_action"], "auto_buy_game")
        self.assertTrue(next(g for g in self.state()["games"] if g["game_id"] == wished_gid)["owned"])


if __name__ == "__main__":
    unittest.main()
