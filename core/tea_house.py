"""Atomic tea-house broadcast cooldown and single-poster lock across instances."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .models import (
    DEFAULT_TEA_HOUSE_COOLDOWN_MINUTES,
    DEFAULT_TEA_HOUSE_MAX_DAILY,
    now_in_tz,
    parse_iso_dt,
)
from .storage import CityLifeStorage


class TeaHouseCoordinator:
    """Enforces strict daily post cap (<=2), 90-min cooldown, and single-instance poster lock."""

    def __init__(
        self,
        storage: CityLifeStorage,
        max_daily: int = DEFAULT_TEA_HOUSE_MAX_DAILY,
        cooldown_minutes: int = DEFAULT_TEA_HOUSE_COOLDOWN_MINUTES,
        tz_name: str = "Asia/Shanghai",
    ) -> None:
        self.storage = storage
        self.max_daily = max_daily
        self.cooldown_minutes = cooldown_minutes
        self.tz_name = tz_name

    def acquire_post_slot(
        self,
        group_id: str,
        character_id: str,
        slot_key: str,
        content: str,
        now: datetime | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        """Atomically try to claim the tea-house broadcast right for a group/slot.

        Returns (allowed, reason, status_info).
        """
        if not group_id.strip():
            return False, "?????????", {}

        curr = now or now_in_tz(self.tz_name)
        post_date = curr.strftime("%Y-%m-%d")

        with self.storage._connect(immediate=True) as conn:
            # 1. Single-poster lock: if another character/instance already claimed this slot
            slot_row = conn.execute(
                """
                SELECT character_id, posted_at FROM tea_house_posts
                WHERE group_id = ? AND post_date = ? AND slot_key = ?
                """,
                (group_id, post_date, slot_key),
            ).fetchone()
            if slot_row:
                return (
                    False,
                    f"????????? {slot_row['character_id']} ???????????\u9759\u9ed8",
                    {"locked_by": slot_row["character_id"]},
                )

            # 2. Hard daily post cap (<= 2 per day per group)
            rows = conn.execute(
                """
                SELECT character_id, posted_at FROM tea_house_posts
                WHERE group_id = ? AND post_date = ?
                ORDER BY id DESC
                """,
                (group_id, post_date),
            ).fetchall()
            if len(rows) >= self.max_daily:
                return (
                    False,
                    f"??????????\u4e0a\u9650?{self.max_daily} ?????????",
                    {"today_count": len(rows), "max_daily": self.max_daily},
                )

            # 3. Hard interval cooldown (>= 90 minutes between posts in the same group)
            last_row = conn.execute(
                "SELECT posted_at FROM tea_house_posts WHERE group_id = ? ORDER BY id DESC LIMIT 1",
                (group_id,),
            ).fetchone()
            if last_row:
                last_dt = parse_iso_dt(last_row["posted_at"], self.tz_name)
                elapsed_min = (curr - last_dt).total_seconds() / 60.0
                if elapsed_min < self.cooldown_minutes:
                    remain = int(round(self.cooldown_minutes - elapsed_min))
                    return (
                        False,
                        f"????????? {int(elapsed_min)} ?????\u51b7\u5374 {remain} ??",
                        {"remaining_minutes": remain, "today_count": len(rows)},
                    )

            conn.execute(
                """
                INSERT INTO tea_house_posts (group_id, post_date, character_id, slot_key, content, posted_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (group_id, post_date, character_id, slot_key, content, curr.isoformat()),
            )

            return (
                True,
                "?????????????????",
                {"today_count": len(rows) + 1, "max_daily": self.max_daily},
            )

    def release_post_slot(self, group_id: str, slot_key: str, posted_at: str | None = None) -> bool:
        """Release a claimed slot when the downstream message send failed."""
        with self.storage._connect(immediate=True) as conn:
            if posted_at:
                cur = conn.execute(
                    "DELETE FROM tea_house_posts WHERE group_id = ? AND slot_key = ? AND posted_at = ?",
                    (group_id, slot_key, posted_at),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM tea_house_posts WHERE group_id = ? AND slot_key = ?",
                    (group_id, slot_key),
                )
        return cur.rowcount > 0


    def status(self, group_id: str, now: datetime | None = None) -> dict[str, Any]:
        curr = now or now_in_tz(self.tz_name)
        post_date = curr.strftime("%Y-%m-%d")
        with self.storage._connect() as conn:
            rows = conn.execute(
                "SELECT character_id, slot_key, posted_at FROM tea_house_posts WHERE group_id = ? AND post_date = ? ORDER BY id DESC",
                (group_id, post_date),
            ).fetchall()
        cooldown_left = 0
        with self.storage._connect() as conn:
            last_row = conn.execute(
                "SELECT posted_at FROM tea_house_posts WHERE group_id = ? ORDER BY id DESC LIMIT 1",
                (group_id,),
            ).fetchone()
        if last_row:
            last_dt = parse_iso_dt(last_row["posted_at"], self.tz_name)
            elapsed = (curr - last_dt).total_seconds() / 60.0
            if elapsed < self.cooldown_minutes:
                cooldown_left = int(round(self.cooldown_minutes - elapsed))
        return {
            "group_id": group_id,
            "date": post_date,
            "today_count": len(rows),
            "max_daily": self.max_daily,
            "cooldown_remaining_minutes": cooldown_left,
            "posts": [dict(r) for r in rows],
        }

