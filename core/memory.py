"""Five-class long-term memory system with deduplication, habit detection, and 3-way retrieval."""

from __future__ import annotations

import hashlib
from typing import Any

from .models import (
    ALLOWED_MEMORY_CLASSES,
    DEFAULT_HABIT_THRESHOLD_DAYS,
    DEFAULT_HABIT_THRESHOLD_VISITS,
    MEMORY_CATEGORIES,
    now_in_tz,
)
from .storage import CityLifeStorage


class MemoryManager:
    """Enforces the 5-class memory gate, visit counts, daily snapshots, and categorized retrieval."""

    def __init__(self, storage: CityLifeStorage, tz_name: str = "Asia/Shanghai") -> None:
        self.storage = storage
        self.tz_name = tz_name

    def planning_visit_history(self, character_id: str, target_date: str) -> list[dict[str, Any]]:
        """读取习惯统计窗口内每个地点的到访次数和最近到访日期。"""
        with self.storage._connect() as conn:
            rows = conn.execute(
                """
                SELECT poi_id, SUM(visit_count) AS visit_count, MAX(visit_date) AS created_at
                FROM poi_visits
                WHERE character_id = ? AND visit_date > date(?, ?) AND visit_date <= ?
                GROUP BY poi_id
                """,
                (character_id, target_date, f"-{DEFAULT_HABIT_THRESHOLD_DAYS} days", target_date),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def build_fingerprint(
        character_id: str,
        category: str,
        event_type: str,
        poi_id: str,
        key_phrase: str,
    ) -> str:
        """Create deterministic deduplication fingerprint for a memory event."""
        norm = f"{character_id}|{category}|{event_type}|{poi_id}|{key_phrase.strip().lower()}"
        return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:20]

    def record_poi_visit(
        self,
        character_id: str,
        poi_id: str,
        poi_name: str,
        visit_date: str | None = None,
        summary: str = "",
        utterance: str = "",
        image_ref: str = "",
    ) -> dict[str, Any]:
        """Log routine visit count and daily snapshot; promote exploration/habit if threshold met."""
        now_dt = now_in_tz(self.tz_name)
        v_date = visit_date or now_dt.strftime("%Y-%m-%d")
        now_iso = now_dt.isoformat()

        with self.storage._connect(immediate=True) as conn:
            total_before_row = conn.execute(
                "SELECT COALESCE(SUM(visit_count), 0) AS total FROM poi_visits WHERE character_id = ? AND poi_id = ?",
                (character_id, poi_id),
            ).fetchone()
            total_before = int(total_before_row["total"]) if total_before_row else 0

            conn.execute(
                """
                INSERT INTO poi_visits (character_id, poi_id, visit_date, visit_count, last_visited_at)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(character_id, poi_id, visit_date)
                DO UPDATE SET visit_count = visit_count + 1, last_visited_at = excluded.last_visited_at
                """,
                (character_id, poi_id, v_date, now_iso),
            )

            conn.execute(
                """
                INSERT INTO daily_snapshots (character_id, date, poi_id, poi_name, summary, utterance, image_ref, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    character_id,
                    v_date,
                    poi_id,
                    poi_name,
                    summary or f"去了{poi_name}",
                    utterance,
                    image_ref,
                    now_iso,
                ),
            )

            # Count distinct/total visits in the rolling window (e.g., last 14 days)
            recent_row = conn.execute(
                """
                SELECT COALESCE(SUM(visit_count), 0) AS cnt
                FROM poi_visits
                WHERE character_id = ? AND poi_id = ?
                  AND visit_date > date(?, ?)
                  AND visit_date <= ?
                """,
                (character_id, poi_id, v_date, f"-{DEFAULT_HABIT_THRESHOLD_DAYS} days", v_date),
            ).fetchone()
            recent_visits = int(recent_row["cnt"]) if recent_row else 1

        promoted: list[str] = []
        if total_before == 0 and not poi_id.startswith("daily_shop_"):
            ok, _ = self.record_long_term_memory(
                character_id=character_id,
                category="location",
                event_type="new_exploration",
                poi_id=poi_id,
                summary=f"【新探索】第一次来到{poi_name}：{summary or '记住了这里的环境氛围'}",
                dedup_key=f"first_visit_{poi_id}",
            )
            if ok:
                promoted.append("new_exploration")

        if recent_visits >= DEFAULT_HABIT_THRESHOLD_VISITS and not poi_id.startswith("daily_shop_"):
            ok, _ = self.record_long_term_memory(
                character_id=character_id,
                category="location",
                event_type="habit_preference",
                poi_id=poi_id,
                summary=f"【偏好印象】最近经常来{poi_name}（{DEFAULT_HABIT_THRESHOLD_DAYS}天内去过{recent_visits}次），这里快成常驻据点了",
                dedup_key=f"habit_{poi_id}_{v_date[:7]}",
            )
            if ok:
                promoted.append("habit_preference")

        return {
            "recorded_snapshot": True,
            "recent_visits": recent_visits,
            "promoted_memories": promoted,
        }

    def record_long_term_memory(
        self,
        character_id: str,
        category: str,
        event_type: str,
        summary: str,
        poi_id: str = "",
        dedup_key: str = "",
    ) -> tuple[bool, str]:
        """校验长期记忆类别；引擎生成的突发事件使用经验类别。"""
        is_unexpected_event = (category, event_type) == ("experience", "unexpected_event")
        if event_type not in ALLOWED_MEMORY_CLASSES and not is_unexpected_event:
            return (
                False,
                f"事件类型 '{event_type}' 不在五类长期记忆白名单内，已拦截（仅记打卡与当日快照）",
            )
        cat = category if is_unexpected_event or category in MEMORY_CATEGORIES else "location"
        normalized_summary = " ".join(summary.split()).casefold()
        fp = self.build_fingerprint(
            character_id, cat, event_type, poi_id,
            dedup_key.strip() if dedup_key.strip() else normalized_summary,
        )
        now_iso = now_in_tz(self.tz_name).isoformat()
        with self.storage._connect(immediate=True) as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO long_term_memories
                (character_id, category, event_type, poi_id, fingerprint, summary, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (character_id, cat, event_type, poi_id, fp, summary.strip(), now_iso),
            )
            inserted = cur.rowcount > 0
        if not inserted:
            return False, "相似记忆指纹已存在，自动去重跳过"
        return True, fp

    def retrieve_memories(
        self,
        character_id: str,
        poi_id: str = "",
        limit_per_category: int = 2,
    ) -> dict[str, list[dict[str, Any]]]:
        """Retrieve categorized memories (location / relation / mood) without overflowing prompt."""
        results: dict[str, list[dict[str, Any]]] = {
            "location": [],
            "relation": [],
            "mood": [],
        }
        with self.storage._connect() as conn:
            if poi_id:
                loc_rows = conn.execute(
                    """
                    SELECT id, category, event_type, poi_id, summary, created_at
                    FROM long_term_memories
                    WHERE character_id = ? AND category = 'location' AND poi_id = ?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (character_id, poi_id, limit_per_category),
                ).fetchall()
            else:
                loc_rows = conn.execute(
                    """
                    SELECT id, category, event_type, poi_id, summary, created_at
                    FROM long_term_memories
                    WHERE character_id = ? AND category = 'location'
                    ORDER BY id DESC LIMIT ?
                    """,
                    (character_id, limit_per_category),
                ).fetchall()
            results["location"] = [dict(r) for r in loc_rows]

            for cat in ("relation", "mood", "experience"):
                rows = conn.execute(
                    """
                    SELECT id, category, event_type, poi_id, summary, created_at
                    FROM long_term_memories
                    WHERE character_id = ? AND category = ?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (character_id, cat, limit_per_category),
                ).fetchall()
                if rows or cat in results:
                    results[cat] = [dict(r) for r in rows]

        return results

    def list_daily_snapshots(self, character_id: str, date_str: str) -> list[dict[str, Any]]:
        with self.storage._connect() as conn:
            rows = conn.execute(
                """
                SELECT poi_id, poi_name, summary, utterance, image_ref, created_at
                FROM daily_snapshots
                WHERE character_id = ? AND date = ?
                ORDER BY id ASC
                """,
                (character_id, date_str),
            ).fetchall()
        return [dict(r) for r in rows]
