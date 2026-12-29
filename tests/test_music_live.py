import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.music_live import LiveMusic, NetEaseSession, handle


def track(**kw):
    return dict(dict(app="cloudmusic.exe", title="One", artist="Test", position=1,
                     duration=50, stamp=1, status="playing"), **kw)


class TestListen(unittest.TestCase):
    def setUp(self):
        self.s = NetEaseSession()
        self.s.update([track()], 1)

    def test_source(self):
        for app in ["chrome.exe", "cloudmusic.exe.fake", "other", None]:
            self.assertEqual(self.s.update([track(app=app)],2)["title"], "")
        self.assertEqual(self.s.update([track(),track()],3)["state"], "ambiguous")

    def test_stale(self):
        for i in range(2, 8):
            self.assertEqual(self.s.update([track()],i)["elapsed"], 0)
        self.assertEqual(self.s.update([track(position=2)],8)["elapsed"], 0)

    def test_pause_resume(self):
        self.assertEqual(self.s.update([track(position=2,stamp=2)],2)["elapsed"],1)
        self.assertEqual(self.s.update([track(status="paused")],3)["event"],"pause")
        self.assertEqual(self.s.update([track()],5)["event"],"resume")
        self.assertEqual(self.s.update([track()],6)["elapsed"],1)

    def test_jump(self):
        j=self.s.update([track(position=31, stamp=2)],2)
        self.assertEqual((j["event"],j["elapsed"]),("seek",0))
        self.assertEqual(self.s.update([track(position=0,stamp=3)],3)["event"],"seek")

    def test_switch(self):
        self.s.update([track(position=2,stamp=2)],2)
        n=self.s.update([track(title="Two")],3)
        self.assertEqual((n["event"],n["elapsed"]),("track_change",0))
        self.assertEqual(self.s.update([],4)["title"],"")

    def test_no_progress(self):
        for x in (None,-1,51,float("nan"),10**500):
            n=self.s.update([track(position=x)],2)
            self.assertIsNone(n["position"])
            self.assertEqual(n["elapsed"],0)

    def test_no_backfill(self):
        self.assertEqual(self.s.update([track(position=14,stamp=14)],14)["elapsed"],0)

    def test_shared(self):
        calls=[]
        def probe():
            calls.append(True)
            return "meter", [track(position=None,duration=None)]
        m=LiveMusic(probe, lambda:2)
        self.addCleanup(m.clear)
        self.assertEqual([m.poll()["state"] for _ in range(4)],["signal"]*4)
        self.assertEqual(len(calls),1)
        self.assertIsNone(m.poll()["position"])
        m.clear()
        self.assertIsNone(m.snapshot)

    def test_errors(self):
        m=LiveMusic(lambda:1/0)
        self.addCleanup(m.clear)
        self.assertEqual(m.poll()["source"],"error")

    def test_local_only(self):
        head={"Origin":"http://localhost:8080","Host":"127.0.0.1:8765",
              "X-CityLife-Server-Id":"test","Content-Length":"18"}
        h=SimpleNamespace(client_address=("127.0.0.1",55),headers=head,
            _send_json=lambda n,data:n,_read_json=lambda:{"mode":"observe"})
        srv=SimpleNamespace(port=8765,server_id="test",live_music=SimpleNamespace(poll=lambda:{}))
        self.assertEqual(handle(h,srv),200)
        for key in ("Origin","Host","X-CityLife-Server-Id"):
            h.headers=dict(head,**{key:"https://remote.invalid"})
            self.assertEqual(handle(h,srv),403)
        h.headers=head
        h._read_json=lambda:{"mode":"play"}
        self.assertEqual(handle(h,srv),400)
        h.client_address=("192.0.2.2",55)
        self.assertEqual(handle(h,srv),403)
