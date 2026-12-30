import contextlib
import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core import leisure_ai, pc_autonomy, tv_hub


class _FakeMap:
    def __init__(self):
        self.home_poi_id = "6f42a70f81854c8493079dc57f5facc3"
        self.pois = [
            SimpleNamespace(poi_id=self.home_poi_id, category="home", name="合租小窝"),
            SimpleNamespace(poi_id="baishetang_park", category="park", name="白蛇塘公园"),
        ]

    def get_poi(self, pid):
        return next((p for p in self.pois if p.poi_id == pid), None)


class _FakeStorage:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._map = _FakeMap()
        with self._connect(immediate=True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS wallets (character_id TEXT PRIMARY KEY, balance REAL)")
            db.execute("CREATE TABLE IF NOT EXISTS wish_goals (id TEXT PRIMARY KEY, character_id TEXT, title TEXT, place_id TEXT, target_amount REAL, progress REAL, status TEXT, note TEXT, created_at TEXT, updated_at TEXT)")
            db.execute("INSERT INTO wallets(character_id, balance) VALUES ('hajimi', 5000.0)")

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

    def load_city_map(self):
        return self._map

    def load_profile(self, cid):
        return SimpleNamespace(character_id=cid, display_name="哈基米", persona_summary="爱看电影的小猫娘")

    def _ensure_wallet(self, conn, cid, stamp):
        pass


class _FakeEngine:
    def __init__(self, db_path: Path):
        self.storage = _FakeStorage(db_path)
        self._mutation_thread_lock = threading.Lock()

    def is_character_sleeping(self, cid, now):
        return False

    def get_current_block(self, cid, now):
        return None, None, None


class TestVideoAndHomeFixes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = _FakeEngine(Path(self.tmp.name) / "tv.sqlite")

    def tearDown(self):
        self.tmp.cleanup()

    def test_idle_tv_recognizes_uuid_home_poi(self):
        now = datetime(2026, 12, 30, 20, 15)
        with self.engine.storage._connect(immediate=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                ("tv_hub:v1:hajimi", json.dumps({
                    "owned_consoles": {}, "owned_games": {},
                    "wishlist_consoles": {}, "wishlist_games": {},
                    "watch_history": [], "play_history": [],
                    "settings": {"tv_auto_movie": True, "tv_auto_console": True, "tv_theme": "aurora"},
                    "auto_days": {}, "seen": [],
                })),
            )

        # Outside POI should NOT trigger TV
        outside_block = {"key": "b_out", "revision": ["2026-12-30T18:00:00+08:00", "逛公园", "baishetang_park"]}
        self.assertIsNone(pc_autonomy._idle_tv(self.engine, "hajimi", now, outside_block, {"enabled": True}))

        # Real UUID home POI SHOULD trigger TV movie watching!
        home_block = {"key": "b_home_1", "revision": ["2026-12-30T21:00:00+08:00", "在家摸鱼", "6f42a70f81854c8493079dc57f5facc3"]}
        res = pc_autonomy._idle_tv(self.engine, "hajimi", now, home_block, {"enabled": True})
        self.assertIsNotNone(res)
        self.assertTrue(res.get("acted"))
        self.assertEqual(res.get("kind"), "tv_movie")
        with self.engine.storage._connect() as db:
            st = tv_hub._load(db, "hajimi")
        self.assertEqual(len(st["watch_history"]), 1)

    def test_leisure_ai_offers_autonomous_video_option(self):
        now = datetime(2026, 12, 30, 20, 15)
        stamp = int(now.timestamp())
        slot = {"key": "b_free", "start": stamp, "end": stamp + 3600}
        state = {"enabled": True, "online": True, "topic": "explore", "used_blocks": [], "pc": {}}
        opts = leisure_ai.options(self.engine, "hajimi", state, now, slot)
        self.assertIn("video", opts)
        self.assertIn("read", opts)
        self.assertIn("rest", opts)


if __name__ == "__main__":
    unittest.main()
