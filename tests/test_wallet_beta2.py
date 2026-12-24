import asyncio
import json
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch

import test_funds
from core import long_goal, daily_life, funds
from core.engine import CityLifeEngine


class WalletRegression(unittest.TestCase):
    def setUp(self):
        self.f = f = test_funds.TestFunds()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.db, self.cid = f.db, f.cid

    def plan(self, category, name):
        self.f.decide(plan="start", focus=category, review_days=1, **{category:name})
        self.f.now += timedelta(days=1)

    def test_conflicting_outfit(self):
        self.plan("outfit", "防水冲锋衣")
        info = self.f.decide(outfit="宽松连帽卫衣", buy="outfit")
        self.assertIn("不一致",info["purchase_hold"])
        self.assertFalse(any(row["kind"]=="wardrobe" for row in self.f.tick()))
        self.assertEqual(self.f.count("wardrobe"), 0)
        self.assertIn("purchase_hold",daily_life.snapshot(self.f.e,self.cid,self.f.now)["budget"])
        self.assertNotIn("purchase_hold",funds.decision(self.f.e,self.cid,self.f.now+timedelta(days=1)))

    def test_unknown_outfit(self):
        self.plan("outfit", "防水冲锋衣")
        self.f.decide(outfit="不存在的衣服", buy="outfit")
        self.f.tick()
        self.assertEqual(self.f.count("wardrobe"), 0)

    def test_conflicting_goods(self):
        self.plan("goods", "自行车")
        self.f.decide(goods="游戏机", buy="goods")
        self.f.tick()
        self.assertEqual(self.f.count("purchase"), 0)

    def test_autonomous_tick_cannot_replace_named_outfit(self):
        self.plan("outfit","防水冲锋衣")
        self.f.existing_plan("free")
        calls=[]
        async def decide(prompt):
            calls.append(prompt)
            return json.dumps(dict(action="none",savings=dict(outfit="宽松连帽卫衣", buy="outfit")))
        with patch("core.career_travel._destination_weather",return_value="晴"):
            asyncio.run(self.f.e.run_autonomous_life_tick(self.cid,decide,self.f.now))
            self.f.tick()
        self.assertEqual(len(calls),1)
        self.assertIn("purchase_hold",self.f.state()["choices"])
        self.assertEqual(self.f.count("wardrobe"),0)

    def test_valid_purchase_once(self):
        self.plan("outfit", "防水冲锋衣")
        self.f.decide(outfit="防水冲锋衣", buy="outfit")
        self.f.tick()
        self.f.tick()
        self.assertEqual(self.f.count("wardrobe"), 1)

    def test_change_of_price(self):
        self.f.decide(outfit="防水冲锋衣", buy="outfit")
        state = self.f.state()
        state["choices"]["intent"]["price"] += 1
        self.db.set_setting("daily_life:"+self.cid, state)
        self.f.tick()
        self.assertEqual(self.f.count("wardrobe"), 0)
        self.assertNotIn("intent",self.f.state()["choices"])
        self.assertIn("价格",self.f.state()["choices"]["purchase_hold"]["reason"])

    def test_paused_priority(self):
        self.plan("goods","自行车")
        self.f.decide(plan="pause",goods="自行车",buy="goods")
        with patch("core.emotion_growth_bridge.emit_item_or_wish_emotion") as emit:
            self.f.tick()
            self.assertFalse(emit.called)
        self.assertEqual(self.f.count("purchase"),0)

    def test_reselect_after_abandon(self):
        self.plan("outfit","防水冲锋衣")
        self.f.decide(plan="abandon",buy="outfit",outfit="防水冲锋衣")
        self.f.tick()
        self.assertEqual(self.f.count("wardrobe"),0)
        self.f.now += timedelta(days=1)
        self.f.decide(outfit="防水冲锋衣",buy="outfit")
        self.f.tick()
        self.assertEqual(self.f.count("wardrobe"),1)
        self.assertEqual(self.f.state()["choices"]["priority"]["status"],"bought")

    def test_switch_with_explicit_new_plan(self):
        self.plan("outfit","防水冲锋衣")
        self.f.decide(plan="start",focus="outfit",outfit="宽松连帽卫衣",buy="outfit")
        self.f.tick()
        charges = [r["amount"] for r in self.db.get_economy(self.cid)["ledger_entries"] if r["kind"]=="wardrobe"]
        self.assertEqual(charges,[-50])

    def test_restart_intent_and_committed_event(self):
        self.plan("goods","自行车")
        self.f.decide(buy="goods")
        with patch("core.emotion_growth_bridge.emit_item_or_wish_emotion") as emit:
            for n in range(2):
                self.f.e=CityLifeEngine(self.db.db_path.parent,enable_desktop_toast=False)
                self.f.e.daily_enabled=True
                self.f.e._fetch_emotion_mood_hint=lambda *a:{}
                self.f.e._push_emotion_life_event=lambda *a,**k:None
                self.f.tick(n)
            self.assertEqual(emit.call_count,1)
        self.assertEqual(self.f.count("purchase"),1)

    def test_mind_chooses_only_between_affordable_items(self):
        e = self.f.e
        self.db.set_setting("daily_life:"+self.cid, {"choices":{"fullness":40}})
        bridge = e.mind_bridge = Mock()
        bridge.prepare.return_value=([],True,lambda prefs,kind,options:options[::-1])
        e._fetch_emotion_mood_hint=lambda cid:dict(axes=dict(valence=55,energy=55,hurt=0,anger=0))
        with patch("core.daily_choices.FOODS",[("甲",10,40,set()),("乙",10,40,set())]):
            emitted=daily_life.tick(e,self.cid,self.f.now)
            e.get_structured_widget_state(self.cid,self.f.now)
            self.assertFalse(daily_life.tick(e,self.cid,self.f.now))
        self.assertEqual(bridge.record.call_count,1)
        who,day,op,kind,options,chosen,source=bridge.record.call_args.args
        self.assertEqual((who,kind,chosen,source),(self.cid,"food",options[1],"guided"))
        self.assertIn(op,[event["operation_key"] for event in emitted])
        self.assertEqual(self.f.count("meal"),1)

    def test_page_insert_and_role_isolation(self):
        for i in range(27):
            for who in [self.cid, "second"]:
                self.db.transact(who, 10, "test", f"deposit:{who}:{i}")
        full = self.db.get_economy(self.cid)["ledger_entries"]
        page = self.db.wallet_snapshot(self.cid, limit=12)
        self.assertEqual(len(page["ledger_entries"]), 12)
        seen = page["ledger_entries"]
        self.db.transact(self.cid, 20, "test", "late")
        while page["next_before"]:
            page = self.db.wallet_snapshot(self.cid, limit=12, before=page["next_before"])
            seen.extend(page["ledger_entries"])
        self.assertEqual(seen, full)
        self.assertGreater(self.db.wallet_snapshot(self.cid)["latest_id"], full[0]["id"])
        self.assertFalse(self.db.wallet_snapshot(self.cid)["ledger_entries"])

    def test_bounds(self):
        for kwargs in [dict(limit=-1), dict(limit=101), dict(before=0),dict(before=2**63)]:
            with self.assertRaises(ValueError):
                self.db.wallet_snapshot(self.cid, **kwargs)

    def test_state_light_read(self):
        self.plan("travel","杭州")
        with patch.object(self.db, "get_economy", side_effect=AssertionError("full read")), \
             patch.object(long_goal, "week", wraps=long_goal.week) as week:
            state = self.f.e.get_structured_widget_state(self.cid,self.f.now)
            self.assertEqual(week.call_count, 1)
            self.assertEqual(state["ledger_latest_id"], self.db.wallet_snapshot(self.cid)["latest_id"])
            self.assertEqual(state["wallet"], self.db.get_wallet(self.cid))
