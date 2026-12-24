import json
import time
import threading
import unittest
from datetime import timedelta
import test_leisure_ai as ai
from core import column_ai
from core.digital import device

FIRST = dict(title="晨间", original="我靠着窗边等公交，天色很好看，树上的鸟叫得格外欢快，连路人都停了下来。")
EDIT = dict(revision="我靠着窗边等公交，朝阳把站牌涂成了金色，树上的鸟叫得格外欢快，连路人都停了下来。",
            skill="色彩", feedback="把好看的评价换成站牌受光的具体变化。", rule="用物体表面颜色的变化描写光线。", before="天色很好看", after="站牌涂成了金色")
NEXT = dict(title="琴房", original="最后一个音落下，琴盖上的夕阳从橙黄变成深红，我悄悄把窗帘拉上了一半。", evidence="夕阳从橙黄变成深红")


class Workshop(unittest.TestCase):
    setUp = ai.Leisure.setUp

    def enable(self):
        self.call("column_on")
        return device(self.e, "a", self.f.now, "writing_on", topic="active")

    def later(self):
        self.f.now += timedelta(days=1)
        self.f.plan()

    def stored(self):
        return self.e.storage.get_setting("digital:v1:a", {})

    def wait(self):
        for _ in range(250):
            if not self.stored().get("task"):
                return self.stored()["column"]
            time.sleep(.01)
        self.fail("still running")

    def work(self, reply, mode="write"):
        self.ask.side_effect = [json.dumps(dict(activity=mode)), json.dumps(reply,ensure_ascii=False)]
        self.assertTrue(self.call("tick")["column"]["active"])
        self.call("tick",100)
        self.call("tick",200)
        return self.wait()

    def test_workshop(self):
        self.assertTrue(self.enable()["writing"]["ready"])
        self.assertTrue(self.work(FIRST)["pending"]["ai"])
        self.assertNotIn("PRIVATE", self.ask.call_args.args[1])
        self.later()
        result = self.work(EDIT, "study")
        self.assertIn(FIRST["original"], self.ask.call_args.args[1])
        self.assertEqual(result["practice"],1)
        self.later()
        row = self.work(NEXT)["pending"]
        self.assertEqual(row["applied"], EDIT["rule"])
        self.assertIn(EDIT["rule"],self.ask.call_args.args[1])
        self.assertNotIn(FIRST["original"],self.ask.call_args.args[1])
        self.assertEqual(self.ask.call_count,6)

    def test_unconfirmed(self):
        self.call("column_on")
        with self.assertRaises(ValueError):
            device(self.e,"a",self.f.now,"writing_on",topic="other")
        self.assertFalse(self.call()["writing"]["enabled"])

    def test_failed_draft(self):
        self.enable()
        log=self.work({})
        self.assertNotIn("pending",log)
        self.assertIn("material",log)
        self.call("column_reset")
        self.assertTrue(self.enable()["writing"]["used"])

    def test_failed_revision(self):
        self.enable()
        self.work(FIRST)
        self.later()
        log=self.work(dict(EDIT,before="编造的句子"),"study")
        self.assertEqual(log["pending"]["original"],FIRST["original"])
        self.assertNotIn("method",log)

    def test_disabled_pending(self):
        self.enable()
        self.work(FIRST)
        self.call("writing_off")
        self.later()
        self.ask.side_effect=None
        self.ask.return_value='{"activity":"study"}'
        self.assertFalse(self.call("tick")["column"]["active"])
        self.assertTrue(self.stored()["column"]["pending"]["ai"])

    def test_output(self):
        for bad in ('{"title":"x","title":"y","original":"'+('x'*30)+'"}',json.dumps(dict(FIRST,extra=1)),'[]'):
            with self.assertRaises(ValueError):
                column_ai.parse(bad,False)
        log=dict(day="2026-12-20",method="test",material={})
        with self.assertRaises(ValueError):
            column_ai.complete(log,json.dumps(dict(NEXT,evidence="凭空捏造")))

    def test_revoke_inflight(self):
        self.enable()
        started, release = threading.Event(), threading.Event()
        def respond(*args,**kwargs):
            if kwargs.get("tokens")!=850:
                return '{"activity":"write"}'
            started.set()
            release.wait(3)
            return json.dumps(FIRST)
        self.ask.side_effect=respond
        for t in (0,100,200):
            self.call("tick",t)
        self.assertTrue(started.wait(2))
        worker=next(t for t in threading.enumerate() if t.name=="city-column")
        self.call("tick",201)
        self.call("offline",202)
        release.set()
        worker.join(3)
        self.assertEqual(self.ask.call_count,2)
        self.assertNotIn("pending",self.stored()["column"])
        self.assertNotIn("writing_scope",self.stored())

