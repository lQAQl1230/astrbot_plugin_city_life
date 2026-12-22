import unittest
from threading import Event
from unittest.mock import patch
import test_web_reading as fixtures
from core.digital import device, video_result
from core.video import canonical, permitted, Tracker, measure

BV="BV1234567890"
KEY=BV+"?p=1"

class Meter(unittest.TestCase):
    def test_identity(self):
        for suffix in ("?spm_id=123","?p=1&t=789","#id"):
            self.assertEqual(canonical("https://www.bilibili.com/video/"+BV+"/"+suffix),KEY)
        self.assertNotEqual(canonical(BV+"?p=2"),KEY)
        for s in (BV+"?p=0",BV+"?p=2&p=1","http://localhost/"+BV,"https://www.bilibili.com.evil/video/"+BV,None,"",BV+"\n"):
            with self.assertRaises(ValueError):canonical(s)

    def test_routes(self):
        for url in ("https://127.0.0.1/x","https://x.hdslb.com.evil","http://x.bilivideo.com","https://user@api.bilibili.com","https://x.hdslb.com:8080"):
            self.assertFalse(permitted(url,'media',''))
        self.assertFalse(permitted("https://www.bilibili.com/",'document','other'))

    def test_timing(self):
        for i in range(50):
            tr=Tracker()
            for j in range(11):tr.feed(j*.5,i+j*.5,True,0)
            for j in range(11):tr.feed(6+j*.5,i+j*.5,True,1)
            self.assertEqual(tr.ranges,[(i,i+5)])
            tr.feed(11.5,50+i,True,1)
            tr.feed(12,50.5+i,False,1)
            tr.feed(12.5,51+i,True,2)
            tr.feed(16,54.5+i,True,2)
            tr.feed(16.5,float('nan'),True,2)
            self.assertEqual(tr.ranges,[(i,i+5)])

    def test_union(self):
        state={}
        for part,start in [(1,0),(1,1),(2,10)]:
            video_result(state,{'video':BV+'?p='+str(part)},{'ranges':[(start,start+2)]},10)
            self.assertEqual(state['video_record']['ranges'],[(0,start+2)] if part==1 else [(10,12)])

    def test_samples(self):
        class Page:
            url=KEY
            def wait_for_timeout(self,t): pass
            def evaluate(self,s):return next(stream)
        def sample(i,**kw):
            return dict(dict(valid=True,changed=False,bv=BV,part=1,epoch=0,ended=False,frames=i,pos=i/2),**kw)
        for change in (dict(valid=False),dict(frames=0),dict(epoch=1),dict(pos=45),dict(changed=True),dict(part=2),dict(ended=True)):
            stream=iter([sample(0),sample(1,**change),sample(2,ended=True)])
            with patch("core.video.time.monotonic",side_effect=[0,0,.5,.5,1,1]):
                self.assertIn("error",measure(Page(),KEY,[],lambda:False,4))

class Trial(unittest.TestCase):
    setUp=fixtures.Reading.setUp
    make=fixtures.Reading.make
    plan=fixtures.Reading.plan
    call=fixtures.Reading.call
    wait=fixtures.Reading.wait
    setup_read=fixtures.Reading.setup_read

    def queue(self):
        return device(self.e,'a',self.now,'video_once',topic=BV)

    def test_consent(self):
        with self.assertRaises(ValueError):self.queue()
        self.setup_read()
        self.assertFalse(self.call()['video_queue'])
        self.queue()
        with self.assertRaises(ValueError):self.queue()
        self.assertFalse(device(self.e,'b',self.now)['video_queue'])
        self.assertFalse(self.call('video_cancel')['video_queue'])
        self.queue()
        self.assertFalse(self.call('disable')['video_queue'])

    def test_success(self):
        self.setup_read()
        self.call("offline")
        self.queue()
        with patch("core.video.play",return_value={'ranges':[(1,5)]}) as play:
            self.call("tick")
            self.wait()
            self.call("tick")
            play.assert_called_once()
        r=self.call()
        self.assertEqual(r['video_record']['last'],[[1,5]])
        self.assertEqual(r['attempts'],1)
        self.assertIsNone(r['article'])
        self.assertFalse(r['video_queue'])
        self.assertFalse(self.call('forget')['video_record'])

    def test_cancel(self):
        self.setup_read()
        self.queue()
        start,done=Event(),Event()
        def simulate(key,stop,**kw):
            start.set()
            done.wait(2)
            return {'ranges':[(0,5)]}
        with patch('core.video.play',side_effect=simulate):
            self.call('tick')
            self.assertTrue(start.wait(1))
            self.call('video_cancel')
            done.set()
            self.wait()
        self.assertIsNone(self.call()['video_record'])
        self.assertEqual(self.call()['attempts'],1)

    def test_fail_closed(self):
        self.setup_read()
        self.queue()
        with patch('core.video.play',return_value={'error':'测试断网'}):
            self.call('tick')
            self.wait()
        self.assertFalse(self.call()['video_record']['ranges'])
        self.assertFalse(self.call()['video_queue'])
        self.assertFalse(self.call()['article'])
