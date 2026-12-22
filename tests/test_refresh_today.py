import asyncio
import unittest
from unittest.mock import patch
from datetime import timedelta
import test_digital as fixture
from test_weekly_and_planner import make_weather
from core.models import DailyPlan, PlanBlock
from core.refresh_today import preserve


class Refresh(unittest.TestCase):
    make=fixture.Offline.make
    plan=fixture.Offline.plan
    call=fixture.Offline.call
    def setUp(self):
        fixture.Offline.setUp(self)
        self.addCleanup(self.e.reader.shutdown)
        self.day=self.now.date().isoformat()
        self.e.ensure_default_city_map()

    def at(self,minutes):
        return (self.now+timedelta(minutes=minutes)).isoformat()

    def block(self,key,start,end,**kw):
        return PlanBlock(key,self.at(start),self.at(end),"home","小窝",True,"安排"+key,**kw)

    def refresh(self,ids=("a",),elapsed=0,date=None):
        async def generate(**kw):
            return DailyPlan(kw["profile"].character_id,date or self.day,"晴",
                [self.block("x",-90,-5),self.block("one",-5,52),self.block("y",52,112)]),[]
        times=iter([self.now,self.now+timedelta(minutes=elapsed)])
        with patch("core.engine.now_in_tz",side_effect=lambda tz: next(times,self.now+timedelta(minutes=elapsed))),              patch.object(self.e,"refresh_weather",return_value=make_weather()),              patch.object(self.e,"_fetch_emotion_mood_hint",return_value={}),              patch("core.engine.generate_daily_plan",side_effect=generate),              patch.object(self.e.comfy,"invalidate_after") as invalidate:
            result=asyncio.run(self.e.plan_for_date(list(ids),date or self.day,prepare_images=False))
            self.cache=invalidate.call_args_list
        return result

    def test_active_device(self):
        self.call("enable")
        self.assertEqual(self.call("tick")["remaining"],600)
        before=self.e.storage.load_plan("a",self.day).blocks[0].to_dict()
        result=self.refresh()
        blocks=result["plans"]["a"]["blocks"]
        self.assertEqual(blocks[0],before)
        self.assertEqual(blocks[1]["start_at"],self.at(30))
        self.assertEqual(len({b["block_id"] for b in blocks}),len(blocks))
        self.assertEqual(self.cache[0].args[2],self.at(30))
        self.assertEqual(self.call("read",90)["remaining"],510)

    def test_during_generation(self):
        plan=self.e.storage.load_plan("a",self.day)
        plan.blocks.append(self.block("progress",30,63,activity_cost=13,meetup_id="joint"))
        plan.replan_count=2
        self.e.storage.save_plan(plan)
        result=self.refresh(("a","b"),30)
        self.assertEqual(result["plans"]["a"]["blocks"][:2],[b.to_dict() for b in plan.blocks])
        self.assertEqual(result["plans"]["a"]["replan_count"],2)
        self.assertEqual(result["preserved_until"]["a"],self.at(63))
        self.assertNotEqual(result["preserved_until"]["b"],self.at(63))

    def test_work_trip_and_past(self):
        old=DailyPlan("a",self.day,"晴",[self.block("past",-80,-10,status="completed"),
            self.block("shift",-10,20,block_kind="work",job_id="barista",status="active"),
            self.block("train",60,95,block_kind="travel",trip_id="trip")])
        self.e.storage.save_plan(old)
        for _ in range(2):
            blocks=self.refresh()["plans"]["a"]["blocks"]
            for b in old.blocks:self.assertIn(b.to_dict(),blocks)
            for a,b in zip(blocks,blocks[1:]):self.assertLessEqual(a["end_at"],b["start_at"])

    def test_gap(self):
        self.e.storage.save_plan(DailyPlan("a",self.day,"晴",[self.block("past",-60,-10)]))
        blocks=self.refresh()["plans"]["a"]["blocks"]
        self.assertEqual(blocks[0]["block_id"],"past")
        self.assertGreater(blocks[1]["start_at"],self.at(0))

    def test_transit(self):
        old=DailyPlan("a",self.day,"晴",[self.block("past",-60,-1),self.block("dest",10,25)])
        draft=DailyPlan("a",self.day,"晴",[self.block("new",5,40)])
        with patch("core.refresh_today.compute_transit_state") as transit:
            boundary,ids=preserve(self.e,old,draft,self.now,None)
        self.assertIn("dest",ids)
        self.assertEqual(boundary.isoformat(),self.at(25))

    def test_midnight(self):
        old=self.e.storage.load_plan("a",self.day).to_dict()
        with self.assertRaises(ValueError):self.refresh(elapsed=481)
        self.assertEqual(self.e.storage.load_plan("a",self.day).to_dict(),old)

    def test_tomorrow(self):
        result=self.refresh(date=(self.now+timedelta(days=1)).date().isoformat())
        self.assertEqual(result["preserved_until"],{})
        self.assertEqual(result["plans"]["a"]["blocks"][0]["block_id"],"x")

    def test_screening_keeps_token(self):
        import test_invites
        case=test_invites.Screening("test_once")
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.start()
        self.e=case.e
        self.refresh(("a","b"))
        case.finish(ranges=[[0,21]])
        self.assertEqual(case.card()["status"],"together")
        self.assertEqual(case.card("b")["seconds"],21)

    def test_empty_tail(self):
        old=DailyPlan("a",self.day,"晴",[self.block("current",-10,20),self.block("later",30,60)])
        draft=DailyPlan("a",self.day,"晴",[self.block("past",-50,-10)])
        preserve(self.e,old,draft,self.now,None)
        self.assertEqual(draft.blocks,old.blocks)
