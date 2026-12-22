import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from core.engine import CityLifeEngine
from core.home_service import HomeService
from core.models import DailyPlan, PlanBlock, WeatherSnapshot
from core.place_service import PlaceService
from core.server import CityLifeHTTPServer
from core.storage import CityLifeStorage
from core.wish_service import WishService


class Phase2Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = CityLifeEngine(data_dir=self.root)
        self.storage = self.engine.storage
        self.home = HomeService(self.engine)
        self.place = PlaceService(self.storage, self.root).create_place(name="书店")

    def legacy(self):
        with self.storage._connect(immediate=True) as db:
            for trigger in ("reset_scene", "clear_scene_delete_on_places",
                            "clear_scene_delete_on_place_photos", "sync_wish_wallet"):
                db.execute("DROP TRIGGER " + trigger)
            for table in ("home_zone_states", "home_items", "timeline_events", "wish_goals"):
                db.execute("DROP TABLE " + table)
            db.execute("UPDATE meta SET value='3' WHERE key='schema_version'")

    def test_upgrade_and_restart(self):
        self.legacy()
        for run in range(2):
            storage = CityLifeStorage(self.storage.db_path)
            if not run:
                WishService(storage).create_wish("gpt", "新书", place_id=self.place["id"])
                self.home.record_homecoming("gpt", "茶")
            with storage._connect() as db:
                self.assertEqual(db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "4")
                for table in ("home_zone_states", "home_items", "timeline_events", "wish_goals"):
                    self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT count(*) FROM places WHERE name='书店'").fetchone()[0], 1)

    def test_rollback(self):
        self.legacy()
        migrate = CityLifeStorage._migrate_life

        def fail(db):
            migrate(db)
            raise sqlite3.OperationalError("injected after DDL")

        with patch.object(CityLifeStorage, "_migrate_life", side_effect=fail):
            with self.assertRaises(sqlite3.OperationalError):
                CityLifeStorage(self.storage.db_path)
        with self.storage._connect() as db:
            self.assertEqual(db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "3")
            self.assertFalse(db.execute("SELECT name FROM sqlite_master WHERE name IN "
                                        "('wish_goals','timeline_events','home_items','home_zone_states','sync_wish_wallet')").fetchall())

    def test_wishes(self):
        wishes = WishService(self.storage)
        self.storage.get_economy("gpt")
        goal = wishes.create_wish("gpt", "书架", target_amount=150)
        self.assertIn("还差 ¥50", goal["narrative"])
        wishes.update_wish(goal["id"], title="小书架", progress=120)
        self.assertEqual(wishes.list_wishes("gpt")[0]["narrative"], "距离「小书架」还差 ¥30")
        with self.storage._connect(immediate=True) as db:
            db.execute("UPDATE wallets SET balance=160 WHERE character_id='gpt'")
        self.assertIn("攒够", wishes.list_wishes()[0]["narrative"])
        wishes.delete_wish(goal["id"])
        self.assertEqual(wishes.list_wishes(), [])

    def _schedule(self, cid, now, poi, activity):
        date = now.date().isoformat()
        block = PlanBlock(cid, now.replace(hour=18, minute=0).isoformat(),
                          now.replace(hour=23, minute=59).isoformat(),
                          poi, "小窝" if poi == "home" else "书店", True, activity)
        self.storage.save_plan(DailyPlan(cid, date, "小雨", [block]))

    def test_auto_sync_follows_live_schedule_and_persona(self):
        now = datetime.fromisoformat("2026-12-19T21:00:00+08:00")
        self.storage.save_weather(WeatherSnapshot("2026-12-19", "小雨", "rain", 4, 8, 80))
        for cid in ("dafeiyu", "hajimi", "gpt", "mang"):
            self._schedule(cid, now, "bookstore", "选书")
        with patch("core.engine.now_in_tz", return_value=now) as clock:
            hub = self.home.get_home_hub()
            self.assertFalse(hub["light"]["is_on"])
            self._schedule("dafeiyu", now, "home", "吃宵夜")
            self.home.sync_live_household(now)
            self._schedule("mang", now, "home", "窗边听雨")
            self._schedule("hajimi", now, "home", "做手作")
            hub = self.home.get_home_hub()
            members = hub["members"]
            self.assertTrue(hub["light"]["is_on"])
            self.assertEqual(hub["light"]["turned_on_by"], "dafeiyu")
            self.assertFalse(members["gpt"]["is_home"])
            self.assertIn("书店", members["gpt"]["activity"])
            self.assertEqual(members["dafeiyu"]["zone_id"], "kitchen")
            self.assertEqual(members["mang"]["zone_id"], "balcony")
            self.assertEqual(members["hajimi"]["zone_id"], "bedroom:hajimi")
            self.assertIn("歌词", members["hajimi"]["ongoing_task"])
            self.assertEqual(self.home.get_home_hub(), hub)
            self.assertEqual(sum(e["event_type"] == "homecoming" for e in hub["timeline"]), 3)
            with patch.object(self.storage, "_now", return_value=now.isoformat()):
                self.home.set_member_zone("hajimi", zone_id="living_room", ongoing_progress=80)
            clock.return_value = now + timedelta(minutes=14)
            self.assertEqual(self.home.get_home_hub()["members"]["hajimi"]["zone_id"], "living_room")
            clock.return_value = now + timedelta(minutes=30)
            hub = self.home.get_home_hub()
            self.assertIn("竹编", hub["members"]["hajimi"]["ongoing_task"])
            self.assertEqual(sum("完成了" in e["summary"] for e in hub["timeline"]), 1)
            self.assertEqual(self.home.get_home_hub(), hub)
            clock.return_value = now.replace(hour=23, minute=30)
            hub = self.home.get_home_hub()
            self.assertEqual(hub["members"]["hajimi"]["door_state"], "sleeping")
            self.assertEqual(hub["members"]["dafeiyu"]["zone_id"], "bedroom:dafeiyu")
            self.assertFalse(hub["members"]["gpt"]["is_home"])

    def test_auto_sync_updates_wish_progress_from_wallet(self):
        now = datetime.fromisoformat("2026-12-19T21:00:00+08:00")
        self._schedule("gpt", now, "home", "读书")
        self.engine.settle_plan("gpt", now)  # Settle daily allowance before fixing balances.
        wishes = WishService(self.storage)
        goal = wishes.create_wish("gpt", "书架", target_amount=150)
        for balance, expected in ((130, "还差 ¥20"), (160, "攒够")):
            with self.storage._connect(immediate=True) as db:
                db.execute("UPDATE wallets SET balance=? WHERE character_id='gpt'", (balance,))
            # Force drift after the wallet trigger so only the live sync can repair it.
            wishes.update_wish(goal["id"], progress=1)
            self.home.sync_live_household(now)
            wish = wishes.list_wishes("gpt")[0]
            self.assertEqual(wish["progress"], balance)
            self.assertIn(expected, wish["narrative"])

    def test_rooms(self):
        people = ["dafeiyu", "gpt", "mang", "hajimi"]
        for cid, door in zip(people, ["open", "ajar", "sleeping", "dnd"]):
            self.home.set_member_zone(cid, "private", "bedroom:" + cid, "读书", door, "竹编", 42)
        hub = self.home.get_home_hub()
        self.assertEqual(set(hub["bedrooms"]), {"bedroom:" + c for c in people})
        self.assertEqual([hub["bedrooms"]["bedroom:" + c]["door_state"] for c in people],
                         ["open", "ajar", "sleeping", "dnd"])
        for zone in ("living_room", "kitchen", "balcony"):
            self.home.set_member_zone("hajimi", zone_id=zone, activity="泡茶")
            self.assertEqual(self.home.get_home_hub()["public_zones"][zone]["members"][0]["activity"], "泡茶")
        self.home.set_member_zone("hajimi", "private", "bedroom:hajimi")
        room = HomeService(self.engine).get_home_hub()["bedrooms"]["bedroom:hajimi"]
        self.assertEqual((room["ongoing_task"], room["ongoing_progress"]), ("竹编", 42))

    def test_lights_and_items(self):
        before = self.storage.get_economy("gpt")
        for cid in ("dafeiyu", "gpt", "mang", "hajimi"):
            self.home.set_member_zone(cid, is_home=False)
        self.assertFalse(self.home.get_home_hub()["light"]["is_on"])
        with self.assertRaises(ValueError):
            self.home.record_homecoming("gpt", "书", "bedroom:mang")
        self.assertFalse(self.home.get_home_hub()["light"]["is_on"])
        first = self.home.record_homecoming("gpt", "书", "bedroom:gpt")
        self.assertTrue(first["event"]["payload"]["first"])
        self.assertTrue(first["light"]["is_on"])
        self.home.record_homecoming("mang", "菜")
        self.home.record_homecoming("hajimi")
        self.assertEqual(self.home.get_home_hub()["light"]["waiting_for"], ["dafeiyu"])
        last = self.home.record_homecoming("dafeiyu")
        self.assertTrue(last["event"]["payload"]["last"])
        self.assertIn("回来了", last["event"]["summary"])
        hub = self.home.get_home_hub()
        self.assertEqual(hub["light"]["turned_on_by"], "gpt")
        self.assertEqual(hub["bedrooms"]["bedroom:gpt"]["items"][0]["owner_character_id"], "gpt")
        self.assertEqual(hub["public_zones"]["kitchen"]["items"][0]["name"], "菜")
        self.assertEqual(before, self.storage.get_economy("gpt"))

    def test_scene_and_render(self):
        pid = self.place["id"]
        scenes = self.engine.scenes
        self.assertFalse(scenes.get_scene_prompt(pid, time_bucket="night")["cache_hit"])
        hit = scenes.get_scene_prompt(pid, time_bucket="night")
        self.assertTrue(hit["cache_hit"])
        self.assertEqual(hit["scene_prompt"], scenes.lookup({"place_id": pid}))
        render = self.engine.comfy.ensure_block_image_result
        args = ("gpt", "2026-12-19")
        block = {"block_id": "test"}
        self.assertEqual(render(*args, block, settings={})["render_status"], "policy_skipped")
        self.assertEqual(render(*args, {}, settings={})["render_status"], "render_failed")
        image = self.root / "cached.png"
        image.touch()
        with patch("core.comfy_bridge.read_daily_manifest", return_value=[dict(block, image_path=str(image))]):
            self.assertEqual(render(*args, block, settings={})["render_status"], "cache_hit")

    def test_http(self):
        server = CityLifeHTTPServer(self.engine, port=0)
        server.start()
        self.addCleanup(server.stop)

        def request(path, payload=None, identity=True, method=None):
            headers = {"Content-Type": "application/json"}
            if identity:
                headers["X-CityLife-Server-Id"] = server.server_id
            body = json.dumps(payload).encode() if payload is not None else None
            req = Request(f"http://127.0.0.1:{server.port}/api/v2/{path}", body, headers, method=method)
            with urlopen(req, timeout=5) as response:
                return json.load(response)["data"]

        who = {"character_id": "gpt"}
        with self.assertRaises(HTTPError) as err:
            request("home/homecoming", who, False)
        self.assertEqual(err.exception.code, 409)
        err.exception.close()
        before = self.storage.get_economy("gpt")
        route = request("routes/homebound", who)
        self.assertTrue(route["suggestion_only"])
        self.assertTrue(route["stops"][0]["suggested_item"])
        self.assertEqual(request("home/hub")["timeline"], [])
        event = request("home/homecoming", dict(who, brought_item="茶"))["event"]
        today = request("today")
        self.assertEqual(today["timeline"][0]["id"], event["id"])
        self.assertIn("带回了茶", today["home_hub"]["timeline"][0]["summary"])
        self.assertEqual(self.storage.get_economy("gpt"), before)
        item = request("home/items", {"name": "杯子"})
        request("home/items/" + item["id"], method="DELETE")
        wish = request("wishes", dict(who, title="花"))
        request("wishes/" + wish["id"], method="DELETE")
        self.assertEqual(request("wishes"), [])
        pid = self.place["id"]
        for i in range(4):
            self.home.record_event("gpt", "visit", str(i), pid)
        path = "places/" + pid
        self.assertEqual([e["summary"] for e in request(path + "/timeline?limit=3")], ["3", "2", "1"])
        self.assertTrue(request(path + "/scene-prompt", {})["scene_prompt"])

