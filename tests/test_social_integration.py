import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core.engine import CityLifeEngine
from core import social, social_local


TZ = timezone(timedelta(hours=8))
IDS = ("hajimi", "dafeiyu", "gpt")
DAY = "2026-12-12"
COMPLETED = {"completed", "done"}
REFUSED = {"refused", "rejected", "declined"}


@unittest.skipUnless(os.name == "nt", "共享社交板的盘符校验集成用例仅在 Windows 执行")
class SocialIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pets = [self.engine(cid) for cid in IDS]
        self.initial = self.balances()

    def engine(self, cid):
        engine = CityLifeEngine(self.root / cid, enable_desktop_toast=False)
        engine.daily_enabled = engine.health_enabled = True
        engine.social_enabled = engine.social_autonomy_enabled = True
        engine.social_board_path = str(self.root / "pets.city-social.sqlite3")
        engine.social_city = "town"
        engine.social_peers = list(IDS)
        engine.social_name = engine.social_cid = cid
        return engine

    def balances(self):
        return [
            pet.storage.get_economy(pet.social_cid)["wallet"]["balance"]
            for pet in self.pets
        ]

    def seed(self, kind):
        self.now = datetime(
            2026, 12, 12, 10 if kind.startswith("meal") else 14, 30, tzinfo=TZ
        )
        for index, pet in enumerate(self.pets):
            pet.storage.set_setting(
                "daily_life:" + pet.social_cid,
                {
                    "day": DAY,
                    "choices": {
                        "fullness": 23,
                        "assets": (
                            [{"name": "游戏机", "last_use": None}] if index == 0 else []
                        ),
                    },
                    "health": {
                        "sick": kind == "visit" and index == 1,
                        "label": "cold",
                        "recovery": 7,
                        "last_day": DAY,
                    },
                },
            )

    def rules(self, kind, accepted=True):
        def propose(me, others, now):
            if me["cid"] != IDS[0]:
                return None
            return {
                "peer": IDS[1],
                "kind": kind,
                "slot": "lunch" if kind.startswith("meal") else "",
            }

        propose_patch = patch("core.social_rules.propose", side_effect=propose)
        decide_patch = patch("core.social_rules.decide", return_value=accepted)
        propose_patch.start()
        decide_patch.start()
        self.addCleanup(propose_patch.stop)
        self.addCleanup(decide_patch.stop)

    def tick(self, minute, absent=()):
        for index in (1, 0, 2):
            if index not in absent:
                pet = self.pets[index]
                social.tick(pet, pet.social_cid, self.now + timedelta(minutes=minute))

    def snapshots(self):
        return [
            social_local.snapshot(pet, pet.social_cid, self.now)
            for pet in self.pets
        ]

    def complete(self, kind):
        self.seed(kind)
        self.rules(kind)
        for minute in range(0, 18, 3):
            self.tick(minute)
        snapshots = self.snapshots()
        for snapshot in snapshots[:2]:
            events = [event for event in snapshot["events"] if event["kind"] == kind]
            self.assertTrue(events, kind)
            self.assertTrue(any(event["status"] in COMPLETED for event in events))
        self.assertEqual(snapshots[2]["events"], [])
        return [before - after for before, after in zip(self.initial, self.balances())]

    def files(self):
        return {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }

    def test_meal_aa_and_no_second_daily_charge(self):
        costs = self.complete("meal_aa")
        self.assertEqual(costs, [18, 18, 0])
        before = self.balances()
        for pet in self.pets[:2]:
            pet.run_daily_life_tick(
                pet.social_cid, self.now + timedelta(minutes=30)
            )
        self.assertEqual(self.balances(), before)

    def test_meal_treat_only_host_pays(self):
        costs = self.complete("meal_treat")
        self.assertEqual(costs, [36, 0, 0])

    def test_game_cost_and_date_only_last_use(self):
        costs = self.complete("game")
        self.assertEqual(costs, [0, 0, 0])
        assets = self.pets[0]._daily_life_snapshot(IDS[0], self.now)["assets"]
        consoles = [asset for asset in assets if asset["name"] == "游戏机"]
        self.assertEqual(len(consoles), 1)
        self.assertEqual(consoles[0]["last_use"], DAY)

    def test_gift_cost_and_recipient_inventory(self):
        costs = self.complete("gift")
        self.assertEqual(costs, [12, 0, 0])
        snapshots = self.snapshots()
        self.assertTrue(snapshots[1]["gifts"])
        self.assertFalse(snapshots[2]["gifts"])

    def test_visit_cost_and_five_recovery(self):
        costs = self.complete("visit")
        self.assertEqual(costs, [10, 0, 0])
        health = self.pets[1]._daily_life_snapshot(IDS[1], self.now)["health"]
        self.assertEqual(health["recovery"], 12)

    def test_refusal_has_no_charge_or_gift(self):
        self.seed("gift")
        self.rules("gift", accepted=False)
        for minute in range(0, 18, 3):
            self.tick(minute)
        self.assertEqual(self.balances(), self.initial)
        snapshots = self.snapshots()
        self.assertTrue(any(e["status"] in REFUSED for e in snapshots[0]["events"]))
        self.assertFalse(snapshots[1]["gifts"])

    def test_disabled_health_does_not_apply_visit_recovery(self):
        self.seed("visit")
        for pet in self.pets:
            pet.health_enabled = False
        self.rules("visit")
        for minute in range(0, 18, 3):
            self.tick(minute)
        stored = self.pets[1].storage.get_setting("daily_life:" + IDS[1])
        self.assertEqual(stored["health"]["recovery"], 7)

    def refund(self, restart):
        self.seed("meal_aa")
        self.rules("meal_aa")
        self.tick(0)
        self.tick(3, absent=(0,))
        pending = self.balances()
        self.assertEqual(pending[0], self.initial[0])
        self.assertEqual(pending[1], self.initial[1] - 18)
        self.assertEqual(pending[2], self.initial[2])
        if restart:
            self.pets[1] = self.engine(IDS[1])
        self.tick(9, absent=(0,))
        self.assertEqual(self.balances(), self.initial)
        self.tick(32, absent=(0,))
        self.assertEqual(self.balances(), self.initial)
        self.tick(35)
        self.assertEqual(self.balances(), self.initial)
        self.tick(38)
        self.assertEqual(self.balances(), self.initial)

    def test_offline_host_refunds_invitee(self):
        self.refund(restart=False)

    def test_restart_preserves_pending_refund(self):
        self.refund(restart=True)

    def test_snapshot_is_scoped_and_read_only(self):
        self.complete("gift")
        before = self.files()
        for _ in range(3):
            snapshots = self.snapshots()
            self.assertEqual(snapshots[2]["events"], [])
            self.assertFalse(snapshots[2]["gifts"])
        self.assertEqual(self.files(), before)

    def test_disabled_social_tick_writes_nothing(self):
        self.seed("gift")
        self.rules("gift")
        for pet in self.pets:
            pet.social_enabled = False
        before = self.files()
        for minute in (0, 3, 32):
            self.tick(minute)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.balances(), self.initial)


if __name__ == "__main__":
    unittest.main()
