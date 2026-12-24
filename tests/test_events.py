import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

from core import events, growth
from core.career_travel import CareerState
from core.models import CityPOI


def poi(name="拾页书屋", category="bookstore", poi_id="books"):
    return CityPOI(poi_id=poi_id, name=name, category=category, is_indoor=True,
                   norm_x=500, norm_y=500, scene_anchor_en="bookshop")


class EventArcTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "events.db"
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def create(self, cid="a", day="2026-12-24", target=None, activity="帮读者挑选一本书", delta=0):
        return events.on_unexpected_event(self.db, cid, day, day + "T12:00:00", target or poi(),
                                          activity, "读者很难说清想找什么", delta)

    def test_bookstore_arc_and_idempotence(self):
        first = self.create()
        again = self.create()
        self.assertEqual(first, again)
        view = events.view(self.db, "a", date(2026, 12, 24))
        self.assertEqual(view["active"]["status"], "open")
        self.assertIn("书屋", view["active"]["source"])
        self.assertTrue(view["active"]["blocker"] and view["active"]["next_try"])
        state = growth._load(self.db, "a")
        self.assertEqual(view["active"]["obstacle_id"], state["obstacle_id"])
        self.assertEqual(len(view["entries"]), 1)

    def test_practice_and_failed_proof_do_not_resolve(self):
        self.create()
        state = growth._load(self.db, "a")
        dream = CareerState().practice(1)
        growth.record_dream_practice(self.db, "a", dream, 1, "2026-12-25T10:00:00")
        view = events.view(self.db, "a", date(2026, 12, 25))
        self.assertEqual(view["active"]["status"], "practicing")
        self.assertEqual(view["active"]["applied_kind"], "dream_practice")
        before = dream
        after, _, success = before.attempt_dream(10, .999999)
        self.assertFalse(success)
        growth.record_breakthrough(self.db, "a", before, after, 10, False, "2026-12-25T11:00:00")
        self.assertEqual(events.view(self.db, "a", date(2026, 12, 25))["active"]["status"], "practicing")

    def test_successful_breakthrough_persists_resolution(self):
        self.create()
        before = CareerState().practice(5)
        growth.record_dream_practice(self.db, "a", before, 5, "2026-12-25T10:00:00")
        after, _, success = before.attempt_dream(100, 0)
        self.assertTrue(success)
        growth.record_breakthrough(self.db, "a", before, after, 100, True, "2026-12-25T11:00:00")
        resolved = events.view(self.db, "a", date(2026, 12, 25))["entries"][0]
        self.assertEqual(resolved["status"], "resolved")
        self.assertEqual(resolved["resolution"]["kind"], "dream_breakthrough")
        self.assertTrue(resolved["resolution"]["proof"])
        self.db.commit()
        self.db.close()
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        again = events.view(self.db, "a", date(2027, 1, 20))["entries"][0]
        self.assertEqual(again["status"], "resolved")

    def test_natural_expiry_does_not_resolve(self):
        self.create(day="2026-12-01")
        row = events.view(self.db, "a", date(2026, 12, 9))["entries"][0]
        self.assertEqual(row["status"], "expired")
        self.assertIn("未在后续练习中闭环", row["label"])
        self.assertIsNone(row["resolution"])
        self.assertEqual(events.view(self.db, "a", date(2026, 12, 9))["counts"]["expired"], 1)

    def test_character_isolation_and_forget(self):
        self.create("a")
        self.create("b", target=poi("街角", "park", "park"))
        self.assertEqual(len(events.view(self.db, "a", date(2026, 12, 24))["entries"]), 1)
        self.assertEqual(len(events.view(self.db, "b", date(2026, 12, 24))["entries"]), 1)
        growth.clear_all(self.db, "a")
        self.assertFalse(events.view(self.db, "a", date(2026, 12, 24))["entries"])
        self.assertTrue(events.view(self.db, "b", date(2026, 12, 24))["entries"])

    def test_old_database_without_events_is_read_only_compatible(self):
        before = self.db.total_changes
        self.assertIsNone(events.view(self.db, "old", date(2026, 12, 24))["active"])
        self.assertEqual(before, self.db.total_changes)


if __name__ == "__main__":
    unittest.main()
