import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from core import funds, daily_life
from core.engine import CityLifeEngine


class LongGoal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.e = CityLifeEngine(self.root, enable_desktop_toast=False)
        self.e.daily_enabled = True
        self.e.get_or_create_profile("a")
        self.now = datetime.fromisoformat("2026-12-19T10:00:00+08:00")

    def read(self, day=0):
        return funds.decision(self.e,"a",self.now+timedelta(days=day))

    def write(self, day=0, **prefs):
        return funds.decision(self.e,"a",self.now+timedelta(days=day),
                              {"action":"none","savings":prefs})

    def start(self):
        return self.write(plan="start",focus="travel",travel="杭州",review_days=3,next_step="save")

    def test_week(self):
        for i,(kind,n,key,age) in enumerate([
                ("allowance",1000,"allowance:a:x",1),("allowance",20,"daily:a:x",2),
                ("meal",-10,"meal",3),("bank_borrow",50,"loan",4),("gig_wage",10,"gig",1),
                ("weekly_wage",960,"old",7),("allowance",10,"future",-1)]):
            self.e.storage.transact("a",n,kind,key,"private",at=(self.now-timedelta(days=age)).isoformat())
        self.e.storage.transact("b",50,"gig_wage","other",at=self.now.isoformat())
        self.assertEqual(self.read()["week"],dict(inflow=1080,outflow=10,gifts=1000,
                         wages=10,borrowed=50,net_without_gifts_or_loans=20))

    def test_restart(self):
        p=self.start()["priority"]
        self.assertIn("还差",p["reason"])
        self.assertEqual(p,self.write(plan="abandon")["priority"])
        self.e=CityLifeEngine(self.root,enable_desktop_toast=False)
        self.e.daily_enabled=True
        self.assertEqual(self.read(1)["priority"],p)
        self.assertTrue(self.read(3)["priority"]["due"])
        self.assertIn("杭州",daily_life.hint(self.e,"a",self.now))
        self.assertNotIn("priority",funds.decision(self.e,"b",self.now))

    def test_pause_resume(self):
        self.start()
        self.assertIsNone(self.write(1,plan="pause")["focus"])
        self.assertEqual(self.write(2,plan="continue")["focus"],"travel")
        self.assertEqual(self.write(3,plan="abandon")["priority"]["status"],"abandoned")
        self.assertEqual(self.write(4,plan="continue")["priority"]["status"],"abandoned")

    def test_invalid(self):
        self.assertNotIn("priority",self.write(plan="start",focus="travel",travel="假城市"))
        p=self.write(plan="start",focus="goods",next_step=["fake"],review_days=-1)["priority"]
        self.assertEqual(p["review"],"2026-12-20")
        self.assertEqual(p["step"],"consider")

    def test_model(self):
        prompts=[]
        async def decide(prompt):
            prompts.append(prompt)
            return json.dumps(dict(action="none",savings=dict(plan="start",focus="travel",travel="杭州")))
        with patch("core.career_travel._destination_weather",return_value="晴"):
            for _ in range(2):
                asyncio.run(self.e.run_autonomous_life_tick("a",decide,self.now))
        self.assertEqual(len(prompts),1)
        self.assertIn("net_without_gifts_or_loans",prompts[0])
        self.assertEqual(self.read()["priority"]["name"],"杭州")

    def test_simulated_month(self):
        db=self.e.storage
        for cid in ("a","b","c","d"):
            self.e.get_or_create_profile(cid)
            for day in range(30):
                now=self.now+timedelta(days=day)
                db.transact(cid,20,"allowance",f"daily:{cid}:{day}",at=now.isoformat())
                prefs=dict(plan="start" if day==0 else "continue",focus="travel",travel="杭州")
                info=funds.decision(self.e,cid,now,dict(action="none",savings=prefs))
                self.assertEqual(info["priority"]["since"],"2026-12-19")
                self.assertAlmostEqual(sum(r["saved"] for r in info["rows"])+info["free"]+info["reserve"],
                                       db.get_economy(cid)["wallet"]["balance"])
            self.assertEqual(len(db.get_economy(cid)["ledger_entries"]),30)
