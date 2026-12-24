import unittest
from datetime import timedelta
from unittest.mock import patch
from core import trip_desk as desk
from core.career_travel import BankLoan
from core.models import SharedMeetup
from core.digital import device
import test_pc_games as games
import test_leisure_ai as ai


class Travel(unittest.TestCase):
    make,call,plan=games.Gaming.make,games.Gaming.call,games.Gaming.plan
    setUp=games.Gaming.setUp

    def view(self):
        return desk.browse(self.e,"a",self.now)

    def goal(self,city="成都"):
        self.e.storage.set_setting("daily_life:a",{"choices":{"funds":{
            "travel":dict(name=city,saved=200,weight=0,price=960),
            "goods":dict(name="琴",saved=100,weight=0,price=150)}}})
        self.e.storage.transact("a",500,"test","增加预算")

    def test_view(self):
        self.goal()
        before=self.e.storage.get_setting("daily_life:a")
        with patch("socket.socket.connect",side_effect=AssertionError):
            data=self.view()
        self.assertEqual(data["rows"][0]["name"],"成都")
        train,flight=data["rows"][0]["routes"]
        self.assertEqual(train["savings_gap"],760)
        self.assertEqual(train["payment_gap"],610)
        self.assertEqual(flight["fare"],1900)
        self.assertEqual(self.e.storage.get_setting("daily_life:a"),before)
        self.assertEqual(self.e.storage.get_economy("a")["wallet"]["balance"],600)
        self.assertFalse(self.e.storage.list_travel_trips("a"))
        self.assertEqual(desk.browse(self.e,"b",self.now)["saved"],0)

    def test_changes(self):
        self.goal()
        self.e.storage.transact("a",610,"test","补足")
        train=self.view()["rows"][0]["routes"][0]
        self.assertTrue(train["ready"])
        self.assertEqual(train["savings_gap"],760)
        self.e.storage.save_bank_loan("a",BankLoan(debt=10))
        self.assertFalse(self.view()["rows"][0]["routes"][0]["ready"])

    def test_reserve(self):
        for r in self.view()["rows"]:
            self.assertEqual(r["routes"][0]["payment_gap"],r["routes"][0]["fare"]+50)

    def test_meetup(self):
        t=self.now+timedelta(days=6)
        self.e.storage.save_meetup(SharedMeetup("test",str(t.date()),t.isoformat(),
            (t+timedelta(hours=1)).isoformat(),"home","家",["a","b"],"a","一起"))
        for row in self.view()["rows"]:
            for route in row["routes"]:
                s=route["slot"]
                self.assertTrue(not s or s["start"]>t.isoformat() or s["end"]<=t.isoformat())

    def test_work_and_trip(self):
        self.goal()
        self.assertTrue(self.view()["rows"][0]["routes"][0]["slot"]["start"].startswith("2026-12-25T19"))
        with patch.object(self.e.storage,"list_travel_trips",return_value=[
                type("T",(),dict(departure_at=self.now.isoformat(),completed_at=(self.now+timedelta(days=10)).isoformat()))]):
            self.assertIsNone(self.view()["rows"][0]["routes"][0]["slot"])

    def test_disabled(self):
        self.assertFalse(self.call("tick")["trip_planning"])

    def test_start(self):
        self.call("trip_desk_on")
        with patch("core.trip_desk.Random.random",return_value=0):
            self.assertTrue(self.call("tick")["trip_planning"])
        self.call("tick",100)
        self.assertIsNone(self.call("stop",120)["trip_saved"])

    def test_unknown(self):
        with self.assertRaises(ValueError):
            desk.browse(self.e,"unknown",self.now)

    def test_queue(self):
        self.call("trip_desk_on")
        device(self.e,"a",self.now,"pc_pick",topic="beat")
        self.assertFalse(self.call("tick")["trip_planning"])


class Choice(unittest.TestCase):
    setUp=ai.Leisure.setUp

    def test_ai(self):
        self.call("trip_desk_on")
        self.ask.return_value='{"activity":"trip"}'
        self.assertTrue(self.call("tick")["trip_planning"])
        self.call("tick",120)
        r=self.call("tick",200)
        self.assertFalse(r["active"])
        self.assertEqual(r["trip_saved"],str(self.f.now.date()))
        self.assertEqual(desk.browse(self.e,"a",self.f.now)["planned"],r["trip_saved"])
        self.assertFalse(self.e.storage.list_travel_trips("a"))
        self.e.reader.launch.assert_not_called()
        self.ask.assert_called_once()
        self.assertIsNone(self.call("trip_desk_clear",220)["trip_saved"])

