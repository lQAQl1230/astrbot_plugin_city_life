import json,unittest
from unittest.mock import patch,Mock
import test_web_reading as fixtures
from core.digital import device
from core.local_media import supplemental
from core.video_notes import review


class Frame(unittest.TestCase):
    def test_scope(self):
        data=dict(frames=[(0,1,"outside"),(2,3,"ok")],audio=[],cloud_dir="fixture")
        proof={"from":2,"to":3,"content":"蓝色背景上有红色方块"}
        with patch("core.cloud_frame.describe",return_value=[proof]) as vision:
            self.assertEqual(supplemental(data,[(2,4)],lambda:False)[0],"云端画面描述")
            self.assertEqual(vision.call_args.args[0][2],"ok")
            supplemental(data,[(3,4)],lambda:False)
            supplemental(data,[(2,4)],lambda:True)
            review(dict(media=data,ranges=[(2,4)],cues=[proof]),Mock(return_value='{"skip":true}'),lambda:False)
            vision.assert_called_once()

    def test_fail_closed(self):
        with patch("core.cloud_frame.describe",side_effect=TimeoutError),patch("core.local_media.subprocess.Popen") as local:
            self.assertEqual(supplemental(dict(audio=[],frames=[(1,2,"x")],cloud_dir="fixture"),[(0,3)],lambda:False),("",[]))
            local.assert_not_called()


class Queue(unittest.TestCase):
    setUp=fixtures.Reading.setUp
    make=fixtures.Reading.make
    plan=fixtures.Reading.plan
    call=fixtures.Reading.call
    wait=fixtures.Reading.wait
    setup_read=fixtures.Reading.setup_read

    def test_explicit(self):
        self.setup_read()
        self.e.video_pid="fixture"
        self.e.video_ask=Mock(return_value=json.dumps(dict(evidence=1,summary="蓝色背景",thought="我在观察颜色。")))
        self.e.starpost_directory=str(self.path)
        with self.assertRaises(ValueError):
            device(self.e,"a",self.now,"video_review",topic="BV1234567890",cloud_frame=True)
        with patch("core.cloud_frame.available",return_value=True),patch("core.video.play",return_value=dict(ranges=[(0,5)],media=dict(audio=[],frames=[(1,2,"private")]))) as play,patch("core.cloud_frame.describe",return_value=[{"from":1,"to":2,"content":"蓝色背景上有红色方块"}]) as vision:
            device(self.e,"a",self.now,"video_review",topic="BV1234567890",cloud_frame=True)
            self.call("tick")
            self.wait()
            vision.assert_called_once()
            self.assertEqual(play.call_args.kwargs["extended"],"frame")
            self.assertNotIn("private",str(self.e.video_ask.call_args))
            result=self.call()
            self.assertEqual(result["video_record"]["note"]["source"],"云端画面描述")
            self.assertFalse(result["cloud_frame"])
