import unittest
from datetime import timedelta
from unittest.mock import patch
import test_pc_games as games
import test_leisure_ai as ai
from core.digital import device
from core import desktop


class Desk(unittest.TestCase):
    make,call,plan=games.Gaming.make,games.Gaming.call,games.Gaming.plan
    setUp,pick,start=games.Gaming.setUp,games.Gaming.pick,games.Gaming.start

    def next_slot(self,hours=24):
        self.now+=timedelta(hours=hours)
        self.plan()

    def flower(self):
        self.start("garden")
        self.call("tick",180)
        return self.call("tick",360)["desktop"]["garden"]

    def test_cross_day(self):
        money=self.e.storage.get_economy("a")
        first=self.flower()
        self.assertEqual(first["pending"]["customer"],"小满")
        self.assertEqual(first["pending"]["flower"],"白雏菊")
        self.next_slot(1)
        self.assertEqual(self.flower(),first)
        self.e=self.make()
        self.addCleanup(self.e.reader.shutdown)
        self.next_slot(48)
        self.assertEqual(self.call()["desktop"]["garden"],first)
        later=self.flower()
        self.assertEqual(later["last_delivery"]["order_id"],first["pending"]["id"])
        self.assertEqual(later["last_delivery"]["restocked"],1)
        self.assertEqual(self.e.storage.get_economy("a"),money)
        self.assertIsNone(device(self.e,"b",self.now)["desktop"]["garden"])
        self.assertIsNone(self.call("pc_reset",370)["desktop"]["garden"])

    def test_interruption(self):
        self.start("garden")
        self.call("tick",180)
        self.assertIsNone(self.call("stop",190)["desktop"]["garden"])

    def test_wallpaper(self):
        self.assertEqual(device(self.e,"a",self.now,"desk_theme",topic="forest")["desktop"]["wallpaper"],"forest")
        with self.assertRaises(ValueError):
            device(self.e,"a",self.now,"desk_theme",topic="file://")
        self.assertEqual(self.call()["desktop"]["theme"],"forest")

    def begin(self):
        self.call("mix_on")
        with patch("core.desktop.Random") as rng:
            rng.return_value.random.return_value=0
            return self.call("tick")["desktop"]["active"]

    def test_resume(self):
        self.assertTrue(self.begin())
        self.call("tick",100)
        r=self.call("stop",110)["desktop"]
        self.assertIsNone(r["draft"])
        self.assertEqual(r["progress"],100)
        self.next_slot()
        self.assertTrue(self.begin())
        r=self.call("tick",90)
        self.assertEqual(r["pc"]["starts"],0)
        self.assertEqual(r["attempts"],0)
        d=r["desktop"]["draft"]
        self.assertEqual(d["sessions"],1)
        self.next_slot(1)
        self.assertFalse(self.begin())
        self.next_slot()
        self.assertTrue(self.begin())
        self.call("tick",100)
        d2=self.call("tick",200)["desktop"]["draft"]
        self.assertEqual(d2["sessions"],2)
        self.assertEqual(abs(d2["rain_volume"]-d["rain_volume"]),5)
        self.assertIsNone(self.call("mix_reset",220)["desktop"]["draft"])

    def test_work(self):
        self.plan(activity="上班",job_id="teacher")
        self.assertFalse(self.begin())

    def test_plan_change(self):
        self.assertTrue(self.begin())
        self.call("tick",100)
        self.plan(activity="上班",job_id="teacher")
        self.assertIsNone(self.call("tick",200)["desktop"]["draft"])

    def test_queue(self):
        self.pick()
        self.assertFalse(self.begin())
        self.assertEqual(self.call()["pc"]["active"],"beat")

    def test_late(self):
        self.assertTrue(self.begin())
        self.assertEqual(self.call("tick",430)["desktop"]["progress"],0)

    def test_off(self):
        self.assertFalse(self.call()["desktop"]["enabled"])
        self.assertTrue(self.begin())
        self.assertFalse(self.call("mix_off",50)["active"])

    def test_long_run(self):
        day=self.now.date()
        garden=draft=None
        for i in range(365):
            d=str(day+timedelta(days=i))
            garden=desktop.garden(garden,d,d)
            draft=desktop.mix(draft,d,d)
            self.assertEqual(desktop.garden(garden,d,"again"),garden)
            self.assertEqual(desktop.mix(draft,d,"again"),draft)
            self.assertEqual(draft["rain_volume"]+draft["synth_volume"],100)
            self.assertLess(len(str(garden)),500)
        self.assertEqual(draft["sessions"],365)


class Choice(unittest.TestCase):
    setUp=ai.Leisure.setUp

    def test_mix(self):
        self.call("mix_on")
        self.ask.return_value='{"activity":"mix"}'
        self.assertTrue(self.call("tick")["desktop"]["active"])
        self.e.reader.launch.assert_not_called()
        self.ask.assert_called_once()

