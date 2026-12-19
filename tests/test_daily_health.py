import copy
import json
import unittest
from unittest.mock import patch

from core.daily_health import advance, plan_hint


class DailyHealthTests(unittest.TestCase):
    def ctx(self, **changes):
        result = {
            "day": "2026-12-12",
            "hour": 9,
            "balance": 100.0,
            "mood": "neutral",
            "rain": False,
            "temp_swing": 0.0,
            "busy": False,
            "home": True,
            "sick": False,
            "care": False,
            "health_enabled": True,
            "seed": "role-1",
            "yesterday_meals": None,
        }
        result.update(changes)
        return result

    def sick(self, recovery=0, **changes):
        state = {"sick": True, "label": "感冒", "recovery": recovery}
        state.update(changes)
        return state

    def decision(self, draw, **changes):
        with patch("core.daily_health.Random") as random_class:
            random_class.return_value.random.return_value = draw
            return advance({}, self.ctx(**changes))

    def test_baseline_probability_boundary(self):
        self.assertTrue(self.decision(0.004999))
        self.assertEqual(self.decision(0.005), [])
        self.assertEqual(self.decision(0.01), [])

    def test_temperature_threshold_and_cap(self):
        for swing in (-10, 0, 5, 9.999):
            with self.subTest(swing=swing):
                self.assertEqual(self.decision(0.005, temp_swing=swing), [])
        self.assertTrue(self.decision(0.009999, temp_swing=10))
        self.assertEqual(self.decision(0.01, temp_swing=10), [])
        self.assertTrue(
            self.decision(0.019999, temp_swing=1000, yesterday_meals=0)
        )
        self.assertEqual(
            self.decision(0.02, temp_swing=1000, yesterday_meals=0), []
        )

    def test_meal_risk_and_labels(self):
        self.assertTrue(self.decision(0.009999, yesterday_meals=1))
        self.assertEqual(self.decision(0.01, yesterday_meals=1), [])
        events = self.decision(0.014999, yesterday_meals=0)
        self.assertIn("肠胃不适", events[0]["text"])
        self.assertEqual(self.decision(0.015, yesterday_meals=0), [])
        for meals in (None, -1, 2, 3, False, True, "0", 0.0):
            with self.subTest(meals=meals):
                self.assertEqual(self.decision(0.005, yesterday_meals=meals), [])
                events = self.decision(0.0, yesterday_meals=meals)
                self.assertIn("轻微感冒", events[0]["text"])

    def test_disabled_clears_and_consumes_day(self):
        state = self.sick(20)
        self.assertEqual(advance(state, self.ctx(health_enabled=False)), [])
        self.assertEqual(
            (state["sick"], state["label"], state["recovery"]),
            (False, "", 100),
        )
        with patch("core.daily_health.Random") as random_class:
            self.assertEqual(advance(state, self.ctx()), [])
            random_class.assert_not_called()
        self.assertEqual(state["last_day"], "2026-12-12")

    def test_daily_decision_and_restart_do_not_repeat(self):
        for draw in (0.0, 1.0):
            with self.subTest(draw=draw):
                state = {}
                with patch("core.daily_health.Random") as random_class:
                    random_class.return_value.random.return_value = draw
                    advance(state, self.ctx())
                    restored = json.loads(json.dumps(state))
                    self.assertEqual(advance(restored, self.ctx()), [])
                    self.assertEqual(random_class.call_count, 1)
                self.assertEqual(restored, state)

    def test_random_is_reproducible(self):
        for index in range(100):
            ctx = self.ctx(seed=f"role-{index}", temp_swing=10)
            first, second = {}, {}
            self.assertEqual(advance(first, ctx), advance(second, ctx))
            self.assertEqual(first, second)

    def test_natural_recovery_takes_four_daily_advances(self):
        state = self.sick(last_day="2026-12-12")
        for day, expected in ((13, 25), (14, 50), (15, 75), (16, 100)):
            events = advance(state, self.ctx(day=f"2026-12-{day}"))
            self.assertEqual(state["recovery"], expected)
            self.assertEqual(len(events), int(expected == 100))
        self.assertFalse(state["sick"])
        self.assertEqual(state["label"], "")

    def test_later_same_day_care_and_mood_are_independent(self):
        state = self.sick()
        self.assertEqual(advance(state, self.ctx()), [])
        self.assertEqual(state["recovery"], 25)
        self.assertEqual(advance(state, self.ctx(care=True)), [])
        self.assertEqual(state["recovery"], 35)
        self.assertEqual(advance(state, self.ctx(mood="positive")), [])
        self.assertEqual(state["recovery"], 40)
        restored = json.loads(json.dumps(state))
        for _ in range(3):
            self.assertEqual(
                advance(restored, self.ctx(care=True, mood="positive")), []
            )
        self.assertEqual(restored, state)
        self.assertEqual(state["care_day"], "2026-12-12")
        self.assertEqual(state["positive_day"], "2026-12-12")
        advance(
            restored,
            self.ctx(day="2026-12-13", care=True, mood="positive"),
        )
        self.assertEqual(restored["recovery"], 80)

    def test_mood_then_care_also_works(self):
        state = self.sick(last_day="2026-12-12")
        advance(state, self.ctx(mood="positive"))
        self.assertEqual(state["recovery"], 5)
        advance(state, self.ctx(care=True))
        self.assertEqual(state["recovery"], 15)

    def test_ineligible_care_does_not_consume_bonus(self):
        for changes in (
            {"home": False},
            {"busy": True},
            {"home": "true"},
            {"busy": None},
            {"care": "true"},
        ):
            with self.subTest(changes=changes):
                state = self.sick(last_day="2026-12-12")
                ctx = self.ctx(care=True)
                ctx.update(changes)
                advance(state, ctx)
                self.assertEqual(state["recovery"], 0)
                self.assertEqual(state["care_day"], "")
                advance(state, self.ctx(care=True))
                self.assertEqual(state["recovery"], 10)

    def test_onset_allows_later_care_without_natural_gain(self):
        state = {}
        with patch("core.daily_health.Random") as random_class:
            random_class.return_value.random.return_value = 0.0
            events = advance(state, self.ctx(yesterday_meals=0))
        self.assertEqual(state["recovery"], 0)
        self.assertEqual(events[0]["joy"], -1)
        self.assertEqual(advance(state, self.ctx(care=True, mood="positive")), [])
        self.assertEqual(state["recovery"], 15)

    def test_same_day_recovery_rewards_only_once(self):
        state = self.sick(90, last_day="2026-12-12")
        with patch("core.daily_health.Random") as random_class:
            events = advance(state, self.ctx(care=True))
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["key"], "2026-12-12:health")
            self.assertIs(type(events[0]["joy"]), int)
            self.assertEqual(events[0]["joy"], 1)
            self.assertTrue(events[0]["text"])
            self.assertEqual(advance(state, self.ctx(mood="positive")), [])
            random_class.assert_not_called()
        self.assertFalse(state["sick"])

    def test_invalid_and_old_days_do_not_progress_or_consume_bonuses(self):
        state = self.sick(last_day="2026-12-12")
        advance(state, self.ctx())
        original = copy.deepcopy(state)
        for day in (
            "2026-12-11", "bad", "2026-02-30", "20261212",
            "2026-12-12T09:00:00", None,
        ):
            with self.subTest(day=day):
                self.assertEqual(
                    advance(state, self.ctx(day=day, care=True, mood="positive")),
                    [],
                )
                self.assertEqual(state, original)

    def test_skipped_days_do_not_apply_multiple_recovery_ticks(self):
        state = self.sick(last_day="2026-12-01")
        advance(state, self.ctx())
        self.assertEqual(state["recovery"], 25)

    def test_malformed_values_and_legacy_state(self):
        for value in (None, "bad", float("nan"), float("inf"), True):
            with self.subTest(value=value):
                state = self.sick(value, last_day=value, care_day=value)
                advance(state, self.ctx())
                self.assertEqual(state["recovery"], 25)
                self.assertEqual(
                    self.decision(0.005, temp_swing=value, yesterday_meals=value),
                    [],
                )
        state = self.sick(-50, label=None)
        advance(state, self.ctx(sick=False))
        self.assertEqual(state["label"], "轻微不适")
        self.assertEqual(state["recovery"], 25)
        state = {"sick": False, "recovery": -10, "label": "旧病情"}
        with patch("core.daily_health.Random") as random_class:
            random_class.return_value.random.return_value = 1.0
            advance(state, self.ctx(sick=True))
        self.assertFalse(state["sick"])
        self.assertEqual(state["recovery"], 100)

    def test_hint_is_read_only_and_handles_bad_values(self):
        for recovery, expected in ((40, "40%"), (float("nan"), "0%")):
            state = self.sick(recovery)
            before = json.dumps(state)
            hint = plan_hint(state)
            self.assertIn("感冒", hint)
            self.assertIn(expected, hint)
            self.assertIn("不要预设已经康复", hint)
            self.assertEqual(json.dumps(state), before)
        self.assertIn("正常节奏", plan_hint({}))


if __name__ == "__main__":
    unittest.main()
