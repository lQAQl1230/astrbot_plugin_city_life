import json
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import urlopen

from core.career_travel import CareerState, default_job_for_character
from core.daily_choices import PERSONA_GOODS, advance
from core.engine import CityLifeEngine
from core.server import CityLifeHTTPServer
from core.transport import DEFAULT_MODES, effective_modes_for_assets, plan_trip


class Phase5Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.engine = CityLifeEngine(folder.name, enable_desktop_toast=False)
        self.engine.daily_enabled = True
        self.engine.health_enabled = False
        self.db = self.engine.storage
        self.now = datetime.fromisoformat("2026-12-07T06:00:00+08:00")

    def test_jobs_and_migration(self):
        self.assertEqual(CareerState().job_id, "office")
        self.assertEqual(default_job_for_character("other"), "office")
        for cid, job in dict(dafeiyu="programmer", hajimi="media_editor",
                             gpt="museum_guide", mang="bookseller").items():
            self.assertEqual(self.engine._career(cid).job_id, job)
            self.db.save_career_state(cid, CareerState(worked_hours=3))
            self.assertEqual(self.engine._career(cid).job_id, job)
            self.assertEqual(self.db.load_career_state(cid).worked_hours, 3)
            self.engine.set_long_term_job(cid, "office")
            self.assertEqual(self.engine._career(cid).job_id, "office")
        self.db.save_career_state("gpt", CareerState(last_weekly_decision="switch"))
        self.assertEqual(self.engine._career("gpt").job_id, "office")

    def test_persona_pools(self):
        for cid, pool in PERSONA_GOODS.items():
            state = {"assets": [{"name": n} for n in
                     ("自行车", "折叠滑板车", "小电驴", "游戏机", "舒适椅", "书架")]}
            advance(state, dict(day="2026-12-07", hour=6, seed=cid, balance=0))
            self.assertIn(state["wish"]["name"], pool)
        self.assertEqual(len(set().union(*PERSONA_GOODS.values())), 16)

    def test_script_purchase_and_use(self):
        state = {}
        ctx = dict(day="2026-12-07", hour=6, home=True, balance=20, seed="gpt")
        advance(state, dict(ctx, script_items=[
            dict(name="自行车", price=1), dict(name="坏物品", price="NaN"),
            dict(name="星盘", price=50, category="hobby", purpose="辨认星座", zone="balcony")]))
        self.assertEqual(state["wish"], {"name": "星盘", "price": 50})
        with patch("core.daily_choices.random.Random.random", return_value=0):
            events = advance(state, dict(ctx, hour=7, balance=200))
        self.assertEqual([e["cost"] for e in events if e["kind"] == "purchase"], [50])
        self.assertTrue(any("辨认星座" in e["text"] for e in events if e["kind"] == "use"))

    def buy(self, cid, name):
        self.db.transact(cid, 2000, "test", "fund-" + cid)
        self.db.set_setting("daily_life:" + cid, {"choices": {"wish": {"name": name}}})
        # A funded wish now also requires an explicit decision by the pet.
        from core.funds import decision
        decision(self.engine,cid,self.now,{"action":"none","savings":{"goods":name,"buy":"goods","travel":"景德镇"}})
        events = self.engine.run_daily_life_tick(cid, self.now)
        self.assertTrue(any(e["kind"] == "purchase" for e in events))
        self.engine.run_daily_life_tick(cid, self.now)

    def test_home_items(self):
        self.buy("dafeiyu", "机械键盘")
        self.buy("mang", "粗陶茶具套装")
        with self.db._connect() as db:
            rows = db.execute("SELECT name, zone_id FROM home_items").fetchall()
        self.assertCountEqual([tuple(r) for r in rows],
                              [("机械键盘", "bedroom:dafeiyu"), ("粗陶茶具套装", "living_room")])

    def test_transport_and_http(self):
        self.buy("gpt", "自行车")
        self.buy("mang", "小电驴")
        server = CityLifeHTTPServer(self.engine, port=0)
        server.start()
        self.addCleanup(server.stop)
        for cid, expected in (("gpt", ["owned_bike"]), ("mang", ["owned_ebike"]), ("hajimi", [])):
            with urlopen(f"http://127.0.0.1:{server.port}/transports?character_id={cid}", timeout=5) as r:
                data = json.load(r)
            self.assertEqual([m["mode_id"] for m in data["unlocked_transports"]], expected)
            self.assertFalse(any(m["mode_id"].startswith("owned_") for m in data["transport_modes"]))
        with self.db._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM home_items").fetchone()[0], 0)
        modes = effective_modes_for_assets(DEFAULT_MODES, ["自行车", "小电驴", "折叠滑板车"])
        self.assertEqual(len(modes), len(DEFAULT_MODES) + 3)
        args = (SimpleNamespace(pois=[]), SimpleNamespace(poi_id="a"), SimpleNamespace(poi_id="b"))
        with patch("core.transport.distance_km", return_value=3):
            for cid, mode, price in (("gpt", "owned_bike", 0), ("mang", "owned_ebike", .2)):
                trip = plan_trip(*args, "clear", 20, self.engine.character_modes(cid))
                self.assertEqual((trip["transport_mode"], trip["travel_cost"]), (mode, price))
            self.assertIsNone(plan_trip(*args, "rain", 0, modes))
