import unittest
from unittest.mock import patch,Mock
from threading import Event
import test_web_reading as fixtures
from core.digital import device
from core.discover import shortlist,SEARCH
from core.video_notes import configured, STANDARD

BV="BV1234567890"
ROW=dict(bvid=BV,title="水彩画绘制教程",duration="03:01")
FOUND=dict(bvid=BV,title=ROW["title"],seconds=181,matches=1)

class Search(unittest.TestCase):
    setUp=fixtures.Reading.setUp
    make=fixtures.Reading.make
    plan=fixtures.Reading.plan
    call=fixtures.Reading.call
    wait=fixtures.Reading.wait
    setup_read=fixtures.Reading.setup_read

    def test_rank(self):
        self.assertEqual(shortlist([ROW,ROW],"art",[])[0]["bvid"],BV)
        self.assertEqual(len(shortlist([ROW,ROW],"art",[])),1)
        self.assertFalse(shortlist([ROW],"art",[BV]))
        for k,values in {"duration":["00:29","1:20:00","20:01","05:60",None],
                         "bvid":["file://","BV","http://x"],"title":["广告水彩画教程","水彩画歌曲","猫咪","水彩画教程加群"]}.items():
            for v in values:self.assertFalse(shortlist([dict(ROW,**{k:v})],"art",[]))

    def test_consent(self):
        with self.assertRaises(ValueError):self.call("video_auto")
        self.setup_read()
        with self.assertRaises(ValueError):device(self.e,"a",self.now,"video_auto",topic="陌生词")
        with self.assertRaises(ValueError):self.call("video_auto_review")
        self.call("video_auto")
        with self.assertRaises(ValueError):self.call("video_auto")
        self.call("video_cancel")
        self.assertFalse(self.call()["video_queue"])

    def test_selection(self):
        self.setup_read()
        self.call("reflect_on")
        device(self.e,"a",self.now,"interests",topic="绘画 不外传")
        self.call("video_auto")
        with patch("core.discover.find",return_value=FOUND) as f,patch("core.video.play",return_value={"ranges":[(1,3)]}) as p,patch("core.reading.fetch") as w:
            self.call("tick")
            self.wait()
            self.call("tick")
            self.assertEqual(f.call_args.args[:2],("art",[]))
            p.assert_called_once()
            self.assertFalse(p.call_args.kwargs["collect"])
            w.assert_not_called()
        state=self.call()
        self.assertEqual(state["attempts"],1)
        self.assertEqual(state["video_record"]["query"],SEARCH["art"])
        self.assertEqual(state["video_record"]["key"],BV+"?p=1")
        self.assertFalse(device(self.e,"b",self.now)["video_record"])
        self.assertNotIn("不外传",str(state["video_record"]))
        self.assertTrue(self.e.storage.get_setting("digital:v1:a",{}).get("video_seen"))
        self.call("forget")
        self.assertFalse(self.e.storage.get_setting("digital:v1:a",{}).get("video_seen"))

    def test_no_match(self):
        self.setup_read()
        self.call("video_auto")
        with patch("core.discover.find",return_value={"error":"空"}),patch("core.video.play") as p:
            self.call("tick")
            self.wait()
            p.assert_not_called()
        self.assertFalse(self.call()["video_record"]["ranges"])
        self.assertEqual(self.call()["attempts"],1)

    def test_cancellation(self):
        self.setup_read()
        self.call("video_auto")
        started,done=Event(),Event()
        def lookup(*args):
            started.set()
            done.wait(2)
            return FOUND
        with patch("core.discover.find",side_effect=lookup),patch("core.video.play") as p:
            self.call("tick")
            self.assertTrue(started.wait(1))
            self.call("video_cancel")
            done.set()
            self.wait()
            p.assert_not_called()
        self.assertFalse(self.call()["video_record"])

    def test_role_model(self):
        self.setup_read()
        ctx=Mock()
        prov=ctx.get_provider_by_id.return_value
        prov.get_model.return_value=STANDARD
        prov.provider_config={"api_base":"https://ai-api.minekuai.cn/v1"}
        self.assertTrue(configured(ctx,"fixture"))
        self.e.video_pid="fixture"
        self.e.video_owner="a"
        self.assertTrue(self.call()['video_configured'])
        device(self.e,"b",self.now,"enable")
        self.assertFalse(device(self.e,"b",self.now)["video_configured"])
        for action in ["video_review","video_auto_review"]:
            with self.assertRaises(ValueError):device(self.e,"b",self.now,action,topic=BV)
