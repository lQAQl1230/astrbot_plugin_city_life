import asyncio
import json
import random
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from core import funds, daily_life
from core.engine import CityLifeEngine
from core.models import DailyPlan, PlanBlock
from core.career_travel import BankLoan
from core.autonomous_lifestyle import shopping


class TestFunds(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.e = CityLifeEngine(tmp.name, enable_desktop_toast=False)
        self.e.daily_enabled = True
        self.e._fetch_emotion_mood_hint = lambda *a: {}
        self.e._push_emotion_life_event = lambda *a, **k: None
        self.db = self.e.storage
        self.cid = "new-friend"
        self.e.get_or_create_profile(self.cid)
        self.now = datetime.fromisoformat("2026-12-19T10:00:00+08:00")
        self.db.transact(self.cid,2000,"test","initial")

    def state(self):
        return self.db.get_setting("daily_life:"+self.cid,{})
    
    def decide(self, **prefs):
        return funds.decision(self.e,self.cid,self.now,dict(action="none",savings=prefs))

    def tick(self, hour=0):
        with patch("core.mind_link.prepare",return_value=None):
            return daily_life.tick(self.e,self.cid,self.now+timedelta(hours=hour))

    def count(self,kind):
        with self.db._connect() as db:
            return db.execute("SELECT COUNT(*) FROM ledger_entries WHERE character_id=? AND kind=?",
                              (self.cid,kind)).fetchone()[0]

    def test_integer_invariants(self):
        rng = random.Random(300)
        for _ in range(5000):
            goals = {k:dict(price=rng.randrange(20000)/100,saved=rng.randrange(20000)/100,
                            weight=rng.randrange(11)) for k in funds.KEYS}
            total = rng.randrange(60000)
            result = funds.allocate(total/100,goals)
            self.assertLessEqual(sum(round(v*100) for v in result.values()),total)
            for k,v in result.items():
                self.assertTrue(0<=v<=goals[k]["price"])
        self.assertEqual(funds.allocate(.01,dict(goods=dict(price=5,saved=4)))["goods"],.01)
        self.assertFalse(sum(funds.allocate(100,dict(goods=dict(price=10,weight=0))).values()))

    def test_migration_and_wait(self):
        old = {"choices":{"wish":{"name":"自行车","price":1}}}
        self.db.set_setting("daily_life:"+self.cid,old)
        panel = daily_life.snapshot(self.e,self.cid,self.now)
        self.assertEqual(panel["wish"],{"name":"自行车","price":280})
        self.assertEqual(self.state(),old)
        self.decide(buy="wait",focus="travel",goods="伪造商品",price=1)
        self.tick()
        self.assertEqual(self.state()["choices"]["funds"]["goods"]["name"],"自行车")
        self.assertEqual(self.count("purchase")+self.count("wardrobe"),0)
        self.assertEqual(self.db.get_setting("daily_life:other",{}),{})

    def test_wardrobe_once_late_night(self):
        self.now=self.now.replace(hour=23)
        self.decide(outfit="防水冲锋衣",buy="outfit")
        self.tick(9)
        self.tick(9)
        self.tick(10)
        self.assertEqual(self.count("wardrobe"),1)
        with self.db._connect() as db:
            self.assertTrue(db.execute("SELECT 1 FROM character_wardrobe WHERE item_id='rain_shell' AND character_id=?",(self.cid,)).fetchone())
        self.assertNotIn("防水冲锋衣",funds.decision(self.e,self.cid,self.now)["candidates"]["outfit"])

    def test_purchase_rollback(self):
        self.decide(outfit="防水冲锋衣",buy="outfit")
        with patch("core.wardrobe.acquire_wardrobe_item",side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.tick()
        self.assertFalse(self.count("wardrobe"))
        self.tick()
        self.assertEqual(self.count("wardrobe"),1)

    def test_no_spending_protected_funds(self):
        self.db.transact(self.cid,-1400,"test","reduce")
        self.decide(travel="杭州",goods="游戏机",buy="goods")
        self.tick()
        self.assertEqual(self.count("purchase"),0)
        with self.db._connect(immediate=True) as db:
            self.assertIsNone(shopping(db,self.db,None,self.cid,self.now,"温柔",{"starred":True,"name":"测试小店"},roll=lambda *a:0))
        self.assertEqual(self.count("shop"),0)

    def trip(self):
        with patch("core.career_travel._destination_weather",return_value="晴"):
            return self.e.execute_life_action(self.cid,"start_travel",
                dict(destination_name="杭州",mode="train",visit_days=1),autonomous=True,now=self.now)

    def test_blocked_loan(self):
        self.decide(travel="杭州",buy="goods")
        self.db.save_bank_loan(self.cid,BankLoan(debt=50))
        self.tick()
        with self.assertRaises(ValueError):
            self.trip()
        self.assertFalse(self.count("purchase")+self.count("travel_fare"))

    def test_blocked_schedule(self):
        self.decide(travel="杭州")
        self.existing_plan("work")
        with self.assertRaises(ValueError):
            self.trip()
        self.assertFalse(self.count("travel_fare"))
        self.assertEqual(self.state()["choices"]["funds"]["travel"]["saved"],520)

    def existing_plan(self,kind):
        block=PlanBlock("existing",self.now.isoformat(),(self.now+timedelta(hours=1)).isoformat(),
                        "home","小窝",True,"日常",mood="开心",block_kind=kind)
        self.db.save_plan(DailyPlan(self.cid,self.now.date().isoformat(),"晴",blocks=[block]))

    def test_existing_script_and_booking(self):
        self.existing_plan("free")
        self.decide(travel="杭州")
        prompts=[]
        async def decide(prompt):
            prompts.append(prompt)
            return json.dumps(dict(action="start_travel",destination_name="杭州",mode="train",visit_days=1))
        with patch("core.career_travel._destination_weather",return_value="晴"):
            result=asyncio.run(self.e.run_autonomous_life_tick(self.cid,decide,self.now))
            self.assertTrue(result.get("acted"),result)
            asyncio.run(self.e.run_autonomous_life_tick(self.cid,decide,self.now))
        self.assertEqual(len(prompts),1)
        self.assertIn("开心",prompts[0])
        self.assertEqual(self.count("travel_fare"),1)
        self.assertNotIn("travel",self.state()["choices"]["funds"])
        self.assertEqual(len(self.db.list_travel_trips(self.cid)),1)
        self.assertEqual(self.db.get_economy(self.cid)["wallet"]["balance"],1580)

    def test_disabled(self):
        self.decide(buy="goods")
        self.e.update_panel_settings({"enable_ai_autonomy":False})
        self.tick()
        self.assertFalse(self.count("purchase"))

    def test_invalid_selection_not_charged(self):
        self.decide(goods="不存在的物品",buy="goods")
        self.tick()
        self.assertEqual(self.count("purchase"),0)

    def test_change_priority_and_preserve_cash(self):
        self.db.transact(self.cid,-1650,"test","reduce")
        a=self.decide(focus="outfit",travel="杭州",goods="自行车",outfit="防水冲锋衣")
        b=self.decide(focus="travel",rebalance=True)
        self.assertGreater(b["rows"][0]["saved"],a["rows"][0]["saved"])
        self.assertEqual(self.db.get_economy(self.cid)["wallet"]["balance"],450)
        with self.assertRaises(ValueError):
            self.e.execute_life_action(self.cid,"attempt_dream",dict(stake=200),autonomous=True,now=self.now)

    def test_ticket_cannot_use_other_savings(self):
        self.db.transact(self.cid,-1350,"test","reduce")
        self.decide(travel="杭州",goods="小电驴",focus="goods")
        with self.assertRaises(ValueError):
            self.trip()
        self.assertFalse(self.count("travel_fare"))
