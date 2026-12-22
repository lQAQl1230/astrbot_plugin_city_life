import unittest
from unittest.mock import patch
from datetime import timedelta
import test_invites
from core.cinema import willing
from core.screening import valid


class Cinema(unittest.TestCase):
    do=test_invites.Party.do
    card=test_invites.Party.card
    make=test_invites.Party.make
    plan=test_invites.Party.plan
    finish=test_invites.Party.finish
    ready=test_invites.Party.ready
    send=test_invites.Party.send
    key=test_invites.Party.key
    def setUp(self):
        test_invites.Party.setUp(self)
        for k in "abcd":
            self.do(k,"online")
        mock=patch("core.cinema.willing",return_value=True)
        self.will=mock.start()
        self.addCleanup(mock.stop)
    def enable(self,ids="abcd",room="tv"):
        for k in ids:
            self.do(k,"cinema_mode",room)
    def test_consent(self):
        self.enable("ab")
        with patch.object(self.e.reader,"prepare"):
            self.do("a","tick")
        self.assertIsNone(self.card())
        self.e.reader.launch.assert_not_called()
    def test_auto(self):
        self.enable()
        self.do("a","tick")
        self.e.reader.launch.assert_called_once()
        self.assertTrue(self.card()["automatic"])
        self.assertEqual(set(self.card()["members"]),set("abcd"))
        self.finish()
        for k in "abcd":
            self.assertEqual(self.card(k)["status"],"together")
            self.assertEqual(self.do(k,t=31)["attempts"],1)
    def test_selective(self):
        self.enable("abc","pc")
        self.enable("d","tv")
        self.do("a","tick")
        self.assertEqual(self.card()["room"],"pc")
        self.assertIsNone(self.card("d"))
    def test_revoked(self):
        self.enable()
        self.do("a","tick")
        self.do("d","cinema_mode","off",t=1)
        self.finish()
        self.assertEqual(self.card()["status"],"ended_early")
        self.assertEqual(self.do("d")["social"]["cinema"],"off")
    def test_offline(self):
        self.enable()
        self.do("d","offline")
        self.assertEqual(self.do("d")["social"]["cinema"],"off")
        with self.assertRaises(ValueError):self.enable("d")
        self.do("a","tick")
        self.assertNotIn("d",self.card()["members"])
    def test_busy(self):
        self.enable()
        self.e.reader.job=("x","x",None)
        try:
            self.do("a","tick")
            for k in "abcd":self.assertIsNone(self.card(k))
        finally:self.e.reader.job=None
    def test_leave(self):
        self.enable()
        self.do("a","tick")
        task=self.e.reader.launch.call_args.args[2]
        token=self.card()["id"]
        with self.assertRaises(ValueError):self.do("d","cinema_leave","wrong",t=3)
        with self.assertRaises(ValueError):self.do("a","cinema_leave",token,t=3)
        self.do("d","cinema_leave",token,t=4)
        self.assertTrue(valid(self.e,"a",task,self.now+timedelta(seconds=5)))
        self.assertEqual(self.card("d")["status"],"left")
        self.assertTrue(self.card("b")["quiet"])
        with self.assertRaises(ValueError):self.do("c","cinema_leave",token,t=6)
        self.finish()
        for k in "abc":
            self.assertEqual(self.card(k)["status"],"together")
            self.assertEqual(len(self.card(k)["members"]),3)
        self.assertEqual(self.card("d")["status"],"left")
        self.assertFalse(self.do("d",t=31)["active"])
    def test_manual_not_autoaccepted(self):
        self.enable()
        self.send()
        self.do("a","tick")
        self.assertEqual(self.card()["status"],"pending")
    def test_tastes(self):
        self.assertFalse(willing("不喜欢一起看","火星","火星",0))
        self.assertTrue(willing("外向","火星","火星探测",.8))
        self.assertFalse(willing("内向","","火星探测",.8))

    def test_limits(self):
        self.enable()
        for cid in "bc":
            key="digital:v1:"+cid
            s=self.e.storage.get_setting(key)
            if cid=="b":s["cinema_day"]=self.now.date().isoformat()
            else:s.update(attempts=2,day=self.now.date().isoformat())
            self.e.storage.set_setting(key,s)
        with patch.object(self.e.reader,"prepare"):
            self.do("a","tick")
        self.assertIsNone(self.card())
        self.e.reader.launch.assert_not_called()

    def test_guest_declines(self):
        self.enable()
        self.will.side_effect=lambda bio,interests,topic,roll: interests!="不想看"
        self.do("c","interests","不想看")
        self.do("a","tick")
        self.assertEqual(set(self.card()["members"]),set("abd"))
        self.assertIsNone(self.card("c"))
        self.assertEqual(self.do("c")["attempts"],0)

    def test_refusal(self):
        self.assertFalse(willing("不喜欢火星","火星","火星探测",0))
        self.assertFalse(willing("不爱看视频","","视频",0))

    def test_manual_guest_leave(self):
        token=self.ready("pc")
        self.do("b","tick")
        self.assertFalse(self.do("b")["social"]["can_leave"])
        self.assertFalse(self.do("a")["social"]["can_leave"])
        self.assertTrue(self.do("c")["social"]["can_leave"])
        self.do("c","cinema_leave",token,t=2)
        self.finish()
        self.assertEqual(self.card("b")["status"],"together")
        self.assertEqual(self.card("c")["status"],"left")
