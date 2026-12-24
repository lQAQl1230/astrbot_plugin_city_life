import unittest
from datetime import timedelta
from core import pocket_threads as threads, social_local
import test_invites as fixtures

class Threads(unittest.TestCase):
    make=fixtures.Party.make
    plan=fixtures.Party.plan
    do=fixtures.Party.do
    key=fixtures.Party.key
    send=fixtures.Party.send
    ready=fixtures.Party.ready
    finish=fixtures.Party.finish
    def setUp(self):
        fixtures.Party.setUp(self)
        for k in "abcd":
            self.do(k,"mail_mode",True)
            self.do(k,"multi_chat",True)

    def box(self,k):
        return self.do(k)["pocket"]

    def relation(self,k,peer):
        with self.e.storage._connect() as db:
            return social_local._load(db,k)["relations"].get(peer,0)

    def test_four(self):
        self.do("a","tick")
        self.assertFalse(self.box("a")["shared"])
        self.do("b","tick")
        self.assertEqual(self.relation("a","b"),1)
        self.assertEqual(self.relation("b","a"),1)
        self.e.reader.shutdown()
        self.e=self.make()
        self.addCleanup(self.e.reader.shutdown)
        self.now+=timedelta(minutes=31)
        for k in 'ab':self.plan(k)
        for k in 'ab':self.do(k,'tick')
        msgs=self.box("a")["messages"]
        self.assertEqual(len(msgs),4)
        for m,old in zip(msgs,msgs[1:]):
            self.assertEqual(m["reply_to"],old["id"])
            self.assertNotEqual(m["sender"],old["sender"])
        self.assertEqual(len(self.box("b")["shared"]),1)
        self.assertFalse(self.box("c")["shared"])
        self.assertEqual(self.relation("a","b"),1)
        self.assertEqual(self.relation("b","a"),1)
        self.assertIsNone(threads.turn(msgs,"a","b","2026-12-20",self.now.timestamp()+1800,True))

    def test_unilateral(self):
        self.do("b","multi_chat",False)
        self.do("a","tick")
        self.do("b","tick")
        self.assertFalse(self.box("b")["shared"])
        self.assertEqual(self.relation("a","b"),0)
        self.assertIsNone(threads.turn(self.box("a")["messages"],"a","b","2026-12-20",self.now.timestamp()+1800,False))

    def test_cooldown(self):
        self.do("a","tick")
        self.do("b","tick")
        rows=self.box("a")["messages"]
        self.assertIsNone(threads.turn(rows,"a","b","2026-12-20",self.now.timestamp()+899,True))
        self.assertIsNone(threads.turn(rows,"a","c","2026-12-20",self.now.timestamp()+901,True))
        self.assertEqual(threads.turn(rows,"a","b","2026-12-20",self.now.timestamp()+900,True),rows[0]["id"])

    def test_game(self):
        token=self.do("a","invite_send",dict(to="b",game="beat"))["social"]["card"]["id"]
        self.do("b","invite_accept",token)
        for t in (0,180,360,360):
            for k in "ab":self.do(k,"tick",t=t)
        for k in "ab":
            self.assertEqual([x["kind"] for x in self.box(k)["shared"]],["一起游戏"])
        self.assertEqual(self.relation("a","b"),0)

    def test_screen(self):
        self.ready()
        self.do("a","tick")
        self.finish()
        for k in "abcd":
            self.assertEqual({x["peer"] for x in self.box(k)["shared"]},set("abcd")-{k})
            self.assertEqual(len(self.box(k)["shared"]),3)
            self.assertNotIn("BV1",str(self.box(k)["shared"]))

    def test_cancel(self):
        self.ready()
        self.do("a","tick")
        self.do("a","video_cancel")
        for k in "abcd":self.assertFalse(self.box(k)["shared"])


    def test_expired_album_only(self):
        from core.leisure_ai import options
        stamp=int(self.now.timestamp())
        slot=dict(key="new",end=stamp+200)
        task=dict(activity="organize_phone_album",ends_at=stamp-1,block_key="old")
        state=dict(task=task,enabled=True,online=True)
        self.assertIn("rest",options(self.e,"a",state,self.now,slot))
        for change in (dict(token="running"),dict(joint="reserved"),dict(block_key="new"),dict(ends_at=stamp+5)):
            self.assertFalse(options(self.e,"a",dict(state,task=dict(task,**change)),self.now,slot))
