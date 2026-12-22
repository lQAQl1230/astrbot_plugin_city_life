import unittest,json
from unittest.mock import patch,Mock
import test_web_reading as fixtures
from core.local_media import valid_samples
from core.digital import device
from core.video_notes import review

BV="BV1234567890"
PROOF={"from":1,"to":2,"content":"今天小猫回家啦。"}
def reply():
    return Mock(return_value=json.dumps(dict(evidence=1,summary="小猫回家了",thought="我很开心。")))

class Media(unittest.TestCase):
    def test_gaps(self):
        rows=[(0,1,"ok"),(1,4,"gap"),(0,.9,"short"),(3,5,"ok"),(float('nan'),6,"bad")]
        self.assertEqual([r[2] for r in valid_samples(rows,[(0,1),(3,5)])],["short","ok"])
        self.assertEqual(valid_samples(rows,[]),[])

    def test_evidence(self):
        data=dict(ranges=[(0,4)],media=dict(audio=[(1,2,"audio")],frames=[(1,2,"image")]))
        with patch("core.local_media.transcribe",return_value=[PROOF]) as voice,patch("core.cloud_frame.describe",return_value=[PROOF]) as vision:
            self.assertEqual(review(dict(data,cues=[PROOF]),reply(),lambda:False)["source"],"字幕")
            voice.assert_not_called()
            self.assertEqual(review(data,reply(),lambda:False)["source"],"语音转写")
            vision.assert_not_called()
            voice.side_effect=TimeoutError
            self.assertIn("notice",review(data,reply(),lambda:False))
            vision.assert_not_called()
            data["media"]["cloud_dir"]="fixture"
            self.assertEqual(review(data,reply(),lambda:False)["source"],"云端画面描述")
            vision.side_effect=TimeoutError
            ask=reply()
            self.assertIn("notice",review(data,ask,lambda:False))
            self.assertIn("notice",review(data,ask,lambda:True))
            ask.assert_not_called()

class Queue(unittest.TestCase):
    setUp=fixtures.Reading.setUp
    make=fixtures.Reading.make
    plan=fixtures.Reading.plan
    call=fixtures.Reading.call
    wait=fixtures.Reading.wait
    setup_read=fixtures.Reading.setup_read

    def test_scope(self):
        self.setup_read()
        self.e.video_pid="test"
        for a,v in [("video_once",True),("video_review","true"),("read",True)]:
            with self.assertRaises(ValueError):
                device(self.e,"a",self.now,a,topic=BV,local_media=v)
        device(self.e,"a",self.now,"video_review",topic=BV,local_media=True)
        self.assertTrue(self.call()["local_media"])
        self.call("video_cancel")
        self.assertFalse(self.call()["local_media"])

    def watch(self,enabled):
        self.setup_read()
        self.e.video_pid="test"
        self.e.video_ask=reply()
        mock=dict(ranges=[(0,4)],media=dict(audio=[(1,2,"sample")],frames=[(1,2,"raw-frame")]))
        with patch("core.video.play",return_value=mock) as play,patch("core.local_media.transcribe",return_value=[PROOF]) as voice,patch("core.cloud_frame.describe") as vision,patch("core.video_feedback._local",side_effect=TimeoutError):
            device(self.e,"a",self.now,"video_link",topic=BV,local_media=enabled)
            self.call("tick")
            self.wait()
            r=self.call()
            self.assertEqual(bool(play.call_args.kwargs.get("extended")),enabled)
            vision.assert_not_called()
            self.assertEqual(voice.called,enabled)
            self.assertEqual(bool(r["video_memories"]),enabled)
            self.assertFalse(r["local_media"])
            self.assertNotIn("raw-frame",str(r))
            self.assertNotIn("raw-frame",str(self.e.video_ask.call_args))
            if enabled:self.assertEqual(r["video_record"]["note"]["source"],"语音转写")

    def test_link(self):
        self.watch(True)

    def test_default(self):
        self.watch(False)
