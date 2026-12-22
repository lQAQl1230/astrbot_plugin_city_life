from datetime import datetime
from tempfile import TemporaryDirectory
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo
from core.engine import CityLifeEngine
from core.city_calendar import calendar_for
from core.autonomous_lifestyle import habit, shopping
from core.home_service import HomeService
from core.daily_journal import evening
from core.models import DailyPlan,PlanBlock


class City250(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.engine=CityLifeEngine(data_dir=Path(temp.name),enable_desktop_toast=False)
        self.store=self.engine.storage
        self.now=datetime(2026,12,20,20,tzinfo=ZoneInfo("Asia/Shanghai"))
        self.cid="custom"

    def test_calendar(self):
        self.assertFalse(calendar_for("2026-12-21")["popups"])
        self.assertTrue(calendar_for("2026-12-20")["popups"])
        self.assertEqual(calendar_for("2026-12-31")["festival"],"跨年灯会")
        self.assertTrue(any("popup" in p.poi_id for p in self.engine.city_map_for_date("2026-12-20").pois))
        outfit=self.engine.get_character_ootd(self.cid,self.now.replace(day=31),mutate=True)
        self.assertIn("limited_",str(outfit))

    def test_gift_transaction(self):
        with self.store._connect(immediate=True) as db:
            self.store._ensure_wallet(db,self.cid,self.now.isoformat())
            def buy():
                return shopping(db,self.store,HomeService(self.engine),self.cid,self.now,"",
                                {"starred":True,"name":"咖啡馆"},roll=lambda *_:0)
            db.execute("UPDATE wallets SET balance=42")
            self.assertIsNone(buy())
            db.execute("UPDATE wallets SET balance=43")
            self.assertTrue(buy())
            self.assertIsNone(buy())
            self.assertEqual(db.execute("SELECT balance FROM wallets").fetchone()[0],31)
            self.assertEqual(db.execute("SELECT count(*) FROM home_items WHERE name='手作曲奇'").fetchone()[0],1)

    def test_habit(self):
        with self.store._connect(immediate=True) as db:
            self.assertFalse(habit(db,"a","a","电影","1"))
            for cid,peer in [("a","b"),("b","a")]:
                self.assertEqual([habit(db,cid,peer,"电影",str(i)) for i in (1,1,2,3,4)],[False,False,False,True,False])

    def test_journal(self):
        d=self.now.date().isoformat()
        self.store.save_plan(DailyPlan(character_id=self.cid,date=d,weather_summary="晴",blocks=[
            PlanBlock("home1",d+"T18:00:00+08:00",d+"T23:00:00+08:00","home","家",True,"在家读书")]))
        self.engine._fetch_emotion_mood_hint=lambda cid:{"axes":{"valence":40}}
        evening(self.engine,self.cid,self.now)
        key=f"journal:{self.cid}:{d}"
        self.assertIsNone(self.store.get_setting(key))
        self.engine._fetch_emotion_mood_hint=lambda cid:{"axes":{"valence":60}}
        evening(self.engine,self.cid,self.now.replace(hour=22))
        self.assertEqual(self.store.get_setting(key)["changes"],["愉悦↑"])


    def test_home_evening(self):
        from core.autonomous_lifestyle import advance
        from core.home_lifestyle import place_furniture
        from unittest.mock import Mock
        now=self.now.replace(hour=22)
        d=now.date().isoformat()
        self.store.save_plan(DailyPlan(character_id=self.cid,date=d,weather_summary="晴",blocks=[
            PlanBlock("home1",d+"T18:00:00+08:00",d+"T23:00:00+08:00","home","家",True,"看电影")]))
        with self.store._connect(immediate=True) as db:
            place_furniture(db,"projector","living_room")
        self.engine._push_emotion_life_event=Mock()
        advance(self.engine,self.cid,now)
        advance(self.engine,self.cid,now)
        self.engine._push_emotion_life_event.assert_called_once()
        self.assertEqual(self.store.get_setting(f"care:{self.cid}:{d}"),"电影夜")

    def test_two_pets_three_evenings(self):
        from core.autonomous_lifestyle import advance
        from core.models import SharedMeetup
        from core.home_lifestyle import place_furniture
        from unittest.mock import Mock
        self.engine._push_emotion_life_event=Mock()
        with self.store._connect(immediate=True) as db:
            place_furniture(db,"projector","living_room")
        for i in range(3):
            now=self.now.replace(day=20+i,hour=22)
            day=now.date().isoformat()
            start,end=day+"T20:00:00+08:00",day+"T23:00:00+08:00"
            self.store.save_meetup(SharedMeetup(day,day,start,end,"home","家",["a","b"],"a","电影夜"))
            for cid in ("a","b"):
                self.engine.get_or_create_profile(cid)
                self.store.save_plan(DailyPlan(character_id=cid,date=day,weather_summary="晴",blocks=[
                    PlanBlock(day+cid,start,end,"home","家",True,"看电影",meetup_id=day)]))
            for cid in ("b","a","a"):
                deliveries = self.engine._push_emotion_life_event.call_args_list
                start_idx = len(deliveries)
                advance(self.engine,cid,now)
                for event in deliveries[start_idx:]:
                    self.assertEqual(event.args[0], cid)
            notes=[x.args[0] for x in self.engine._push_emotion_life_event.call_args_list if "共同习惯" in x.args[2]]
            self.assertEqual(sorted(notes),["a","b"] if i==2 else [])
