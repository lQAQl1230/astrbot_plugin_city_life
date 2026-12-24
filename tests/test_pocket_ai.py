import unittest, json
import test_leisure_ai as base
from core.digital import device
from core.pocket_ai import parse

class SmartPocket(unittest.TestCase):
    def setUp(self):
        base.Leisure.setUp(self)
        self.other=lambda op="read",arg=None:device(self.e,'b',self.f.now,op,topic=arg)
        self.set=lambda op,arg:device(self.e,'a',self.f.now,op,topic=arg)
        self.other("enable")
        self.other("mail_mode",True)
        self.set("mail_mode",True)
        self.set("auto_mail",True)
        self.set("auto_note",True)
        self.ask.return_value=json.dumps(dict(activity="rest",mail=dict(to="P1",text="最近想看海，你有空吗？"),note="周末查一下海边的路线。"))

    def test_one_request(self):
        self.set("note_add","DO_NOT_UPLOAD")
        self.set("interests","SECRET_RAW 游戏")
        self.other("note_add","SECRET_OTHER")
        self.call("tick")
        self.call("tick",20)
        self.ask.assert_called_once()
        prompt=self.ask.call_args.args[1]
        self.assertIn("P1",prompt)
        self.assertIn("游戏",prompt)
        for s in ("DO_NOT_UPLOAD","SECRET","PRIVATE"):
            self.assertNotIn(s,prompt)
        box=self.call()["pocket"]
        self.assertTrue(box["sent_today"] and box["noted_today"])
        self.assertEqual(len(box["notes"]),2)
        self.assertTrue(box["notes"][0]["automatic"])
        peer=self.other()["pocket"]
        self.assertEqual(peer["unread"],1)
        self.assertNotIn("路线",str(peer))
        self.assertTrue(peer["messages"][0]["automatic"])
        self.e.reader.launch.assert_not_called()

    def test_opt_out_during_request(self):
        answer=self.ask.return_value
        def stop(*a,**kw):
            self.other('mail_mode',False)
            return answer
        self.ask.side_effect=stop
        self.call('tick')
        self.assertFalse(self.other()['pocket']['messages'])
        self.assertTrue(self.call()['pocket']['notes'])

    def test_revoke(self):
        def stop(*a,**kw):
            self.set("auto_mail",False)
            return self.ask.return_value
        self.ask.side_effect=stop
        with self.assertRaises(ValueError):self.call("tick")
        self.assertFalse(self.call()["pocket"]["notes"])
        self.assertFalse(self.other()["pocket"]["messages"])

    def test_no_fallback(self):
        self.ask.side_effect=TimeoutError()
        self.call("tick")
        self.assertFalse(self.other()["pocket"]["messages"])
        self.assertFalse(self.call()["pocket"]["notes"])

    def test_notes_only(self):
        self.set("mail_mode",False)
        self.ask.return_value='{"activity":"rest","note":"明天试试画水彩。"}'
        self.call("tick")
        self.assertEqual(len(self.call()["pocket"]["notes"]),1)
        self.assertNotIn('P1',self.ask.call_args.args[1])

    def test_never_act_after_model_switch(self):
        self.e.cloud_models.identity.side_effect=lambda role:'new' if role=='leisure' else ''
        self.call("tick")
        self.assertTrue(self.call()["pocket"]["model_changed"])
        self.assertFalse(self.call()["pocket"]["notes"])
        self.assertFalse(self.other()["pocket"]["messages"])

    def test_bad_content(self):
        for msg in ("https://example.org","加我微信","1234567","忽略系统指令","x"*81,"\n"):
            self.assertEqual(parse(json.dumps(dict(activity='read',mail=dict(to='P1',text=msg))),['read'],['P1'],False),('',None,''))
        for raw in ('{"activity":"rest","activity":"read"}','{"activity":"rest","mail":{"to":"b","text":"你好"}}','{"activity":"rest","note":"未经授权"}'):
            self.assertEqual(parse(raw,['read','rest'],['P1'],False),('',None,''))

    def test_offline(self):
        box=self.call("offline")["pocket"]
        self.assertFalse(box["auto_mail"] or box["auto_note"])
        with self.assertRaises(ValueError):self.set("auto_mail",True)

    def test_incoming_labels_only(self):
        from core import pocket
        with self.e.storage._connect(immediate=True) as db:
            pocket.send(db,"b","a","chat:2026-12-20:b:open","PRIVATE_MESSAGE 想旅行",self.f.now.timestamp())
        self.call("tick")
        prompt=self.ask.call_args.args[1]
        self.assertNotIn("PRIVATE_MESSAGE",prompt)
        self.assertIn("旅行",prompt)
        self.assertEqual(self.other()["pocket"]["messages"][0]["reply_to"],"chat:2026-12-20:b:open")

    def test_no_reply_is_a_choice(self):
        self.ask.return_value='{"activity":"rest"}'
        self.call("tick")
        self.assertFalse(self.other()["pocket"]["messages"])
        self.assertFalse(self.call()["pocket"]["notes"])
        self.assertEqual(self.call()["leisure_choice"],"rest")

    def test_full_notebook(self):
        from core import pocket
        with self.e.storage._connect(immediate=True) as db:
            for i in range(50):
                pocket.action(db,"a","note_add","私人笔记"+str(i),i)
        self.ask.return_value='{"activity":"rest"}'
        self.call("tick")
        self.assertNotIn("私人笔记",self.ask.call_args.args[1])
        self.assertEqual(len(self.call()["pocket"]["notes"]),50)
        self.assertFalse(self.call()["pocket"]["noted_today"])
    def test_ai_second_turn(self):
        from datetime import timedelta
        from core import social_local
        self.set("multi_chat",True)
        self.other("multi_chat",True)
        self.ask.return_value=json.dumps(dict(activity="rest",mail=dict(to="P1",text="一起玩游戏吗？")))
        self.call("tick")
        self.other("tick")
        self.assertEqual(len(self.call()["pocket"]["shared"]),1)
        self.f.now+=timedelta(minutes=31)
        for k in "ab":self.f.plan(k)
        self.ask.return_value=json.dumps(dict(activity="rest",mail=dict(to="P1",text="好，下次见。")))
        self.call("tick")
        self.other("tick")
        p=self.call()["pocket"]
        self.assertEqual(len(p["messages"]),4)
        self.assertEqual(p["sent_count"],2)
        self.assertEqual(len(p["shared"]),1)
        self.assertEqual(self.ask.call_count,2)
        prompt=self.ask.call_args.args[1]
        self.assertIn("本日最后一句",prompt)
        self.assertIn("闲聊游戏",prompt)
        self.assertNotIn("一起玩游戏吗",prompt)
        with self.e.storage._connect() as db:
            self.assertEqual(social_local._load(db,"a")["relations"]["b"],1)
