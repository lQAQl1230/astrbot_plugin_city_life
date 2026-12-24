import json, unittest
from datetime import timedelta
from unittest.mock import patch
import test_pocket_group
from core import pocket_group


class Social(unittest.TestCase):
    for attr in ("enable","do","state","setUp","say","inbox","plan"):
        locals()[attr]=getattr(test_pocket_group.Circle,attr)

    def test_second_turn(self):
        for k in "abcd":
            self.say(k,k+"一起看电影")
        self.assertFalse(self.plan("b"))
        self.f.now+=timedelta(minutes=16)
        p=self.plan("b")
        self.assertTrue(p["follow"])
        with self.e.storage._connect(immediate=True) as db:
            self.assertTrue(pocket_group.settle(self.e,db,"b",self.state("b"),self.f.now,
                dict(circle=p,mail=dict(to="all",text="我想看海边的纪录片"))))
        self.assertFalse(self.plan("b"))
        self.assertEqual(len(self.plan("c")["recent"]),3)
        self.assertTrue(self.plan("a")["closing"])

    def test_tomorrow(self):
        self.say("a","私人片名一起看电影")
        self.say("b","电影很棒")
        self.f.now+=timedelta(days=1)
        p=self.plan("c")
        self.assertEqual(p["previous"],"观影")
        self.assertEqual(p["recent"],[])
        self.assertNotIn("私人片名",str(p))
        self.do("a","group_off")
        self.do("a","group_on","active")
        self.assertFalse(self.plan("c")["previous"])

    def games(self):
        for k in "ab":
            self.do(k,"invite_mode","auto")
            self.do(k,"pc_auto","beat")
        self.say("c","想一起玩游戏呀")

    def test_game(self):
        self.games()
        self.assertIn("group_game",self.plan("a")["activities"])
        self.ask.return_value=json.dumps(dict(activity="group_game"))
        self.do("a","tick")
        self.assertEqual(self.do("a")["social"]["card"]["status"],"started")
        notice=self.inbox("d")["messages"][0]
        self.assertEqual(notice["activity"],"group_game")
        self.assertEqual(set(notice["participants"]),{"a","b"})
        self.assertFalse(self.plan("d")["activities"])
        self.assertEqual(self.ask.call_count,2)

    def test_revoke(self):
        self.games()
        plan=self.plan("a")
        self.do("b","invite_mode","manual")
        self.assertFalse(self.plan("a")["activities"])
        with self.e.storage._connect() as db:
            self.assertIsNone(pocket_group.organize(self.e,db,"a",self.state("a"),self.f.now,
                              dict(circle=plan,kind="group_game")))

    def test_no_fallback(self):
        self.games()
        self.ask.return_value='{"activity":"group_movie"}'
        self.do("a","tick")
        self.assertFalse(self.do("a")["social"]["card"])
        self.assertEqual(len(self.inbox("a")["messages"]),1)

    def test_movie(self):
        for k in "abd":
            self.do(k,"cinema_mode","tv")
        s=self.state("a")
        s["video_record"]=dict(last=[[10,22]],ranges=[[10,22]],key="BV1ouUWzPED9?p=2",at=int(self.f.now.timestamp()))
        self.e.storage.set_setting("digital:v1:a",s)
        self.say("c","一起看电影吧")
        self.ask.return_value='{"activity":"group_movie"}'
        with patch("core.cinema.willing",return_value=True):
            self.do("a","tick")
        self.e.reader.launch.assert_called_once()
        notice=self.inbox("c")["messages"][0]
        self.assertEqual(notice["activity"],"group_movie")
        self.assertEqual(set(notice["participants"]),set("abd"))


    def test_negative(self):
        for k in "abc":
            self.do(k,"invite_mode","auto")
        self.say("c","今天不想玩游戏")
        self.assertFalse(self.plan("a")["activities"])
        self.say("d","有谁想玩游戏吗")
        p=self.plan("a")
        self.assertIn("group_game",p["activities"])
        self.assertNotIn("c",p["eligible"])

    def test_stale_topic(self):
        self.games()
        self.f.now+=timedelta(days=2)
        self.assertFalse(self.plan("a")["previous"])
