"""共享 SQLite 邀请板；只调用当前角色的本地回调。"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import uuid
from datetime import datetime, timedelta
from typing import Callable

try:
    from astrbot.api import logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
    logger = _NullLogger()


_COSTS = {
    "meal_aa": (18, 18),
    "meal_treat": (36, 0),
    "gift": (12, 0),
    "game": (0, 0),
    "visit": (10, 0),
}
_ONLINE_SECONDS = 7 * 60
_RETENTION_SECONDS = 7 * 86400


def _copy(value):
    """使用 JSON 深拷贝，隔离回调对共享资料的修改。"""
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _report(action: str, event_id: str, exc: Exception) -> None:
    logger.error(
        f"城市社交邀请板 {action} 失败，将重试："
        f"event={event_id}, error={type(exc).__name__}"
    )


def _check_profile(value: dict) -> dict:
    """校验公开资料，不读取其他实例的本地数据。"""
    if not isinstance(value, dict):
        raise ValueError("社交资料必须是 JSON 对象")
    result = _copy(value)
    for key in ("cid", "name", "city"):
        if not isinstance(result.get(key), str) or not result[key].strip():
            raise ValueError(f"社交资料 {key} 必须是非空字符串")
    peers = result.get("peers")
    if not isinstance(peers, list) or any(
        not isinstance(peer, str) or not peer for peer in peers
    ):
        raise ValueError("社交资料 peers 必须是角色 ID 字符串列表")
    for key in ("busy", "sick", "health_enabled", "home", "console"):
        if not isinstance(result.get(key), bool):
            raise ValueError(f"社交资料 {key} 必须是布尔值")
    if result.get("mood") not in ("negative", "positive", "tired", "neutral"):
        raise ValueError("社交资料 mood 无效")
    for key in ("balance", "fullness"):
        number = result.get(key)
        if (
            isinstance(number, bool)
            or not isinstance(number, (int, float))
            or not math.isfinite(number)
        ):
            raise ValueError(f"社交资料 {key} 必须是有限数值")
    relations = result.get("relations")
    if not isinstance(relations, dict) or any(
        not isinstance(peer, str)
        or not isinstance(score, int)
        or isinstance(score, bool)
        for peer, score in relations.items()
    ):
        raise ValueError("社交资料 relations 必须是角色 ID 到整数的映射")
    if result.get("meal_slot") not in ("lunch", "dinner", ""):
        raise ValueError("社交资料 meal_slot 无效")
    return result


class Board:
    """使用 BEGIN IMMEDIATE 串行协调邀请、预扣与终态确认。

    reserve 和 finish 必须在本地按事件 ID 幂等。回调成功后共享事务
    仍可能回滚，因此回调可能重复执行。finish 必须允许未预扣事件，
    完成事件结算，或为拒绝、过期事件退款。

    回调必须同步、尽快返回，且不得递归调用共享邀请板。
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = os.fspath(path)
        if not isinstance(self.path, str) or not os.path.isabs(self.path):
            raise ValueError("共享邀请板必须配置明确的绝对文件路径")

    @staticmethod
    def _schema(db: sqlite3.Connection) -> None:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS city_social_profiles_v1 (
                cid TEXT PRIMARY KEY,
                heartbeat REAL NOT NULL,
                payload TEXT NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS city_social_events_v1 (
                id TEXT PRIMARY KEY,
                a TEXT NOT NULL,
                b TEXT NOT NULL CHECK (a <> b),
                day TEXT NOT NULL,
                created REAL NOT NULL,
                deadline REAL NOT NULL,
                status TEXT NOT NULL CHECK (
                    status IN ('pending','accepted','done','rejected','expired')
                ),
                payload TEXT NOT NULL,
                reserved_a INTEGER NOT NULL DEFAULT 0,
                reserved_b INTEGER NOT NULL DEFAULT 0,
                ack_a INTEGER NOT NULL DEFAULT 0,
                ack_b INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS city_social_events_a_v1 "
            "ON city_social_events_v1(a, day, status)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS city_social_events_b_v1 "
            "ON city_social_events_v1(b, day, status)"
        )

    @staticmethod
    def _event(row) -> dict:
        event = json.loads(row["payload"])
        event["status"] = row["status"]
        return event

    @staticmethod
    def _occupied(db: sqlite3.Connection, cid: str) -> bool:
        return db.execute(
            """
            SELECT 1 FROM city_social_events_v1
            WHERE (a = ? OR b = ?) AND (
                status IN ('pending', 'accepted')
                OR (a = ? AND ack_a = 0)
                OR (b = ? AND ack_b = 0)
            ) LIMIT 1
            """,
            (cid, cid, cid, cid),
        ).fetchone() is not None

    @staticmethod
    def _successes(db: sqlite3.Connection, cid: str, day: str) -> int:
        return db.execute(
            """
            SELECT COUNT(*) FROM city_social_events_v1
            WHERE day = ? AND status = 'done' AND (a = ? OR b = ?)
            """,
            (day, cid, cid),
        ).fetchone()[0]

    @staticmethod
    def _public(
        db: sqlite3.Connection, cid: str, stamp: float
    ) -> dict | None:
        row = db.execute(
            "SELECT heartbeat, payload FROM city_social_profiles_v1 WHERE cid = ?",
            (cid,),
        ).fetchone()
        if row is None or not 0 <= stamp - row["heartbeat"] <= _ONLINE_SECONDS:
            return None
        return json.loads(row["payload"])

    def _eligible(self, db: sqlite3.Connection, row, now: datetime) -> bool:
        """在接受和每次预扣前重新检查双方最新公开状态。"""
        stamp = now.timestamp()
        if stamp >= row["deadline"] or row["day"] != now.date().isoformat():
            return False
        event = self._event(row)
        a = self._public(db, row["a"], stamp)
        b = self._public(db, row["b"], stamp)
        if a is None or b is None:
            return False
        if (
            a["city"] != b["city"]
            or b["cid"] not in a["peers"]
            or a["cid"] not in b["peers"]
            or a["busy"]
            or b["busy"]
        ):
            return False
        if any(
            self._successes(db, cid, row["day"]) >= 2
            for cid in (row["a"], row["b"])
        ):
            return False
        kind = event["kind"]
        if kind in ("meal_aa", "meal_treat"):
            return a["meal_slot"] == b["meal_slot"] == event["slot"]
        if kind == "game":
            return a["console"] and a["home"]
        if kind == "visit":
            return b["health_enabled"] and b["sick"]
        return kind == "gift"

    @staticmethod
    def _terminal_callbacks(
        db: sqlite3.Connection, cid: str, finish: Callable[[dict], None]
    ) -> None:
        rows = db.execute(
            """
            SELECT * FROM city_social_events_v1
            WHERE status IN ('done', 'rejected', 'expired')
              AND ((a = ? AND ack_a = 0) OR (b = ? AND ack_b = 0))
            ORDER BY created, id
            """,
            (cid, cid),
        ).fetchall()
        for row in rows:
            try:
                finish(Board._event(row))
            except Exception as exc:
                _report("finish", row["id"], exc)
                continue
            column = "ack_a" if row["a"] == cid else "ack_b"
            db.execute(
                f"UPDATE city_social_events_v1 SET {column} = 1 WHERE id = ?",
                (row["id"],),
            )

    def _advance(
        self,
        db: sqlite3.Connection,
        cid: str,
        now: datetime,
        decide: Callable[[dict, dict, dict, datetime], bool],
        reserve: Callable[[dict], bool],
    ) -> None:
        rows = db.execute(
            """
            SELECT * FROM city_social_events_v1
            WHERE (a = ? OR b = ?) AND status IN ('pending', 'accepted')
            ORDER BY created, id
            """,
            (cid, cid),
        ).fetchall()
        for row in rows:
            if row["status"] == "pending":
                if row["b"] != cid:
                    continue
                accepted = False
                if self._eligible(db, row, now):
                    me = self._public(db, cid, now.timestamp())
                    other = self._public(db, row["a"], now.timestamp())
                    try:
                        accepted = decide(
                            _copy(me), _copy(other), self._event(row), now
                        ) is True
                    except Exception as exc:
                        _report("decide", row["id"], exc)
                        continue
                db.execute(
                    "UPDATE city_social_events_v1 SET status = ? WHERE id = ?",
                    ("accepted" if accepted else "rejected", row["id"]),
                )
                if not accepted:
                    continue
                row = db.execute(
                    "SELECT * FROM city_social_events_v1 WHERE id = ?",
                    (row["id"],),
                ).fetchone()

            if not self._eligible(db, row, now):
                db.execute(
                    "UPDATE city_social_events_v1 SET status = 'rejected' "
                    "WHERE id = ?",
                    (row["id"],),
                )
                continue
            column = "reserved_a" if row["a"] == cid else "reserved_b"
            if not row[column]:
                try:
                    reserved = reserve(self._event(row))
                except Exception as exc:
                    # 本地扣款可能已提交；幂等重试，或到期后幂等退款。
                    _report("reserve", row["id"], exc)
                    continue
                if reserved is not True:
                    db.execute(
                        "UPDATE city_social_events_v1 SET status = 'rejected' "
                        "WHERE id = ?",
                        (row["id"],),
                    )
                    continue
                db.execute(
                    f"UPDATE city_social_events_v1 SET {column} = 1 WHERE id = ?",
                    (row["id"],),
                )
            db.execute(
                """
                UPDATE city_social_events_v1 SET status = 'done'
                WHERE id = ? AND status = 'accepted'
                  AND reserved_a = 1 AND reserved_b = 1
                """,
                (row["id"],),
            )

    def _propose(
        self,
        db: sqlite3.Connection,
        me: dict,
        now: datetime,
        propose: Callable[[dict, list[dict], datetime], dict | None],
    ) -> None:
        cid = me["cid"]
        day = now.date().isoformat()
        if (
            me["busy"]
            or self._occupied(db, cid)
            or self._successes(db, cid, day) >= 2
            or db.execute(
                "SELECT 1 FROM city_social_events_v1 "
                "WHERE a = ? AND day = ? LIMIT 1",
                (cid, day),
            ).fetchone()
        ):
            return
        others = []
        for peer in dict.fromkeys(me["peers"]):
            if peer == cid or self._occupied(db, peer):
                continue
            other = self._public(db, peer, now.timestamp())
            if (
                other is None
                or other["city"] != me["city"]
                or cid not in other["peers"]
                or other["busy"]
                or self._successes(db, peer, day) >= 2
            ):
                continue
            if db.execute(
                """
                SELECT 1 FROM city_social_events_v1
                WHERE day = ? AND ((a = ? AND b = ?) OR (a = ? AND b = ?))
                LIMIT 1
                """,
                (day, cid, peer, peer, cid),
            ).fetchone():
                continue
            others.append(other)
        if not others:
            return
        try:
            proposal = propose(_copy(me), _copy(others), now)
        except Exception as exc:
            _report("propose", "", exc)
            return
        if not isinstance(proposal, dict):
            return
        peer = proposal.get("peer")
        kind = proposal.get("kind")
        slot = proposal.get("slot")
        if not isinstance(kind, str) or kind not in _COSTS:
            return
        other = next((item for item in others if item["cid"] == peer), None)
        if other is None:
            return
        deadline = now + timedelta(minutes=15)
        if kind in ("meal_aa", "meal_treat"):
            if not isinstance(slot, str):
                return
            hour = {"lunch": 10, "dinner": 16}.get(slot)
            if hour is None:
                return
            start = now.replace(hour=hour, minute=30, second=0, microsecond=0)
            end = start.replace(minute=56)
            if not start <= now < end:
                return
            deadline = start.replace(hour=hour + 1, minute=0)
        elif slot != "":
            return
        event = {
            "id": uuid.uuid4().hex,
            "a": cid,
            "b": peer,
            "a_name": me["name"],
            "b_name": other["name"],
            "kind": kind,
            "slot": slot,
            "day": day,
            "cost_a": _COSTS[kind][0],
            "cost_b": _COSTS[kind][1],
            "status": "pending",
        }
        candidate = {
            **event,
            "deadline": deadline.timestamp(),
            "payload": json.dumps(event, ensure_ascii=False, allow_nan=False),
        }
        if not self._eligible(db, candidate, now):
            return
        db.execute(
            """
            INSERT INTO city_social_events_v1
                (id, a, b, day, created, deadline, status, payload)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (
                event["id"],
                cid,
                peer,
                day,
                now.timestamp(),
                deadline.timestamp(),
                candidate["payload"],
            ),
        )

    def step(
        self,
        profile: dict,
        now: datetime,
        propose: Callable[[dict, list[dict], datetime], dict | None],
        decide: Callable[[dict, dict, dict, datetime], bool],
        reserve: Callable[[dict], bool],
        finish: Callable[[dict], None],
    ) -> None:
        """每三分钟由本机角色调用；只操作该角色的本地回调。"""
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise ValueError("社交邀请板 now 必须是带时区的 datetime")
        me = _check_profile(profile)
        stamp = now.timestamp()
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA synchronous = FULL")
            db.execute("BEGIN IMMEDIATE")
            self._schema(db)
            db.execute(
                """
                INSERT INTO city_social_profiles_v1(cid, heartbeat, payload)
                VALUES (?, ?, ?)
                ON CONFLICT(cid) DO UPDATE SET
                    heartbeat = excluded.heartbeat, payload = excluded.payload
                """,
                (
                    me["cid"],
                    stamp,
                    json.dumps(me, ensure_ascii=False, allow_nan=False),
                ),
            )
            db.execute(
                """
                UPDATE city_social_events_v1 SET status = 'expired'
                WHERE status IN ('pending', 'accepted') AND deadline <= ?
                """,
                (stamp,),
            )
            self._advance(db, me["cid"], now, decide, reserve)
            self._terminal_callbacks(db, me["cid"], finish)
            self._propose(db, me, now, propose)
            db.execute(
                """
                DELETE FROM city_social_events_v1
                WHERE status IN ('done', 'rejected', 'expired')
                  AND ack_a = 1 AND ack_b = 1 AND deadline < ?
                  AND day < ?
                """,
                (stamp - _RETENTION_SECONDS, now.date().isoformat()),
            )
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()
