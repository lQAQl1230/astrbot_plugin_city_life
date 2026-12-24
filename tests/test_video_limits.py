"""Offline tests for personal playback budgets and shared screenings."""
import unittest
from datetime import timedelta
from unittest.mock import patch
import test_video
import test_invites
from core import film_book as book
from core.digital import device, timeout, video_result


class VideoLimits(unittest.TestCase):
    fx=test_video.Trial
    setUp, make, plan, call, wait, setup_read, queue=fx.setUp, fx.make, fx.plan, fx.call, fx.wait, fx.setup_read, fx.queue

    def change(self, seconds, daily):
        return device(self.e,"a",self.now,"video_limits",topic=dict(seconds=seconds,daily=daily))

    def test_defaults_invalid_and_pending(self):
        with self.assertRaises(ValueError):
            self.change(45,1)
        self.call("enable")
        f=self.call()["film"]
        self.assertEqual((f["seconds"],f["daily"],f["custom"]),(90,2,False))
        for s,d in ((9,1),(301,1),(45,0),(45,41),(20,True),(20,"2"),(30.5,3)):
            with self.assertRaises(ValueError):
                self.change(s,d)
        self.assertFalse(self.change(10,40)["online_access"])
        self.assertFalse(self.call()["video_queue"])
        self.assertFalse(device(self.e,"b",self.now)["film"]["custom"])
        self.queue()
        with self.assertRaises(ValueError):
            self.change(20,1)

    def test_worker_duration_and_totals(self):
        self.setup_read()
        self.change(300,1)
        s=self.e.storage.get_setting("digital:v1:a")
        s.update(day=self.now.date().isoformat(),attempts=2,web_used=2)
        self.e.storage.set_setting("digital:v1:a",s)
        self.queue()
        with patch("core.video.play",return_value={"ranges":[(2,152)]}) as player:
            self.call("tick")
            self.wait()
            self.assertEqual(player.call_args.kwargs["seconds"],300)
        r=self.call()
        self.assertEqual(r["video_record"]["last"],[[2,152]])
        self.assertEqual((r["attempts"],r["film"]["used"]),(3,1))
        with self.assertRaises(ValueError):
            self.queue()
        self.assertEqual(self.change(15,3)["film"]["used"],1)
        preset=device(self.e,"a",self.now,"video_profile",topic="eco")["film"]
        self.assertEqual((preset["used"],preset["daily"],preset["seconds"]),(3,2,90))
        self.assertEqual(self.call(delta=86400)["film"]["used"],0)

    def test_clip_integrity(self):
        task=dict(video=test_video.KEY,video_seconds=17)
        self.assertEqual(timeout(task),32)
        out={}
        video_result(out,task,dict(ranges=[[0,18]]),1)
        self.assertFalse(out["video_record"]["last"])
        task.update(video_seconds=300,review_pid="local",cloud_frame=True)
        self.assertEqual(timeout(task),450)
        self.assertEqual(book.duration({"video_seconds":999}),90)


class RoomLimits(unittest.TestCase):
    fx=test_invites.Party
    make,plan,setUp,do,send,ready=fx.make,fx.plan,fx.setUp,fx.do,fx.send,fx.ready
    key=fx.key

    def test_four_take_shortest(self):
        for cid,seconds in zip("abcd",[300,60,30,180]):
            self.do(cid,"video_limits",dict(seconds=seconds,daily=1))
        self.ready()
        self.do("b","tick")
        task=self.e.reader.launch.call_args.args[2]
        self.assertEqual(task["video_seconds"],30)
        for cid in "abcd":
            self.assertEqual(self.do(cid)["active_seconds"],30)
            self.assertEqual(self.do(cid)["film"]["used"],1)
        device(self.e,"b",self.now+timedelta(seconds=35),"finish",
               delivery=(task["token"],dict(ranges=[[0,31]])))
        self.assertEqual(self.do("a",t=36)["social"]["card"]["status"],"ended_early")

    def test_no_overdraft(self):
        self.do("d","video_limits",dict(seconds=20,daily=1))
        s=self.e.storage.get_setting("digital:v1:d")
        s.update(day=self.now.date().isoformat(),attempts=1,web_used=0)
        self.e.storage.set_setting("digital:v1:d",s)
        self.ready()
        self.do("b","tick")
        self.e.reader.launch.assert_not_called()
        self.assertEqual(self.do("a")["film"]["used"],0)
