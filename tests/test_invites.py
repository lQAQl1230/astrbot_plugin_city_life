import unittest
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
import test_digital as fixture
from core.digital import device
from core.invites import overlap
from core.local_peers import _peer_view


class Pair(unittest.TestCase):
    make=fixture.Offline.make
    plan=fixture.Offline.plan

    def setUp(self):
        fixture.Offline.setUp(self)
        self.addCleanup(self.e.reader.shutdown)
        for k in "ab":
            self.do(k,"enable")

    def do(self,k,action="read",arg=None,t=0):
        return device(self.e,k,self.now+timedelta(seconds=t),action,topic=arg)

    def card(self,k="a"):
        return self.do(k)["social"]["card"]

    def send(self,game="beat"):
        return self.do("a","invite_send",dict(to="b",game=game))["social"]["card"]["id"]

    def ready(self):
        self.do("b","invite_accept",self.send())

    def test_common(self):
        a=dict(start=0,end=500)
        self.assertEqual(overlap(a,a,80,420),500)
        self.assertIsNone(overlap(a,a,81,420))
        self.assertIsNone(overlap(a,None,0,420))

    def test_concurrent(self):
        self.ready()
        for t in (0,0,180,360):
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(lambda k:self.do(k,"tick",t=t),"ab"))
        for k in "ab":
            pc=self.do(k,t=360)["pc"]
            self.assertEqual(pc["starts"],1)
            self.assertEqual(len(pc["history"]),1)
            self.assertEqual(self.card(k)["status"],"completed")

    def test_peer_first(self):
        self.e.social_cid="a"
        b=_peer_view(self.e,"b")
        b.social_cid="b"
        self.e.social_enabled=b.social_enabled=True
        self.ready()
        device(b,"b",self.now,"tick")
        self.assertEqual(self.card()["status"],"started")

    def test_decline(self):
        token=self.send()
        with self.assertRaises(ValueError):self.do("a","invite_accept",token)
        with self.assertRaises(ValueError):self.do("b","invite_accept","invalid")
        with self.assertRaises(ValueError):self.send()
        self.do("b","invite_decline",token)
        self.assertEqual(self.card()["status"],"declined")
        with self.assertRaises(ValueError):self.do("b","invite_accept",token)

    def test_auto(self):
        for k in "ab":
            self.do(k,"invite_mode","auto")
            self.do(k,"pc_auto","beat")
        self.do("b","tick")
        self.assertEqual(self.card()["status"],"started")
        self.assertEqual(self.do("a")["pc"]["active"],"beat")

    def test_dislike(self):
        self.do("b","invite_mode","auto")
        self.do("b","interests","音乐 不玩游戏")
        self.send()
        self.assertEqual(self.card()["status"],"declined")

    def test_busy(self):
        self.ready()
        self.plan("b","上班")
        self.do("a","tick")
        self.assertEqual(self.card()["status"],"accepted")
        self.assertFalse(self.do("b")["active"])

    def test_preserve_queue(self):
        self.ready()
        self.do("b","pc_pick","garden")
        self.do("a","tick")
        self.assertEqual(self.do("b")["pc"]["queue"],"garden")

    def test_cancel(self):
        self.ready()
        self.do("a","invite_cancel",self.card()["id"])
        self.assertEqual(self.card("b")["status"],"cancelled")
        self.send()
        self.do("b","disable")
        self.assertIsNone(self.card())
        with self.assertRaises(ValueError):self.send()

    def test_expire(self):
        token=self.send()
        self.assertIsNone(self.do("b",t=86400)["social"]["card"])
        with self.assertRaises(ValueError):self.do("b","invite_accept",token,86400)

    def test_video(self):
        with self.assertRaises(ValueError):self.send("video")
        key="digital:v1:a"
        state=self.e.storage.get_setting(key)
        state["video_record"]=dict(last=[[0,15]],key="BV1ouUWzPED9",at=int(self.now.timestamp()),note="PRIVATE")
        self.e.storage.set_setting(key,state)
        self.do("b","invite_mode","auto")
        token=self.send("video")
        self.assertEqual(self.card("b")["status"],"pending")
        result=self.do("b","invite_accept",token)
        self.assertNotIn("PRIVATE",str(result))
        self.assertIsNone(result["video_record"])
        self.assertIsNone(result["video_queue"])
        self.assertEqual(self.card("b")["key"],"BV1ouUWzPED9?p=1")

    def test_stale_heartbeat(self):
        self.e.social_cid="a"
        b=_peer_view(self.e,"b")
        b.social_cid="b"
        self.e.social_enabled=b.social_enabled=True
        b._digital_heartbeat=self.now.timestamp()-86400
        self.ready()
        self.do("a","tick")
        self.assertFalse(self.do("b")["active"])
        self.assertEqual(self.card()["status"],"accepted")

    def test_four(self):
        for k in "cd":
            self.e.get_or_create_profile(k)
            self.plan(k)
            self.do(k,"enable")
        self.ready()
        token=self.do("c","invite_send",dict(to="d",game="garden"))["social"]["card"]["id"]
        self.do("d","invite_accept",token)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda k:self.do(k,"tick"),"abcd"))
        self.assertNotEqual(self.card("a")["id"],self.card("c")["id"])
        for k in "abcd":
            self.assertEqual(self.do(k)["pc"]["active"],"beat" if k in "ab" else "garden")

    def test_finish_wait(self):
        self.ready()
        for t in (0,180,360):self.do("a","tick",t=t)
        self.assertEqual(self.card("b")["status"],"finishing")
        with self.assertRaises(ValueError):self.send()
        self.do("b","tick",t=370)
        self.do("b","tick",t=550)
        self.assertEqual(self.card()["status"],"completed")

    def test_leave_resume(self):
        self.do("a","interests","喜欢游戏")
        self.ready()
        self.do("a","tick")
        self.do("b","stop",t=30)
        for k in "ab":self.assertEqual(self.card(k)["status"],"interrupted")
        for t in (180,360,370):self.do("a","tick",t=t)
        self.assertEqual(len(self.do("a",t=370)["pc"]["history"]),1)
        self.assertFalse(self.do("b",t=370)["pc"]["history"])

    def test_leave_pause(self):
        self.do("a","interests","不玩游戏")
        self.ready()
        self.do("a","tick")
        self.do("a","tick",t=180)
        self.do("b","stop",t=185)
        pc=self.do("a",t=190)["pc"]
        self.assertIsNone(pc["active"])
        self.assertEqual(pc["games"][2]["progress"],180)

    def test_joint_sleep(self):
        self.now=self.now.replace(hour=2)
        self.plan("a","关灯睡觉")
        self.ready()
        self.do("a","tick")
        for k in "ab":self.assertFalse(self.do(k)["pc"]["active"])

    def test_joint_mood(self):
        from unittest.mock import patch
        self.do("a","pc_link")
        self.ready()
        with patch("core.video_feedback._local") as api:
            for t in (0,180,360):
                for k in "ab":self.do(k,"tick",t=t)
                if t==180:self.do("a","pc_unlink",t=181)
            self.assertFalse(api.called)
        self.e.social_autonomy_enabled=False
        self.assertEqual(self.do("a",t=86400)["pc"]["starts"],0)

    def test_explore_neutral_pair(self):
        from unittest.mock import patch
        for k in 'ab':self.do(k,'invite_mode','auto')
        with patch('core.pc_games.explore',return_value=True):
            for t in (0,180,360,370):
                for k in 'ab':self.do(k,'tick',t=t)
            for k in 'ab':
                pc=self.do(k,t=370)['pc']
                self.assertEqual(pc['starts'],1)
                self.assertEqual(sum(abs(g['taste']) for g in pc['games']),1)
                self.assertEqual(self.card(k)['status'],'completed')

    def test_explore_refusal_and_manual(self):
        from unittest.mock import patch
        self.do('a','invite_mode','auto')
        self.do('a','interests','喜欢音乐 但不想玩游戏')
        with patch('core.pc_games.explore',return_value=True):
            for k in 'ab':
                self.assertEqual(self.do(k,'tick')['pc']['starts'],0)
                self.assertIsNone(self.card(k))

    def test_explore_seed(self):
        from core.pc_games import explore
        def sample():
            return [explore("a",str(day)) for day in range(1000)]
        self.assertEqual(sample(),sample())
        self.assertTrue(150 < sum(sample()) < 250)
        with self.assertRaises(ValueError):explore("a","day",float("nan"))

    def test_explore_once(self):
        from unittest.mock import patch
        self.do('a','invite_mode','auto')
        with patch('core.pc_games.explore',return_value=True):
            for t in (0,180,360):self.do('a','tick',t=t)
            self.now+=timedelta(hours=1)
            self.plan()
            self.assertEqual(self.do('a','tick')['pc']['starts'],1)
            self.assertIsNone(self.do('a')['pc']['active'])

class Screening(unittest.TestCase):
    make=fixture.Offline.make
    plan=fixture.Offline.plan
    do=Pair.do
    card=Pair.card
    key="BV1ouUWzPED9?p=2"

    def setUp(self):
        from unittest.mock import Mock
        Pair.setUp(self)
        self.e.reader.launch=Mock()
        s=self.e.storage.get_setting("digital:v1:a")
        s["video_record"]=dict(last=[[10,22]],ranges=[[10,22]],key=self.key,at=int(self.now.timestamp()),note="PRIVATE")
        self.e.storage.set_setting("digital:v1:a",s)
        self.token=self.do("a","invite_send",dict(to="b",game="video",screen=True,key=self.key))["social"]["card"]["id"]

    def start(self):
        self.do("b","invite_watch",self.token)
        self.do("a","tick")
        self.e.reader.launch.assert_called_once()
        self.task=self.e.reader.launch.call_args.args[2]
        self.assertEqual(self.task["video"],self.key)

    def finish(self,**answer):
        device(self.e,"a",self.now+timedelta(seconds=30),"finish",delivery=(self.task["token"],answer))

    def test_consent(self):
        with self.assertRaises(ValueError):self.do("b","invite_accept",self.token)
        with self.assertRaises(ValueError):self.do("a","invite_watch",self.token)
        self.assertNotIn("PRIVATE",str(self.do("b")))
        self.do("a","tick")
        self.e.reader.launch.assert_not_called()

    def test_once(self):
        self.start()
        self.do("b","tick",t=10)
        self.finish(ranges=[[0,5],[3,7],[15,20]],note="PRIVATE")
        self.finish(ranges=[[0,25]])
        for k in "ab":
            v=self.do(k,t=31)
            self.assertEqual(v["attempts"],1)
            self.assertEqual(v["social"]["card"]["status"],"together")
            self.assertEqual(v["social"]["card"]["seconds"],12)
            self.assertFalse(v["online_access"])
            self.assertNotIn("PRIVATE",str(v["video_record"]))
            self.assertFalse(v["video_memories"])
        from core.video_feedback import chat_hint
        from types import SimpleNamespace
        self.assertIn("12",chat_hint(SimpleNamespace(engine=self.e),"b","一起看什么",self.now.timestamp()+31))
        self.assertFalse(chat_hint(SimpleNamespace(engine=self.e),"b","一起看什么",self.now.timestamp()+86401))

    def test_stop(self):
        self.start()
        self.do("b","video_cancel",t=10)
        self.finish(ranges=[[0,20]])
        for k in "ab":
            self.assertFalse(self.do(k,t=31)["active"])
            self.assertEqual(self.card(k)["status"],"ended_early")
        self.assertIsNone(self.do("b")["video_record"])

    def test_failure(self):
        self.start()
        self.finish(ranges=[[0,20]],error="blocked")
        self.assertEqual(self.card()["status"],"ended_early")
        self.assertIsNone(self.do("b")["video_record"])

    def test_changed_plan(self):
        self.start()
        self.plan("b","睡觉")
        self.finish(ranges=[[0,20]])
        self.assertIsNone(self.do("b")["video_record"])

    def test_forget(self):
        self.start()
        self.do("a","forget",t=10)
        self.finish(ranges=[[0,20]])
        self.assertIsNone(self.card("b"))
        self.assertIsNone(self.do("a")["video_record"])

    def test_limit(self):
        s=self.e.storage.get_setting("digital:v1:b")
        s.update(day=self.now.date().isoformat(),attempts=2)
        self.e.storage.set_setting("digital:v1:b",s)
        self.do("b","invite_watch",self.token)
        self.do("a","tick")
        self.e.reader.launch.assert_not_called()
        self.assertEqual(self.do("a")["attempts"],0)

    def test_expiry(self):
        self.do("b","invite_watch",self.token)
        self.now+=timedelta(days=1)
        for k in "ab":self.plan(k)
        self.do("a","tick")
        self.e.reader.launch.assert_not_called()

    def test_reader_thread(self):
        from unittest.mock import patch
        from core.reading import Reader
        import time
        self.e.reader=Reader()
        self.addCleanup(self.e.reader.shutdown)
        self.do("b","invite_watch",self.token)
        def play(key,stop,**kw):
            assert key==self.key and not stop() and not kw["check_slot"]() and not kw["collect"]
            return {"ranges":[[1,7],[9,14]]}
        with patch("core.video.play",side_effect=play) as player, patch("core.reading.now_in_tz",return_value=self.now+timedelta(seconds=20)):
            self.do("b","tick")
            for _ in range(200):
                if not self.e.reader.job:break
                time.sleep(.01)
            player.assert_called_once()
        self.assertEqual(self.do("a",t=21)["social"]["card"]["seconds"],11)
        self.assertEqual(self.do("b",t=21)["social"]["card"]["seconds"],11)

    def test_concurrent_start(self):
        self.do("b","invite_watch",self.token)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda k:self.do(k,"tick"),"ab"))
        self.e.reader.launch.assert_called_once()
        for k in "ab":self.assertEqual(self.do(k)["attempts"],1)

    def test_replay_and_disabled(self):
        self.start()
        self.do("b","disable",t=12)
        self.finish(ranges=[[1,5]])
        self.assertIsNone(self.card("a"))
        self.assertFalse(self.do("a")["active"])
        self.assertIsNone(self.do("b")["video_record"])

    def test_wrong_episode(self):
        self.do("a","invite_cancel",self.token)
        with self.assertRaises(ValueError):
            self.do("a","invite_send",dict(to="b",game="video",screen=True,key=self.key.replace("p=2","p=1")))

    def test_intersection(self):
        from core.screening import intersect_intervals
        self.assertEqual(intersect_intervals([(0,5),(8,12)],[(1,3),(4,9),(12,13)]),[(1,3),(4,5),(8,9)])

class Party(unittest.TestCase):
    make=fixture.Offline.make
    plan=fixture.Offline.plan
    do=Pair.do
    card=Pair.card
    key="BV1ouUWzPED9?p=2"

    def setUp(self):
        from unittest.mock import Mock
        Pair.setUp(self)
        self.e.reader.launch=Mock()
        for k in 'cd':
            self.e.get_or_create_profile(k)
            self.plan(k)
            self.do(k,"enable")
        s=self.e.storage.get_setting("digital:v1:a")
        s["video_record"]=dict(last=[[10,22]],ranges=[[10,22]],key=self.key,at=int(self.now.timestamp()))
        self.e.storage.set_setting("digital:v1:a",s)

    def send(self,room="tv",guests="bcd"):
        return self.do("a","party_send",dict(room=room,guests=list(guests),key=self.key))["social"]["card"]["id"]

    def ready(self,room="tv",guests="bcd"):
        token=self.send(room,guests)
        for k in guests:self.do(k,"party_watch",token)
        return token

    def finish(self):
        k=self.e.reader.launch.call_args.args[1]
        task=self.e.reader.launch.call_args.args[2]
        device(self.e,k,self.now+timedelta(seconds=30),"finish",delivery=(task["token"],{"ranges":[[0,12]]}))

    def test_four(self):
        self.ready()
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda k:self.do(k,"tick"),"abcd"))
        self.e.reader.launch.assert_called_once()
        self.finish()
        self.finish()
        for k in "abcd":
            v=self.do(k,t=31)
            self.assertEqual(v["social"]["card"]["seconds"],12)
            self.assertEqual(v["attempts"],1)

    def test_three_pc(self):
        self.ready("pc","bc")
        self.do("b","tick")
        from core.party import overlay
        states={k:{} for k in "abcd"}
        with self.e.storage._connect() as db:overlay(db,states,self.now.timestamp())
        self.assertEqual([states[k]["zone_id"] for k in "abc"],["bedroom:a"]*3)
        self.assertEqual(states["d"],{})
        self.finish()
        self.assertEqual(self.card("a")["status"],"together")
        self.assertIsNone(self.card("d"))

    def test_bad(self):
        for room,guests in (("phone","bc"),("tv","b"),("pc","bb"),("tv","abc"),("tv","bcde"),("pc","bz")):
            with self.assertRaises(ValueError): self.send(room,guests)

    def test_not_all(self):
        token=self.send()
        self.do("c","party_watch",token)
        self.do("a","tick")
        self.e.reader.launch.assert_not_called()
        self.do("d","invite_decline",token)
        for k in "abcd":self.assertEqual(self.card(k)["status"],"declined")

    def test_pc_power(self):
        self.ready("pc")
        self.do("a","pc_off")
        self.do("c","tick")
        self.e.reader.launch.assert_not_called()
        self.assertEqual(self.card("d")["status"],"cancelled")

    def test_outside(self):
        self.ready()
        p=self.e.storage.load_plan("d",self.now.date().isoformat())
        p.blocks[0].poi_id="cafe"
        self.e.storage.save_plan(p)
        self.do("b","tick")
        self.e.reader.launch.assert_not_called()

    def test_exit(self):
        self.ready()
        self.do("b","tick")
        self.do("d","video_cancel",t=5)
        self.finish()
        for k in 'abcd':
            self.assertEqual(self.card(k)["status"],"ended_early")
            self.assertFalse(self.do(k,t=31)["active"])

    def test_do_not_disturb(self):
        self.ready("pc")
        with self.e.storage._connect(immediate=True) as db:
            db.execute("INSERT INTO home_zone_states(character_id,door_state) VALUES ('a','dnd')")
        self.do("b","tick")
        self.e.reader.launch.assert_not_called()
        self.assertEqual(self.do("c")["attempts"],0)

    def test_leave_during_show(self):
        self.ready()
        self.do("a","tick")
        self.plan("d","出发")
        self.finish()
        for k in "abcd":self.assertEqual(self.card(k)["status"],"ended_early")

    def test_single_consent(self):
        token=self.send()
        with self.assertRaises(ValueError):self.do("b","invite_watch",token)
        self.do("b","party_watch",token)
        with self.assertRaises(ValueError):self.do("b","party_watch",token)
        self.assertEqual(len(self.card()["accepted"]),2)

    def test_host_turns_off(self):
        self.ready("pc")
        self.do("b","tick")
        self.do("a","pc_off",t=6)
        self.finish()
        for k in "abcd":
            self.assertFalse(self.do(k,t=31)["active"])
            self.assertEqual(self.card(k)["status"],"ended_early")
