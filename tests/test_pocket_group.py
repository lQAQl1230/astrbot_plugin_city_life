import json, unittest
from datetime import timedelta
from core import pocket_group as group
import test_letters


class Circle(unittest.TestCase):
    enable=test_letters.Works.enable
    do=test_letters.Works.do
    state=test_letters.Works.state

    def setUp(self):
        test_letters.Works.setUp(self)
        for k in "cd":
            self.enable(k)
        for k in "abcd":
            self.do(k,"multi_chat",True)
            self.do(k,"group_on","active")

    def inbox(self,k):
        return self.do(k)["pocket"]["group"]

    def say(self,k,text,to="all"):
        self.ask.return_value=json.dumps(dict(activity="group",mail=dict(to=to,text=text)))
        self.do(k,"tick")

    def plan(self,k):
        return group.prepare(self.e,k,self.state(k),self.f.now)

    def test_four(self):
        self.do("a","note_add","私有笔记")
        self.say("a","一起去看雨吧","B")
        self.assertEqual(self.inbox("b")["unread"],1)
        self.assertNotIn("私有笔记",self.ask.call_args.args[1])
        self.assertFalse(self.plan("c"))
        self.assertFalse(self.plan("a"))
        self.say("b","我带伞")
        self.assertIn("一起去看雨吧",self.ask.call_args.args[1])
        self.say("c","我带茶")
        self.say("d","我拿点心")
        self.assertEqual(self.ask.call_count,4)
        self.assertTrue(self.plan("a")["closing"])
        self.assertNotIn("一起去看雨吧",str(self.plan("a")["recent"]))
        for k in "abcd":
            self.assertEqual(self.inbox(k)["unread"],3)
            self.assertFalse(self.do(k)["pocket"]["messages"])
            self.assertEqual(self.do(k)["social"]["mode"],"manual")
        self.do("a","group_read",self.inbox("a")["messages"][0]["id"])
        self.assertEqual(self.inbox("a")["unread"],0)
        self.assertEqual(self.inbox("c")["unread"],3)

    def test_race(self):
        plan=self.plan("b")
        self.say("a","早上好")
        with self.e.storage._connect(immediate=True) as db:
            self.assertFalse(group.settle(self.e,db,"b",{},self.f.now,dict(circle=plan)))
        self.assertEqual(len(self.inbox("c")["messages"]),1)

    def test_consent(self):
        self.do("c","group_off")
        self.say("a","三人聊")
        self.assertFalse(self.inbox("c")["messages"])
        self.assertTrue(self.plan("b"))
        self.do("b","auto_mail",False)
        self.assertFalse(self.plan("d"))
        self.assertFalse(self.inbox("b")["enabled"])

    def test_timeout(self):
        self.say("a","去看书","D")
        self.assertFalse(self.plan("c"))
        self.f.now+=timedelta(seconds=121)
        self.assertTrue(self.plan("c"))

    def test_invalid(self):
        self.say("a","https://example.com")
        self.assertFalse(self.inbox("d")["messages"])
        with self.assertRaises(ValueError):
            self.do("c","group_on","changed")


    def test_scope(self):
        self.e.cloud_models.identity.side_effect=lambda r:"other"
        self.assertFalse(self.plan("b"))
        self.do("b","auto_mail",True)
        self.assertFalse(self.inbox("b")["enabled"])

    def test_privacy(self):
        from core import pocket
        with self.e.storage._connect(immediate=True) as db:
            pocket.send(db,"a","d","private","私信正文",int(self.f.now.timestamp()))
        self.say("a","天气晴朗")
        self.assertNotIn("私信正文",self.ask.call_args.args[1])
        self.assertEqual(self.inbox("b")["unread"],1)
        self.assertNotIn("私信正文",str(self.inbox("b")))

    def test_repeat_and_close(self):
        self.say("a","喝茶")
        self.say("b","喝茶")
        self.assertEqual(len(self.inbox("c")["messages"]),1)
        self.say("c","一起")
        self.say("d","好呀")
        self.f.now+=timedelta(minutes=11)
        plan=self.plan("a")
        self.assertTrue(plan["closing"])
        with self.e.storage._connect(immediate=True) as db:
            self.assertTrue(group.settle(self.e,db,"a",self.state("a"),self.f.now,
                dict(circle=plan,mail=dict(to="all",text="那就说好啦"))))
        self.assertFalse(self.plan("b"))
