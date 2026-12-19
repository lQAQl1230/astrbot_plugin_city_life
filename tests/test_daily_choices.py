"""执行：python -m unittest discover -s tests -p test_daily_choices.py。"""

import copy
import json
import unittest

from core.daily_choices import advance


def context(**changes):
    result = {
        "day": "2026-12-12",
        "hour": 8,
        "balance": 100.0,
        "mood": "neutral",
        "rain": False,
        "temp_swing": 0.0,
        "busy": False,
        "home": False,
        "sick": False,
        "care": False,
        "health_enabled": True,
        "seed": "角色甲",
    }
    result.update(changes)
    return result


def meals(events):
    return [event for event in events if event["kind"] == "meal"]


def purchases(events):
    return [event for event in events if event["kind"] == "purchase"]


class DailyChoicesTests(unittest.TestCase):
    def test_schema_json_and_reproducibility(self):
        first, second = {}, {}
        events = advance(first, context())
        self.assertEqual(events, advance(second, context()))
        self.assertEqual(first, second)
        self.assertEqual(json.loads(json.dumps(first)), first)
        self.assertTrue({"fullness", "meals_today", "wish", "assets", "favorites"} <= first.keys())
        self.assertTrue(all(isinstance(name, str) for name in first["favorites"]))
        for event in events:
            self.assertTrue({"key", "text", "cost", "joy", "kind"} <= event.keys())
            self.assertGreaterEqual(event["cost"], 0)
            self.assertIsInstance(event["joy"], int)
            self.assertTrue(-2 <= event["joy"] <= 2)
            self.assertIn(event["kind"], {"meal", "skip", "purchase", "use", "wish"})
        self.assertEqual(len({event["key"] for event in events}), len(events))

    def test_retry_same_period_and_replayed_old_day_are_deduplicated(self):
        state = {}
        initial = advance(state, context())
        self.assertEqual(advance(state, context()), [])
        self.assertEqual(advance(state, context(hour=9)), [])
        advance(state, context(day="2026-12-13"))
        replay = advance(state, context())
        old_keys = {event["key"] for event in initial}
        self.assertFalse(old_keys & {event["key"] for event in replay})
        self.assertFalse(meals(replay))
        self.assertEqual(state["last_tick"], "2026-12-13T08:00:00")

    def test_fullness_uses_real_elapsed_hours_across_midnight(self):
        state = {"fullness": 80, "last_tick": "2026-12-12T23:00:00"}
        advance(state, context(day="2026-12-13", hour=1, balance=0))
        self.assertEqual(state["fullness"], 72)
        advance(state, context(day="2026-12-13", hour=1, balance=0))
        self.assertEqual(state["fullness"], 72)
        advance(state, context(day="2026-12-13", hour=5, balance=0))
        self.assertEqual(state["fullness"], 56)
        advance(state, context(day="2026-12-15", hour=1, balance=0))
        self.assertEqual(state["fullness"], 0)

    def test_satiated_skip_and_separate_snack_counter(self):
        state = {"fullness": 90}
        events = advance(state, context(balance=0))
        self.assertEqual([event["kind"] for event in events if event["kind"] != "wish"], ["skip"])
        self.assertEqual(state["meals_today"], 0)
        state["fullness"] = 0
        events = advance(state, context(hour=16, balance=0))
        self.assertEqual(len(meals(events)), 1)
        self.assertEqual(state["snacks_today"], 1)
        self.assertEqual(state["meals_today"], 0)
        self.assertFalse(meals(advance(state, context(hour=16, balance=0))))

    def test_three_meals_and_new_day_counters(self):
        state = {}
        for hour in (8, 12, 18):
            state["fullness"] = 0
            events = advance(state, context(hour=hour, balance=0))
            self.assertEqual(len(meals(events)), 1)
            self.assertEqual(meals(events)[0]["joy"], 0)
        self.assertEqual(state["meals_today"], 3)
        self.assertEqual(state["snacks_today"], 0)
        advance(state, context(day="2026-12-13", hour=1, balance=0))
        self.assertEqual(state["meals_today"], 0)

    def test_delivery_same_food_costs_more_than_shop(self):
        shop = meals(advance({}, context(mood="negative")))[0]
        delivery = meals(advance({}, context(mood="negative", rain=True)))[0]
        self.assertEqual(shop["text"].split("吃了")[1], delivery["text"].split("吃了")[1])
        self.assertEqual(delivery["cost"], shop["cost"] + 5)

    def test_home_can_order_delivery(self):
        found = False
        for seed in map(str, range(50)):
            event = meals(advance({}, context(home=True, seed=seed)))[0]
            if "外卖" in event["text"]:
                found = True
                break
        self.assertTrue(found)

    def test_no_money_and_exact_meal_price_use_free_food(self):
        for balance in (0, 0.5, 8):
            events = advance({}, context(balance=balance))
            meal = meals(events)[0]
            self.assertEqual(meal["cost"], 0)
            self.assertIn("存粮", meal["text"])
            self.assertFalse(purchases(events))

    def test_mood_changes_food_selection(self):
        positive = meals(advance({}, context(mood="positive")))[0]["text"]
        negative = meals(advance({}, context(mood="negative")))[0]["text"]
        self.assertNotEqual(positive, negative)
        self.assertTrue(any(name in positive for name in ("麻辣拌", "烤鸡饭", "红豆包", "水果酸奶")))
        self.assertTrue(any(name in negative for name in ("鸡蛋面", "小米粥", "番茄汤饭", "红豆包")))

    def test_weather_care_and_busy_affect_food(self):
        for change in ({"sick": True}, {"care": True}, {"temp_swing": 12}):
            meal = meals(advance({}, context(mood="positive", **change)))[0]
            self.assertTrue(any(name in meal["text"] for name in ("鸡蛋面", "小米粥", "番茄汤饭", "蔬菜饺子")))
        busy = meals(advance({}, context(busy=True)))[0]
        self.assertIn("外卖", busy["text"])
        self.assertTrue(any(name in busy["text"] for name in ("鸡蛋面", "小米粥", "烤鸡饭", "红豆包", "水果酸奶")))

    def test_recent_food_causes_boredom(self):
        first = meals(advance({}, context(mood="positive")))[0]
        name = first["text"].split("吃了")[1]
        state = {"recent_foods": [name, name, name], "favorites": [name]}
        second = meals(advance(state, context(mood="positive")))[0]
        self.assertNotIn(name, second["text"])

    def test_only_current_meal_deducted_before_reserving_thirty(self):
        state = {"wish": {"name": "自行车", "price": 280}}
        advance(state, context(hour=8, balance=100))
        state["fullness"] = 0
        events = advance(state, context(hour=12, balance=330))
        meal_cost = sum(event["cost"] for event in meals(events))
        self.assertLessEqual(meal_cost, 20)
        self.assertEqual(len(purchases(events)), 1)
        self.assertGreaterEqual(330 - sum(event["cost"] for event in events), 30)
        self.assertEqual(state["assets"][0]["name"], "自行车")

    def test_current_meal_can_prevent_purchase(self):
        state = {"wish": {"name": "自行车", "price": 280}}
        events = advance(state, context(balance=310))
        self.assertTrue(meals(events))
        self.assertFalse(purchases(events))
        self.assertEqual(state["wish"]["name"], "自行车")

    def test_no_virtual_savings_or_duplicate_owned_goods(self):
        state = {"wish": {"name": "自行车", "price": 280}}
        for day in range(1, 29):
            events = advance(state, context(day=f"2026-11-{day:02d}", hour=6, balance=100))
            self.assertFalse(purchases(events))
        self.assertEqual(state["assets"], [])
        state["assets"] = [
            {"name": name, "last_use": None}
            for name in ("自行车", "游戏机", "舒适椅", "书架")
        ]
        events = advance(state, context(day="2026-12-12", hour=6, balance=10000))
        self.assertFalse(purchases(events))
        self.assertEqual(state["wish"], {})
        self.assertEqual(len(state["assets"]), 4)

    def test_usage_obeys_context_and_is_not_forced(self):
        assets = [
            {"name": "自行车", "last_use": None},
            {"name": "游戏机", "last_use": None},
        ]
        for change in (
            {"busy": True, "home": True},
            {"rain": True},
            {"sick": True},
        ):
            state = {"assets": copy.deepcopy(assets)}
            events = advance(state, context(hour=6, balance=0, **change))
            self.assertFalse([event for event in events if event["kind"] == "use"])

        outcomes = set()
        for seed in map(str, range(50)):
            state = {"assets": copy.deepcopy(assets)}
            ctx = context(hour=6, balance=0, home=True, seed=seed)
            events = advance(state, ctx)
            used = [event for event in events if event["kind"] == "use"]
            outcomes.add(bool(used))
            if used:
                self.assertIn("游戏机", used[0]["text"])
                self.assertEqual(state["assets"][1]["last_use"], ctx["day"])
            self.assertFalse([event for event in advance(state, ctx) if event["kind"] == "use"])
        self.assertEqual(outcomes, {True, False})

    def test_outdoors_never_uses_indoor_items(self):
        for seed in map(str, range(20)):
            state = {"assets": [{"name": "游戏机", "last_use": None}]}
            events = advance(state, context(hour=6, balance=0, seed=seed))
            self.assertFalse([event for event in events if event["kind"] == "use"])

    def test_never_overspends_and_respects_fullness_bounds(self):
        for balance in (0, 1, 8, 10, 30, 100, 310, 1000):
            for hour in (8, 12, 16, 18, 22):
                state = {"fullness": 0}
                events = advance(state, context(balance=balance, hour=hour))
                self.assertLessEqual(sum(event["cost"] for event in events), balance)
                self.assertTrue(0 <= state["fullness"] <= 100)
                if purchases(events):
                    self.assertGreaterEqual(balance - sum(event["cost"] for event in events), 30)


class DailyChoicesBoundaryTests(unittest.TestCase):
    def test_favorite_comforts_negative_or_tired_once_daily(self):
        from core.daily_choices import FOODS

        for mood in ("negative", "tired"):
            with self.subTest(mood=mood):
                state = {
                    "fullness": 45,
                    "favorites": [food[0] for food in FOODS],
                }
                first = meals(advance(state, context(mood=mood)))[0]
                self.assertEqual(first["joy"], 1)
                self.assertEqual(advance(state, context(mood=mood)), [])
                state["fullness"] = 45
                second = meals(advance(state, context(hour=12, mood=mood)))[0]
                self.assertEqual(second["joy"], 0)
                state["fullness"] = 45
                third = meals(advance(
                    state, context(day="2026-12-13", mood=mood)
                ))[0]
                self.assertEqual(third["joy"], 1)

    def test_hungry_preferred_food_reward_boundary(self):
        for fullness, expected in ((25, 1), (26, 0)):
            with self.subTest(fullness=fullness):
                state = {"fullness": fullness}
                meal = meals(advance(state, context(mood="positive")))[0]
                self.assertEqual(meal["joy"], expected)

    def test_ordinary_food_and_new_favorite_do_not_reward(self):
        for fullness in (0, 45):
            with self.subTest(fullness=fullness):
                meal = meals(advance(
                    {"fullness": fullness}, context()
                ))[0]
                self.assertEqual(meal["joy"], 0)
        for mood in ("negative", "tired"):
            meal = meals(advance(
                {"fullness": 45}, context(mood=mood)
            ))[0]
            self.assertEqual(meal["joy"], 0)

    def test_free_food_never_rewards_or_consumes_daily_reward(self):
        from core.daily_choices import FOODS

        state = {
            "fullness": 0,
            "favorites": ["家中存粮"] + [food[0] for food in FOODS],
        }
        free = meals(advance(
            state, context(balance=0, mood="negative")
        ))[0]
        self.assertEqual(free["cost"], 0)
        self.assertEqual(free["joy"], 0)
        self.assertNotIn("meal_joy", state["_days"]["2026-12-12"]["seen"])
        state["fullness"] = 0
        paid = meals(advance(
            state, context(hour=12, mood="negative")
        ))[0]
        self.assertGreater(paid["cost"], 0)
        self.assertEqual(paid["joy"], 1)

    def test_no_purchase_or_use_before_six(self):
        for hour in range(6):
            for seed in map(str, range(10)):
                with self.subTest(hour=hour, seed=seed):
                    state = {
                        "fullness": 100,
                        "wish": {"name": "书架", "price": 180},
                        "assets": [{"name": "游戏机", "last_use": None}],
                    }
                    events = advance(state, context(
                        hour=hour, balance=1000, home=True, seed=seed
                    ))
                    self.assertFalse(purchases(events))
                    self.assertFalse([
                        event for event in events if event["kind"] == "use"
                    ])
                    self.assertEqual(len(state["assets"]), 1)
                    self.assertIsNone(state["assets"][0]["last_use"])
                    self.assertNotIn("purchase", state["_days"]["2026-12-12"]["seen"])
                    self.assertNotIn("use", state["_days"]["2026-12-12"]["seen"])
                    later = advance(state, context(
                        hour=6, balance=1000, home=True, seed=seed
                    ))
                    self.assertEqual(len(purchases(later)), 1)

    def test_daily_ledger_is_bounded_and_expired_replay_is_inert(self):
        from datetime import date, timedelta

        state = {}
        start = date(2026, 10, 1)
        for offset in range(90):
            day = (start + timedelta(days=offset)).isoformat()
            advance(state, context(day=day, balance=1000))
            self.assertLessEqual(len(state["_days"]), 7)
        expected_days = {
            (start + timedelta(days=offset)).isoformat()
            for offset in range(83, 90)
        }
        self.assertEqual(set(state["_days"]), expected_days)
        snapshot = copy.deepcopy(state)
        for day in (start.isoformat(), (start + timedelta(days=88)).isoformat()):
            events = advance(state, context(day=day, balance=10000))
            self.assertEqual(events, [])
            self.assertEqual(sum(event["cost"] for event in events), 0)
            self.assertEqual(state, snapshot)
        self.assertEqual(advance(
            state,
            context(day=(start + timedelta(days=89)).isoformat(), balance=1000),
        ), [])

    def test_backward_hour_cannot_trigger_an_unseen_meal(self):
        state = {}
        advance(state, context(hour=18, balance=0))
        snapshot = copy.deepcopy(state)
        self.assertEqual(advance(state, context(hour=12, balance=10000)), [])
        self.assertEqual(state, snapshot)


if __name__ == "__main__":
    unittest.main()
