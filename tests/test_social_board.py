"""共享邀请板契约测试：真实 SQLite、固定东八区及独立本地账本。"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone

from core.social_board import Board


TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 12, 10, 31, tzinfo=TZ)
COSTS = {
    "meal_aa": (18, 18),
    "meal_treat": (36, 0),
    "gift": (12, 0),
    "game": (0, 0),
    "visit": (10, 0),
}
TERMINAL = {"done", "rejected", "expired"}


class LocalWallet:
    """模拟仅属于当前角色、能够跨对象重启的本地幂等账本。"""

    def __init__(self, path: str, cid: str, balance: float = 100) -> None:
        self.path = path
        self.cid = cid
        self.reserve_calls: list[str] = []
        self.finish_calls: list[tuple[str, str]] = []
        self.raise_after_reserve = False
        self.raise_after_finish = False
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS wallet "
                "(id INTEGER PRIMARY KEY CHECK (id = 1), balance REAL NOT NULL)"
            )
            db.execute(
                "INSERT OR IGNORE INTO wallet(id, balance) VALUES (1, ?)",
                (balance,),
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS journal (
                    id TEXT PRIMARY KEY,
                    reserved INTEGER NOT NULL DEFAULT 0,
                    cost REAL NOT NULL DEFAULT 0,
                    final_status TEXT NOT NULL DEFAULT '',
                    effects INTEGER NOT NULL DEFAULT 0
                )
                """
            )

    @property
    def balance(self) -> float:
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(
                "SELECT balance FROM wallet WHERE id = 1"
            ).fetchone()[0]

    def entries(self) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in db.execute("SELECT * FROM journal ORDER BY id")
            ]

    def _validate(self, event: dict) -> None:
        if self.cid not in (event["a"], event["b"]):
            raise AssertionError("邀请板调用了不属于当前角色的本地回调")

    def reserve(self, event: dict) -> bool:
        self._validate(event)
        if event["status"] != "accepted":
            raise AssertionError("只能为 accepted 事件预扣")

        self.reserve_calls.append(event["id"])
        cost = event["cost_a"] if event["a"] == self.cid else event["cost_b"]
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO journal(id) VALUES (?)",
                (event["id"],),
            )
            row = db.execute(
                "SELECT reserved, final_status FROM journal WHERE id = ?",
                (event["id"],),
            ).fetchone()
            if row[0]:
                result = True
            elif row[1]:
                raise AssertionError("已终结且未预扣的事件不应再次预扣")
            else:
                balance = db.execute(
                    "SELECT balance FROM wallet WHERE id = 1"
                ).fetchone()[0]
                result = balance >= cost
                if result:
                    db.execute(
                        "UPDATE wallet SET balance = balance - ? WHERE id = 1",
                        (cost,),
                    )
                    db.execute(
                        "UPDATE journal SET reserved = 1, cost = ? WHERE id = ?",
                        (cost, event["id"]),
                    )

        if result and self.raise_after_reserve:
            self.raise_after_reserve = False
            raise RuntimeError("模拟本地扣款提交后回调响应丢失")
        return result

    def finish(self, event: dict) -> None:
        self._validate(event)
        if event["status"] not in TERMINAL:
            raise AssertionError("finish 只能接收终态事件")

        self.finish_calls.append((event["id"], event["status"]))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO journal(id) VALUES (?)",
                (event["id"],),
            )
            row = db.execute(
                "SELECT reserved, cost, final_status FROM journal WHERE id = ?",
                (event["id"],),
            ).fetchone()
            if row[2]:
                if row[2] != event["status"]:
                    raise AssertionError("同一事件出现互相冲突的终态")
            else:
                if event["status"] != "done" and row[0]:
                    db.execute(
                        "UPDATE wallet SET balance = balance + ? WHERE id = 1",
                        (row[1],),
                    )
                db.execute(
                    """
                    UPDATE journal
                    SET final_status = ?, effects = effects + ?
                    WHERE id = ?
                    """,
                    (
                        event["status"],
                        int(event["status"] == "done"),
                        event["id"],
                    ),
                )

        if self.raise_after_finish:
            self.raise_after_finish = False
            raise RuntimeError("模拟本地结算提交后回调响应丢失")


class RollbackOnceBoard(Board):
    """在本地回调结束后，模拟共享事务提交前发生故障。"""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.armed = True

    def _propose(self, *args, **kwargs) -> None:
        if self.armed:
            self.armed = False
            raise RuntimeError("模拟共享事务提交前故障")
        super()._propose(*args, **kwargs)


class Scenario:
    """每个场景拥有独立共享文件及每角色独立本地文件。"""

    def __init__(
        self,
        directory: str,
        label: str,
        roles: tuple[str, ...] = ("a", "b", "c"),
        balances: dict[str, float] | None = None,
    ) -> None:
        self.path = os.path.join(directory, f"{label}_board.sqlite3")
        self.board = Board(self.path)
        self.wallets: dict[str, LocalWallet] = {}
        self.profiles: dict[str, dict] = {}
        self.decisions: list[tuple[str, str]] = []
        for cid in roles:
            self.wallets[cid] = LocalWallet(
                os.path.join(directory, f"{label}_{cid}.sqlite3"),
                cid,
                (balances or {}).get(cid, 100),
            )
            self.profiles[cid] = {
                "cid": cid,
                "name": f"角色{cid}",
                "city": "测试城",
                "peers": [peer for peer in roles if peer != cid],
                "busy": False,
                "sick": True,
                "health_enabled": True,
                "home": True,
                "console": True,
                "mood": "neutral",
                "balance": 100.0,
                "fullness": 50.0,
                "relations": {peer: 0 for peer in roles if peer != cid},
                "meal_slot": "lunch",
            }

    def tick(
        self,
        cid: str,
        now: datetime = NOW,
        offer: dict | None = None,
        accept: bool = True,
        board: Board | None = None,
        propose=None,
        decide=None,
    ) -> None:
        profile = json.loads(json.dumps(self.profiles[cid]))
        profile["balance"] = self.wallets[cid].balance

        def default_propose(me, others, callback_now):
            return dict(offer) if offer is not None else None

        def default_decide(me, other, event, callback_now):
            self.decisions.append((cid, event["id"]))
            if me["cid"] != cid or event["b"] != cid:
                raise AssertionError("decide 必须属于当前受邀角色")
            if other["cid"] != event["a"]:
                raise AssertionError("decide 的对方资料必须属于邀请者")
            return accept

        result = (board or self.board).step(
            profile,
            now,
            propose if propose is not None else default_propose,
            decide if decide is not None else default_decide,
            self.wallets[cid].reserve,
            self.wallets[cid].finish,
        )
        if result is not None:
            raise AssertionError("Board.step 必须返回 None")

    def seed(self, now: datetime = NOW) -> None:
        for cid in self.profiles:
            self.tick(cid, now)

    def rows(self) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM city_social_events_v1 ORDER BY created, id"
                )
            ]

    def complete(
        self,
        inviter: str,
        invitee: str,
        kind: str = "gift",
        now: datetime = NOW,
    ) -> dict:
        slot = self.profiles[inviter]["meal_slot"] if kind.startswith("meal") else ""
        self.tick(
            inviter,
            now,
            offer={"peer": invitee, "kind": kind, "slot": slot},
        )
        self.tick(invitee, now)
        self.tick(inviter, now)
        self.tick(invitee, now)
        matches = [
            row
            for row in self.rows()
            if row["a"] == inviter
            and row["b"] == invitee
            and row["day"] == now.date().isoformat()
        ]
        if len(matches) != 1:
            raise AssertionError("预期双方当日恰好存在一个邀请")
        return matches[0]


class SocialBoardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def scenario(self, label: str, **kwargs) -> Scenario:
        return Scenario(self.temp.name, label, **kwargs)

    def assert_settled(self, h: Scenario, row: dict, status: str) -> None:
        self.assertEqual(row["status"], status)
        self.assertEqual((row["ack_a"], row["ack_b"]), (1, 1))
        for cid in (row["a"], row["b"]):
            entries = [
                entry
                for entry in h.wallets[cid].entries()
                if entry["id"] == row["id"]
            ]
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["final_status"], status)
            self.assertEqual(entries[0]["effects"], int(status == "done"))

    def test_five_costs_and_exactly_once_local_settlement(self) -> None:
        for kind, costs in COSTS.items():
            with self.subTest(kind=kind):
                h = self.scenario(kind)
                h.seed()
                slot = "lunch" if kind.startswith("meal") else ""
                h.tick("a", offer={"peer": "b", "kind": kind, "slot": slot})
                pending = h.rows()[0]
                self.assertEqual(pending["status"], "pending")
                self.assertEqual(h.wallets["a"].reserve_calls, [])
                self.assertEqual(h.wallets["b"].reserve_calls, [])

                event = json.loads(pending["payload"])
                self.assertTrue(
                    {
                        "id", "a", "b", "a_name", "b_name", "kind",
                        "slot", "day", "cost_a", "cost_b", "status",
                    }.issubset(event)
                )
                self.assertIsInstance(event["id"], str)
                self.assertTrue(event["id"])
                self.assertEqual(event["day"], NOW.date().isoformat())
                self.assertEqual((event["cost_a"], event["cost_b"]), costs)

                h.tick("b")
                accepted = h.rows()[0]
                self.assertEqual(accepted["status"], "accepted")
                self.assertEqual(
                    (accepted["reserved_a"], accepted["reserved_b"]), (0, 1)
                )
                self.assertEqual(h.wallets["a"].finish_calls, [])
                self.assertEqual(h.wallets["b"].finish_calls, [])

                h.tick("a")
                done = h.rows()[0]
                self.assertEqual(done["status"], "done")
                self.assertEqual((done["ack_a"], done["ack_b"]), (1, 0))
                self.assertEqual(h.wallets["b"].finish_calls, [])
                h.tick("b")

                for _ in range(3):
                    h.tick("a")
                    h.tick("b")
                self.assert_settled(h, h.rows()[0], "done")
                self.assertEqual(h.wallets["a"].balance, 100 - costs[0])
                self.assertEqual(h.wallets["b"].balance, 100 - costs[1])
                for cid in ("a", "b"):
                    self.assertEqual(h.wallets[cid].reserve_calls, [event["id"]])
                    self.assertEqual(
                        h.wallets[cid].finish_calls, [(event["id"], "done")]
                    )
                self.assertEqual(h.wallets["c"].reserve_calls, [])
                self.assertEqual(h.wallets["c"].finish_calls, [])

    def test_three_roles_compete_for_one_invitee(self) -> None:
        h = self.scenario("race")
        h.seed()
        barrier = threading.Barrier(2)

        def attempt(cid: str) -> None:
            barrier.wait(timeout=10)
            h.tick(
                cid,
                offer={"peer": "b", "kind": "gift", "slot": ""},
                board=Board(h.path),
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt, cid) for cid in ("a", "c")]
            for future in futures:
                future.result(timeout=20)

        rows = h.rows()
        self.assertEqual(len(rows), 1)
        winner = rows[0]["a"]
        loser = "c" if winner == "a" else "a"
        self.assertIn(winner, ("a", "c"))
        h.tick("b")
        h.tick(winner)
        h.tick("b")
        self.assert_settled(h, h.rows()[0], "done")
        self.assertEqual(h.wallets[loser].balance, 100)
        self.assertEqual(h.wallets[loser].reserve_calls, [])
        self.assertEqual(h.wallets[loser].finish_calls, [])

    def test_daily_success_cap_blocks_unattempted_pair(self) -> None:
        h = self.scenario("daily_cap", roles=("a", "b", "c", "d"))
        h.seed()
        self.assertEqual(h.complete("b", "a")["status"], "done")
        self.assertEqual(h.complete("c", "a")["status"], "done")
        h.tick("a", offer={"peer": "d", "kind": "gift", "slot": ""})
        self.assertEqual(len(h.rows()), 2)
        self.assertEqual(h.wallets["d"].reserve_calls, [])

        tomorrow = NOW + timedelta(days=1)
        h.seed(tomorrow)
        row = h.complete("a", "d", now=tomorrow)
        self.assert_settled(h, row, "done")
        self.assertEqual(len(h.rows()), 3)

    def test_daily_initiation_limit_and_reverse_pair_limit(self) -> None:
        h = self.scenario("daily_pairs")
        h.seed()
        h.tick("a", offer={"peer": "b", "kind": "gift", "slot": ""})
        h.tick("b", accept=False)
        h.tick("a")
        self.assert_settled(h, h.rows()[0], "rejected")

        h.tick("a", offer={"peer": "c", "kind": "gift", "slot": ""})
        h.tick("b", offer={"peer": "a", "kind": "gift", "slot": ""})
        self.assertEqual(len(h.rows()), 1)

        row = h.complete("b", "c")
        self.assert_settled(h, row, "done")
        self.assertEqual(len(h.rows()), 2)

    def test_three_role_triangle_allows_two_successes_each(self) -> None:
        h = self.scenario("triangle")
        h.seed()
        for inviter, invitee in (("a", "b"), ("b", "c"), ("c", "a")):
            self.assert_settled(h, h.complete(inviter, invitee), "done")
        rows = h.rows()
        self.assertEqual(len({row["id"] for row in rows}), 3)
        for cid in h.profiles:
            successes = [
                row for row in rows
                if row["status"] == "done" and cid in (row["a"], row["b"])
            ]
            self.assertEqual(len(successes), 2)
            self.assertEqual(
                sum(entry["effects"] for entry in h.wallets[cid].entries()), 2
            )

    def test_never_online_and_stale_peer_cannot_receive_invitation(self) -> None:
        h = self.scenario("offline")
        offer = {"peer": "b", "kind": "gift", "slot": ""}
        h.tick("a", offer=offer)
        self.assertEqual(h.rows(), [])
        h.tick("b", NOW - timedelta(minutes=8))
        h.tick("a", offer=offer)
        self.assertEqual(h.rows(), [])
        h.tick("b")
        h.tick("a", offer=offer)
        self.assertEqual(len(h.rows()), 1)

    def test_heartbeat_seven_minute_boundary(self) -> None:
        for seconds, expected in ((420, 1), (421, 0), (-1, 0)):
            with self.subTest(age_seconds=seconds):
                h = self.scenario(f"heartbeat_{seconds}")
                h.tick("b", NOW - timedelta(seconds=seconds))
                h.tick("a", offer={"peer": "b", "kind": "gift", "slot": ""})
                self.assertEqual(len(h.rows()), expected)

    def test_pending_expires_and_absent_role_finishes_after_reconnect(self) -> None:
        h = self.scenario("pending_expiry")
        h.seed()
        h.tick("a", offer={"peer": "b", "kind": "gift", "slot": ""})
        later = NOW + timedelta(minutes=15)
        h.tick("a", later)
        row = h.rows()[0]
        self.assertEqual(row["status"], "expired")
        self.assertEqual((row["ack_a"], row["ack_b"]), (1, 0))
        self.assertEqual(h.wallets["b"].finish_calls, [])
        h.tick("b", later)
        self.assert_settled(h, h.rows()[0], "expired")
        for cid in ("a", "b"):
            self.assertEqual(h.wallets[cid].balance, 100)
            self.assertEqual(h.wallets[cid].reserve_calls, [])

    def test_partial_reservation_expires_and_refunds_on_reconnect(self) -> None:
        h = self.scenario("reserved_expiry")
        h.seed()
        h.tick("a", offer={"peer": "b", "kind": "meal_aa", "slot": "lunch"})
        h.tick("b")
        self.assertEqual(h.wallets["b"].balance, 82)
        deadline = NOW.replace(hour=11, minute=0)
        h.tick("a", deadline)
        self.assertEqual(h.rows()[0]["status"], "expired")
        self.assertEqual(h.wallets["b"].balance, 82)
        h.tick("b", deadline)
        self.assert_settled(h, h.rows()[0], "expired")
        self.assertEqual(h.wallets["a"].balance, 100)
        self.assertEqual(h.wallets["b"].balance, 100)

    def test_peer_goes_offline_before_second_reservation(self) -> None:
        h = self.scenario("offline_accepted")
        h.seed()
        h.tick("a", offer={"peer": "b", "kind": "meal_aa", "slot": "lunch"})
        h.tick("b")
        later = NOW + timedelta(minutes=8)
        h.tick("a", later)
        self.assertEqual(h.rows()[0]["status"], "rejected")
        self.assertEqual(h.wallets["a"].reserve_calls, [])
        h.tick("b", later)
        self.assert_settled(h, h.rows()[0], "rejected")
        self.assertEqual(h.wallets["b"].balance, 100)

    def test_active_rejection_never_deducts(self) -> None:
        h = self.scenario("decline")
        h.seed()
        h.tick("a", offer={"peer": "b", "kind": "meal_treat", "slot": "lunch"})
        h.tick("b", accept=False)
        h.tick("a")
        self.assert_settled(h, h.rows()[0], "rejected")
        self.assertEqual(len(h.decisions), 1)
        for cid in ("a", "b"):
            self.assertEqual(h.wallets[cid].reserve_calls, [])
            self.assertEqual(h.wallets[cid].balance, 100)

    def test_second_role_insufficient_funds_refunds_first_reservation(self) -> None:
        h = self.scenario("refund", balances={"a": 0})
        h.seed()
        h.tick("a", offer={"peer": "b", "kind": "meal_aa", "slot": "lunch"})
        h.tick("b")
        self.assertEqual(h.wallets["b"].balance, 82)
        h.tick("a")
        self.assertEqual(h.rows()[0]["status"], "rejected")
        h.tick("b")
        self.assert_settled(h, h.rows()[0], "rejected")
        self.assertEqual(h.wallets["a"].balance, 0)
        self.assertEqual(h.wallets["b"].balance, 100)
        self.assertEqual(len(h.wallets["a"].reserve_calls), 1)
        self.assertEqual(len(h.wallets["b"].reserve_calls), 1)

    def test_reserve_response_loss_retries_after_restart_without_double_charge(
        self,
    ) -> None:
        h = self.scenario("reserve_retry")
        h.seed()
        h.tick("a", offer={"peer": "b", "kind": "meal_aa", "slot": "lunch"})
        h.wallets["b"].raise_after_reserve = True
        h.tick("b")
        row = h.rows()[0]
        self.assertEqual(row["status"], "accepted")
        self.assertEqual(row["reserved_b"], 0)
        self.assertEqual(h.wallets["b"].balance, 82)

        old_wallet = h.wallets["b"]
        h.wallets["b"] = LocalWallet(old_wallet.path, "b")
        h.board = Board(h.path)
        h.tick("b")
        h.tick("a")
        h.tick("b")
        self.assert_settled(h, h.rows()[0], "done")
        self.assertEqual(h.wallets["a"].balance, 82)
        self.assertEqual(h.wallets["b"].balance, 82)
        self.assertEqual(old_wallet.reserve_calls, [row["id"]])
        self.assertEqual(h.wallets["b"].reserve_calls, [row["id"]])

    def test_finish_response_loss_retries_without_duplicate_effect(self) -> None:
        h = self.scenario("finish_retry")
        h.seed()
        h.tick("a", offer={"peer": "b", "kind": "gift", "slot": ""})
        h.tick("b")
        h.wallets["a"].raise_after_finish = True
        h.tick("a")
        row = h.rows()[0]
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["ack_a"], 0)
        self.assertEqual(h.wallets["a"].entries()[0]["effects"], 1)

        old_wallet = h.wallets["a"]
        h.wallets["a"] = LocalWallet(old_wallet.path, "a")
        h.board = Board(h.path)
        h.tick("a")
        h.tick("b")
        self.assert_settled(h, h.rows()[0], "done")
        self.assertEqual(h.wallets["a"].balance, 88)
        self.assertEqual(old_wallet.finish_calls, [(row["id"], "done")])
        self.assertEqual(
            h.wallets["a"].finish_calls, [(row["id"], "done")]
        )

    def test_shared_rollback_replays_committed_local_callbacks_safely(self) -> None:
        h = self.scenario("shared_rollback")
        h.seed()
        h.tick("a", offer={"peer": "b", "kind": "meal_aa", "slot": "lunch"})
        h.tick("b")
        with self.assertRaisesRegex(RuntimeError, "共享事务"):
            h.tick("a", board=RollbackOnceBoard(h.path))

        row = h.rows()[0]
        self.assertEqual(row["status"], "accepted")
        self.assertEqual((row["reserved_a"], row["ack_a"]), (0, 0))
        self.assertEqual(h.wallets["a"].balance, 82)
        self.assertEqual(h.wallets["a"].entries()[0]["effects"], 1)

        h.board = Board(h.path)
        h.tick("a")
        h.tick("b")
        self.assert_settled(h, h.rows()[0], "done")
        self.assertEqual(h.wallets["a"].balance, 82)
        self.assertEqual(h.wallets["b"].balance, 82)
        self.assertEqual(h.wallets["a"].reserve_calls, [row["id"], row["id"]])
        self.assertEqual(
            h.wallets["a"].finish_calls,
            [(row["id"], "done"), (row["id"], "done")],
        )

    def test_refund_response_loss_does_not_refund_twice(self) -> None:
        h = self.scenario("refund_retry", balances={"a": 0})
        h.seed()
        h.tick("a", offer={"peer": "b", "kind": "meal_aa", "slot": "lunch"})
        h.tick("b")
        h.tick("a")
        h.wallets["b"].raise_after_finish = True
        h.tick("b")
        self.assertEqual(h.wallets["b"].balance, 100)
        self.assertEqual(h.rows()[0]["ack_b"], 0)
        h.tick("b")
        self.assert_settled(h, h.rows()[0], "rejected")
        self.assertEqual(h.wallets["b"].balance, 100)
        self.assertEqual(len(h.wallets["b"].finish_calls), 2)

    def test_city_mutual_peers_and_busy_gate_proposals(self) -> None:
        cases = (
            ("different_city", "b", "city", "另一座城"),
            ("missing_reverse_peer", "b", "peers", ["c"]),
            ("missing_forward_peer", "a", "peers", ["c"]),
            ("inviter_busy", "a", "busy", True),
            ("invitee_busy", "b", "busy", True),
        )
        for label, cid, key, value in cases:
            with self.subTest(case=label):
                h = self.scenario(label)
                h.profiles[cid][key] = value
                h.seed()
                h.tick("a", offer={"peer": "b", "kind": "gift", "slot": ""})
                self.assertEqual(h.rows(), [])

    def test_eligibility_rechecked_before_acceptance_and_each_reservation(
        self,
    ) -> None:
        for phase in ("before_accept", "before_second_reserve"):
            with self.subTest(phase=phase):
                h = self.scenario(phase)
                h.seed()
                h.tick(
                    "a",
                    offer={"peer": "b", "kind": "meal_aa", "slot": "lunch"},
                )
                if phase == "before_accept":
                    h.profiles["b"]["city"] = "另一座城"
                    h.tick("b")
                    self.assertEqual(h.decisions, [])
                else:
                    h.tick("b")
                    self.assertEqual(h.wallets["b"].balance, 82)
                    h.profiles["a"]["busy"] = True
                h.tick("a")
                h.tick("b")
                self.assert_settled(h, h.rows()[0], "rejected")
                self.assertEqual(h.wallets["a"].balance, 100)
                self.assertEqual(h.wallets["b"].balance, 100)
                self.assertEqual(h.wallets["a"].reserve_calls, [])

    def test_game_and_visit_specific_requirements(self) -> None:
        cases = (
            ("game_console", "game", "a", "console"),
            ("game_home", "game", "a", "home"),
            ("visit_sick", "visit", "b", "sick"),
            ("visit_health", "visit", "b", "health_enabled"),
        )
        for label, kind, cid, key in cases:
            with self.subTest(case=label):
                h = self.scenario(label)
                h.profiles[cid][key] = False
                h.seed()
                h.tick("a", offer={"peer": "b", "kind": kind, "slot": ""})
                self.assertEqual(h.rows(), [])

    def test_meal_invitation_window_boundaries_and_deadlines(self) -> None:
        cases = (
            ("lunch", 10, 29, 59, False),
            ("lunch", 10, 30, 0, True),
            ("lunch", 10, 55, 59, True),
            ("lunch", 10, 56, 0, False),
            ("dinner", 16, 29, 59, False),
            ("dinner", 16, 30, 0, True),
            ("dinner", 16, 55, 59, True),
            ("dinner", 16, 56, 0, False),
        )
        for index, (slot, hour, minute, second, allowed) in enumerate(cases):
            with self.subTest(slot=slot, time=(hour, minute, second)):
                h = self.scenario(f"meal_window_{index}")
                now = NOW.replace(hour=hour, minute=minute, second=second)
                for profile in h.profiles.values():
                    profile["meal_slot"] = slot
                h.seed(now)
                h.tick(
                    "a", now,
                    offer={"peer": "b", "kind": "meal_aa", "slot": slot},
                )
                rows = h.rows()
                self.assertEqual(len(rows), int(allowed))
                if allowed:
                    deadline = now.replace(
                        hour=11 if slot == "lunch" else 17,
                        minute=0, second=0, microsecond=0,
                    )
                    self.assertEqual(rows[0]["deadline"], deadline.timestamp())
                    h.tick("a", deadline)
                    self.assertEqual(h.rows()[0]["status"], "expired")

    def test_meal_requires_both_profiles_to_match_requested_slot(self) -> None:
        for slot in ("dinner", ""):
            with self.subTest(invitee_slot=slot):
                h = self.scenario(f"meal_slot_{slot or 'empty'}")
                h.profiles["b"]["meal_slot"] = slot
                h.seed()
                h.tick(
                    "a",
                    offer={"peer": "b", "kind": "meal_aa", "slot": "lunch"},
                )
                self.assertEqual(h.rows(), [])

    def test_invalid_proposals_are_ignored(self) -> None:
        offers = (
            {"peer": "a", "kind": "gift", "slot": ""},
            {"peer": "unknown", "kind": "gift", "slot": ""},
            {"peer": "b", "kind": "unknown", "slot": ""},
            {"peer": "b", "kind": "gift", "slot": "lunch"},
            {"peer": "b", "kind": "gift"},
            {"peer": "b", "kind": "meal_aa", "slot": ""},
            {"peer": "b", "kind": ["gift"], "slot": ""},
        )
        for index, offer in enumerate(offers):
            with self.subTest(offer=offer):
                h = self.scenario(f"bad_offer_{index}")
                h.seed()
                h.tick("a", offer=offer)
                self.assertEqual(h.rows(), [])

    def test_callback_profile_mutation_does_not_modify_shared_profiles(self) -> None:
        h = self.scenario("copy_isolation")
        h.seed()

        def mutate_propose(me, others, now):
            me["name"] = "被修改的自己"
            me["peers"].clear()
            for other in others:
                other["name"] = "被修改的对方"
                other["peers"].clear()
            return {"peer": "b", "kind": "gift", "slot": ""}

        h.tick("a", propose=mutate_propose)

        def mutate_decide(me, other, event, now):
            me["peers"].clear()
            other["peers"].clear()
            event["cost_a"] = 999
            return True

        h.tick("b", decide=mutate_decide)
        h.tick("a")
        h.tick("b")
        self.assert_settled(h, h.rows()[0], "done")
        self.assertEqual(h.wallets["a"].balance, 88)
        event = json.loads(h.rows()[0]["payload"])
        self.assertEqual(event["a_name"], "角色a")
        self.assertEqual(event["b_name"], "角色b")
        with closing(sqlite3.connect(h.path)) as db:
            profiles = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM city_social_profiles_v1"
                )
            ]
        self.assertTrue(all(profile["peers"] for profile in profiles))

    def test_invalid_profiles_and_naive_datetime_fail_before_callbacks(self) -> None:
        invalid_values = (
            ("cid", ""),
            ("name", " "),
            ("city", ""),
            ("peers", "b"),
            ("peers", [1]),
            ("home", "家"),
            ("console", 1),
            ("busy", 0),
            ("sick", None),
            ("health_enabled", "true"),
            ("mood", "unknown"),
            ("balance", True),
            ("balance", float("nan")),
            ("balance", float("inf")),
            ("fullness", "50"),
            ("relations", {"b": True}),
            ("meal_slot", "breakfast"),
        )
        h = self.scenario("validation")
        calls = []

        def unexpected(*args):
            calls.append(args)
            raise AssertionError("无效输入不应调用回调")

        for key, value in invalid_values:
            with self.subTest(field=key, value=value):
                profile = dict(h.profiles["a"])
                profile[key] = value
                with self.assertRaises(ValueError):
                    h.board.step(
                        profile, NOW,
                        unexpected, unexpected, unexpected, unexpected,
                    )
        with self.assertRaises(ValueError):
            h.board.step(
                h.profiles["a"], NOW.replace(tzinfo=None),
                unexpected, unexpected, unexpected, unexpected,
            )
        self.assertEqual(calls, [])
        self.assertFalse(os.path.exists(h.path))

    def test_relative_board_path_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Board("relative_social_board.sqlite3")


if __name__ == "__main__":
    unittest.main()
