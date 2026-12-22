from types import SimpleNamespace
from tempfile import TemporaryDirectory
from datetime import datetime, timezone, timedelta
from pathlib import Path
import unittest
from astrbot_plugin_city_life.core.storage import CityLifeStorage
from astrbot_plugin_city_life.core.memory import MemoryManager
from astrbot_plugin_city_life.core.local_peers import _shared_encounters

class SyncTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.storage = CityLifeStorage(self.path)
        self.mm = MemoryManager(self.storage)

    def test_fold(self):
        for i in range(4):
            note = "在小窝偶遇了同城的甲！" if i%2 else "在小窝偶遇甲"
            self.mm.record_long_term_memory("a","relation","meetup",note,"home")
        mm = MemoryManager(CityLifeStorage(self.path))
        items = mm.retrieve_memories("a")["relation"]
        self.assertEqual([i["occurrences"] for i in items], [4])
        mm.record_long_term_memory("a","relation","meetup",note,"park")
        self.assertEqual(len(mm.retrieve_memories("a")["relation"]),2)
        self.assertFalse(mm.retrieve_memories("b")["relation"])

    def test_pulse(self):
        now = datetime(2026,12,15,12,tzinfo=timezone(timedelta(hours=8)))
        sent = []
        def pet(cid):
            block = SimpleNamespace(block_kind="leisure", status="active", poi_id="home",
                                    poi_name="小窝", activity="看书", start_at="12:00")
            return SimpleNamespace(social_cid=cid, social_name=cid, social_enabled=True, daily_enabled=True,
                social_autonomy_enabled=True, get_panel_settings=lambda:{}, memory=self.mm,
                storage=self.storage, get_current_block=lambda *a,**kw:(None,block,None),
                _push_emotion_life_event=lambda *args:sent.append(args))
        views = {name:pet(name) for name in ("a","b")}
        views["b"].social_enabled=False
        _shared_encounters(views, now)
        self.assertFalse(sent)
        views["b"].social_enabled=True
        for _ in range(4):
            _shared_encounters(views, now)
        self.assertEqual(len(sent),2)
        views["a"].get_current_block()[1].start_at="13:00"
        _shared_encounters(views,now+timedelta(hours=1))
        self.assertEqual(len(sent),3)
        self.assertEqual(self.mm.retrieve_memories("a")["relation"][0]["occurrences"],2)
