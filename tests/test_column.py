from datetime import timedelta
import unittest
from unittest.mock import patch
from core import column
from core.digital import device
import test_pc_games as games
import test_leisure_ai as ai


class Column(unittest.TestCase):
    make,call,plan=games.Gaming.make,games.Gaming.call,games.Gaming.plan
    setUp=games.Gaming.setUp

    def later(self,h=24):
        self.now+=timedelta(hours=h)
        self.plan()

    def begin(self):
        self.call("column_on")
        with patch("core.column.Random.random",return_value=0):
            return self.call("tick")["column"]

    def finish(self):
        self.assertTrue(self.begin()["active"])
        self.call("tick",100)
        return self.call("tick",190)["column"]

    def test_two_days(self):
        before=self.e.storage.get_economy("a")
        with patch("socket.socket.connect",side_effect=AssertionError):
            first=self.finish()
            self.assertFalse(first["entries"])
            self.assertFalse(first["pause"])
            self.later(1)
            self.assertFalse(self.begin()["active"])
            self.e=self.make()
            self.addCleanup(self.e.reader.shutdown)
            self.later(48)
            result=self.finish()
            self.assertEqual(result["practice"],1)
            work=result["entries"][0]
            self.assertEqual(work["original"],first["pending"]["original"])
            self.assertNotEqual(work["original"],work["revision"])
            self.assertTrue(work["feedback"])
            self.assertTrue(work["source"])
            self.assertFalse(result["pending"])
            self.assertEqual(before,self.e.storage.get_economy("a"))
            self.assertFalse(device(self.e,"b",self.now)["column"]["entries"])
            self.assertEqual(self.call("read",200)["attempts"],0)

    def test_no_auto_optin(self):
        self.assertFalse(self.call("tick")["column"]["enabled"])
        self.assertIsNone(self.call()["column"]["material"])

    def test_stop_resume(self):
        mat=self.begin()["material"]
        self.call("tick",110)
        self.assertEqual(self.call("stop",120)["column"]["pause"],"手动暂停")
        self.later()
        self.assertEqual(self.begin()["material"],mat)
        r=self.call("tick",90)["column"]
        self.assertEqual(r["pending"]["source"],mat["source"])
        self.assertEqual(r["pending"]["inspired"],mat["inspired"])

    def test_interrupted_edit(self):
        first=self.finish()
        self.later()
        self.begin()
        self.call("tick",100)
        self.plan(activity="上班",job_id="teacher")
        r=self.call("tick",210)["column"]
        self.assertEqual(r["pending"],first["pending"])
        self.assertTrue(r["pause"])
        self.assertFalse(r["entries"])

    def test_busy(self):
        self.plan(activity="上班",job_id="teacher")
        self.assertFalse(self.begin()["active"])

    def test_queue(self):
        device(self.e,"a",self.now,"pc_pick",topic="beat")
        self.assertFalse(self.begin()["active"])
        self.assertEqual(self.call()["pc"]["active"],"beat")

    def test_gap(self):
        self.begin()
        r=self.call("tick",430)["column"]
        self.assertFalse(r["active"])
        self.assertFalse(r["progress"])
        self.assertFalse(r["pending"])

    def test_reset(self):
        self.begin()
        self.call("tick",100)
        self.assertFalse(self.call("column_off",120)["column"]["active"])
        self.assertEqual(self.call("column_reset",130)["column"]["progress"],0)
        self.now+=timedelta(seconds=140)
        self.assertFalse(self.begin()["active"])

    def test_bounded(self):
        log={}
        for i in range(366):
            d=str(self.now.date()+timedelta(days=i))
            if not log.get("pending"):
                log["material"]=dict(scene="window",source="test")
            log=column.revise(log,d)
            self.assertEqual(column.revise(log,d),log)
        self.assertEqual(log["practice"],183)
        self.assertEqual(len(log["entries"]),3)
        self.assertEqual(len({e["skill"] for e in log["entries"]}),3)


class Choice(unittest.TestCase):
    setUp=ai.Leisure.setUp

    def test_ai(self):
        self.call("column_on")
        self.ask.return_value='{"activity":"write"}'
        self.assertTrue(self.call("tick")["column"]["active"])
        self.call("tick",100)
        first=self.call("tick",200)["column"]
        self.f.now+=timedelta(days=1)
        self.f.plan()
        self.ask.return_value='{"activity":"study"}'
        self.assertTrue(self.call("tick")["column"]["active"])
        self.assertNotIn(first["pending"]["original"],self.ask.call_args.args[1])
        self.assertEqual(self.ask.call_count,2)
        self.e.reader.launch.assert_not_called()

    def test_rest(self):
        self.call("column_on")
        self.assertFalse(self.call("tick")["column"]["active"])

