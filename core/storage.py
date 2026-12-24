"""SQLite persistence layer with schema versioning, concurrency safety, and backup."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, replace
from datetime import datetime
from math import isfinite
from pathlib import Path
from typing import Any, Iterator

from .career_travel import BankLoan, CareerState, TravelTrip
from .models import (
    DEFAULT_DAILY_ALLOWANCE,
    SCHEMA_VERSION,
    CharacterProfile,
    CityMap,
    DailyPlan,
    SharedMeetup,
    WeatherSnapshot,
    now_in_tz,
)

_SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS wallets (
 character_id TEXT PRIMARY KEY, balance REAL NOT NULL DEFAULT 100,
 allowance_daily REAL NOT NULL DEFAULT {DEFAULT_DAILY_ALLOWANCE}, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_shops (date TEXT PRIMARY KEY, shops TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ledger_entries (
 id INTEGER PRIMARY KEY AUTOINCREMENT, character_id TEXT NOT NULL,
 amount REAL NOT NULL, kind TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
 operation_key TEXT UNIQUE, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ledger_cid_id ON ledger_entries(character_id, id);
CREATE INDEX IF NOT EXISTS ix_ledger_cid_day ON ledger_entries(character_id, julianday(created_at));
CREATE TABLE IF NOT EXISTS gift_inventory (
 gift_id TEXT PRIMARY KEY, character_id TEXT NOT NULL, name TEXT NOT NULL,
 price REAL NOT NULL, bought_poi_id TEXT NOT NULL, bought_at TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'held', note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS career_states (
    character_id TEXT PRIMARY KEY, data_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bank_loans (
    character_id TEXT PRIMARY KEY, data_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS travel_trips (
    trip_id TEXT PRIMARY KEY, data_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS travel_trip_members (
    trip_id TEXT NOT NULL REFERENCES travel_trips(trip_id) ON DELETE CASCADE,
    character_id TEXT NOT NULL,
    PRIMARY KEY (trip_id, character_id)
);
CREATE INDEX IF NOT EXISTS ix_travel_trip_members_character
 ON travel_trip_members(character_id, trip_id);

CREATE TABLE IF NOT EXISTS city_maps (
    map_id TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS weather_cache (
    date TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS character_profiles (
    character_id TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_plans (
    character_id TEXT NOT NULL,
    date TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (character_id, date)
);

CREATE TABLE IF NOT EXISTS shared_meetups (
    meetup_id TEXT PRIMARY KEY,
    date TEXT NOT NULL,
    start_at TEXT NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS poi_visits (
    character_id TEXT NOT NULL,
    poi_id TEXT NOT NULL,
    visit_date TEXT NOT NULL,
    visit_count INTEGER NOT NULL DEFAULT 1,
    last_visited_at TEXT NOT NULL,
    PRIMARY KEY (character_id, poi_id, visit_date)
);

CREATE TABLE IF NOT EXISTS daily_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    character_id TEXT NOT NULL,
    date TEXT NOT NULL,
    poi_id TEXT NOT NULL,
    poi_name TEXT NOT NULL,
    summary TEXT NOT NULL,
    utterance TEXT NOT NULL DEFAULT '',
    image_ref TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS long_term_memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    character_id TEXT NOT NULL,
    category TEXT NOT NULL,
    event_type TEXT NOT NULL,
    poi_id TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL,
    summary TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (character_id, fingerprint)
);

CREATE INDEX IF NOT EXISTS idx_ltm_lookup
    ON long_term_memories (character_id, category, poi_id, created_at DESC);

CREATE TABLE IF NOT EXISTS tea_house_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    post_date TEXT NOT NULL,
    character_id TEXT NOT NULL,
    slot_key TEXT NOT NULL,
    content TEXT NOT NULL,
    posted_at TEXT NOT NULL,
    UNIQUE (group_id, post_date, slot_key)
);

CREATE TABLE IF NOT EXISTS incident_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT NOT NULL,
    component TEXT NOT NULL,
    message TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{{}}',
    created_at TEXT NOT NULL
);
"""


class _LifeConnection(sqlite3.Connection):
    """Keep wallet milestones local to one transaction until it commits."""
    reached_wishes = None


class CityLifeStorage:
    """Thread/process-safe SQLite storage with off-site snapshot backups."""

    def __init__(self, db_path: str | Path, tz_name: str = "Asia/Shanghai") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.tz_name = tz_name
        self._init_db()

    @contextmanager
    def _connect(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, isolation_level=None, factory=_LifeConnection)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=10000;")
            conn.execute("PRAGMA foreign_keys=ON;")
            if immediate:
                conn.execute("BEGIN IMMEDIATE;")
            else:
                conn.execute("BEGIN;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        if conn.reached_wishes and getattr(self, "growth_engine", None):
            from .emotion_growth_bridge import emit_item_or_wish_emotion
            for cid, title in conn.reached_wishes:
                emit_item_or_wish_emotion(self.growth_engine, cid, kind="wish", title=title)

    def _init_db(self) -> None:
        with self._connect(immediate=True) as conn:
            has_meta = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
            version = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() if has_meta else None
            old_version = int(version[0]) if version else 0
            if old_version > SCHEMA_VERSION:
                raise ValueError("Database schema is newer than this plugin")
            # Execute DDL individually so executescript cannot commit the version check.
            statement = ""
            for line in _SCHEMA_SQL.splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    conn.execute(statement)
                    statement = ""
            if statement.strip():
                raise ValueError("Incomplete database schema")
            if old_version < 3:
                self._migrate_places(conn)
            if old_version < 4:
                self._migrate_life(conn)
            migration = conn.execute(
                "INSERT OR IGNORE INTO meta VALUES ('migrated_allowance_20', 'true')"
            )
            if migration.rowcount:
                conn.execute(
                    "UPDATE wallets SET allowance_daily=? WHERE allowance_daily=50",
                    (DEFAULT_DAILY_ALLOWANCE,),
                )
            if old_version < SCHEMA_VERSION:
                conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", ("schema_version", str(SCHEMA_VERSION)))

    @staticmethod
    def _migrate_life(conn):
        conn.execute("""CREATE TABLE IF NOT EXISTS wish_goals(
            id TEXT PRIMARY KEY, character_id TEXT NOT NULL, title TEXT NOT NULL,
            place_id TEXT REFERENCES places(id) ON DELETE SET NULL,
            target_amount REAL DEFAULT 0, progress REAL DEFAULT 0,
            status TEXT DEFAULT 'active', note TEXT DEFAULT '', created_at TEXT, updated_at TEXT)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS timeline_events(
            id TEXT PRIMARY KEY, place_id TEXT REFERENCES places(id) ON DELETE CASCADE,
            character_id TEXT NOT NULL, event_type TEXT NOT NULL, occurred_at TEXT NOT NULL,
            weather_json TEXT DEFAULT '{}', companions_json TEXT DEFAULT '[]',
            summary TEXT NOT NULL, payload_json TEXT DEFAULT '{}')""")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_events_place ON timeline_events(place_id, occurred_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_events_character ON timeline_events(character_id, occurred_at)")
        conn.execute("""CREATE TABLE IF NOT EXISTS home_items(
            id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT DEFAULT 'misc',
            scope TEXT NOT NULL DEFAULT 'public', zone_id TEXT NOT NULL DEFAULT 'living_room',
            owner_character_id TEXT DEFAULT '', source_place_id TEXT DEFAULT '',
            status TEXT DEFAULT 'kept', note TEXT DEFAULT '', created_at TEXT, updated_at TEXT)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS home_zone_states(
            character_id TEXT PRIMARY KEY, is_home INTEGER DEFAULT 1, scope TEXT DEFAULT 'public',
            zone_id TEXT DEFAULT 'living_room', door_state TEXT DEFAULT 'open',
            activity TEXT DEFAULT '', ongoing_task TEXT DEFAULT '', ongoing_progress INTEGER DEFAULT 0,
            updated_at TEXT)""")
        conn.execute("""CREATE INDEX IF NOT EXISTS ix_events_recent ON timeline_events(occurred_at)""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS reset_scene AFTER UPDATE OF name,kind ON places
            WHEN (NEW.name<>OLD.name OR NEW.kind<>OLD.kind)
              AND EXISTS (SELECT 1 FROM meta WHERE key='scene:' || OLD.id)
            BEGIN
              UPDATE places SET scene_prompt='' WHERE id=OLD.id AND NEW.scene_prompt=OLD.scene_prompt;
              DELETE FROM meta WHERE key='scene:' || OLD.id;
            END""")
        for action, key in (("DELETE ON places", "OLD.id"),
                            ("DELETE ON place_photos", "OLD.place_id")):
            trigger = "clear_scene_" + action.lower().replace(" ", "_").replace(",", "_")
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {trigger} BEFORE {action}
                BEGIN
                  UPDATE places SET scene_prompt='' WHERE id={key} AND EXISTS
                    (SELECT 1 FROM meta WHERE key='scene:' || {key});
                  DELETE FROM meta WHERE key='scene:' || {key};
                END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS sync_wish_wallet AFTER UPDATE OF balance ON wallets
            BEGIN
              UPDATE wish_goals SET progress=max(0, NEW.balance), updated_at=NEW.updated_at
              WHERE character_id=NEW.character_id AND status='active' AND target_amount>0;
            END""")

    def _migrate_places(self, conn: sqlite3.Connection) -> None:
        from uuid import uuid4
        conn.execute("""CREATE TABLE IF NOT EXISTS places (id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, map_id TEXT NOT NULL DEFAULT 'default', poi_id TEXT NOT NULL DEFAULT '', lat REAL, lon REAL, radius_m REAL NOT NULL DEFAULT 500, crs TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', scene_prompt TEXT NOT NULL DEFAULT '', privacy_level TEXT NOT NULL DEFAULT 'private', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_places_poi ON places(map_id, poi_id) WHERE poi_id <> ''")
        conn.execute("""CREATE TABLE IF NOT EXISTS place_photos (id TEXT PRIMARY KEY, place_id TEXT NOT NULL REFERENCES places(id) ON DELETE CASCADE, filename TEXT NOT NULL UNIQUE, mime_type TEXT NOT NULL, size_bytes INTEGER NOT NULL, created_at TEXT NOT NULL)""")
        for row in conn.execute("SELECT map_id, payload_json FROM city_maps").fetchall():
            payload = json.loads(row['payload_json'])
            for poi in payload.get('pois', []):
                if any(not isinstance(poi[k], str) or not poi[k].strip() for k in ('poi_id', 'name')):
                    raise ValueError("Invalid legacy POI")
                stamp = self._now()
                conn.execute("INSERT INTO places (id,name,kind,map_id,poi_id,source,scene_prompt,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)", (uuid4().hex, poi['name'], 'temp', row['map_id'], poi['poi_id'], 'legacy_poi', poi.get('scene_anchor_en', ''), stamp, stamp))

    def _now(self) -> str:
        return now_in_tz(self.tz_name).isoformat()

    # --- City map ---
    def save_city_map(self, city_map: CityMap, map_id: str = "default") -> None:
        payload = json.dumps(city_map.to_dict(), ensure_ascii=False)
        with self._connect(immediate=True) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO city_maps (map_id, payload_json, updated_at) VALUES (?, ?, ?)",
                (map_id, payload, self._now()),
            )

    def load_city_map(self, map_id: str = "default") -> CityMap | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM city_maps WHERE map_id = ?", (map_id,)
            ).fetchone()
        if not row:
            return None
        return CityMap.from_dict(json.loads(row["payload_json"]))

    # --- Weather ---
    def save_weather(self, weather: WeatherSnapshot) -> None:
        payload = json.dumps(weather.to_dict(), ensure_ascii=False)
        with self._connect(immediate=True) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO weather_cache (date, payload_json, updated_at) VALUES (?, ?, ?)",
                (weather.date, payload, self._now()),
            )

    def load_weather(self, date_str: str) -> WeatherSnapshot | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM weather_cache WHERE date = ?", (date_str,)
            ).fetchone()
        if not row:
            return None
        return WeatherSnapshot.from_dict(json.loads(row["payload_json"]))

    # --- Character profiles ---
    def save_profile(self, profile: CharacterProfile) -> None:
        profile.updated_at = self._now()
        payload = json.dumps(profile.to_dict(), ensure_ascii=False)
        with self._connect(immediate=True) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO character_profiles (character_id, payload_json, updated_at) VALUES (?, ?, ?)",
                (profile.character_id, payload, profile.updated_at),
            )

    def load_profile(self, character_id: str) -> CharacterProfile | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM character_profiles WHERE character_id = ?",
                (character_id,),
            ).fetchone()
        if not row:
            return None
        return CharacterProfile.from_dict(json.loads(row["payload_json"]))

    def list_profiles(self) -> list[CharacterProfile]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM character_profiles ORDER BY character_id"
            ).fetchall()
        return [CharacterProfile.from_dict(json.loads(r["payload_json"])) for r in rows]

    # --- Daily plans ---
    def save_plan(self, plan: DailyPlan, *, transaction=None) -> None:
        if not plan.generated_at:
            plan.generated_at = self._now()
        payload = json.dumps(plan.to_dict(), ensure_ascii=False)
        with (nullcontext(transaction) if transaction is not None else self._connect(immediate=True)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO daily_plans (character_id, date, payload_json, updated_at) VALUES (?, ?, ?, ?)",
                (plan.character_id, plan.date, payload, self._now()),
            )

    def load_plan(self, character_id: str, date_str: str) -> DailyPlan | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM daily_plans WHERE character_id = ? AND date = ?",
                (character_id, date_str),
            ).fetchone()
        if not row:
            return None
        return DailyPlan.from_dict(json.loads(row["payload_json"]))

    # --- Shared meetups ---
    def save_meetup(self, meetup: SharedMeetup) -> None:
        payload = json.dumps(meetup.to_dict(), ensure_ascii=False)
        with self._connect(immediate=True) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO shared_meetups
                (meetup_id, date, start_at, status, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    meetup.meetup_id,
                    meetup.date,
                    meetup.start_at,
                    meetup.status,
                    payload,
                    self._now(),
                ),
            )

    def load_meetup(self, meetup_id: str) -> SharedMeetup | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM shared_meetups WHERE meetup_id = ?",
                (meetup_id,),
            ).fetchone()
        if not row:
            return None
        return SharedMeetup.from_dict(json.loads(row["payload_json"]))

    def list_meetups_for_date(self, date_str: str) -> list[SharedMeetup]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM shared_meetups WHERE date = ? ORDER BY start_at",
                (date_str,),
            ).fetchall()
        return [SharedMeetup.from_dict(json.loads(r["payload_json"])) for r in rows]

    # --- Incident logs ---
    def log_incident(
        self, level: str, component: str, message: str, detail: dict[str, Any] | None = None
    ) -> None:
        with self._connect(immediate=True) as conn:
            conn.execute(
                "INSERT INTO incident_logs (level, component, message, detail_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    level.upper(),
                    component,
                    message,
                    json.dumps(detail or {}, ensure_ascii=False),
                    self._now(),
                ),
            )

    def recent_incidents(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, level, component, message, detail_json, created_at FROM incident_logs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # --- Off-site backup ---
    def backup_snapshot(self, backup_dir: str | Path, keep_last: int = 14) -> Path:
        """Create an atomic SQLite + JSON backup in a separate backup directory."""
        dest_dir = Path(backup_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = now_in_tz(self.tz_name).strftime("%Y%m%d_%H%M%S")
        db_backup = dest_dir / f"city_life_{stamp}.sqlite"
        json_backup = dest_dir / f"city_life_memories_{stamp}.json"

        src_conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        dst_conn = sqlite3.connect(str(db_backup))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        with self._connect() as conn:
            memories = [
                dict(r)
                for r in conn.execute(
                    "SELECT character_id, category, event_type, poi_id, fingerprint, summary, created_at FROM long_term_memories ORDER BY id"
                ).fetchall()
            ]
            profiles = [
                json.loads(r["payload_json"])
                for r in conn.execute("SELECT payload_json FROM character_profiles").fetchall()
            ]
        export_payload = {
            "schema_version": SCHEMA_VERSION,
            "exported_at": self._now(),
            "profiles": profiles,
            "long_term_memories": memories,
        }
        tmp_json = str(json_backup) + ".tmp"
        with open(tmp_json, "w", encoding="utf-8") as f:
            json.dump(export_payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_json, json_backup)

        self._prune_old_backups(dest_dir, "city_life_*.sqlite", keep_last)
        self._prune_old_backups(dest_dir, "city_life_memories_*.json", keep_last)
        return db_backup

    @staticmethod
    def _prune_old_backups(folder: Path, pattern: str, keep_last: int) -> None:
        files = sorted(folder.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep_last:]:
            try:
                old.unlink()
            except OSError:
                pass


    def get_setting(self, key: str, default=None):
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key: str, value, *, transaction=None) -> None:
        with (nullcontext(transaction) if transaction is not None else self._connect(immediate=True)) as conn:
            conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, json.dumps(value, ensure_ascii=False)))

    @staticmethod
    def income_source(entry):
        """Read-only classification. Keep unrecognized or non-income flows unlabelled."""
        if entry["amount"] <= 0:
            return ""
        if entry["kind"] == "allowance":
            key = entry.get("operation_key") or ""
            for prefix, label in (("daily", "每日零花钱"), ("allowance", "主人赠予")):
                if key.startswith(f"{prefix}:{entry['character_id']}:"):
                    return label
            return ""
        return {"weekly_wage": "工作薪资", "gig_wage": "兼职与副业",
                "unexpected_event": "意外收入"}.get(entry["kind"], "")

    @staticmethod
    def peek_wallet(conn, character_id: str) -> dict:
        """A wallet without transactions has no persisted update timestamp."""
        row = conn.execute("SELECT * FROM wallets WHERE character_id=?", (character_id,)).fetchone()
        return dict(row) if row else dict(character_id=character_id, balance=100.0,
                                          allowance_daily=DEFAULT_DAILY_ALLOWANCE, updated_at="")

    def get_wallet(self, character_id: str) -> dict:
        from .wallet_read import opened
        with opened(self, character_id) as (_, wallet):
            return wallet

    def wallet_snapshot(self, character_id: str, *, limit=0, before=None):
        from .wallet_read import snapshot
        return snapshot(self, character_id, limit=limit, before=before)

    def get_economy(self, character_id: str) -> dict:
        data = self.wallet_snapshot(character_id, limit=None)
        return {key:data[key] for key in ("wallet", "ledger_entries", "gifts")}

    @staticmethod
    def _ensure_wallet(conn: sqlite3.Connection, character_id: str, stamp: str) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO wallets VALUES (?,100,?,?)",
            (character_id, DEFAULT_DAILY_ALLOWANCE, stamp),
        )

    def transact(
        self, character_id: str, amount: float, kind: str, operation_key: str,
        note: str = "", at: str = "", gift: dict | None = None,
        allow_negative: bool = False, *, transaction=None,
    ) -> bool:
        """余额、流水和礼物在同一事务内提交，重试不重复扣款。"""
        if not isfinite(amount):
            raise ValueError("金额无效")
        stamp = at or self._now()
        with (nullcontext(transaction) if transaction is not None else self._connect(immediate=True)) as conn:
            self._ensure_wallet(conn, character_id, stamp)
            if conn.execute("SELECT 1 FROM ledger_entries WHERE operation_key=?", (operation_key,)).fetchone():
                return True
            row = conn.execute("SELECT balance FROM wallets WHERE character_id=?", (character_id,)).fetchone()
            if amount < 0 and not allow_negative and round(row[0] + amount, 2) < 0:
                return False
            self._post_wallet_entry(
                conn, character_id, amount, kind, operation_key, stamp, note,
            )
            if kind in {"consumption", "transport", "gift"}:
                conn.execute("INSERT INTO daily_snapshots(character_id,date,poi_id,poi_name,summary,created_at) VALUES (?,?,?,?,?,?)",
                             (character_id, stamp[:10], gift['poi_id'] if gift else '', note, f"{kind} 支出 {-amount:.2f} 元", stamp))
            if gift:
                conn.execute("INSERT INTO gift_inventory VALUES (?,?,?,?,?,?,?,?)", (gift['gift_id'], character_id, gift['name'], -amount, gift['poi_id'], stamp, 'held', note))
                self._gift_memory(conn, character_id, gift['gift_id'] + ':buy', gift['poi_id'], f"买下{gift['name']}，准备送给老板", stamp)
        return True

    @staticmethod
    def _post_wallet_entry(
        conn: sqlite3.Connection, character_id: str, amount: float,
        kind: str, operation_key: str, stamp: str, note: str = "",
    ) -> None:
        """在调用方事务内同时更新钱包与流水。"""
        # sync_wish_wallet overwrites the old progress during the UPDATE.
        if amount > 0 and isinstance(conn, _LifeConnection):
            rows = conn.execute("""SELECT w.character_id,w.title FROM wish_goals w
                JOIN wallets b ON b.character_id=w.character_id
                WHERE w.character_id=? AND w.status='active' AND w.progress<w.target_amount
                AND w.target_amount<=ROUND(b.balance+?,2)""", (character_id, amount)).fetchall()
            if rows:
                if conn.reached_wishes is None:
                    conn.reached_wishes = []
                conn.reached_wishes.extend(rows)
        conn.execute(
            "UPDATE wallets SET balance=ROUND(balance+?,2),updated_at=? "
            "WHERE character_id=?",
            (amount, stamp, character_id),
        )
        conn.execute(
            "INSERT INTO ledger_entries"
            "(character_id,amount,kind,note,operation_key,created_at) "
            "VALUES (?,?,?,?,?,?)",
            (character_id, amount, kind, note, operation_key, stamp),
        )

    @staticmethod
    def _gift_memory(conn, cid, fingerprint, poi_id, summary, stamp):
        conn.execute("INSERT OR IGNORE INTO long_term_memories(character_id,category,event_type,poi_id,fingerprint,summary,created_at) VALUES (?,'relation','owner_interaction',?,?,?,?)", (cid, poi_id, fingerprint, summary, stamp))

    def deliver_gift(self, character_id: str, gift_id: str) -> dict:
        with self._connect(immediate=True) as conn:
            row = conn.execute("SELECT * FROM gift_inventory WHERE gift_id=? AND character_id=?", (gift_id, character_id)).fetchone()
            if not row:
                raise ValueError("背包里没有这件礼物")
            gift = dict(row)
            conn.execute("UPDATE gift_inventory SET status='delivered' WHERE gift_id=?", (gift_id,))
            self._gift_memory(conn, character_id, gift_id + ':deliver', gift['bought_poi_id'], f"亲手把{gift['name']}送给老板", self._now())
            gift['status'] = 'delivered'
        return gift

    def set_allowance(self, character_id: str, amount: float):
        from math import isfinite
        if not isfinite(amount) or amount < 0:
            raise ValueError("每日额度无效")
        self.get_wallet(character_id)
        with self._connect(immediate=True) as conn:
            conn.execute("UPDATE wallets SET allowance_daily=?,updated_at=? WHERE character_id=?", (amount, self._now(), character_id))

    @staticmethod
    def _load_game_data(
        conn: sqlite3.Connection, table: str, key: str,
    ) -> dict[str, Any] | None:
        row = conn.execute(
            f"SELECT data_json FROM {table} WHERE character_id=?", (key,),
        ).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def _save_game_data(
        conn: sqlite3.Connection, table: str, key: str,
        state: CareerState | BankLoan,
    ) -> None:
        conn.execute(
            f"INSERT INTO {table}(character_id,data_json) VALUES (?,?) "
            "ON CONFLICT(character_id) DO UPDATE SET data_json=excluded.data_json",
            (key, json.dumps(asdict(state), ensure_ascii=False)),
        )

    def load_career_state(self, character_id: str) -> CareerState | None:
        """读取已保存的职业状态。"""
        with self._connect() as conn:
            data = self._load_game_data(conn, "career_states", character_id)
        # 旧记录缺少自定义岗位、梦想或面试时，由数据类补齐默认值。
        return CareerState(**data) if data is not None else None

    def save_career_state(self, character_id: str, state: CareerState) -> None:
        """新增或更新职业状态。"""
        with self._connect(immediate=True) as conn:
            self._save_game_data(conn, "career_states", character_id, state)

    def delete_career_state(self, character_id: str) -> None:
        """删除指定角色的职业状态。"""
        with self._connect(immediate=True) as conn:
            conn.execute("DELETE FROM career_states WHERE character_id=?", (character_id,))

    def load_bank_loan(self, character_id: str) -> BankLoan | None:
        """读取已保存的贷款。"""
        with self._connect() as conn:
            data = self._load_game_data(conn, "bank_loans", character_id)
        return BankLoan(**data) if data is not None else None

    def save_bank_loan(self, character_id: str, loan: BankLoan) -> None:
        """新增或更新贷款。"""
        with self._connect(immediate=True) as conn:
            self._save_game_data(conn, "bank_loans", character_id, loan)

    def delete_bank_loan(self, character_id: str) -> None:
        """删除指定角色的贷款记录。"""
        with self._connect(immediate=True) as conn:
            conn.execute("DELETE FROM bank_loans WHERE character_id=?", (character_id,))

    def transact_loan(
        self, character_id: str, amount: float, operation_key: str,
        now_dt: datetime, *, repay: bool = False,
    ) -> bool:
        """借款或还款与流水一起提交，还款须有足够现金。"""
        stamp = now_dt.isoformat()
        kind = "bank_repay" if repay else "bank_borrow"
        key = json.dumps([kind, character_id, operation_key], ensure_ascii=False)
        with self._connect(immediate=True) as conn:
            if conn.execute(
                "SELECT 1 FROM ledger_entries WHERE operation_key=?", (key,),
            ).fetchone():
                return True
            loan = BankLoan(**(self._load_game_data(conn, "bank_loans", character_id) or {}))
            updated, delta = (
                loan.repay(amount, now_dt) if repay else loan.borrow(amount, now_dt)
            )
            self._ensure_wallet(conn, character_id, stamp)
            balance = conn.execute(
                "SELECT balance FROM wallets WHERE character_id=?", (character_id,),
            ).fetchone()[0]
            if delta < 0 and round(balance + delta, 2) < 0:
                return False
            self._post_wallet_entry(conn, character_id, delta, kind, key, stamp)
            self._save_game_data(conn, "bank_loans", character_id, updated)
        return True

    def accrue_bank_interest(self, character_id: str, now_dt: datetime) -> None:
        """计息与写回共用事务，避免覆盖同时发生的借还款。"""
        with self._connect(immediate=True) as conn:
            data = self._load_game_data(conn, "bank_loans", character_id)
            if data and data["debt"]:
                loan = BankLoan(**data)
                updated = loan.accrue_interest(now_dt)
                if updated != loan:
                    self._save_game_data(conn, "bank_loans", character_id, updated)

    def record_career_shift(
        self, character_id: str, started_at: datetime, finished_at: datetime,
        *, job_id: str | None = None, wake_hour: int | None = None,
        scheduled: bool = False,
    ) -> CareerState:
        """登记长工出勤或发放兼职工资，重复登记同一兼职只发一次。"""
        stamp = finished_at.isoformat()
        with self._connect(immediate=True) as conn:
            data = self._load_game_data(conn, "career_states", character_id)
            state = (
                CareerState(**data) if data
                else CareerState.for_character(character_id, started_at)
            )
            # 已发布的班次按原岗位结薪，当前岗位可能已经变更。
            shift_state = replace(state, job_id=job_id) if scheduled and job_id else state
            # 领域层统一解析内置岗位和角色自己的自定义岗位。
            updated, wage = shift_state.record_shift(
                started_at, finished_at, job_id=job_id, wake_hour=wake_hour,
            )
            if shift_state.job_id != state.job_id:
                updated = replace(updated, job_id=state.job_id)
            if wage:
                key = json.dumps(
                    ["gig_wage", character_id, job_id, started_at.isoformat()],
                    ensure_ascii=False,
                )
                if not conn.execute(
                    "SELECT 1 FROM ledger_entries WHERE operation_key=?", (key,),
                ).fetchone():
                    self._ensure_wallet(conn, character_id, stamp)
                    self._post_wallet_entry(conn, character_id, wage, "gig_wage", key, stamp)
            self._save_game_data(conn, "career_states", character_id, updated)
        return updated

    def attempt_career_dream(
        self, character_id: str, stake: float, roll: float,
        operation_key: str, now_dt: datetime,
    ) -> bool:
        """提交梦想投入与突破结果，允许投入造成钱包赤字。"""
        stamp = now_dt.isoformat()
        if type(stake) not in (int, float) or type(roll) not in (int, float):
            raise ValueError("投入金额与随机数须为数字")
        key = json.dumps(["dream_stake", character_id, operation_key], ensure_ascii=False)
        with self._connect(immediate=True) as conn:
            entry = conn.execute(
                "SELECT note FROM ledger_entries WHERE operation_key=?", (key,),
            ).fetchone()
            if entry:
                return entry[0] == "突破成功"
            data = self._load_game_data(conn, "career_states", character_id)
            state = (
                CareerState(**data) if data
                else CareerState.for_character(character_id, now_dt)
            )
            updated, delta, success = state.attempt_dream(stake, roll)
            self._ensure_wallet(conn, character_id, stamp)
            self._post_wallet_entry(
                conn, character_id, delta, "dream_stake", key, stamp,
                "突破成功" if success else "突破失败",
            )
            self._save_game_data(conn, "career_states", character_id, updated)
            from . import growth
            growth.record_breakthrough(conn, character_id, state, updated, -delta, success, stamp)
        return success

    def settle_career_week(
        self, character_id: str, now_dt: datetime, *, manual: bool = False,
        auto_repay: bool = True, safe_balance: float = 100.0,
    ) -> CareerState | None:
        """一次提交周薪、梦想收入、自动还款和下周职业选择。"""
        stamp = now_dt.isoformat()
        with self._connect(immediate=True) as conn:
            data = self._load_game_data(conn, "career_states", character_id)
            if data is None:
                return None
            state = CareerState(**data)
            loan = BankLoan(**(self._load_game_data(conn, "bank_loans", character_id) or {}))
            self._ensure_wallet(conn, character_id, stamp)
            balance = conn.execute(
                "SELECT balance FROM wallets WHERE character_id=?", (character_id,),
            ).fetchone()[0]
            result = state.settle_week(
                now_dt, balance, loan, manual=manual, auto_repay=auto_repay,
                safe_balance=safe_balance,
            )
            if result is None:
                return None
            state, updated_loan = result
            for kind, amount in (
                ("weekly_wage", state.last_weekly_wage),
                ("dream_revenue", state.last_weekly_dream_payout),
                ("loan_repayment", -state.last_weekly_repayment),
            ):
                if amount:
                    key = json.dumps(
                        [kind, character_id, state.last_settled_week],
                        ensure_ascii=False,
                    )
                    self._post_wallet_entry(conn, character_id, amount, kind, key, stamp)
            self._save_game_data(conn, "career_states", character_id, state)
            if updated_loan != loan and (loan.debt or updated_loan.debt):
                self._save_game_data(conn, "bank_loans", character_id, updated_loan)
        return state

    def save_travel_trip(self, trip: TravelTrip) -> None:
        """保存同一行程及其全部参与角色。"""
        with self._connect(immediate=True) as conn:
            self._write_travel_trip(conn, trip)

    @staticmethod
    def _write_travel_trip(conn: sqlite3.Connection, trip: TravelTrip) -> None:
        conn.execute(
            "INSERT INTO travel_trips(trip_id,data_json) VALUES (?,?) "
            "ON CONFLICT(trip_id) DO UPDATE SET data_json=excluded.data_json",
            (trip.trip_id, json.dumps(asdict(trip), ensure_ascii=False)),
        )
        conn.execute("DELETE FROM travel_trip_members WHERE trip_id=?", (trip.trip_id,))
        conn.executemany(
            "INSERT INTO travel_trip_members VALUES (?,?)",
            ((trip.trip_id, member) for member in trip.participants),
        )

    def book_travel_trip(self, trip: TravelTrip, *, allow_negative: bool = False, autonomous: bool = False) -> None:
        """同一事务核验所有参与者并扣除往返车费。"""
        stamp = trip.departure_at
        departure = datetime.fromisoformat(stamp)
        completion = datetime.fromisoformat(trip.completed_at)
        fare = round(2 * trip.fare_per_leg, 2)
        with self._connect(immediate=True) as conn:
            for member in trip.participants:
                rows = conn.execute(
                    "SELECT t.data_json FROM travel_trips AS t "
                    "JOIN travel_trip_members AS m ON m.trip_id=t.trip_id "
                    "WHERE m.character_id=?",
                    (member,),
                )
                for row in rows:
                    other = self._decode_trip(row[0])
                    if (datetime.fromisoformat(other.departure_at) < completion
                            and datetime.fromisoformat(other.completed_at) > departure):
                        raise ValueError(f"{member} 已有时间重叠的旅行")
                self._ensure_wallet(conn, member, stamp)
                balance = conn.execute(
                    "SELECT balance FROM wallets WHERE character_id=?", (member,),
                ).fetchone()[0]
                if not allow_negative and balance < fare:
                    raise ValueError(f"{member} 的钱包余额不足以支付往返车费")
                from .funds import settle_trip
                settle_trip(conn, member, trip, balance, fare, autonomous)
                self._post_wallet_entry(
                    conn, member, -fare, "travel_fare", f"travel:{trip.trip_id}:{member}", stamp,
                )
            self._write_travel_trip(conn, trip)

    @staticmethod
    def _decode_trip(payload: str) -> TravelTrip:
        data = json.loads(payload)
        data["companions"] = tuple(data["companions"])
        data.setdefault("destination_name", "")
        data.setdefault("destination_country", "")
        data.setdefault("scene_hint_en", "")
        return TravelTrip(**data)

    def load_travel_trip(self, trip_id: str) -> TravelTrip | None:
        """按独立行程 ID 查询旅行。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT data_json FROM travel_trips WHERE trip_id=?", (trip_id,),
            ).fetchone()
        return self._decode_trip(row[0]) if row else None

    def list_travel_trips(self, character_id: str) -> list[TravelTrip]:
        """查询角色发起或作为同伴参与的行程。"""
        with self._connect() as conn:
            trips = [
                self._decode_trip(row[0])
                for row in conn.execute(
                    "SELECT t.data_json FROM travel_trip_members AS m "
                    "JOIN travel_trips AS t ON t.trip_id=m.trip_id "
                    "WHERE m.character_id=?",
                    (character_id,),
                )
            ]
        return sorted(trips, key=lambda trip: (trip.departure_at, trip.trip_id))

    def delete_travel_trip(self, trip_id: str) -> None:
        """删除旅行及其参与记录。"""
        with self._connect(immediate=True) as conn:
            conn.execute("DELETE FROM travel_trips WHERE trip_id=?", (trip_id,))

    def load_owner_schedule(self):
        from .models import OwnerSchedule
        return OwnerSchedule.from_dict(self.get_setting("owner_schedule", {}))

    def save_owner_schedule(self, schedule) -> None:
        self.set_setting("owner_schedule", schedule.to_dict())

    def settle_block(self, character_id: str, date: str, block, at: str) -> bool:
        """交通和活动一起结算，余额不足时整段均不入账。"""
        from math import isfinite

        charges = [("transport", block.travel_cost), ("consumption", block.activity_cost)]
        if any(not isfinite(cost) or cost < 0 for _, cost in charges):
            raise ValueError("活动费用无效")
        with self._connect(immediate=True) as conn:
            self._ensure_wallet(conn, character_id, at)
            pending = []
            for kind, cost in charges:
                key = f"block:{character_id}:{date}:{block.block_id}:{kind}"
                if cost and not conn.execute("SELECT 1 FROM ledger_entries WHERE operation_key=?", (key,)).fetchone():
                    pending.append((kind, cost, key))
            total = round(sum(cost for _, cost, _ in pending), 2)
            balance = conn.execute("SELECT balance FROM wallets WHERE character_id=?", (character_id,)).fetchone()[0]
            if total > balance:
                return False
            if pending:
                conn.execute("UPDATE wallets SET balance=ROUND(balance-?,2),updated_at=? WHERE character_id=?", (total, at, character_id))
            for kind, cost, key in pending:
                conn.execute("INSERT INTO ledger_entries(character_id,amount,kind,note,operation_key,created_at) VALUES (?,?,?,?,?,?)",
                             (character_id, -cost, kind, block.poi_name, key, at))
                conn.execute("INSERT INTO daily_snapshots(character_id,date,poi_id,poi_name,summary,created_at) VALUES (?,?,?,?,?,?)",
                             (character_id, date, block.poi_id, block.poi_name, f"{kind} 支出 {cost:.2f} 元", at))
        return True
