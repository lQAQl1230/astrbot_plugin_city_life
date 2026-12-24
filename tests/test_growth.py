"""Growth requires evidence beyond accumulated practice time."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import growth, portfolio
from core.career_travel import CareerState
from core.engine import CityLifeEngine


class GrowthTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
        self.row = dict(title="窗", day="2026-12-01", original="窗边的光很好看。", skill="动作")
        self.draft = dict(pending=self.row, saved="2026-12-01")

    def view(self, cid="a"):
        return growth.view(self.db, cid)

    def revision(self, **extra):
        row = dict(self.row, revision="风把窗帘掀起一角。", edited="2026-12-02", **extra)
        return dict(entries=[row], practice=1, method="用动作代替评价")

    def test_draft_and_idempotence(self):
        for _ in range(3):
            growth.sync_column(self.db, "a", {}, self.draft)
        view = self.view()
        self.assertEqual(len(view["entries"]), 1)
        self.assertEqual(view["verified_changes"], 0)
        self.assertIsNone(view["latest_proof"])
        self.assertIn("不虚构进步", view["status_label"])

    def test_local_revision_marks_draft(self):
        growth.sync_column(self.db, "a", {}, self.draft)
        log = self.revision()
        for _ in range(3):
            growth.sync_column(self.db, "a", self.draft, log)
        view = self.view()
        self.assertEqual(len(view["entries"]), 2)
        self.assertEqual(view["verified_changes"], 1)
        self.assertTrue(all(r["verified"] for r in view["entries"]))
        self.assertEqual(view["latest_proof"]["original"], self.row["original"])

    def test_ai_evidence(self):
        for extra, valid in [(dict(ai=True, before="光很好看", after="掀起一角"), True),
                             (dict(ai=True, before="不存在", after="掀起一角"), False),
                             (dict(ai=True, evidence="窗边的光"), False),
                             (dict(ai_edit=True, before="光很好看", after="掀起一角", evidence="不存在"), False),
                             (dict(ai=True, before="光很好看", after="掀起一角", evidence="窗边的光"), True),
                             (dict(ai=True), False)]:
            with self.subTest(extra=extra):
                growth.clear_all(self.db, "a")
                growth.sync_column(self.db, "a", {}, self.revision(**extra))
                self.assertEqual(bool(self.view()["verified_changes"]), valid)

    def test_no_change(self):
        log = self.revision()
        log["entries"][0]["revision"] = "  " + self.row["original"]
        growth.sync_column(self.db, "a", {}, log)
        self.assertEqual(self.view()["entries"][0]["status"], "no_change")
        self.assertIsNone(self.view()["latest_proof"])

    def test_practice_restart_limit_isolation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"growth.db"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
                state = CareerState()
                for i in range(25):
                    state = state.practice(1)
                    growth.record_dream_practice(db, "a", state, 1, f"2026-12-01T10:00:{i:02d}")
            with closing(sqlite3.connect(path)) as db, db:
                view = growth.view(db, "a")
                self.assertEqual(view["unverified_practices"], 20)
                self.assertEqual(len(view["entries"]), 10)
                self.assertTrue(view["current_blocker"] and view["next_try"])
                self.assertEqual(growth.view(db, "b")["entries"], [])

    def test_obstacle_and_cleanup(self):
        growth.set_obstacle(self.db, "a", "书屋", "难以描述声音", "重写声音细节")
        growth.record_dream_practice(self.db, "a", CareerState(), 1, "2026-12-01")
        self.assertEqual(self.view()["current_blocker"], "难以描述声音")
        growth.sync_column(self.db, "a", {}, self.draft)
        growth.sync_column(self.db, "a", self.draft, self.revision())
        self.assertIsNone(self.view()["pending_obstacle"])
        portfolio.sync(self.db, "a", {}, {}, "column_reset")
        self.assertEqual([r["kind"] for r in self.view()["entries"]], ["dream_practice"])
        portfolio.sync(self.db, "a", {}, {}, "forget")
        self.assertEqual(self.view()["status_label"], "")
        self.assertIsNone(self.db.execute("SELECT value FROM meta WHERE key='growth:v1:a'").fetchone())

    def test_breakthrough_and_formula(self):
        before = CareerState().practice(5)
        probability = before.breakthrough_probability()
        for success, roll in [(True, 0), (False, .999999)]:
            after, _, actual = before.attempt_dream(100, roll)
            self.assertEqual(actual, success)
            growth.set_obstacle(self.db, "a", "书屋", "卡点", "再练一次")
            growth.record_dream_practice(self.db, "a", before, 5, "2026-12-01")
            growth.record_breakthrough(self.db, "a", before, after, 100, success, str(roll))
            view = self.view()
            self.assertEqual(view["entries"][0]["verified"], success)
            self.assertEqual(view["pending_obstacle"] is None, success)
            self.assertEqual(before.breakthrough_probability(), probability)
        growth.clear_obstacle(self.db, "a")
        self.assertIsNone(self.view()["pending_obstacle"])

    def test_whitespace_and_unchanged_quotes(self):
        for revision in ("窗 边的光\n很好看。", "窗\u200b边的光很好看。", None):
            row = dict(self.row, revision=revision)
            self.assertFalse(growth.valid_revision(row))
        self.assertFalse(growth.valid_revision(dict(self.row, ai=True, before="窗边", after="很好看",
                                                   revision="窗边的光很好看，风起了。")))

    def test_obstacle_validation_and_idempotence(self):
        growth.clear_obstacle(self.db, "a")
        self.assertEqual(self.db.total_changes, 0)
        args = ["a", "来源", "卡点", "方法"]
        for i in range(4):
            for value in (" ", None, 7, [], "\u200b"):
                bad = args.copy()
                bad[i] = value
                with self.assertRaises(ValueError):
                    growth.set_obstacle(self.db, *bad)
        with self.assertRaises(ValueError):
            growth.clear_obstacle(self.db, " ")
        with self.assertRaises(ValueError):
            growth.set_obstacle(self.db, *args, at="bad")
        for _ in range(2):
            growth.set_obstacle(self.db, *args)
        self.assertEqual(self.db.total_changes, 1)
        self.assertIn("不虚构进步", self.view()["status_label"])
        for _ in range(2):
            growth.clear_obstacle(self.db, "a")
        self.assertEqual(self.db.total_changes, 2)

    def test_same_text_new_obstacle_and_other_topic(self):
        growth.set_obstacle(self.db, "a", "一", "卡点", "方法")
        other = dict(pending=dict(self.row, scene="street"))
        growth.sync_column(self.db, "a", {}, other)
        growth.sync_column(self.db, "a", other, self.draft)
        growth.clear_obstacle(self.db, "a")
        growth.set_obstacle(self.db, "a", "一", "卡点", "方法")
        growth.sync_column(self.db, "a", self.draft, self.revision())
        v = self.view()
        self.assertEqual([r["verified"] for r in v["entries"]], [True, True, False])
        self.assertTrue(v["pending_obstacle"])
        edited = self.revision()
        edited["entries"][0].update(edited="2026-12-03", revision="再改")
        growth.sync_column(self.db, "a", self.draft, edited)
        self.assertEqual(self.view(), v)
        for i in range(22):
            growth.record_dream_practice(self.db, "a", CareerState().practice(1), 1, str(i))
        growth.sync_column(self.db, "a", self.draft, self.revision())
        self.assertIsNone(self.view()["latest_proof"])
        self.assertTrue(self.view()["pending_obstacle"])

    def test_both_column_paths(self):
        import json
        from core import column, column_ai
        from test_column_ai import FIRST, EDIT
        for cid, ai in (("a", True), ("b", False)):
            log = dict(material=dict(scene="window"), day="2026-12-01")
            first = column_ai.complete(log, json.dumps(FIRST)) if ai else column.revise(log, log["day"])
            portfolio.sync(self.db, cid, dict(column=log), dict(column=first), "tick")
            self.assertIsNone(self.view(cid)["latest_proof"])
            first["day"] = "2026-12-02"
            if ai:
                result = column_ai.complete(first, json.dumps(EDIT))
                portfolio.save(self.db, cid, first, result)
            else:
                result = column.revise(first, first["day"])
                portfolio.sync(self.db, cid, dict(column=first), dict(column=result), "tick")
            self.assertEqual(self.view(cid)["verified_changes"], 1)
            self.assertEqual(self.view(cid)["latest_proof"]["revision"], result["entries"][0]["revision"])
        portfolio.sync(self.db, "a", {}, {}, "forget")
        self.assertEqual(self.view("b")["verified_changes"], 1)

    def test_readonly_concurrency_and_switch(self):
        from concurrent.futures import ThreadPoolExecutor
        from core.career_travel import DREAM_TRACKS
        with tempfile.TemporaryDirectory() as folder:
            engines = [CityLifeEngine(folder, enable_desktop_toast=False) for _ in range(2)]
            e = engines[0]
            with e.storage._connect(immediate=True) as db:
                self.assertFalse(engines[1].get_career_panel_state("hajimi")["growth"]["entries"])
                self.assertFalse(db.execute("SELECT 1 FROM meta WHERE key LIKE 'growth:v1:%'").fetchone())
                growth.set_obstacle(db, "a", "一", "旧赛道", "方法")
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(lambda i: engines[i%2].practice_dream("a", 1), range(12)))
            self.assertEqual(e._career("a").effort, 12)
            e.attempt_dream_breakthrough("a", 100.123, roll=0)
            panel = e.get_career_panel_state("a")
            self.assertEqual(panel["growth"]["latest_proof"]["stake"], 100.12)
            self.assertFalse(panel["growth"]["pending_obstacle"])
            e.switch_dream_track("a", next(k for k in DREAM_TRACKS if k != e._career("a").dream_track))
            panel = e.get_career_panel_state("a")
            self.assertFalse(panel["growth"]["current_blocker"])
            self.assertIsNone(panel["growth"]["latest_proof"])
            self.assertIsNone(panel["career"]["last_practice"])

    def test_invalid_and_failed_debit(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            e = CityLifeEngine(folder, enable_desktop_toast=False)
            for stake, roll in [(True, 0), (1, False), (0, 0), (float("nan"), 0), (1, 1)]:
                with self.assertRaises(ValueError):
                    e.attempt_dream_breakthrough("a", stake, roll=roll)
            for hours in (True, 0, float("inf")):
                with self.assertRaises(ValueError):
                    e.practice_dream("a", hours)
            with patch.object(e.storage, "_post_wallet_entry", side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    e.attempt_dream_breakthrough("a", 100, roll=0)
            self.assertIsNone(e.storage.get_setting("growth:v1:a"))
            self.assertIsNone(e.storage.load_career_state("a"))
            self.assertFalse(e.storage.get_economy("a")["ledger_entries"])

    def test_engine_contract(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = CityLifeEngine(folder, enable_desktop_toast=False)
            before = engine._career("a")
            result = engine.practice_dream("a", 2)
            self.assertEqual(result, asdict(before.practice(2)))
            receipt = engine.storage.get_setting("practice_last:a")
            self.assertEqual(set(receipt), {"at", "text"})
            panel = engine.get_career_panel_state("a")
            self.assertEqual(panel["growth"]["verified_changes"], 0)
            engine.attempt_dream_breakthrough("a", 100, roll=0)
            panel = engine.get_career_panel_state("a")
            self.assertEqual(panel["growth"]["verified_changes"], 1)
            self.assertEqual(panel["growth"]["latest_proof"]["stake"], 100)

    def test_atomic_writes(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            engine = CityLifeEngine(folder, enable_desktop_toast=False)
            before = asdict(engine._career("a"))
            balance = engine.storage.get_wallet("a")["balance"]
            with patch.object(growth, "record_dream_practice", side_effect=RuntimeError("rollback")):
                with self.assertRaises(RuntimeError):
                    engine.practice_dream("a", 2)
            self.assertEqual(asdict(engine._career("a")), before)
            self.assertIsNone(engine.storage.get_setting("practice_last:a"))
            with patch.object(growth, "record_breakthrough", side_effect=RuntimeError("rollback")):
                with self.assertRaises(RuntimeError):
                    engine.attempt_dream_breakthrough("a", 100, roll=0)
            self.assertEqual(asdict(engine._career("a")), before)
            self.assertEqual(engine.storage.get_wallet("a")["balance"], balance)

    def test_replayed_revision_keeps_new_obstacle(self):
        growth.sync_column(self.db, "a", {}, self.revision())
        growth.set_obstacle(self.db, "a", "新事件", "新卡点", "新的尝试")
        growth.sync_column(self.db, "a", {}, self.revision())
        self.assertEqual(self.view()["pending_obstacle"]["blocker"], "新卡点")


if __name__ == "__main__":
    unittest.main()
