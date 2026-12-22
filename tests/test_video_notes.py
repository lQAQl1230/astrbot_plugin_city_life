import unittest,json
from unittest.mock import Mock,patch
import test_web_reading as fixtures
from core.digital import device
from core.video_notes import review,configured,MODEL,clean

def cue(a,b,s):
    return {"from":a,"to":b,"content":s}

A=cue(1,2,"小猫今天在窗边等了很久")
B=cue(3,4,"隔壁的小狗也很开心")
data=dict(ranges=[(0,2.5)],cues=[A,B],ocr=[B])
reply=json.dumps({"summary":"小猫在等待","thought":"我想陪它","evidence":1})

class Notes(unittest.TestCase):
    def test_intervals(self):
        self.assertEqual(clean([A,A,B,{},None, cue(1,float("nan"),"x")],[(0,2.5),(3.1,6)]),[A])
        self.assertFalse(clean([A],[(0,1.5),(1.6,4)]))
        self.assertFalse(clean([cue(0,1,"https://example.org")],[(0,1)]))
        self.assertEqual(len(clean([cue(i,i+.2,"第"+str(i)+"句") for i in range(40)],[(0,60)])),8)

    def test_provider(self):
        ctx=Mock()
        prov=ctx.get_provider_by_id.return_value
        prov.provider_config={"api_base":"https://ai-api.minekuai.cn/v1"}
        prov.get_model.return_value=MODEL
        self.assertTrue(configured(ctx,"a"))
        prov.get_model.return_value="deepseek-v4.1-flash-1017"
        self.assertTrue(configured(ctx,"a"))
        prov.get_model.return_value=MODEL
        prov.provider_config["api_base"]="http://localhost:11434"
        self.assertFalse(configured(ctx,"a"))

    def test_quote(self):
        fn=Mock(return_value=reply)
        note=review(data,fn,lambda:False)
        self.assertEqual(note['source'],'字幕')
        self.assertEqual(note['evidence'],A)
        self.assertNotIn("小狗",fn.call_args.args[0])
        self.assertEqual(review(dict(data,cues=[],ocr=[A]),fn,lambda:False)['source'],'画面识字')

    def test_fail_closed(self):
        for raw in ("not-json",reply.replace('1','0'),reply.replace('1','true'),reply.replace('1','2'),'{"skip":true}',reply.replace('1','-1')):
            self.assertIn("notice",review(data,Mock(return_value=raw),lambda:False))
        fn=Mock()
        for bad in (dict(data,ranges=[]),dict(data,cues=[],ocr=[])):
            self.assertIn("notice",review(bad,fn,lambda:False))
        self.assertIn("notice",review(data,fn,lambda:True))
        fn.assert_not_called()
        fn.side_effect=TimeoutError
        self.assertIn("notice",review(data,fn,lambda:False))

class Consent(unittest.TestCase):
    setUp=fixtures.Reading.setUp
    make=fixtures.Reading.make
    plan=fixtures.Reading.plan
    call=fixtures.Reading.call
    wait=fixtures.Reading.wait
    setup_read=fixtures.Reading.setup_read

    def start(self,action="video_review"):
        return device(self.e,'a',self.now,action,topic="BV1234567890")

    def test_normal(self):
        self.setup_read()
        with self.assertRaises(ValueError):self.start()
        self.e.video_pid="test"
        self.e.video_ask=Mock(return_value=reply)
        self.start()
        self.call("video_cancel")
        self.start("video_once")
        with patch("core.video.play",return_value=dict(data)) as p:
            self.call('tick')
            self.wait()
            self.assertFalse(p.call_args.kwargs["collect"])
        self.e.video_ask.assert_not_called()
        self.assertNotIn("note",self.call()["video_record"])

    def test_review(self):
        self.setup_read()
        self.e.video_pid="test"
        self.e.video_ask=Mock(return_value=reply)
        self.start()
        with patch("core.video.play",return_value=dict(data)) as p, patch("core.reading.fetch") as f:
            self.call('tick')
            self.wait()
            self.assertTrue(p.call_args.kwargs["collect"])
            f.assert_not_called()
        record=self.call()["video_record"]
        self.assertEqual(record["note"]["evidence"],A)
        self.assertNotIn("小狗",str(record))
        self.assertIsNone(device(self.e,"b",self.now)["video_record"])
        self.assertIsNone(self.call("forget")["video_record"])

    def test_switch(self):
        self.setup_read()
        self.e.video_pid="one"
        self.e.video_ask=Mock()
        self.start()
        self.e.video_pid="two"
        with patch("core.video.play",return_value=dict(data)):
            self.call("tick")
            self.wait()
        self.e.video_ask.assert_not_called()
        self.assertIn("notice",self.call()["video_record"]["note"])
