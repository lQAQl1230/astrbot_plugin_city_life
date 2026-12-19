import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from core.engine import CityLifeEngine


SHANGHAI_TZ = timezone(timedelta(hours=8))


class DailyLifeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.data_dir = Path(self.temp_dir.name)
        self.engine = self._new_engine()
        self.engine.daily_enabled = True
        self.engine.health_enabled = False

    def _new_engine(self):
        return CityLifeEngine(
            data_dir=str(self.data_dir),
            enable_desktop_toast=False,
        )

    def _balance(self, engine, character_id):
        economy = engine.storage.get_economy(character_id)
        return float(economy["wallet"]["balance"])

    def _seed_balance(self, engine, character_id, balance):
        with engine.storage._connect(immediate=True) as conn:
            engine.storage._ensure_wallet(
                conn, character_id, datetime(2025, 1, 1, tzinfo=SHANGHAI_TZ).isoformat()
            )
            conn.execute(
                "UPDATE wallets SET balance=? WHERE character_id=?",
                (balance, character_id),
            )

    def _meal_advance(self, state, ctx):
        state["meals_today"] = state.get("meals_today", 0) + 1
        return [{
            "key": "meal1",
            "text": "晚饭",
            "kind": "meal",
            "cost": 12,
            "joy": 1,
        }]

    def test_meal_event_is_charged_once_and_same_hour_restart_does_not_repeat(self):
        now = datetime(2025, 1, 2, 18, 0, tzinfo=SHANGHAI_TZ)
        self._seed_balance(self.engine, "fish", 100)
        pushed = []
        self.engine._push_emotion_life_event = lambda *args, **kwargs: pushed.append(
            (args, kwargs)
        )

        with patch("core.daily_choices.advance", side_effect=self._meal_advance):
            events = self.engine.run_daily_life_tick("fish", now, care=False)

        self.assertEqual([event["key"] for event in events], ["meal1"])
        self.assertEqual(self._balance(self.engine, "fish"), 88)
        self.assertEqual(len(pushed), 1)

        restarted_engine = self._new_engine()
        restarted_engine.daily_enabled = True
        restarted_engine.health_enabled = False
        with patch("core.daily_choices.advance", side_effect=self._meal_advance) as advance:
            repeated = restarted_engine.run_daily_life_tick(
                "fish", now + timedelta(minutes=15), care=False
            )

        self.assertEqual(repeated, [])
        self.assertEqual(advance.call_count, 0)
        self.assertEqual(self._balance(restarted_engine, "fish"), 88)

    def test_snapshot_after_midnight_does_not_settle_new_day(self):
        first_tick = datetime(2025, 1, 2, 23, 0, tzinfo=SHANGHAI_TZ)
        next_day = datetime(2025, 1, 3, 0, 1, tzinfo=SHANGHAI_TZ)
        self._seed_balance(self.engine, "fish", 100)
        self.engine._push_emotion_life_event = lambda *args, **kwargs: None

        with patch("core.daily_choices.advance", side_effect=self._meal_advance):
            self.engine.run_daily_life_tick("fish", first_tick, care=False)

        before_midnight_panel = self.engine._daily_life_snapshot("fish", first_tick)
        self.assertEqual(before_midnight_panel["meals_today"], 1)
        self.assertEqual(len(before_midnight_panel["events"]), 1)

        with patch("core.daily_choices.advance") as advance:
            panel = self.engine._daily_life_snapshot("fish", next_day)

        self.assertEqual(advance.call_count, 0)
        self.assertEqual(self._balance(self.engine, "fish"), 88)
        self.assertEqual(panel["meals_today"], 0)
        self.assertEqual(panel["events"], [])

    def test_emotion_service_failure_does_not_block_daily_settlement(self):
        now = datetime(2025, 1, 2, 18, 0, tzinfo=SHANGHAI_TZ)
        self._seed_balance(self.engine, "fish", 100)

        def fail_push(*args, **kwargs):
            raise RuntimeError("emotion service unavailable")

        self.engine._push_emotion_life_event = fail_push
        with patch("core.daily_choices.advance", side_effect=self._meal_advance):
            events = self.engine.run_daily_life_tick("fish", now, care=False)

        self.assertEqual(len(events), 1)
        self.assertEqual(self._balance(self.engine, "fish"), 88)

    def test_disabling_health_hides_sickness_from_daily_context(self):
        now = datetime(2025, 1, 2, 18, 0, tzinfo=SHANGHAI_TZ)
        self._seed_balance(self.engine, "fish", 100)
        self.engine.storage.set_setting(
            "daily_life:fish",
            {
                "day": "2025-01-02",
                "health": {
                    "sick": True,
                    "label": "感冒",
                    "recovery": 12,
                },
            },
        )
        self.engine.health_enabled = False
        observed = {}

        def advance(state, ctx):
            observed["sick"] = ctx.get("sick")
            observed["health_enabled"] = ctx.get("health_enabled")
            return self._meal_advance(state, ctx)

        self.engine._push_emotion_life_event = lambda *args, **kwargs: None
        with patch("core.daily_choices.advance", side_effect=advance):
            self.engine.run_daily_life_tick("fish", now, care=False)

        self.assertFalse(observed["sick"])
        self.assertFalse(observed["health_enabled"])

    def test_daily_state_and_wallet_are_isolated_by_character(self):
        now = datetime(2025, 1, 2, 18, 0, tzinfo=SHANGHAI_TZ)
        self._seed_balance(self.engine, "fish", 100)
        self._seed_balance(self.engine, "bird", 100)
        self.engine._push_emotion_life_event = lambda *args, **kwargs: None

        with patch("core.daily_choices.advance", side_effect=self._meal_advance):
            self.engine.run_daily_life_tick("fish", now, care=False)

        self.assertEqual(self._balance(self.engine, "fish"), 88)
        self.assertEqual(self._balance(self.engine, "bird"), 100)
        bird_panel = self.engine._daily_life_snapshot("bird", now)
        self.assertEqual(bird_panel["meals_today"], 0)
        self.assertEqual(bird_panel["events"], [])

    def test_autonomy_disabled_skips_daily_settlement(self):
        now = datetime(2025, 1, 2, 18, 0, tzinfo=SHANGHAI_TZ)
        self._seed_balance(self.engine, "fish", 100)
        self.engine.get_panel_settings = lambda: {"enable_ai_autonomy": False}

        with patch("core.daily_choices.advance") as advance:
            events = self.engine.run_daily_life_tick("fish", now, care=False)

        self.assertEqual(events, [])
        self.assertEqual(advance.call_count, 0)
        self.assertEqual(self._balance(self.engine, "fish"), 100)

    def test_real_daily_choices_first_meal_is_charged_once(self):
        now = datetime(2025, 1, 2, 8, 0, tzinfo=SHANGHAI_TZ)
        self._seed_balance(self.engine, "fish", 100)
        self.engine.storage.set_setting(
            "daily_life:fish",
            {
                "day": "2025-01-02",
                "choices": {
                    "fullness": 15,
                },
                "events": [],
            },
        )
        self.engine._push_emotion_life_event = lambda *args, **kwargs: None

        events = self.engine.run_daily_life_tick("fish", now, care=False)

        self.assertTrue(events)
        self.assertTrue(any(event.get("kind") == "meal" for event in events))
        charged_balance = self._balance(self.engine, "fish")
        self.assertLess(charged_balance, 100)

        repeated_events = self.engine.run_daily_life_tick(
            "fish", now + timedelta(minutes=15), care=False
        )

        self.assertEqual(repeated_events, [])
        self.assertEqual(self._balance(self.engine, "fish"), charged_balance)


if __name__ == "__main__":
    unittest.main()
