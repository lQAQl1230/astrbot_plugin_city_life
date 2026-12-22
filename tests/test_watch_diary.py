import unittest
from unittest.mock import patch
from types import SimpleNamespace as NS
from datetime import timedelta
import test_invites
from core.digital import device
from core.watch_models import Live
from core import watch_diary as wd, video_feedback as vf


class Diary(unittest.TestCase):
    make=test_invites.Party.make
    plan=test_invites.Party.plan
    do=test_invites.Party.do
    card=test_invites.Party.card
    send=test_invites.Party.send
    ready=test_invites.Party.ready
    key=test_invites.Party.key
    def setUp(self):
        test_invites.Party.setUp(self)
    def start(self,modes=("link","link","local","off")):
        for k,mode in zip("abcd",modes):self.do(k,"diary_mode",mode)
        self.token=self.ready()
        self.do("a","tick")
        self.task=self.e.reader.launch.call_args.args[2]
        self.chat=Live(self.e,self.task,None)
        self.chat.topics={"mars"}
        self.chat.done=[dict(cid=k,text=t,source="model",phase="watch",at=i+6,reply="",tone="")
                        for i,(k,t) in enumerate(zip("abcd",["我很开心！","我有点紧张","我好奇","我好难过"]))]

    def finish(self,seconds=20):
        return device(self.e,"a",self.now+timedelta(seconds=30),"finish",
                      delivery=(self.task["token"],dict(ranges=[[0,seconds]],watch_chat=self.chat)))

    def seats(self):
        for k in "abcd":
            self.e._local_peer_views[k]=NS(social_cid=k,emotion_engine_url="http://localhost:8766")

    def data(self,k):
        return self.e.storage.get_setting("digital:v1:"+k)

    def test_roles(self):
        self.start()
        jobs=self.finish()
        self.assertEqual({j[0] for j in jobs},set("ab"))
        self.assertEqual([self.data(k)["watch_diary"][0]["mood"] for k in "abc"],["开心","害怕","好奇"])
        self.assertNotIn("watch_diary",self.data("d"))
        self.assertIsNone(self.finish())
        self.assertNotIn("我有点紧张",str(self.data("a")["watch_diary"]))
        self.assertEqual(self.data("c")["watch_diary"][0]["topic"],"火星")

    def test_no_imputation(self):
        self.start()
        self.chat.done[0]["source"]="local"
        self.chat.done[1]["text"]="她说我好害怕"
        self.assertFalse(self.finish())
        self.assertFalse(self.data("a")["watch_diary"][0]["mood"])

    def test_mixed(self):
        self.start()
        self.chat.done.append(dict(self.chat.done[0],text="我很伤心"))
        self.assertEqual([j[0] for j in self.finish()],["b"])
        for t in ("我不开心","我是不是很开心？","他说我有点害怕","我很开心又很难过","我猜她会开心","你看我开心吗","我很开心才怪"):
            self.assertFalse(wd.personal(t),t)

    def test_too_short(self):
        self.start()
        self.assertFalse(self.finish(5))
        self.assertFalse(self.data("a").get("watch_diary"))

    def test_leave(self):
        self.start()
        self.do("b","cinema_leave",self.token,t=7)
        self.assertFalse(self.finish())
        self.assertFalse(self.data("b").get("watch_diary"))
        self.assertEqual(self.data("a")["watch_diary"][0]["peers"],["c","d"])

    def test_cancel(self):
        self.start()
        self.do("a","video_cancel",t=10)
        self.assertFalse(self.finish())
        for k in "abcd":self.assertFalse(self.data(k).get("watch_diary"))

    def test_revoke(self):
        self.start()
        with self.assertRaises(ValueError): self.do("c","diary_mode","link",t=7)
        self.do("b","diary_mode","off",t=8)
        jobs=self.finish()
        self.do("a","diary_mode","off",t=35)
        self.seats()
        with patch("core.video_feedback._local") as api:
            vf.deliver(self.e,"a",jobs)
            api.assert_not_called()

    def test_once(self):
        self.start()
        jobs=self.finish()
        self.seats()
        def local(base,path,body=None):
            return dict(ok=True,enabled=True,character_id=path[-1])
        with patch("core.video_feedback._local",side_effect=local) as api:
            vf.deliver(self.e,"a",jobs)
            vf.deliver(self.e,"a",jobs)
            self.assertEqual(api.call_count,4)
            for c in api.call_args_list:
                if len(c.args)==3:
                    self.assertEqual(c.args[2]["deltas"][0]["tier"],"low")
                    self.assertNotIn("火星",str(c))
                    self.assertNotIn("BV",str(c))

    def test_disabled(self):
        self.start()
        jobs=self.finish()
        self.seats()
        with patch("core.video_feedback._local",side_effect=[dict(enabled=False),dict(enabled=True,character_id="z")]) as api:
            vf.deliver(self.e,"a",jobs)
            self.assertEqual(api.call_count,2)
            self.assertTrue(all(len(x.args)==2 for x in api.call_args_list))

    def test_expiry(self):
        self.start()
        self.finish()
        gateway=NS(engine=self.e)
        def hint(k,text,delta):
            return vf.chat_hint(gateway,k,text,self.now.timestamp()+delta)
        self.assertIn("开心",hint("a","一起看了什么",31))
        self.assertNotIn("开心",hint("b","一起看了什么",31))
        self.assertFalse(hint("a","一起看了什么",86431))
        self.assertFalse(hint("a","最近吃了什么",31))
        self.assertNotIn("好奇",hint("c","一起看什么",31))
        self.assertFalse(hint("a","一起看了BV1ouUWzPED9?p=1吗",31))
        self.do("a","forget",t=32)
        self.assertFalse(self.data("a").get("watch_diary"))
        self.assertTrue(self.data("b").get("watch_diary"))

    def test_replay(self):
        self.start()
        self.finish()
        seats={k:self.data(k) for k in "abcd"}
        card=dict(seats["a"]["invite"],id="second")
        now=int(self.now.timestamp()+60)
        for _ in range(2):self.assertEqual(wd.record(seats,card,now,set()),[])
        items=seats["a"]["watch_diary"]
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]["count"],2)
        del seats["d"]
        self.assertFalse(wd.record(seats,dict(card,id="third"),now+1,set()))
        self.assertEqual(len(seats["a"]["watch_diary"]),2)
        self.assertTrue(wd.record(seats,dict(card,id="next",key=self.key.replace("p=2","p=1")),now+2,set()))

    def test_clear_feedback(self):
        self.start()
        self.finish()
        self.do("a","diary_mode","off",t=31)
        self.assertNotIn("feedback",self.data("a")["video_record"])
        self.assertNotIn("watch_diary",self.data("a"))
        self.assertIn("watch_diary",self.data("b"))

    def test_timeout(self):
        self.start()
        jobs=self.finish()
        self.seats()
        with patch("core.video_feedback._local",side_effect=TimeoutError) as api:
            for _ in range(2):vf.deliver(self.e,"a",jobs)
            self.assertEqual(api.call_count,2)

    def test_solo_first(self):
        self.start()
        key="digital:v1:a"
        state=self.data("a")
        state["video_memories"]=[dict(at=int(self.now.timestamp()),key=self.key)]
        self.e.storage.set_setting(key,state)
        self.assertEqual([x[0] for x in self.finish()],["b"])

    def test_remote(self):
        self.start()
        self.finish()
        data=self.do("b",t=31)
        gateway=NS(engine=None,remote_url="http://localhost:8765")
        with patch("core.video_feedback._local",side_effect=[dict(data=dict(server_id="s")),dict(data=data)]):
            hint=vf.chat_hint(gateway,"b","和谁看的",self.now.timestamp()+32)
            self.assertIn("害怕",hint)
            self.assertNotIn("开心",hint)
