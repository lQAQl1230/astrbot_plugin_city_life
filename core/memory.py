"""Five-class long-term memory system with deduplication, habit detection, and 3-way retrieval."""

from __future__ import annotations

from contextlib import nullcontext
import hashlib
import json
import re
import unicodedata
from typing import Any

from .models import (
    ALLOWED_MEMORY_CLASSES,
    DEFAULT_HABIT_THRESHOLD_DAYS,
    DEFAULT_HABIT_THRESHOLD_VISITS,
    MEMORY_CATEGORIES,
    now_in_tz,
)
from .storage import CityLifeStorage


def _canonical_relation_summary(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    compact = "".join(
        char for char in normalized
        if unicodedata.category(char)[0] not in "PSZ" and char not in "\t\n\v\f\r\ufeff"
    )
    return re.sub(r"偶遇(?:了)?(?:同城的)?", "偶遇", compact)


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
        dedup_key: str = "", *, transaction=None,
    ) -> tuple[bool, str]:
        """校验长期记忆类别；引擎生成的突发事件使用经验类别。"""
        is_unexpected_event = (category, event_type) == ("experience", "unexpected_event")
        if event_type not in ALLOWED_MEMORY_CLASSES and not is_unexpected_event:
            return (
                False,
                f"事件类型 '{event_type}' 不在五类长期记忆白名单内，已拦截（仅记打卡与当日快照）",
            )
        cat = category if is_unexpected_event or category in MEMORY_CATEGORIES else "location"
        if cat == "relation":
            return self._record_relation(character_id, event_type, summary.strip(), poi_id, dedup_key.strip())
        normalized_summary = " ".join(summary.split()).casefold()
        fp = self.build_fingerprint(
            character_id, cat, event_type, poi_id,
            dedup_key.strip() if dedup_key.strip() else normalized_summary,
        )
        now_iso = now_in_tz(self.tz_name).isoformat()
        with (nullcontext(transaction) if transaction is not None else self.storage._connect(immediate=True)) as conn:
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

    def _record_relation(
        self, character_id: str, event_type: str, summary: str, poi_id: str, dedup_key: str,
    ) -> tuple[bool, str]:
        now_iso = now_in_tz(self.tz_name).isoformat()
        day = now_iso[:10]
        canonical = _canonical_relation_summary(summary)
        explicit_fp = (
            self.build_fingerprint(character_id, "relation", event_type, poi_id, dedup_key)
            if dedup_key else ""
        )
        with self.storage._connect(immediate=True) as conn:
            # 首条记录贡献一次；辅助表只记折叠到原记录的额外投递。
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS relation_memory_counts (
                    character_id TEXT NOT NULL,
                    delivery_key TEXT NOT NULL,
                    memory_id INTEGER NOT NULL REFERENCES long_term_memories(id) ON DELETE CASCADE,
                    occurrences INTEGER NOT NULL,
                    PRIMARY KEY (character_id, delivery_key)
                )
                """
            )
            if explicit_fp and conn.execute(
                """
                SELECT 1 FROM long_term_memories WHERE character_id = ? AND fingerprint = ?
                UNION ALL
                SELECT 1 FROM relation_memory_counts WHERE character_id = ? AND delivery_key = ?
                LIMIT 1
                """,
                (character_id, explicit_fp, character_id, explicit_fp),
            ).fetchone() is not None:
                return False, "相似记忆指纹已存在，自动去重跳过"

            candidates = conn.execute(
                """
                SELECT id, fingerprint, summary FROM long_term_memories
                WHERE character_id = ? AND category = 'relation' AND poi_id = ?
                  AND event_type = ? AND substr(created_at, 1, 10) = ?
                ORDER BY id DESC
                """,
                (character_id, poi_id, event_type, day),
            )
            anchor = next((row for row in candidates if _canonical_relation_summary(row["summary"]) == canonical), None)
            candidates.close()
            if anchor is not None:
                conn.execute(
                    """
                    INSERT INTO relation_memory_counts (character_id, delivery_key, memory_id, occurrences)
                    VALUES (?, ?, ?, 1)
                    ON CONFLICT (character_id, delivery_key)
                    DO UPDATE SET occurrences = occurrences + 1
                    """,
                    (character_id, explicit_fp or f"anonymous:{anchor['id']}", anchor["id"]),
                )
                return True, explicit_fp or anchor["fingerprint"]

            # 与旧指纹及显式投递键分开，允许无键事件在不同日期各自成组。
            identity = json.dumps([character_id, day, event_type, poi_id, canonical], ensure_ascii=False)
            fingerprint = explicit_fp or "relation-day:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
            conn.execute(
                """
                INSERT INTO long_term_memories
                (character_id, category, event_type, poi_id, fingerprint, summary, created_at)
                VALUES (?, 'relation', ?, ?, ?, ?, ?)
                """,
                (character_id, event_type, poi_id, fingerprint, summary, now_iso),
            )
        return True, fingerprint

    @staticmethod
    def _retrieve_relations(conn: Any, character_id: str, limit: int) -> list[dict[str, Any]]:
        if limit == 0:
            return []
        # 在同一个读快照内检查辅助表并读取计数，兼容尚未写入新记录的旧库。
        if not conn.in_transaction:
            conn.execute("BEGIN")
        counts = {}
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'relation_memory_counts'"
        ).fetchone() is not None:
            counts = {
                row[0]: row[1]
                for row in conn.execute(
                    """
                    SELECT memory_id, SUM(occurrences) FROM relation_memory_counts
                    WHERE character_id = ? GROUP BY memory_id
                    """,
                    (character_id,),
                )
            }
        groups: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for row in conn.execute(
            """
            SELECT id, category, event_type, poi_id, summary, created_at
            FROM long_term_memories
            WHERE character_id = ? AND category = 'relation'
            ORDER BY id DESC
            """,
            (character_id,),
        ):
            key = (row["created_at"][:10], row["event_type"], row["poi_id"], _canonical_relation_summary(row["summary"]))
            occurrences = 1 + counts.get(row["id"], 0)
            if key in groups:
                groups[key]["occurrences"] += occurrences
            elif limit < 0 or len(groups) < limit:
                groups[key] = dict(row, occurrences=occurrences)
        return list(groups.values())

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

            results["relation"] = self._retrieve_relations(conn, character_id, limit_per_category)
            for cat in ("mood", "experience"):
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
