"""Shared annual occasions, review and saved draft behavior."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from core.city_calendar import festival_context, festival_settings
from core.engine import CityLifeEngine
from core.models import WeatherSnapshot
from core.server import CityLifeHTTPServer


def settings():
    return dict(enabled=True, builtins=True, events=[
        dict(kind="birthday", name="小禾", date="12-25", hint="写一张生日卡"),
        dict(kind="festival", name="闰日限定", date="02-29", hint="赏花"),
    ])


class CalendarTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = CityLifeEngine(data_dir=Path(tmp.name)/"data", backup_dir=Path(tmp.name)/"backup",
                                    enable_desktop_toast=False)
        self.addCleanup(self.engine.reader.shutdown)

    def test_matching_and_suppression(self):
        cfg = festival_settings(settings())
        text = festival_context("2028-12-25", cfg)
        self.assertIn("圣诞节", text)
        self.assertIn("小禾", text)
        self.assertNotIn("闰日限定", text)
        self.assertIn("闰日限定", festival_context("2028-02-29", cfg))
        self.assertEqual("", festival_context("2027-02-28", cfg))
        cfg["builtins"] = False
        self.assertNotIn("圣诞节", festival_context("2028-12-25", cfg))
        cfg["enabled"] = False
        self.assertEqual("", festival_context("2028-12-25", cfg))

    def test_lunar_festivals(self):
        cfg = festival_settings()
        for when, name in [("2026-02-16","除夕"),("2026-02-17","春节"),("2027-02-06","春节"),
                           ("2026-09-25","中秋节"),("2020-10-01","中秋节、国庆节")]:
            self.assertIn(name, festival_context(when, cfg))
        cfg["builtins"] = False
        self.assertEqual("", festival_context("2026-09-25",cfg))

    def test_bad_values(self):
        for k,v in [("date","02-30"),("date","2000-01-01"),("hint","a"*81),("name",""),("kind","other")]:
            cfg=settings()
            cfg["events"][0][k]=v
            with self.assertRaises(ValueError):
                festival_settings(cfg)
        with self.assertRaises(ValueError):
            festival_settings(dict(events=settings()["events"]*2))

    def test_save_independently(self):
        server=CityLifeHTTPServer(self.engine,port=0)
        server.start()
        self.addCleanup(server.stop)
        def call(path, data=None):
            with urlopen(Request(f"http://127.0.0.1:{server.port}"+path,
                                 data=json.dumps(data).encode() if data else None,
                                 headers={"Content-Type":"application/json"}),timeout=3) as f:
                return json.load(f)
        self.assertEqual([],call("/owner_schedule")["festivals"]["events"])
        call("/festivals",settings())
        call("/owner_schedule",{"weekday":[]})
        with self.assertRaises(HTTPError):
            call("/festivals",dict(settings(),enabled="false"))
        self.assertEqual(settings()["events"],call("/owner_schedule")["festivals"]["events"])

    def test_review_retry_uses_same_context_and_clears(self):
        e=self.engine
        e.storage.set_setting("festival_calendar",settings())
        weather=WeatherSnapshot("2028-12-25","晴","clear",10,20,0)
        prompts=[]
        async def llm(prompt):
            prompts.append(prompt)
            if len(prompts)==2:
                raise RuntimeError("test")
            if len(prompts)==3:
                return json.dumps({"approve":True,"feedback":"通过"})
            return json.dumps({"blocks":[dict(start_hhmm="10:00",end_hhmm="11:00",poi_id="home",activity="写贺卡")]})
        def run(review):
            return asyncio.run(e.plan_for_date(["test"],weather.date,llm_fn=llm,run_autonomy=False,
                                progress=lambda *_:None,prepare_images=False,review_only=review))
        with patch.object(e,"refresh_weather",new=AsyncMock(return_value=weather)),patch.object(e,"_fetch_emotion_mood_hint",return_value={}):
            self.assertEqual("审阅",run(False)["issues"]["test"]["stage"])
            self.assertTrue(e.storage.load_plan("test",weather.date).review_feedback.startswith("待审"))
            self.assertEqual({},run(True)["issues"])
            plan=e.storage.load_plan("test",weather.date)
            self.assertTrue(plan.locked)
            self.assertEqual("通过",plan.review_feedback)
            self.assertEqual(3,len(prompts))
            for prompt in prompts:
                self.assertIn("小禾",prompt)
                self.assertNotIn("闰日限定",prompt)


class StatutoryHolidayDayOffTests(unittest.TestCase):
    def test_statutory_holiday_ranges_and_work_shift_day_off(self):
        from core.city_calendar import is_statutory_holiday, statutory_holiday_for
        from core.models import CharacterProfile, DailyPlan
        from core.planner import schedule_work_shift

        # 2026: 元旦(01-01~03), 春节(02-16除夕~02-23初七), 清明(04-04~06), 劳动节(05-01~05), 端午(06-19~21), 中秋(09-25~27), 国庆(10-01~07)
        for day, expected in [
            ("2026-01-01", "元旦假期"),
            ("2026-02-16", "春节假期"),
            ("2026-02-23", "春节假期"),
            ("2026-04-06", "清明假期"),
            ("2026-05-01", "劳动节假期"),
            ("2026-05-05", "劳动节假期"),
            ("2026-06-19", "端午假期"),
            ("2026-09-25", "中秋假期"),
            ("2026-10-01", "国庆假期"),
            ("2026-10-07", "国庆假期"),
        ]:
            info = statutory_holiday_for(day)
            self.assertIsNotNone(info, day)
            self.assertIn(expected, info["name"])
            self.assertTrue(is_statutory_holiday(day))

        # 普通工作日与非放假节日（如圣诞节 2026-12-25 周五）照常上班
        self.assertFalse(is_statutory_holiday("2026-12-25"))
        self.assertFalse(is_statutory_holiday("2026-02-24"))

        prof = CharacterProfile(character_id="hajimi", display_name="哈基米", persona_summary="软萌小猫", wake_hour=7, sleep_hour=23)
        # 国庆首日 2026-10-01 (周四) 默认放假不排班
        self.assertIsNone(schedule_work_shift(DailyPlan(character_id="hajimi", date="2026-10-01", weather_summary="晴", blocks=[]), prof, "bookseller", "Asia/Shanghai"))
        # 关闭 holiday_day_off 后照常排班
        self.assertIsNotNone(schedule_work_shift(DailyPlan(character_id="hajimi", date="2026-10-01", weather_summary="晴", blocks=[]), prof, "bookseller", "Asia/Shanghai", holiday_day_off=False))
        # 非放假节日 2026-12-25 (周五) 照常排班
        self.assertIsNotNone(schedule_work_shift(DailyPlan(character_id="hajimi", date="2026-12-25", weather_summary="晴", blocks=[]), prof, "bookseller", "Asia/Shanghai"))
