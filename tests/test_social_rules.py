"""社交规则的独立 unittest；不依赖 AstrBot、数据库或系统时区。"""

from __future__ import annotations

import copy
import unittest
from datetime import datetime, timedelta, timezone

from core.social_rules import decide, propose

TZ = timezone(timedelta(hours=8))
BASE = datetime(2026, 1, 1, tzinfo=TZ)
COSTS = {
    "meal_aa": (18, 18),
    "meal_treat": (36, 0),
    "gift": (12, 0),
    "game": (0, 0),
    "visit": (10, 0),
}


def moment(day: int = 0, hour: int = 14, minute: int = 0) -> datetime:
    return (BASE + timedelta(days=day)).replace(hour=hour, minute=minute)


def profiles(slot: str = "") -> tuple[dict, dict]:
    a = {
        "cid": "cat-a",
        "name": "阿城",
        "city": "春城",
        "peers": ["cat-b"],
        "busy": False,
        "sick": False,
        "health_enabled": True,
        "home": True,
        "console": True,
        "mood": "positive",
        "balance": 100.0,
        "fullness": 35.0,
        "relations": {"cat-b": 80},
        "meal_slot": slot,
    }
    b = copy.deepcopy(a)
    b.update(cid="cat-b", name="小春", peers=["cat-a"], relations={"cat-a": 80})
    return a, b


def invitation(a: dict, b: dict, kind: str, now: datetime, slot: str = "") -> dict:
    cost_a, cost_b = COSTS[kind]
    return {
        "id": "event-1",
        "a": a["cid"],
        "b": b["cid"],
        "a_name": a["name"],
        "b_name": b["name"],
        "kind": kind,
        "slot": slot,
        "day": now.date().isoformat(),
        "cost_a": cost_a,
        "cost_b": cost_b,
        "status": "pending",
    }


class SocialRulesTests(unittest.TestCase):
    def test_each_kind_can_occur_and_be_accepted_over_many_days(self) -> None:
        proposed = {kind: 0 for kind in COSTS}
        accepted = {kind: 0 for kind in COSTS}
        scenarios = (
            (10, 33, "lunch", False),
            (16, 33, "dinner", False),
            (14, 3, "", False),
            (19, 3, "", False),
            (20, 3, "", False),
            (14, 3, "", True),
            (18, 3, "", True),
        )
        for day in range(365):
            for hour, minute, slot, sick in scenarios:
                now = moment(day, hour, minute)
                a, b = profiles(slot)
                b["sick"] = sick
                result = propose(a, [b], now)
                if result is None:
                    continue
                self.assertIs(type(result), dict)
                self.assertEqual(set(result), {"peer", "kind", "slot"})
                self.assertEqual(result["peer"], b["cid"])
                kind = result["kind"]
                proposed[kind] += 1
                event = invitation(a, b, kind, now, result["slot"])
                response = decide(b, a, event, now)
                self.assertIs(type(response), bool)
                accepted[kind] += int(response)
        for kind in COSTS:
            with self.subTest(kind=kind):
                self.assertGreater(proposed[kind], 5)
                self.assertGreater(accepted[kind], 2)

    def test_valid_invitations_are_not_always_accepted(self) -> None:
        for kind in COSTS:
            responses = []
            for day in range(180):
                slot = "lunch" if kind.startswith("meal_") else ""
                now = moment(day, 10, 33) if slot else moment(day, 14, 3)
                a, b = profiles(slot)
                b["sick"] = kind == "visit"
                responses.append(decide(b, a, invitation(a, b, kind, now, slot), now))
            with self.subTest(kind=kind):
                self.assertIn(True, responses)
                self.assertIn(False, responses)

    def test_busy_city_and_mutual_peers(self) -> None:
        for case in ("a_busy", "b_busy", "city", "a_peers", "b_peers"):
            a, b = profiles("lunch")
            if case == "a_busy":
                a["busy"] = True
            elif case == "b_busy":
                b["busy"] = True
            elif case == "city":
                b["city"] = "别城"
            elif case == "a_peers":
                a["peers"] = []
            else:
                b["peers"] = []
            now = moment(hour=10, minute=33)
            with self.subTest(case=case):
                self.assertIsNone(propose(a, [b], now))
                self.assertFalse(
                    decide(b, a, invitation(a, b, "meal_aa", now, "lunch"), now)
                )

    def test_paid_activities_leave_ten_yuan(self) -> None:
        for kind, (cost_a, cost_b) in COSTS.items():
            if cost_a == 0:
                continue
            slot = "lunch" if kind.startswith("meal_") else ""
            now = moment(hour=10, minute=33) if slot else moment()
            for who, cost in (("a", cost_a), ("b", cost_b)):
                if cost == 0:
                    continue
                a, b = profiles(slot)
                b["sick"] = kind == "visit"
                (a if who == "a" else b)["balance"] = cost + 9.99
                with self.subTest(kind=kind, who=who):
                    self.assertFalse(
                        decide(b, a, invitation(a, b, kind, now, slot), now)
                    )

    def test_exact_budget_and_free_games_can_be_accepted(self) -> None:
        for kind, (cost_a, cost_b) in COSTS.items():
            found = False
            for day in range(120):
                slot = "lunch" if kind.startswith("meal_") else ""
                now = moment(day, 10, 33) if slot else moment(day)
                a, b = profiles(slot)
                a["balance"] = float(cost_a + 10) if cost_a else 0.0
                b["balance"] = float(cost_b + 10) if cost_b else 0.0
                b["sick"] = kind == "visit"
                if decide(b, a, invitation(a, b, kind, now, slot), now):
                    found = True
                    break
            with self.subTest(kind=kind):
                self.assertTrue(found)

    def test_no_paid_proposal_with_insufficient_funds(self) -> None:
        for day in range(60):
            a, b = profiles("lunch")
            a["balance"] = 27.99
            self.assertIsNone(propose(a, [b], moment(day, 10, 33)))
            a, b = profiles()
            a.update(balance=19.99, console=False)
            b["sick"] = True
            self.assertIsNone(propose(a, [b], moment(day)))

    def test_visit_requires_sick_recipient_and_health_enabled(self) -> None:
        for case in ("healthy", "disabled", "sick_inviter", "busy_recipient"):
            a, b = profiles()
            b["sick"] = True
            if case == "healthy":
                b["sick"] = False
            elif case == "disabled":
                b["health_enabled"] = False
            elif case == "sick_inviter":
                a["sick"] = True
            else:
                b["busy"] = True
            now = moment()
            with self.subTest(case=case):
                self.assertFalse(decide(b, a, invitation(a, b, "visit", now), now))
        a, b = profiles()
        b.update(sick=True, health_enabled=False)
        for day in range(60):
            self.assertIsNone(propose(a, [b], moment(day)))

    def test_game_requires_inviter_home_and_console(self) -> None:
        for field in ("home", "console"):
            a, b = profiles()
            a[field] = False
            now = moment(hour=20)
            with self.subTest(field=field):
                self.assertFalse(decide(b, a, invitation(a, b, "game", now), now))
                self.assertIsNone(propose(a, [b], now))

    def test_meal_invitation_boundaries(self) -> None:
        for slot, hour in (("lunch", 10), ("dinner", 16)):
            a, b = profiles(slot)
            for minute in (29, 56, 59):
                self.assertIsNone(propose(a, [b], moment(hour=hour, minute=minute)))
            for minute in (30, 55):
                successes = [
                    propose(a, [b], moment(day, hour, minute))
                    for day in range(60)
                ]
                self.assertTrue(any(result is not None for result in successes))

    def test_meal_can_accept_after_invitation_window_until_deadline(self) -> None:
        for slot, hour in (("lunch", 10), ("dinner", 16)):
            a, b = profiles(slot)
            responses = []
            for day in range(60):
                now = moment(day, hour, 58)
                event = invitation(a, b, "meal_aa", now, slot)
                responses.append(decide(b, a, event, now))
                self.assertFalse(decide(b, a, event, now.replace(hour=hour + 1, minute=0)))
            self.assertIn(True, responses)
            before = moment(hour=hour, minute=29)
            self.assertFalse(
                decide(b, a, invitation(a, b, "meal_aa", before, slot), before)
            )

    def test_both_must_need_the_meal(self) -> None:
        now = moment(hour=10, minute=33)
        for who in ("a", "b"):
            for field, value in (("fullness", 75.0), ("meal_slot", "")):
                a, b = profiles("lunch")
                (a if who == "a" else b)[field] = value
                with self.subTest(who=who, field=field):
                    self.assertIsNone(propose(a, [b], now))
                    self.assertFalse(
                        decide(b, a, invitation(a, b, "meal_treat", now, "lunch"), now)
                    )

    def test_no_morning_gifts_or_games_or_meal_window_competition(self) -> None:
        for day in range(90):
            for hour in (7, 9, 12):
                a, b = profiles()
                self.assertIsNone(propose(a, [b], moment(day, hour)))
            for slot, hour in (("lunch", 10), ("dinner", 16)):
                a, b = profiles(slot)
                result = propose(a, [b], moment(day, hour, 33))
                if result:
                    self.assertIn(result["kind"], ("meal_aa", "meal_treat"))

    def test_sleeping_and_naive_datetimes_are_rejected(self) -> None:
        a, b = profiles()
        b["sick"] = True
        for now in (moment(hour=6), moment(hour=23), moment().replace(tzinfo=None)):
            self.assertIsNone(propose(a, [b], now))
            self.assertFalse(decide(b, a, invitation(a, b, "visit", now), now))

    def test_randomness_stable_within_period_and_independent_of_uuid(self) -> None:
        for day in range(30):
            for slot, hour, first, last in (
                ("lunch", 10, 33, 54),
                ("", 14, 3, 57),
                ("", 20, 3, 57),
            ):
                a, b = profiles(slot)
                now = moment(day, hour, first)
                later = moment(day, hour, last).replace(second=59, microsecond=123)
                before = copy.deepcopy((a, b))
                self.assertEqual(propose(a, [b], now), propose(a, [b], later))
                kinds = ("meal_aa", "meal_treat") if slot else ("gift", "game", "visit")
                for kind in kinds:
                    b["sick"] = kind == "visit"
                    event = invitation(a, b, kind, now, slot)
                    expected = decide(b, a, event, now)
                    event["id"] = "a-completely-different-uuid"
                    self.assertEqual(expected, decide(b, a, event, later))
                b["sick"] = False
                self.assertEqual((a, b), before)

    def test_proposals_are_sparse_and_stable_when_peers_reordered(self) -> None:
        a, b = profiles()
        c = copy.deepcopy(b)
        c.update(cid="cat-c", name="小夏")
        a["peers"].append(c["cid"])
        a["relations"][c["cid"]] = 80
        c["relations"] = {a["cid"]: 80}
        empty = 0
        present = 0
        for day in range(180):
            now = moment(day)
            result = propose(a, [b, c], now)
            self.assertEqual(result, propose(a, [c, b], now))
            empty += int(result is None)
            present += int(result is not None)
        self.assertGreater(empty, 20)
        self.assertGreater(present, 10)

    def test_malformed_and_terminal_events_are_rejected(self) -> None:
        a, b = profiles("lunch")
        now = moment(hour=10, minute=33)
        original = invitation(a, b, "meal_aa", now, "lunch")
        changes = (
            ("id", ""),
            ("a", b["cid"]),
            ("b", a["cid"]),
            ("a_name", "冒名者"),
            ("b_name", "冒名者"),
            ("day", "2025-12-31"),
            ("kind", "birthday"),
            ("kind", []),
            ("slot", ""),
            ("slot", []),
            ("cost_a", 0),
            ("cost_b", True),
            ("cost_b", float("nan")),
            ("status", "accepted"),
            ("status", "done"),
            ("status", "rejected"),
            ("status", "expired"),
        )
        for field, value in changes:
            event = dict(original)
            event[field] = value
            with self.subTest(field=field, value=value):
                self.assertIs(decide(b, a, event, now), False)

    def test_malformed_profiles_fail_closed(self) -> None:
        now = moment()
        a, b = profiles()
        for field, value in (
            ("balance", float("inf")),
            ("fullness", "35"),
            ("busy", 0),
            ("peers", "cat-b"),
            ("relations", []),
            ("mood", "unknown"),
        ):
            broken = copy.deepcopy(a)
            broken[field] = value
            with self.subTest(field=field):
                self.assertIsNone(propose(broken, [b], now))
                self.assertFalse(
                    decide(b, broken, invitation(a, b, "game", now), now)
                )
        self.assertIsNone(propose(a, [None, {}], now))
        self.assertIsNone(propose(a, None, now))
        self.assertIs(decide(b, a, None, now), False)


if __name__ == "__main__":
    unittest.main()
