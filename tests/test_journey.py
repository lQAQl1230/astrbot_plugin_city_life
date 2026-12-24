import asyncio
import json
import unittest
from dataclasses import replace
from core.models import DailyPlan, PlanBlock, SharedMeetup
from datetime import datetime, timedelta
from unittest.mock import patch
import test_funds
import test_pocket_ai
from core import journey, invites, pocket, pocket_threads, pocket_ai, funds, trip_desk


class Journeys(unittest.TestCase):
    def setUp(self):
        f=self.f=test_funds.TestFunds()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.e,self.now,self.db=f.e,f.now,f.db
        for cid in ("a","b","c"):
            self.e.get_or_create_profile(cid)
            self.db.set_setting("digital:v1:"+cid,dict(enabled=True,online=True,mail_mode=True,auto_mail=True,multi_chat=True))
        funds.decision(self.e,"a",self.now,dict(action="none",savings=dict(travel="杭州")))

    def send(self,cid,command,now=None):
        now=now or self.now
        peer="b" if cid=="a" else "a"
        day=str(now.date())
        with self.db._connect(immediate=True) as db:
            state=invites.load(db,cid)
            reply=pocket_threads.turn(pocket.view(db,cid)["messages"],cid,peer,day,now.timestamp(),True)
            ok=journey.deliver(db,cid,state,peer,day,int(now.timestamp()),reply,command)
            if ok:
                invites.save(db,cid,state)
            return ok

    def view(self,cid="a",now=None,trips=()):
        with self.db._connect() as db:
            return journey.view(db,cid,now or self.now,trips)

    def test_accept_is_not_travel(self):
        self.assertTrue(self.send("a","约旅行"))
        self.assertFalse(self.send("a","接受约定"))
        self.assertEqual(self.view()[0]["status"],"pending")
        self.assertTrue(self.send("b","接受约定"))
        self.assertEqual(self.view(),self.view("b"))
        self.assertEqual(self.view()[0]["status"],"accepted")
        self.assertEqual(self.view("c"),[])
        with self.db._connect() as db:
            self.assertFalse(pocket._load(db).get("shared"))
            self.assertEqual(len(pocket.view(db,"b")["messages"]),2)
        self.assertFalse(self.db.list_travel_trips("a"))

    def test_plan_id_and_fulfillment_survive_trip_window(self):
        self.send("a","约旅行")
        self.send("b","接受约定")
        with self.db._connect(immediate=True) as db:
            card=journey.records(db)[0]
            self.assertRegex(card["plan_id"],r"^plan:\d{4}-\d{2}-\d{2}:\d+$")
            trip=dict(trip_id="t1",destination_name="杭州",participants=["a","b"],
                      departure_at=self.now.isoformat(),completed_at=self.now.isoformat(),status="completed")
            self.assertEqual(journey.sync(db,card,[trip],stamp=self.now.timestamp()),"done")
            journey.save_records(db,[card])
            self.assertEqual(journey.view(db,"a",self.now,[]) [0]["status"],"done")
            self.assertEqual(len(pocket._load(db)["shared"]["a"]),1)

    def test_single_participant_is_partial_without_shared_memory(self):
        self.send("a","约旅行")
        self.send("b","接受约定")
        with self.db._connect(immediate=True) as db:
            card=journey.records(db)[0]
            trip=dict(trip_id="t2",destination_name="杭州",participants=["a"],
                      departure_at=self.now.isoformat(),status="visiting")
            self.assertEqual(journey.sync(db,card,[trip],stamp=self.now.timestamp()),"partial")
            self.assertEqual(card["fulfillment"]["reason"],"仅单方成行")
            self.assertFalse(pocket._load(db).get("shared"))

    def test_shared_window_and_conflict(self):
        slot=trip_desk.shared_window(self.e,"a","b",self.now,duration_hours=2)
        self.assertIsNotNone(slot)
        self.assertGreaterEqual(slot["end"],slot["start"])
        with patch("core.trip_desk.calendar",side_effect=lambda engine,cid,profile,now:
                   [(now+timedelta(days=1),now+timedelta(days=8))] if cid=="a" else []):
            self.assertIsNone(trip_desk.shared_window(self.e,"a","b",self.now,duration_hours=2))

    def test_proof(self):
        self.send("a","约旅行")
        self.send("b","接受约定")
        trip=dict(destination_name="杭州",participants=["a"],departure_at=self.now.isoformat(),status="completed")
        self.assertEqual(self.view(trips=[trip])[0]["status"],"accepted")
        trip["participants"].append("b")
        self.assertEqual(self.view(trips=[trip])[0]["status"],"done")
        trip["status"]="visiting"
        self.assertEqual(self.view(trips=[trip])[0]["status"],"underway")
        trip["departure_at"]=(self.now-timedelta(days=1)).isoformat()
        self.assertEqual(self.view(trips=[trip])[0]["status"],"accepted")

    def test_expiry(self):
        self.send("a","约饭")
        tomorrow=self.now+timedelta(days=1)
        self.assertFalse(self.send("b","接受约定",tomorrow))
        self.assertEqual(self.view(now=tomorrow)[0]["status"],"expired")
        self.assertEqual(self.view()[0]["status"],"pending")

    def test_decline_and_replay(self):
        self.assertTrue(self.send("a","约逛街"))
        self.assertFalse(self.send("a","约逛街"))
        self.assertTrue(self.send("b","婉拒约定"))
        self.assertEqual(self.view()[0]["status"],"declined")
        self.assertFalse(self.send("b","接受约定"))

    def test_cancel(self):
        self.send("a","约饭")
        self.send("b","接受约定")
        self.assertTrue(self.send("a","取消约定",self.now+timedelta(minutes=16)))
        self.assertEqual(self.view()[0]["status"],"cancelled")

    def test_disabled(self):
        self.db.set_setting("digital:v1:b",{})
        self.assertFalse(self.send("a","约饭"))
        self.assertEqual(self.view(),[])

    def tick(self,kind,action="start_travel"):
        f=self.f
        f.existing_plan(kind)
        f.decide(travel="杭州")
        async def choose(prompt):
            self.assertIn("possible_start",prompt)
            return json.dumps(dict(action=action,destination_name="杭州",mode="train",visit_days=1))
        with patch("core.career_travel._destination_weather",return_value="晴"):
            asyncio.run(self.e.run_autonomous_life_tick(f.cid,choose,self.now))
            asyncio.run(self.e.run_autonomous_life_tick(f.cid,choose,self.now))
        rows=self.e.get_career_panel_state(f.cid,self.now)["journeys"]
        self.assertEqual(len(rows),1)
        return rows[0]

    def test_work(self):
        row=self.tick("work")
        self.assertEqual(row["reason"],"工作或约定冲突")
        self.assertGreater(row["fare"],0)
        self.assertEqual(self.f.count("travel_fare"),0)

    def test_book(self):
        row=self.tick("free")
        self.assertEqual(row["reason"],"已订票")
        self.assertEqual(self.f.count("travel_fare"),1)

    def test_skip(self):
        row=self.tick("free","none")
        self.assertEqual(row["reason"],"本轮未选出行")
        self.assertNotIn("fare",row)

    def test_limit(self):
        with self.db._connect(immediate=True) as db:
            for i in range(20):
                journey.log(db,"a",dict(date=str(i)))
        self.assertEqual(len(self.db.get_setting("journey:1:a")),14)

    def test_virtual_chat_path(self):
        f=test_pocket_ai.SmartPocket()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.e.leisure_ai_ids.add("b")
        f.other("online")
        f.other("auto_mail",True)
        for call in [f.other,f.set]:
            call("multi_chat",True)
        f.ask.return_value=json.dumps(dict(activity="rest",mail=dict(to="P1",text="约饭")))
        f.call("tick")
        f.ask.assert_called_once()
        self.assertIn("双人约定",f.ask.call_args.args[1])
        self.assertEqual(f.other()["pocket"]["unread"],1)
        f.ask.return_value=json.dumps(dict(activity="rest",mail=dict(to="P1",text="接受约定")))
        f.other("tick")
        self.assertEqual(f.ask.call_count,2)
        with f.e.storage._connect() as db:
            self.assertEqual(journey.records(db)[0]["status"],"accepted")
            self.assertEqual(len(pocket.view(db,"a")["messages"]),2)

    def accept(self, command="约旅行"):
        self.assertTrue(self.send("a", command))
        self.assertTrue(self.send("b", "接受约定"))
        return self.db.get_setting(journey.KEY)[0]

    def shared(self):
        with self.db._connect() as conn:
            return pocket._load(conn).get("shared", {})

    def test_legacy_readonly_preview_and_rolloff(self):
        card = self.accept()
        del card["plan_id"], card["fulfillment"]
        trip = dict(trip_id="old", destination_name="杭州", participants=["a", "b"],
                    departure_at=self.now.isoformat(), status="completed")
        self.db.set_setting(journey.KEY, [card])
        with self.db._connect() as conn:
            conn.execute("PRAGMA query_only=ON")
            row = journey.view(conn, "b", self.now, [trip], engine=self.e)[0]
            self.assertEqual((row["plan_id"], row["status"]), (card["id"], "done"))
        self.assertFalse(self.shared())
        late = self.now + timedelta(days=30)
        for status in ("underway", "partial", "done"):
            card["fulfillment"] = dict(outcome=status, ref_id="old")
            self.db.set_setting(journey.KEY, [card])
            self.assertEqual(self.view(now=late, trips=None)[0]["status"], status)
            self.assertEqual(self.e.get_career_panel_state("b",late)["pair_plans"][0]["status"], status)
            self.assertEqual(self.view("c",late), [])

    def test_bound_trip_exit_and_unrelated_replay(self):
        card = self.accept()
        trip = dict(trip_id="bound", destination_name="杭州", participants=["a", "b"],
                    departure_at=self.now.isoformat(), status="traveling")
        with self.db._connect(immediate=True) as conn:
            def sync(event):
                return journey.sync(conn, card, [event], stamp=self.now.timestamp())
            for status in ("paid", "booked", "arrived", "done", "attended"):
                self.assertEqual(sync(dict(trip, status=status)), "accepted")
            self.assertEqual(sync(dict(trip, plan_id="other")), "accepted")
            self.assertEqual(sync(dict(trip, departure_at=(self.now+timedelta(hours=1)).isoformat())), "accepted")
            self.assertEqual(sync(trip), "underway")
            self.assertEqual(sync(dict(trip, trip_id="other", status="completed")), "underway")
            saved = dict(card)
            for event in (dict(trip, status="cancelled"), dict(trip, participants=["a"]),
                          dict(trip, actual_participants=["b"], status="completed")):
                card = dict(saved)
                self.assertEqual(sync(event), "partial")
                self.assertEqual(sync(dict(trip, status="completed")), "partial")
        self.assertFalse(self.shared())

    def test_engine_restart_rolloff_and_replay(self):
        card = self.accept()
        for cid in ("a","b"):
            self.db.transact(cid, 2000, "test", "fund-"+cid)
        trip = self.e.start_travel("a", "hangzhou", "train", companions=["b"],
                                   now=self.now, emit_emotion=False)
        self.assertEqual(self.view()[0]["status"], "underway")
        self.assertFalse(self.shared())
        original = self.db.load_travel_trip(trip["trip_id"])
        for i in range(11):
            self.db.save_travel_trip(replace(original, trip_id=f"later{i}",
                **{key: (datetime.fromisoformat(getattr(original,key))+timedelta(days=i+4)).isoformat()
                   for key in ("departure_at","arrival_at","return_at","completed_at")}))
        late = self.now+timedelta(days=30)
        with patch.object(journey, "save_records", side_effect=RuntimeError("rollback")):
            self.assertEqual(self.e.get_career_panel_state("b",late)["pair_plans"][0]["status"], "underway")
        self.assertFalse(self.shared())
        restarted = type(self.e)(self.e.data_dir, enable_desktop_toast=False)
        for cid in ("b","a","b"):
            state = restarted.get_career_panel_state(cid,late)
            proof = state["pair_plans"][0]["fulfillment"]
            self.assertEqual((proof["outcome"], proof["ref_id"]), ("done", trip["trip_id"]))
        self.db.delete_travel_trip(trip["trip_id"])
        self.assertEqual(restarted.get_career_panel_state("a",late)["pair_plans"][0]["status"], "done")
        for cid in ("a","b"):
            self.assertEqual([m["id"] for m in self.shared()[cid]], [card["plan_id"]])
        self.assertFalse(restarted.get_career_panel_state("c",late)["pair_plans"])

    def test_booking_failure_and_sync_retry(self):
        self.accept()
        with self.assertRaises(ValueError):
            self.e.start_travel("a","hangzhou","train",now=self.now,emit_emotion=False)
        self.assertEqual(self.view()[0]["status"], "accepted")
        self.db.transact("a", 2000, "test", "fund")
        with patch.object(journey,"save_records",side_effect=RuntimeError("rollback")):
            self.e.start_travel("a","hangzhou","train",now=self.now,emit_emotion=False)
        self.assertEqual(len(self.db.list_travel_trips("a")),1)
        self.assertEqual(self.e.get_career_panel_state("b",self.now)["pair_plans"][0]["status"],"partial")
        self.assertFalse(self.shared())

    def meetup_case(self, command, second):
        card = self.accept(command)
        day = str(self.now.date())
        start, end = self.now.isoformat(), (self.now+timedelta(hours=1)).isoformat()
        event = SharedMeetup("meet", day, start, end, "shop", "商场", ["a","b"], "a", command)
        late = self.now+timedelta(days=2)
        self.db.save_meetup(event)
        for cid, status in (("a","completed"), ("b",second)):
            block = PlanBlock(cid,start,end,"shop","商场",True,command,meetup_id="meet",status=status)
            self.db.save_plan(DailyPlan(cid,day,"",[block]))
        self.db.save_meetup(replace(event,participants=["a","c"]))
        self.assertEqual(self.e.get_career_panel_state("a",late)["pair_plans"][0]["status"],"expired")
        self.db.save_meetup(event)
        for cid in ("b","a"):
            row = self.e.get_career_panel_state(cid,late)["pair_plans"][0]
            self.assertEqual(row["fulfillment"]["ref_id"],"meet")
            if second == "completed":
                self.assertEqual(row["status"],"done")
                self.assertEqual([m["id"] for m in self.shared()[cid]],[card["plan_id"]])
            else:
                self.assertEqual(row["status"],"partial")
                self.assertFalse(self.shared())

    def test_dinner_meetup(self):
        self.meetup_case("约饭", "completed")

    def test_shopping_meetup(self):
        self.meetup_case("约逛街", "completed")

    def test_meetup_no_show(self):
        self.meetup_case("约饭", "cancelled")

    def test_shared_window_readonly_and_missing_peer(self):
        self.assertIsNone(trip_desk.shared_window(self.e,"a","unknown",self.now))
        self.assertIsNone(self.db.load_profile("unknown"))
        tomorrow = self.now + timedelta(days=1)
        before = self.db.get_wallet("a")
        with patch.object(self.db,"save_plan",side_effect=AssertionError), \
             patch.object(self.db,"book_travel_trip",side_effect=AssertionError):
            self.assertTrue(trip_desk.shared_window(self.e,"a","b",self.now))
            with patch.object(trip_desk,"calendar",side_effect=[
                    [(tomorrow.replace(hour=9),tomorrow)], [(tomorrow.replace(hour=12),tomorrow+timedelta(days=7))]]):
                slot = trip_desk.shared_window(self.e,"a","b",self.now)
                self.assertEqual(slot["start"],tomorrow.isoformat())
        self.assertEqual(self.db.get_wallet("a"),before)
