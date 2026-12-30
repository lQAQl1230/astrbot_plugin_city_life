import contextlib
import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core import invites, pocket, pocket_ai, pocket_group, pocket_life, pocket_threads


class _FakeStorage:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._profiles = {
            "hajimi": SimpleNamespace(character_id="hajimi", display_name="哈基米", persona_summary="元气毒舌小猫娘，自称本喵"),
            "dafeiyu": SimpleNamespace(character_id="dafeiyu", display_name="大肥鱼", persona_summary="嘴硬心软东北味小鲸鱼"),
            "gpt": SimpleNamespace(character_id="gpt", display_name="GPT", persona_summary="冷静温和的银龙陪伴者"),
            "mang": SimpleNamespace(character_id="mang", display_name="芒", persona_summary="慢热安静爱看书的伙伴"),
        }
        with self._connect(immediate=True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS home_zone_states (character_id TEXT PRIMARY KEY, door_state TEXT)")

    @contextlib.contextmanager
    def _connect(self, immediate=False):
        con = sqlite3.connect(self.db_path)
        if immediate:
            con.isolation_level = "IMMEDIATE"
        try:
            with con:
                yield con
        finally:
            con.close()

    def list_profiles(self):
        return list(self._profiles.values())

    def load_profile(self, cid):
        return self._profiles.get(cid)

    def load_weather(self, day):
        return SimpleNamespace(condition="多云", temp_min=4, temp_max=11, current_temp=7)

    def get_setting(self, key, default=None):
        with self._connect() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def set_setting(self, key, value):
        with self._connect(immediate=True) as db:
            db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                       (key, json.dumps(value, ensure_ascii=False)))


class _FakeRoutes:
    def identity(self, role):
        return "scope-test-001"


class _FakeEngine:
    def __init__(self, db_path: Path):
        self.storage = _FakeStorage(db_path)
        self._mutation_thread_lock = threading.Lock()
        self.cloud_models = _FakeRoutes()
        self.leisure_ai_ids = ("hajimi", "dafeiyu", "gpt", "mang")
        self._local_peer_views = {}
        self.social_cid = ""
        self.daily_enabled = True
        self.social_autonomy_enabled = True
        self.tz_name = "Asia/Shanghai"

    def get_current_block(self, cid, now):
        return None, SimpleNamespace(activity="傍晚在家摸鱼", mood="轻松"), None

    def get_panel_settings(self):
        return {"enable_ai_autonomy": True}


class TestVirtualQQUpgrade(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = _FakeEngine(Path(self.tmp.name) / "test.sqlite")
        self.now = datetime(2026, 12, 30, 19, 30)
        for cid in ("hajimi", "dafeiyu", "gpt", "mang"):
            state = {
                "enabled": True,
                "online": True,
                "mail_mode": True,
                "auto_mail": True,
                "multi_chat": True,
                "pocket_scope": "scope-test-001",
                "group_epoch": "ep-" + cid,
                "version": 1,
                "invite_mode": "auto",
            }
            self.engine.storage.set_setting("digital:v1:" + cid, state)

    def tearDown(self):
        self.tmp.cleanup()

    def test_custom_daily_mail_limit_and_multi_turn_delivery(self):
        stamp = int(self.now.timestamp())
        day = self.now.date().isoformat()
        pocket_life.edit(self.engine, "hajimi", "mail_daily_limit", 5, stamp, 1)
        with self.engine.storage._connect() as db:
            st = invites.load(db, "hajimi")
            panel = pocket_life.panel(db, "hajimi", st, "scope-test-001", day)
        self.assertEqual(panel["mail_daily_limit"], 5)

        with self.assertRaises(ValueError):
            pocket_life.edit(self.engine, "hajimi", "mail_daily_limit", 0, stamp, 2)
        with self.assertRaises(ValueError):
            pocket_life.edit(self.engine, "hajimi", "mail_daily_limit", 31, stamp, 2)

        # Simulate 5 full back-and-forth exchanges with custom limit=5 (previously hard-capped at 2!)
        pocket_life.edit(self.engine, "dafeiyu", "mail_daily_limit", 5, stamp, 1)
        cur_ts = stamp
        with self.engine.storage._connect(immediate=True) as db:
            h_st = invites.load(db, "hajimi")
            d_st = invites.load(db, "dafeiyu")
            last_id = ""
            for i in range(5):
                ok1 = pocket_threads.deliver(db, "hajimi", h_st, "dafeiyu", day, cur_ts,
                                             f"晚饭要不要一起吃热汤面 第{i+1}轮", last_id, automatic=True)
                self.assertTrue(ok1, f"hajimi turn {i+1} should succeed")
                h_msgs = pocket.view(db, "hajimi")["messages"]
                h_msg_id = h_msgs[0]["id"]
                cur_ts += 240
                ok2 = pocket_threads.deliver(db, "dafeiyu", d_st, "hajimi", day, cur_ts,
                                             f"行啊我正想喝热汤 第{i+1}轮", h_msg_id, automatic=True)
                self.assertTrue(ok2, f"dafeiyu turn {i+1} should succeed")
                d_msgs = pocket.view(db, "dafeiyu")["messages"]
                last_id = d_msgs[0]["id"]
                cur_ts += 240

            # 6th message should be blocked by custom limit=5
            ok6 = pocket_threads.deliver(db, "hajimi", h_st, "dafeiyu", day, cur_ts,
                                         "超出上限的一句", last_id, automatic=True)
            self.assertFalse(ok6)

    def test_private_prompt_contains_real_text_and_names_not_blind_tags(self):
        stamp = int(self.now.timestamp())
        day = self.now.date().isoformat()
        with self.engine.storage._connect(immediate=True) as db:
            d_st = invites.load(db, "dafeiyu")
            pocket_threads.deliver(db, "dafeiyu", d_st, "gpt", day, stamp - 300,
                                   "今天南昌好冷，晚上要不要去喝瓦罐汤？", "", automatic=True)

        # Monkeypatch side_activity.replyable & invites.online for isolated unit test
        orig_online = invites.online
        from core import side_activity
        orig_replyable = side_activity.replyable
        invites.online = lambda *a, **kw: True
        side_activity.replyable = lambda *a, **kw: True
        try:
            with self.engine.storage._connect() as db:
                g_st = invites.load(db, "gpt")
            plan = pocket_ai.prepare(self.engine, "gpt", g_st, self.now, "scope-test-001")
            self.assertIsNotNone(plan)
            self.assertIn("大肥鱼", plan["targets"])
            _, reply_id, ctx = plan["targets"]["大肥鱼"]
            self.assertTrue(reply_id)
            self.assertIn("瓦罐汤", ctx["对方刚说"])
            p = pocket_ai.prompt(plan, ["rest", "read"], {"personality": "冷静温和的银龙陪伴者", "interests": "画画"})
            self.assertIn("瓦罐汤", p)
            self.assertIn("冬季", p)
            self.assertIn("多云 7°C", p)
            self.assertNotIn('"P1"', p)

            # Code-fenced JSON should parse cleanly
            raw = '```json\n{"activity":"rest","mail":{"to":"大肥鱼","text":"行，晚上一起去喝瓦罐汤暖暖手。"}}\n```'
            act, mail, _ = pocket_ai.parse(raw, ["rest", "read"], plan["targets"], False)
            self.assertEqual(act, "rest")
            self.assertEqual(mail["to"], "大肥鱼")
            self.assertIn("瓦罐汤", mail["text"])
        finally:
            invites.online = orig_online
            side_activity.replyable = orig_replyable

    def test_group_chat_uses_real_names_and_allows_multi_round(self):
        orig_online = invites.online
        invites.online = lambda *a, **kw: True
        try:
            from core import column_ai
            orig_scope = column_ai.scope
            column_ai.scope = lambda *a, **kw: "scope-test-001"
            try:
                t = self.now
                speakers = ["dafeiyu", "hajimi", "gpt", "mang", "dafeiyu", "hajimi"]
                for idx, cid in enumerate(speakers):
                    t = self.now + timedelta(minutes=6 * idx)
                    with self.engine.storage._connect(immediate=True) as db:
                        st = invites.load(db, cid)
                        plan = pocket_group.prepare(self.engine, cid, st, t, db)
                        self.assertIsNotNone(plan, f"speaker {cid} round {idx} should be allowed")
                        self.assertNotIn("A", plan["targets"])
                        self.assertNotIn("B", plan["targets"])
                        p = pocket_group.prompt(plan, ["group", "rest"], {"personality": "测试人设"})
                        self.assertIn("冬季", p)
                        self.assertNotEqual(plan["topic"], "今天的小发现")
                        ok = pocket_group.settle(self.engine, db, cid, st, t,
                                                 {"circle": plan, "mail": {"to": "all", "text": f"{cid} 接话第 {idx+1} 句"}})
                        self.assertTrue(ok)
                with self.engine.storage._connect() as db:
                    rows = pocket._load(db)["circle"]["rows"]
                self.assertEqual(len(rows), 6)
            finally:
                column_ai.scope = orig_scope
        finally:
            invites.online = orig_online


if __name__ == "__main__":
    unittest.main()
