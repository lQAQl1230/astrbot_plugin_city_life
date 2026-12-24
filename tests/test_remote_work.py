import unittest
from datetime import timedelta
from core import workplace
from core.career_travel import CareerState, JOB_CATALOG
from core.digital import device
from core.models import DailyPlan, PlanBlock
from core.refresh_today import preserve
from core.transit import compute_transit_state
import test_pc_games as games


class Office(unittest.TestCase):
    make,call,plan=games.Gaming.make,games.Gaming.call,games.Gaming.plan

    def setUp(self):
        games.Gaming.setUp(self)
        self.now=(self.now+timedelta(days=2)).replace(hour=9)
        self.city=self.e.ensure_default_city_map()
        self.db=self.e.storage
        self.job()

    def job(self,k="programmer",cid="a"):
        self.db.save_career_state(cid,CareerState(job_id=k,job_selected=True))

    def mode(self,m="remote",k="programmer"):
        return device(self.e,"a",self.now,"work_mode",topic={"job":k,"mode":m})

    def generate(self,delta=0,cid="a",save=True):
        day=str((self.now+timedelta(days=delta)).date())
        plan=DailyPlan(cid,day,"晴")
        self.e._plan_commitments(plan,self.db.load_profile(cid),self.city)
        if save:
            self.db.save_plan(plan)
            return self.db.load_plan(cid,day)
        return plan

    def test_calendar(self):
        self.mode("hybrid")
        self.assertEqual([self.generate(i).blocks[0].remote_work for i in range(-1,4)],
                         [False,True,False,True,False])
        self.assertFalse(self.generate(4).blocks)

    def test_old_format(self):
        b=self.generate().blocks[0]
        self.assertFalse(b.remote_work)
        self.assertNotIn("remote_work",b.to_dict())
        self.assertNotIn("居家办公",b.activity)

    def test_unsupported(self):
        self.job("barista")
        with self.assertRaises(ValueError):
            self.mode(k="barista")
        self.assertFalse(self.generate().blocks[0].remote_work)

    def test_stale(self):
        for mode,job in (("holiday","programmer"),("remote","office")):
            with self.assertRaises(ValueError):
                self.mode(mode,job)

    def test_roles(self):
        self.mode()
        self.job(cid="b")
        self.assertFalse(self.generate(cid="b").blocks[0].remote_work)
        self.job("designer")
        self.assertFalse(self.generate().blocks[0].remote_work)
        self.job()
        self.assertTrue(self.generate().blocks[0].remote_work)

    def test_occupancy(self):
        self.mode()
        b=self.generate().blocks[0]
        self.assertTrue(self.call()["workplace"]["occupied"])
        device(self.e,"a",self.now,"pc_pick",topic="garden")
        self.assertFalse(self.call("tick")["active"])
        self.assertTrue(self.call("read",8*3600-1)["workplace"]["occupied"])
        self.assertFalse(self.call("read",8*3600)["workplace"]["occupied"])
        self.assertEqual(b.travel_cost,0)
        self.assertEqual(b.travel_minutes,0)
        self.assertEqual(b.block_kind,"work")

    def test_commute(self):
        self.mode()
        b=self.generate().blocks[0]
        home=next(p for p in self.city.pois if p.category=="home")
        self.assertEqual(b.poi_id,home.poi_id)
        prev=PlanBlock("before",(self.now-timedelta(hours=1)).isoformat(),
            (self.now-timedelta(minutes=15)).isoformat(),home.poi_id,home.name,True,"早餐")
        trans=compute_transit_state([prev,b],self.city,self.e.character_modes("a"),self.now-timedelta(minutes=8))
        self.assertFalse(trans and trans.in_transit)

    def test_refresh(self):
        self.mode()
        old=self.generate()
        self.mode("onsite")
        self.assertTrue(self.call()["workplace"]["occupied"])
        new=self.generate(save=False)
        preserve(self.e,old,new,self.now+timedelta(hours=1),self.city)
        self.assertEqual(new.blocks[0].to_dict(),old.blocks[0].to_dict())
        self.assertFalse(self.generate(1).blocks[0].remote_work)

    def test_cancelled(self):
        self.mode()
        p=self.generate()
        p.blocks[0].status="cancelled"
        self.db.save_plan(p)
        self.assertFalse(self.call()["workplace"]["occupied"])
        self.e._credit_work_blocks("a",p.date,self.now+timedelta(hours=9))
        self.assertEqual(self.db.load_career_state("a").worked_hours,0)

    def test_pay(self):
        self.mode()
        self.job(cid="b")
        paid=[]
        for cid in ("a","b"):
            p=self.generate(cid=cid)
            for h in (7,8,9):
                self.e._credit_work_blocks(cid,p.date,self.now+timedelta(hours=h))
                c=self.db.load_career_state(cid)
                self.assertEqual(c.worked_hours,0 if h==7 else 8)
            self.assertEqual(c.pending_weekly_wage,8*JOB_CATALOG["programmer"].hourly_rate)
            sunday=self.now+timedelta(days=5,hours=11)
            self.db.settle_career_week(cid,sunday,manual=True)
            amount=self.db.load_career_state(cid).last_weekly_wage
            self.assertGreater(amount,0)
            paid.append(amount)
        self.assertEqual(paid[0],paid[1])

