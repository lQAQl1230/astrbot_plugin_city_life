"""Deterministic street-level shop names and lightweight visit registry."""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from typing import Any

try:
    from astrbot.api import logger
except ImportError:  # pragma: no cover - standalone tests
    class _NullLogger:
        def __getattr__(self, _name: str):
            return lambda *args, **kwargs: None

    logger = _NullLogger()


_NAMES = {
    "food_street": ("巷口阿婆豆浆铺", "老街手作面包房", "街角砂锅小馆", "树荫下的糖水铺"),
    "cafe": ("街角现磨咖啡窗", "树荫冰室", "晚风咖啡小站", "慢慢来咖啡"),
    "mall": ("转角生活百货", "街坊精选小铺", "橘灯便利店", "新鲜到家超市"),
    "bookstore": ("旧书店·拾光", "巷里书房", "纸间小书店", "晚风旧书摊"),
    "park": ("河边长椅茶摊", "树下饮水小站", "晨光公园茶铺", "草地边补给站"),
    "other": ("巷口便民小铺", "街坊服务站", "转角杂货铺", "老街手作坊"),
}


@dataclass(frozen=True)
class ShopVisit:
    character_id: str
    shop_id: str
    name: str
    category: str
    visits: int
    tier: str
    discount_rate: float
    norm_x: float
    norm_y: float
    lat: float | None
    lon: float | None
    easter_egg: str


def generate_realistic_shop_name(city_name: str, category: str, seed: str) -> str:
    options = _NAMES.get(category, _NAMES["other"])
    digest = hashlib.sha256(f"{city_name}|{category}|{seed}".encode("utf-8")).digest()
    name = options[int.from_bytes(digest[:4], "big") % len(options)]
    city = city_name.strip()
    return f"{city}·{name}" if city else name


def shop_tier(visits: int, crit_success: bool = False) -> str:
    if visits >= 7 or crit_success:
        return "resident"
    if visits >= 3:
        return "familiar"
    return "stranger"


def _ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS visited_shops (
        character_id TEXT NOT NULL, shop_id TEXT NOT NULL, name TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT 'other', visits INTEGER NOT NULL DEFAULT 0,
        tier TEXT NOT NULL DEFAULT 'stranger', norm_x REAL NOT NULL DEFAULT 0,
        norm_y REAL NOT NULL DEFAULT 0, lat REAL, lon REAL,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (character_id, shop_id))""")


def record_shop_visit(conn: sqlite3.Connection, character_id: str, shop_id: str,
                      name: str, category: str, norm_x: float, norm_y: float,
                      lat: float | None, lon: float | None,
                      crit_success: bool = False) -> ShopVisit:
    """Atomically increment visit count and promote shop tier without mutating conn.row_factory."""
    _ensure_table(conn)
    init_tier = shop_tier(1, crit_success)
    conn.execute(
        """INSERT INTO visited_shops
        (character_id, shop_id, name, category, visits, tier, norm_x, norm_y, lat, lon, updated_at)
        VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(character_id, shop_id) DO UPDATE SET
            visits = visited_shops.visits + 1,
            tier = CASE
                WHEN visited_shops.tier = 'resident' OR excluded.tier = 'resident'
                     OR visited_shops.visits + 1 >= 7 THEN 'resident'
                WHEN visited_shops.visits + 1 >= 3 THEN 'familiar'
                ELSE 'stranger'
            END,
            updated_at = CURRENT_TIMESTAMP""",
        (character_id, shop_id, name, category, init_tier, float(norm_x), float(norm_y), lat, lon),
    )
    row = conn.execute(
        "SELECT character_id, shop_id, name, category, visits, tier, norm_x, norm_y, lat, lon "
        "FROM visited_shops WHERE character_id=? AND shop_id=?",
        (character_id, shop_id),
    ).fetchone()
    stable_name = str(row[2]) if row else name
    cat = str(row[3]) if row else category
    visits = int(row[4]) if row else 1
    tier = str(row[5]) if row else init_tier
    rx = float(row[6]) if row else float(norm_x)
    ry = float(row[7]) if row else float(norm_y)
    rlat = row[8] if row else lat
    rlon = row[9] if row else lon
    return ShopVisit(
        character_id, shop_id, stable_name, cat, visits, tier,
        0.85 if tier == "resident" else 1.0, rx, ry, rlat, rlon,
        "老板记得你常来，悄悄多留了一份小惊喜。" if tier == "resident" else "",
    )


def list_character_shops(conn: sqlite3.Connection, character_id: str) -> list[dict[str, Any]]:
    _ensure_table(conn)
    cur = conn.execute(
        "SELECT character_id, shop_id, name, category, visits, tier, norm_x, norm_y, lat, lon, updated_at "
        "FROM visited_shops WHERE character_id=? ORDER BY visits DESC, name",
        (character_id,),
    )
    cols = [d[0] for d in cur.description]
    out: list[dict[str, Any]] = []
    for row in cur.fetchall():
        rec = dict(zip(cols, row))
        rec["discount_rate"] = 0.85 if rec.get("tier") == "resident" else 1.0
        rec["starred"] = rec.get("tier") == "resident"
        out.append(rec)
    return out
