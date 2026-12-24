import json
import unittest
from datetime import timedelta
from unittest.mock import patch
from core import letters,pocket,invites
from core.digital import device
import test_leisure_ai


class Works(unittest.TestCase):
    def setUp(self):
        test_leisure_ai.Leisure.setUp(self)
        self.e.leisure_ai_ids={"a","b","c","d"}
        self.enable("a")
        self.enable("b")
        self.ask.return_value=json.dumps(dict(activity="letter",mail=dict(to="A",text="喜欢花瓣上的光。")))
        self.net=patch("socket.socket.connect",side_effect=AssertionError("no network"))
        self.spy=self.net.start()
        self.addCleanup(self.net.stop)
        self.addCleanup(self.spy.assert_not_called)

    def enable(self,cid):
        self.e.get_or_create_profile(cid)
        self.f.plan(cid)
        for op,value in [("enable",None),("online",None),("mail_mode",True),("auto_mail",True),("work_share_on","active")]:
            self.do(cid,op,value)

    def do(self,cid="a",op="read",topic=None):
        return device(self.e,cid,self.f.now,op,topic=topic)

    def state(self,cid):
        return self.e.storage.get_setting("digital:v1:"+cid)

    def write(self,cid="a",ai=True):
        state=self.state(cid)
        state["column"]=dict(entries=[dict(ai=ai,ai_edit=ai,edited=str(self.f.now.date()),
            title="花房",original="禁止转发的原稿",revision="花瓣上的晨光。"*30,scene="garden")])
        self.e.storage.set_setting("digital:v1:"+cid,state)

    def later(self):
        self.f.now+=timedelta(days=1)
        for k in self.e.leisure_ai_ids:
            if self.e.storage.load_profile(k):
                self.f.plan(k)

    def test_exchange(self):
        self.write()
        self.do("a","tick")
        inbox=self.do("b")["pocket"]
        self.assertEqual(inbox["unread"],1)
        row=inbox["messages"][0]
        self.assertEqual(row["work"]["body"],"花瓣上的晨光。"*30)
        self.assertNotIn("epochs",row["work"])
        self.assertNotIn("禁止转发",str(row))
        self.do("b","tick")
        self.assertIn("花房",self.ask.call_args.args[1])
        self.assertNotIn("禁止转发",self.ask.call_args.args[1])
        reply=self.do()["pocket"]["messages"][0]
        self.assertEqual(reply["reply_to"],row["id"])
        self.assertEqual(self.do("b")["pocket"]["unread"],1)
        self.assertTrue(self.do("b")["pocket"]["messages"][1]["reviewed"])
        self.later()
        self.ask.return_value='{"activity":"rest"}'
        self.do("a","tick")
        self.assertIn("点评",self.ask.call_args.args[1])
        self.assertTrue(self.do()["pocket"]["messages"][0]["reviewed"])
        self.assertEqual(len(self.do()["pocket"]["messages"]),2)
        self.assertEqual(self.ask.call_count,3)

    def test_legacy_no_grant(self):
        self.do("b","work_share_off")
        state=self.state("b")
        state.update(letter_auth=dict(model="active"),letters=[dict(body="旧星邮")])
        self.e.storage.set_setting("digital:v1:b",state)
        self.write()
        self.do("a","tick")
        self.assertNotIn("花房",self.ask.call_args.args[1])
        self.assertNotIn("旧星邮",str(self.do("b")))
        self.assertFalse(self.do("b")["work_share"]["enabled"])

    def test_no_templates(self):
        self.write(ai=False)
        self.do("a","tick")
        self.assertNotIn("花房",self.ask.call_args.args[1])

    def test_exclude_preexisting(self):
        self.write()
        self.do("a","work_share_off")
        self.do("a","work_share_on","active")
        self.assertIsNone(letters.prepare(self.e,"a",self.state("a"),self.f.now))

    def test_disabled_chat(self):
        self.do("a","mail_mode",False)
        self.assertFalse(self.do()["work_share"]["ready"])
        with self.assertRaises(ValueError):self.do("a","work_share_on","active")

    def test_revoke_mid_request(self):
        self.write()
        def revoke(*args,**kw):
            self.do("b","work_share_off")
            return self.ask.return_value
        self.ask.side_effect=revoke
        self.do("a","tick")
        self.assertFalse(self.do("b")["pocket"]["messages"])
        self.assertFalse(self.do()["work_share"]["used"])

    def test_voice_change(self):
        self.write()
        self.e.cloud_models.identity.side_effect=lambda role:"other" if role=="leisure" else ""
        self.assertFalse(self.do()["work_share"]["ready"])
        self.assertIsNone(letters.prepare(self.e,"a",self.state("a"),self.f.now))

    def test_wrong_target(self):
        self.write()
        self.ask.return_value='{"activity":"letter","mail":{"to":"X","text":"其他人"}}'
        self.do("a","tick")
        self.assertFalse(self.do("b")["pocket"]["messages"])

    def test_read_only(self):
        self.write()
        self.do("a","tick")
        self.ask.return_value='{"activity":"rest"}'
        self.do("b","tick")
        box=self.do("b")["pocket"]
        self.assertTrue(box["messages"][0]["reviewed"])
        self.assertEqual(box["unread"],1)
        self.do("b","mail_read",box["messages"][0]["id"])
        self.assertEqual(self.do("b")["pocket"]["unread"],0)

    def test_four(self):
        self.enable("c")
        self.enable("d")
        for k in "abcd":
            self.write(k)
            self.do(k,"tick")
            self.do(k,"tick")
        rows=[x for k in "abcd" for x in self.do(k)["pocket"]["messages"] if x["sender"]==k]
        self.assertEqual(len(rows),4)
        self.assertEqual(len({x["id"] for x in rows}),4)
        self.assertTrue(all(x["sender"]!=x["to"] for x in rows))

    def test_rank(self):
        self.assertEqual(letters.rank_peers("garden",dict(a="植物",b="植物",c="不喜欢植物"),["a"]),["b","a","c"])

    def test_reenable(self):
        self.write()
        self.do("a","tick")
        self.do("b","work_share_off")
        self.do("b","work_share_on","active")
        self.assertIsNone(letters.prepare(self.e,"b",self.state("b"),self.f.now))

