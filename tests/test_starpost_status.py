import json,os,unittest
from datetime import timedelta
from unittest.mock import patch
from core import starpost_status as guard
from core.digital import device
import test_digital


class Guard(unittest.TestCase):
    make,plan=test_digital.Offline.make,test_digital.Offline.plan
    def setUp(self):
        test_digital.Offline.setUp(self)
        self.addCleanup(self.e.reader.shutdown)
        self.e.starpost_directory=str(self.path)
        (self.path/"bus").mkdir(exist_ok=True)
        for cid,name in guard.STATE_FILES.items():
            self.e.get_or_create_profile(cid)
            self.plan(cid)
            (self.path/name).write_text('{"running":false}')
            device(self.e,cid,self.now,"enable")

    @unittest.skipUnless(os.name=="nt","Windows event bus")
    def test_real_lock(self):
        import msvcrt
        path=self.path/"bus"/"feiyu.turn.lock"
        with path.open("wb") as f:
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            try:
                self.assertEqual(guard.snapshot(self.e,"dafeiyu")["turn"],"busy")
                self.assertFalse(device(self.e,"dafeiyu",self.now,"tick")["active"])
                self.assertTrue(device(self.e,"mang",self.now,"tick")["active"])
            finally:
                msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
        self.assertTrue(device(self.e,"dafeiyu",self.now+timedelta(seconds=10),"tick")["active"])

    def test_no_preempt(self):
        device(self.e,"gpt",self.now,"pc_pick",topic="beat")
        device(self.e,"gpt",self.now,"tick")
        with patch("core.starpost_status.turn",return_value="busy"):
            self.assertEqual(device(self.e,"gpt",self.now+timedelta(seconds=70),"tick")["pc"]["active"],"beat")

    def test_video(self):
        (self.path/guard.STATE_FILES["gpt"]).write_text('{"running":true}')
        self.assertFalse(device(self.e,"gpt",self.now,"tick")["active"])
        self.assertTrue(device(self.e,"dafeiyu",self.now,"tick")["active"])

    def test_mapping(self):
        with patch("core.starpost_status.http.client.HTTPConnection") as conn:
            self.assertEqual(guard.health("other"),"unmapped")
            conn.assert_not_called()
            client=conn.return_value
            r=client.getresponse.return_value
            r.status=200
            for data,expected in [({"connected":True},"online"),({"connected":False},"offline"),
                                  ({"connected":True,"suspended":True},"paused"),({},"unknown")]:
                r.read.return_value=json.dumps(dict(ok=True,bots=dict(feiyu=data))).encode()
                self.assertEqual(guard.health("dafeiyu"),expected)
                client.request.assert_called_with("GET","/health")
            client.request.side_effect=TimeoutError
            self.assertEqual(guard.health("gpt"),"unavailable")

