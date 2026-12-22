import unittest
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from core.digital import device
from core import pc_games as games
import test_digital as fixture


class Gaming(unittest.TestCase):
    make = fixture.Offline.make
    call = fixture.Offline.call
    plan = fixture.Offline.plan

    def setUp(self):
        fixture.Offline.setUp(self)
        self.e.emotion_engine_url=""
        self.e.social_cid="a"
        self.call("enable")
        self.addCleanup(self.e.reader.shutdown)

    def pick(self,k="beat"):
        return device(self.e,"a",self.now,"pc_pick",topic=k)

    def start(self,k="beat"):
        self.pick(k)
        self.assertEqual(self.call("tick")["pc"]["active"],k)

    def test_no_wallet_or_network(self):
        before=self.e.storage.get_economy("a")
        with patch("socket.socket.connect",side_effect=AssertionError) as net:
            self.start()
            self.call("tick",180)
            self.assertEqual(self.call("read",350)["pc"]["games"][2]["progress"],180)
            self.assertEqual(self.call("read",350)["pc"]["history"],[])
            r=self.call("tick",360)
            self.assertIsNone(r["pc"]["active"])
            self.assertEqual(r["attempts"],0)
            self.assertEqual(r["pc"]["games"][2]["rounds"],1)
            self.assertFalse(net.called)
        self.assertEqual(before,self.e.storage.get_economy("a"))

    def test_pause_resume(self):
        self.start("garden")
        self.call("tick",180)
        self.call("stop",200)
        self.assertIsNone(self.call("tick",210)["pc"]["active"])
        self.now+=timedelta(hours=1)
        self.plan()
        self.start("garden")
        pc=self.call("tick",180)["pc"]
        self.assertEqual(pc["games"][0]["rounds"],1)
        self.assertEqual(pc["starts"],2)
        self.now+=timedelta(hours=1)
        self.plan()
        self.pick()
        self.assertIsNone(self.call("tick")["pc"]["active"])

    def test_changed_plan(self):
        self.start()
        self.call("tick",180)
        self.plan(activity="上班",job_id="teacher")
        self.assertIsNone(self.call("tick",360)["pc"]["active"])
        self.assertFalse(self.call("read",361)["pc"]["history"])

    def test_late_no_credit(self):
        self.start()
        self.assertIsNone(self.call("tick",421)["pc"]["active"])
        self.assertFalse(self.call("tick",500)["pc"]["history"])

    def test_restart(self):
        self.start()
        self.call("tick",180)
        self.e.digital_session="restarted"
        pc=self.call("tick",360)["pc"]
        self.assertIsNone(pc["active"])
        self.assertEqual(pc["games"][2]["progress"],180)
        self.assertFalse(pc["history"])

    def test_clear_and_off(self):
        self.start()
        self.call("tick",180)
        stopped=self.call("pc_off",230)["pc"]
        self.assertEqual(stopped["games"][2]["progress"],180)
        self.assertIsNone(stopped["active"])
        with self.assertRaises(ValueError):
            self.pick()
        self.call("pc_on",250)
        self.call("pc_reset",260)
        self.assertEqual(self.call("read",265)["pc"]["games"][2]["progress"],0)
        self.assertFalse(self.call("read",265)["pc"]["link"])

    def test_bad_input_and_stale(self):
        with self.assertRaises(ValueError):
            self.pick("unknown")
        with self.assertRaises(ValueError):
            self.pick([])
        with self.assertRaises(ValueError):
            device(self.e,"a",self.now,"pc_auto",expected=-1,topic="beat")
        self.pick()
        self.assertIsNone(self.call("read",86400)["pc"]["queue"])
        self.assertIsNone(self.call("pc_cancel")["pc"]["queue"])

    def test_deterministic_and_preference(self):
        for seed in range(200):
            self.assertEqual(games.outcome(seed,2),games.outcome(seed,2))
            self.assertGreaterEqual(games.outcome(seed,20)[1],games.outcome(seed,0)[1])
        self.assertGreater(sum(games.select({},"音乐 钢琴 音游",i)=="beat" for i in range(100)),70)

    def test_emotion_at_most_once(self):
        self.call("pc_link")
        self.start()
        self.call("tick",180)
        with patch("core.video_feedback._local",return_value={"enabled":True,"character_id":"a"}) as api:
            with ThreadPoolExecutor(6) as pool:
                states=list(pool.map(lambda _:self.call("tick",360),range(12)))
            self.assertTrue(all(len(s["pc"]["history"])==1 for s in states))
            self.assertEqual(api.call_count,2)
            body=api.call_args.args[2]
            self.assertEqual(body["character_id"],"a")
            self.assertEqual(body["deltas"][0]["tier"],"low")

    def test_no_emotion_after_opt_out(self):
        self.call("pc_link")
        self.start()
        self.call("tick",180)
        self.call("pc_unlink",181)
        with patch("core.video_feedback._local") as api:
            self.call("tick",360)
            self.assertFalse(api.called)

    def test_four_independent(self):
        self.e.social_cid=""
        for cid,k in zip("abcd",["beat","beacon","garden","beat"]):
            self.e.get_or_create_profile(cid)
            self.plan(cid)
            device(self.e,cid,self.now,"enable")
            device(self.e,cid,self.now,"pc_pick",topic=k)
            device(self.e,cid,self.now,"tick")
            device(self.e,cid,self.now+timedelta(seconds=180),"tick")
        self.call("forget",181)
        for cid,k in zip("bcd",["beacon","garden","beat"]):
            r=device(self.e,cid,self.now+timedelta(seconds=360),"tick")
            self.assertEqual(r["pc"]["history"][0]["key"],k)
        self.assertFalse(self.call("read",361)["pc"]["history"])

    def test_video_and_reading_priority(self):
        self.pick()
        self.call("online")
        device(self.e,"a",self.now,"topic",topic="mars")
        with patch.object(self.e.reader,"prepare") as reader:
            pc=self.call("tick")["pc"]
            self.assertEqual(pc["queue"],"beat")
            self.assertIsNone(pc["active"])
            reader.assert_called_once()
        self.now+=timedelta(hours=1)
        self.plan()
        device(self.e,"a",self.now,"video_once",topic="BV1ouUWzPED9")
        with patch.object(self.e.reader,"prepare") as reader:
            self.assertIsNone(self.call("tick")["pc"]["active"])
            reader.assert_called_once()

    def test_local_emotion_engine(self):
        from astrbot_plugin_emotion_memory.core.engine import EmotionEngine
        from astrbot_plugin_emotion_memory.core.server import EmotionHTTPServer
        em=EmotionEngine(self.path/"isolated.json",character_id="a")
        server=EmotionHTTPServer(em,port=0)
        server.start()
        self.addCleanup(server.stop)
        self.e.emotion_engine_url=f"http://127.0.0.1:{server.port}"
        self.call("pc_link")
        self.start()
        before=em.axes["valence"]
        self.call("tick",180)
        r=self.call("tick",360)["pc"]["history"][0]
        self.assertNotEqual(before,em.axes["valence"])
        self.assertEqual(em.axes["valence"]>before,r["won"])
        self.assertIn("模拟游戏",str(em.judge_logs[-1]))

    def test_unavailable_or_disabled_engine(self):
        for reason in ({"enabled":False},{"enabled":True,"character_id":"b"},TimeoutError()):
            self.call("pc_link")
            self.start()
            self.call("tick",180)
            with patch("core.video_feedback._local",side_effect=[reason]) as api:
                self.call("tick",360)
                self.call("tick",370)
                self.assertEqual(api.call_count,1)
            self.now+=timedelta(days=1)
            self.plan()

    def test_recall_only_confirmed(self):
        from core.video_feedback import chat_hint
        from types import SimpleNamespace
        gateway=SimpleNamespace(engine=self.e)
        self.start()
        self.call("tick",180)
        stamp=self.now.timestamp()+360
        ask="最近玩什么游戏了"
        self.assertFalse(chat_hint(gateway,"a",ask,stamp))
        self.call("tick",360)
        self.assertIn("雨巷节拍",chat_hint(gateway,"a",ask,stamp))
        self.assertFalse(chat_hint(gateway,"b",ask,stamp))
        self.assertFalse(chat_hint(gateway,"a","云朵花房呢",stamp))
        self.assertFalse(chat_hint(gateway,"a",ask,stamp+86400))
        self.assertFalse(chat_hint(gateway,"a","今天吃了什么",stamp))
        self.call("pc_reset",361)
        self.assertFalse(chat_hint(gateway,"a",ask,stamp+1))

    def test_autonomy_and_sickness(self):
        device(self.e,"a",self.now,"interests",topic="不喜欢玩游戏")
        self.assertIsNone(self.call("tick")["pc"]["active"])
        self.now+=timedelta(hours=1)
        self.plan()
        self.e.health_enabled=True
        self.e.storage.set_setting("daily_life:a",{"health":{"sick":True}})
        self.pick()
        self.assertIsNone(self.call("tick")["pc"]["active"])
