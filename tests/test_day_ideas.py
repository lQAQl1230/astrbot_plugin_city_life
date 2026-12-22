import unittest
from datetime import timedelta
from unittest.mock import patch
from types import SimpleNamespace
from core import day_ideas as ideas, shelf
from core.digital import device
from core.models import PlanBlock,DailyPlan
import test_web_reading as fixture


class Ideas(unittest.TestCase):
    make=fixture.Reading.make
    plan=fixture.Reading.plan
    call=fixture.Reading.call
    wait=fixture.Reading.wait

    def setUp(self):
        fixture.Reading.setUp(self)
        self.addCleanup(self.e.reader.shutdown)
        self.call("enable")
        self.e.ensure_default_city_map()
        self.store=self.e.storage
        self.key="digital:v1:a"
        self.t=self.now+timedelta(days=1,hours=-5)
        self.day=self.t.date().isoformat()
        self.e.social_cid="a"
        st=self.store.get_setting(self.key)
        st.update(article=dict(at=self.now.timestamp(),page="mars",title="private",excerpt="secret text"))
        self.store.set_setting(self.key,st)
        self.id=self.call("save_web")["shelf"]["items"][0]["id"]
        self.blocks=[self.block(),self.block(2)]
        self.save()

    def block(self,i=0,**kw):
        start=self.t+timedelta(hours=i)
        return PlanBlock(str(i),start.isoformat(),(start+timedelta(minutes=30)).isoformat(),
                         "home","家",True,"自由放松",**kw)

    def save(self):
        self.plan_obj=DailyPlan("a",self.day,"晴",blocks=self.blocks)
        self.store.save_plan(self.plan_obj)

    def hints(self,now=None,cid="a"):
        rows=[b.to_dict() for b in self.blocks]
        ideas.annotate(self.e,cid,now or self.now,[(self.plan_obj,rows)])
        return [b["interest_idea"] for b in rows if "interest_idea" in b]

    def test_opt_in_isolation_and_no_leaks(self):
        self.assertFalse(self.hints())
        self.call("ideas_on")
        before=self.store.get_setting(self.key)
        self.assertEqual(self.hints(),[ideas.IDEAS["mars"]])
        self.assertFalse(self.hints(cid="b"))
        self.assertEqual(before,self.store.get_setting(self.key))
        self.assertNotIn("interest_idea",str(self.store.load_plan("a",self.day).to_dict()))
        msg=ideas.next_plan_hint(self.e,"a",self.now,self.day)
        self.assertTrue(msg)
        for value in ("private","secret","火星","wiki"):
            self.assertNotIn(value,msg)
        self.assertFalse(ideas.next_plan_hint(self.e,"a",self.now,self.now.date().isoformat()))
        self.call("ideas_off")
        self.assertFalse(self.hints())

    def test_cancel_clear_rest(self):
        self.call("ideas_on")
        for action in ("rest_topic","resume_topic"):
            device(self.e,"a",self.now,action,topic="mars")
            self.assertEqual(bool(self.hints()),action=="resume_topic")
        self.call("disable")
        self.assertFalse(self.hints())
        self.call("enable")
        self.assertTrue(self.hints())
        device(self.e,"a",self.now,"unsave",topic=self.id)
        self.assertFalse(self.hints())
        self.call("forget")
        self.assertFalse(self.hints())

    def test_local_use_and_restart(self):
        self.call("ideas_on")
        with patch("core.reading.fetch") as fetch:
            outcome=device(self.e,"a",self.t,"tick")
            self.assertIn(ideas.IDEAS["mars"],outcome["status"])
            self.assertEqual(outcome["attempts"],0)
            self.assertFalse(self.hints(self.t))
            self.assertFalse(fetch.called)
        self.e.digital_session="new"
        self.blocks=self.blocks[1:]
        self.save()
        self.assertFalse(self.hints(self.t+timedelta(hours=1)))
        self.assertNotIn("兴趣小休",device(self.e,"a",self.t+timedelta(hours=2),"tick")["status"])

    def test_schedule(self):
        self.call("ideas_on")
        for k,v in (("job_id","work"),("trip_id","trip"),("meetup_id","meet"),("is_highlight",True),
                    ("travel_minutes",10),("activity_cost",20),("status","cancelled"),("block_kind","work"),
                    ("activity","健康休息"),("activity","晚餐后放松"),("poi_id","outside")):
            b=self.block()
            setattr(b,k,v)
            self.blocks=[b]
            self.save()
            self.assertFalse(self.hints(),k)
        self.blocks=[self.block(),self.block(job_id="work")]
        self.save()
        self.assertFalse(self.hints())
        self.blocks=[self.block()]
        self.blocks[0].poi_id="custom-home"
        self.save()
        with patch.object(self.store,"load_city_map",return_value=SimpleNamespace(
                pois=[SimpleNamespace(category="home",poi_id="custom-home")])):
            self.assertTrue(self.hints())

    def test_expiry_and_revisit(self):
        self.call("ideas_on")
        self.blocks=[self.block(5)]
        self.save()
        self.assertFalse(self.hints())
        st=self.store.get_setting(self.key)
        st["shelf"][0]["at"]-=3*shelf.DAY
        st["shelf"][0]["returns"]=[self.now.timestamp()+120]
        self.store.set_setting(self.key,st)
        self.assertFalse(self.hints())
        self.assertTrue(self.hints(self.now+timedelta(minutes=3)))

    def test_explicit_source_and_explore(self):
        self.call("ideas_on")
        self.call("online")
        device(self.e,"a",self.now,"topic",topic="explore")
        with patch("core.reading.fetch",return_value=dict(title="mock",excerpt="ok")) as f, patch(
                "core.reading.now_in_tz",return_value=self.t):
            device(self.e,"a",self.t,"tick")
            self.wait()
            self.assertEqual(f.call_count,1)
            self.assertIn("find-mars",str(f.call_args))
            result=device(self.e,"a",self.t)
            self.assertEqual(result["attempts"],1)
            self.assertIn("昨天",result["article"]["why"])

    def test_off_switches(self):
        self.call("ideas_on")
        self.e.social_autonomy_enabled=False
        self.assertFalse(self.hints())
        self.e.social_autonomy_enabled=True
        self.e.update_panel_settings({"enable_ai_autonomy":False})
        self.assertFalse(self.hints())
        self.assertFalse(device(self.e,"a",self.t,"tick")["active"])

    def test_explicit_source_is_respected(self):
        self.call("ideas_on")
        self.call("online")
        device(self.e,"a",self.now,"topic",topic="moon")
        with patch("core.reading.fetch",return_value=dict(title="mock",excerpt="ok")) as f, patch(
                "core.reading.now_in_tz",return_value=self.t):
            device(self.e,"a",self.t,"tick")
            self.wait()
            self.assertEqual(f.call_args.args[0],"moon")
            self.assertEqual(f.call_count,1)

    def test_rank_once(self):
        weights={"cat":1,"art":1,"music":float("nan"),"book":5}
        allowed=["music","art","cat","book"]
        self.assertEqual(ideas.pick_topic(weights,allowed,{"art","cat","music"}),"art")
        self.assertIsNone(ideas.pick_topic(weights,allowed,{"music"}))
        self.assertIsNone(ideas.pick_topic(weights,[],{"art"}))

    def test_shared_four(self):
        from core.local_peers import _peer_view
        from copy import deepcopy
        self.call("ideas_on")
        for cid,topic in zip(["a","b","c","d"],["mars","cat","book","music"]):
            self.e.get_or_create_profile(cid)
            if cid!="a":
                view=_peer_view(self.e,cid)
                view.social_cid=cid
                view.daily_enabled=view.social_autonomy_enabled=True
            state=self.store.get_setting(self.key)
            state["shelf"][0]["topic"]=topic
            self.store.set_setting("digital:v1:"+cid,state)
            plan=deepcopy(self.plan_obj)
            plan.character_id=cid
            rows=plan.to_dict()["blocks"]
            ideas.annotate(self.e,cid,self.now,[(plan,rows)])
            self.assertEqual(rows[0]["interest_idea"],ideas.IDEAS[topic])
            self.assertNotIn("interest_idea",rows[1])

    def test_arrival_before_free_time(self):
        self.call("ideas_on")
        self.blocks=[self.block(-1,job_id="office"),self.block(travel_minutes=18)]
        self.save()
        self.assertEqual(self.hints(),[ideas.IDEAS["mars"]])
        self.blocks[1].travel_minutes=40
        self.assertFalse(self.hints())
