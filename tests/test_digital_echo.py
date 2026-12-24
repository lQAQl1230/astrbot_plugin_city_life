import json, time, unittest
from datetime import timedelta
from types import SimpleNamespace as N
from unittest.mock import patch
from core import digital_echo as echo
import test_pocket_group, test_letters, test_column_ai


class Echo(unittest.TestCase):
    for name in ("do","enable","say","state","setUp"):
        locals()[name]=getattr(test_pocket_group.Circle,name)

    def route(self):
        self.e._local_peer_views={k:N(social_cid=k,social_enabled=True,daily_enabled=True,social_autonomy_enabled=True,emotion_engine_url="http://localhost:8766") for k in "abcd"}
        def local(base,path,body=None):
            return dict(ok=True,enabled=True,character_id=path.split("=")[-1])
        p=patch.object(echo.video_feedback,"_local",side_effect=local)
        self.addCleanup(p.stop)
        return p.start()

    def test_circle(self):
        self.say("a","今天很适合去公园")
        self.say("b","带上一些点心")
        self.do("b","digital_echo",False)
        spy=self.route()
        self.say("c","我也想去")
        posts=[c.args[2] for c in spy.call_args_list if len(c.args)>2]
        self.assertEqual({x["character_id"] for x in posts},{"a","c"})
        self.assertNotIn("公园",str(posts))
        self.assertEqual(self.do("b")["pocket"]["echo"]["today"],[])
        self.assertEqual(self.do("a")["pocket"]["echo"]["today"][0]["status"],"已接收")
        self.assertFalse(self.do("d")["pocket"]["echo"]["today"])

    def test_quota(self):
        s=dict(self.state("a"),writing_scope="test")
        with self.e.storage._connect(immediate=True) as db:
            def add(k,i,n=0):
                return echo.reserve(db,"a",s,k,i,self.f.now+timedelta(days=n))
            self.assertTrue(add("revision","稿件私密编号"))
            self.assertFalse(add("revision","other"))
            self.assertTrue(add("circle","test"))
            self.assertFalse(add("review","more"))
            self.assertFalse(add("revision","稿件私密编号",1))
            self.assertTrue(add("review","next",1))
            self.assertFalse(add("circle","old"))
            self.assertNotIn("稿件私密编号",str(echo.read(db,"a")))

    def test_disabled(self):
        spy=self.route()
        self.do("a","digital_echo",False)
        with self.e.storage._connect(immediate=True) as db:
            self.assertFalse(echo.reserve(db,"a",dict(self.state("a")),"circle","id",self.f.now))
        spy.assert_not_called()

    def test_wrong_route(self):
        spy=self.route()
        self.e._local_peer_views["a"].social_cid="b"
        echo.deliver(self.e,("a","circle","x","day"))
        spy.assert_not_called()

    def test_timeout(self):
        spy=self.route()
        spy.side_effect=[dict(enabled=True),TimeoutError()]
        with self.e.storage._connect(immediate=True) as db:
            job=echo.reserve(db,"a",self.state("a"),"circle","sample",self.f.now)
        echo.deliver(self.e,job)
        self.assertEqual(spy.call_count,2)
        self.assertIn("不重试",self.do("a")["pocket"]["echo"]["today"][0]["status"])

    def test_master_off(self):
        spy=self.route()
        spy.side_effect=None
        spy.return_value={"enabled":False}
        echo.deliver(self.e,("a","circle","x","day"))
        self.assertEqual(spy.call_count,1)


class Review(unittest.TestCase):
    for name in ("setUp","enable","do","state","write","later"):
        locals()[name]=getattr(test_letters.Works,name)
    def test_review(self):
        test_letters.Works.test_exchange(self)
        self.assertEqual([x["label"] for x in self.do("a")["pocket"]["echo"]["today"]],["读到点评"])


class Revision(unittest.TestCase):
    for name in ("setUp","enable","later","work","stored","wait"):
        locals()[name]=getattr(test_column_ai.Workshop,name)
    def test_revision(self):
        self.enable()
        self.work(test_column_ai.FIRST)
        self.assertFalse(self.call("read")["pocket"]["echo"]["today"])
        self.later()
        self.work(test_column_ai.EDIT,"study")
        self.assertEqual(self.call("read")["pocket"]["echo"]["today"][0]["label"],"专栏改稿")

