import json
import unittest
from unittest.mock import AsyncMock
from datetime import timedelta
import test_digital
from test_weekly_and_planner import make_profile,make_weather,make_city
from core.models import DailyPlan
from core.planner import generate_daily_plan, review_and_maybe_rewrite_plan
from core.free_time import parse_free,bounds
from core.digital import window,device

MARK={"start":"20:40","end":"21:00"}

def response(mark=MARK,activity="听歌后放空",**kw):
    obj=dict(start_hhmm='20:00',end_hhmm='21:00',activity=activity,poi_id='home',free_time=mark)
    obj.update(kw)
    return json.dumps({"blocks":[obj]},ensure_ascii=False)

class Generation(unittest.IsolatedAsyncioTestCase):
    async def generate(self,raw):
        provider=AsyncMock(return_value=raw)
        plan,w=await generate_daily_plan(make_profile(),make_city(),make_weather(),"2026-12-06",{},provider)
        self.assertIn('free_time',provider.call_args.args[0])
        self.assertEqual(len(plan.blocks),1)
        return plan

    async def test_roundtrip(self):
        plan=await self.generate(response())
        row=plan.to_dict()
        self.assertEqual(row['blocks'][0]['free_time'],MARK)
        self.assertEqual(DailyPlan.from_dict(row).to_dict(),row)
        f=AsyncMock(return_value='{"approve":true}')
        await review_and_maybe_rewrite_plan(plan,make_profile(),make_city(),make_weather(),{},f)
        self.assertIn("20:40",f.call_args.args[0])

    async def test_owner_context(self):
        from core.planner import apply_life_constraints
        plan=await self.generate(response())
        for hint in ["老板在工作学习，先不打扰，可以路过你那片或期待下班","老板有空，可以聊聊近况"]:
            apply_life_constraints(plan,make_city(),100,[],owner_status_at=lambda dt:dict(interaction_hint=hint))
            plan=DailyPlan.from_dict(plan.to_dict())
            self.assertEqual(plan.blocks[0].free_time,MARK)
            self.assertEqual(plan.blocks[0].base_activity(),"听歌后放空")
            self.assertTrue(plan.blocks[0].activity.endswith(hint))

    async def test_rewrite(self):
        plan=await self.generate(response())
        f=AsyncMock(side_effect=['{"approve":false,"feedback":"留出更多时间"}',response({"start":"20:30","end":"21:00"})])
        new,rewritten,_=await review_and_maybe_rewrite_plan(plan,make_profile(),make_city(),make_weather(),{},f)
        self.assertTrue(rewritten)
        self.assertEqual(new.blocks[0].free_time['start'],'20:30')

    async def test_protected(self):
        for activity in ('上班','通勤','见面邀约','做饭','洗漱','训练','就医','午休','工作会议','旅行'):
            plan=await self.generate(response(activity=activity))
            self.assertFalse(plan.blocks[0].free_time)
            self.assertEqual(plan.blocks[0].activity,activity)
        self.assertFalse((await self.generate(response(is_highlight=True))).blocks[0].free_time)

    async def test_malformed(self):
        for mark in [1,None,'12:00',{'start':'20:45'},['20:40','21:00'],dict(MARK,end='21:05')]:
            plan=await self.generate(response(mark))
            self.assertIsNone(plan.to_dict()['blocks'][0]['free_time'])
            self.assertEqual(plan.blocks[0].activity,'听歌后放空')

    def test_clock(self):
        self.assertEqual(parse_free(MARK,1200,1260),(1240,1260))
        for mark in [dict(MARK,start='20:56'),dict(MARK,start='20:60'),dict(MARK,start='２０:４０'),
                     dict(MARK,end='24:00'),dict(MARK,end='20:10'),dict(MARK,extra=1),
                     dict(MARK,start='06:55'),dict(MARK,end='23:01')]:
            self.assertIsNone(parse_free(mark,0,1440))

class Execution(unittest.TestCase):
    def setUp(self):
        f=test_digital.Offline()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.e=f.e
        self.now=f.now.replace(hour=20)
        f.now=self.now
        f.plan(activity='听歌后放空',free_time=dict(start='20:15',end='20:22'))
        self.plan=self.e.storage.load_plan('a',str(self.now.date()))
        self.b=self.plan.blocks[0]
    def at(self,m):
        return self.now+timedelta(minutes=m)
    def slot(self,m):
        return window(self.e,'a',self.at(m))[0]

    def test_partial(self):
        self.assertIsNone(self.slot(14))
        self.assertEqual(self.slot(15)['start'],int(self.at(15).timestamp()))
        self.assertEqual(self.slot(15)['end'],int(self.at(22).timestamp()))
        self.assertIsNone(self.slot(22))

    def test_end(self):
        device(self.e,'a',self.now,'enable')
        self.assertFalse(device(self.e,'a',self.at(10),'tick')['active'])
        self.assertEqual(device(self.e,'a',self.at(15),'tick')['remaining'],420)
        self.assertFalse(device(self.e,'a',self.at(22),'tick')['active'])

    def test_stale(self):
        self.b.activity="自由休息"
        self.e.storage.save_plan(self.plan)
        self.assertIsNone(self.slot(16))

    def test_retimed(self):
        self.b.start_at=self.at(1).isoformat()
        self.assertIsNone(bounds(self.b))

    def test_legacy(self):
        self.b.activity="自由休息"
        self.b.free_time=None
        self.e.storage.save_plan(self.plan)
        self.assertIsNotNone(self.slot(5))
        self.b.free_time={}
        self.e.storage.save_plan(self.plan)
        self.assertIsNone(self.slot(5))

    def test_overlap(self):
        from copy import deepcopy
        work=deepcopy(self.b)
        work.block_id='work'
        work.block_kind='work'
        work.start_at=self.at(18).isoformat()
        self.plan.blocks.append(work)
        self.e.storage.save_plan(self.plan)
        self.assertIsNone(self.slot(16))

    def test_meeting(self):
        self.b.meetup_id='meeting'
        self.e.storage.save_plan(self.plan)
        self.assertIsNone(self.slot(17))

