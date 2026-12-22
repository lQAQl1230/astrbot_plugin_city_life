import base64,io,json,unittest
from unittest.mock import Mock,patch
from PIL import Image
from core.video_mix import combine,collect
from core.video_notes import review
from core.digital import device
import test_web_reading as fixtures


def cue(n,text):
    return {"from":n,"to":n+.3,"content":text}


def frame(n):
    data=io.BytesIO()
    Image.new("RGB",(32,24),(n*20,0,0)).save(data,"JPEG")
    return (n,n+.1,base64.b64encode(data.getvalue()).decode())


def sample():
    return dict(ranges=[(0,4),(6,10)],cues=[cue(1,"这是雪豹生活的地方")],
                ocr=[cue(1,"这是雪豹生活的地方！"),cue(2,"海拔四千多米")],
                media=dict(combined=True,cloud_dir="mock",frames=[frame(i) for i in range(10)],
                           audio=[(2,7,"gap"),(6,8,"ok")]))


class Mix(unittest.TestCase):
    def test_limits(self):
        rows=combine({str(k):[cue(n,str(k)+str(n)+"文"*38) for n in range(12)] for k in range(4)})
        self.assertEqual(len(rows),8)
        self.assertLessEqual(sum(len(r["content"]) for r in rows),360)
        self.assertEqual(len(set(r["kind"] for r in rows)),4)
        self.assertEqual([r["from"] for r in rows],sorted(r["from"] for r in rows))

    @patch("core.cloud_frame.available",return_value=True)
    @patch("core.cloud_frame._request")
    @patch("core.local_media.transcribe")
    def test_timeline(self,voice,cloud,_):
        voice.return_value=[cue(6,"这只雪豹沿着山脊前行")]
        cloud.return_value=json.dumps([f"山坡上的雪豹位置{i}" for i in range(4)])
        ask=Mock(return_value='{"evidence":1,"summary":"雪豹生活在山地","thought":"我很好奇"}')
        note=review(sample(),ask,lambda:False)
        self.assertEqual(note["frames"],4)
        self.assertEqual(len(note["sources"]),4)
        self.assertEqual(voice.call_args.args[0],[(6,8,"ok")])
        cloud.assert_called_once()
        ask.assert_called_once()
        images=cloud.call_args.args[0]
        self.assertEqual(len(images),4)
        for raw,expected in zip(images,[0,40,140,180]):
            with Image.open(io.BytesIO(base64.b64decode(raw))) as image:
                self.assertLess(abs(image.getpixel((16,12))[0]-expected),6)
        lines=json.loads(ask.call_args.args[0])["lines"]
        self.assertEqual(len(lines),7)
        self.assertEqual(note["evidence"]["content"],lines["1"]["text"])
        self.assertNotIn("media",note)

    def test_no_invented_frames(self):
        with patch("core.cloud_frame.available",return_value=True),patch("core.cloud_frame._request",return_value='["错误数量的描述不能用"]'),patch("core.local_media.transcribe",side_effect=TimeoutError):
            self.assertEqual([r["kind"] for r in collect(sample(),lambda:False)],["字幕","画面识字"])

    def test_cancel(self):
        with patch("core.video_mix.describe") as vision,patch("core.local_media.transcribe") as voice:
            vision.return_value=[]
            ask=Mock()
            review(sample(),ask,lambda:vision.called)
            voice.assert_not_called()
            ask.assert_not_called()

    def test_old_consent(self):
        with patch("core.video_mix.describe") as vision:
            s=sample()
            del s["media"]["combined"]
            review(s,Mock(return_value='{"skip":true}'),lambda:False)
            vision.assert_not_called()


class Queue(unittest.TestCase):
    setUp=fixtures.Reading.setUp
    make=fixtures.Reading.make
    plan=fixtures.Reading.plan
    call=fixtures.Reading.call
    wait=fixtures.Reading.wait
    setup_read=fixtures.Reading.setup_read

    @patch("core.cloud_frame.available",return_value=True)
    def test_queue(self,_):
        self.setup_read()
        self.e.video_pid="test"
        self.e.video_ask=Mock(return_value='{"evidence":1,"summary":"雪豹生活在山地","thought":"我很好奇"}')
        for extra in [dict(combined=1),dict(combined=True,cloud_frame=True)]:
            with self.assertRaises(ValueError):
                device(self.e,"a",self.now,"video_review",topic="BV1234567890",**extra)
        with self.assertRaises(ValueError):
            device(self.e,"a",self.now,"video_once",topic="BV1234567890",combined=True)
        s=sample()
        del s["media"]["combined"]
        with patch("core.video.play",return_value=s),patch("core.video_mix.describe",return_value=[cue(3,"一只雪豹在山边休息")]) as vision,patch("core.local_media.transcribe",return_value=[]),patch("core.video_feedback._local",side_effect=TimeoutError):
            device(self.e,"a",self.now,"video_link",topic="BV1234567890",combined=True)
            self.assertTrue(self.call()["combined"])
            self.call("tick")
            self.wait()
            vision.assert_called_once()
            result=self.call()
            self.assertFalse(result["combined"])
            self.assertEqual(len(result["video_memories"]),1)
            self.assertNotIn("base64",str(result))
            self.assertEqual(result["video_record"]["note"]["source"],"综合理解")
