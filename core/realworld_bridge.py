"""Optional real-world shop enrichment. Transactions belong to the caller."""
from __future__ import annotations

import hashlib
import json
import math
import random
import time
import urllib.parse
import urllib.request

from .models import DailyShop

try:
    from astrbot.api import logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    logger = _NullLogger()


def _get(value, key, default=None):
    return value.get(key, default) if isinstance(value, dict) else getattr(value, key, default)


def _coordinates(place):
    try:
        lat, lon = float(_get(place, "lat")), float(_get(place, "lon"))
        if math.isfinite(lat) and math.isfinite(lon) and abs(lat) <= 90 and abs(lon) <= 180:
            return lat, lon
    except (TypeError, ValueError):
        pass
    return None


def project_latlon_to_norm(city_map, lat, lon) -> tuple[float, float]:
    """Map longitude eastward and latitude northward, clamped to map margins."""
    references = [_coordinates(p) for p in (_get(city_map, "pois", []) or [])]
    references = [p for p in references if p is not None]
    point = _coordinates({"lat": lat, "lon": lon})
    if references and point:
        lats, lons = zip(*references)
        def scale(value, values, reverse=False):
            low, high = min(values), max(values)
            ratio = (value - low) / (high - low) if high > low else 0.5
            return max(40.0, min(960.0, 40 + 920 * (1 - ratio if reverse else ratio)))
        return scale(point[1], lons), scale(point[0], lats, True)
    digest = hashlib.sha256(f"{_get(city_map, 'city_name', '')}|{lat}|{lon}".encode()).digest()
    return 420.0 + int.from_bytes(digest[:2], "big") / 65535 * 160, 420.0 + int.from_bytes(digest[2:4], "big") / 65535 * 160


def _tuple_cursor(conn):
    cur = conn.cursor()
    cur.row_factory = None
    return cur


def _realworld_pool(conn, city_map, amap_web_key):
    places = []
    cur = _tuple_cursor(conn)
    if cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='places'").fetchone():
        cur.execute("SELECT * FROM places")
        names = [column[0] for column in cur.description]
        places = [dict(zip(names, row)) for row in cur.fetchall()]
        places = [p for p in places if isinstance(p, dict) and _coordinates(p) and isinstance(p.get("name"), str) and p["name"].strip()]
    if not amap_web_key or not amap_web_key.strip():
        return places
    cur.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    city = str(_get(city_map, "city_name", ""))
    key = "realworld_poi:" + city
    row = cur.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    cached = {}
    cached_places = []
    try:
        cached = json.loads(row[0]) if row else {}
        if not isinstance(cached, dict):
            cached = {}
        raw_list = cached.get("places")
        if isinstance(raw_list, list):
            cached_places = [
                p for p in raw_list
                if isinstance(p, dict) and _coordinates(p) and isinstance(p.get("name"), str) and p["name"].strip()
            ]
        ttl = 7 * 86400 if cached.get("ok", True) else 1800
        if time.time() - float(cached.get("timestamp", 0)) < ttl:
            return places + cached_places
    except (ValueError, TypeError):
        cached = {}
        cached_places = []
    fetched = []
    ok = False
    try:
        center = _coordinates({"lat": _get(city_map, "center_lat"), "lon": _get(city_map, "center_lon")})
        if center is None:
            return places
        query = urllib.parse.urlencode(dict(key=amap_web_key.strip(), location=f"{center[1]},{center[0]}", radius=1500, types="050000|060000", offset=20, page=1, extensions="base"))
        with urllib.request.urlopen("https://restapi.amap.com/v3/place/around?" + query, timeout=4) as response:
            payload = json.loads(response.read(1024 * 1024).decode("utf-8"))
        if str(payload.get("status")) != "1":
            raise ValueError("POI service unavailable")
        for poi in (payload.get("pois") or []):
            if not isinstance(poi, dict):
                continue
            loc = str(poi.get("location") or "")
            name = str(poi.get("name") or "").strip()
            if "," not in loc or not name:
                continue
            try:
                lon, lat = map(float, loc.split(",")[:2])
            except ValueError:
                continue
            place = dict(id=str(poi.get("id") or ""), name=name, lat=lat, lon=lon, address=str(poi.get("address") or ""), category="other", source="amap")
            if _coordinates(place):
                fetched.append(place)
        ok = True
    except Exception:
        fetched = cached_places
        ok = False
    cur.execute(
        "INSERT INTO meta(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(dict(timestamp=time.time(), ok=ok, places=fetched), ensure_ascii=False)),
    )
    return places + fetched


def sync_place_to_main_poi(city_map, place: dict) -> dict:
    coordinates = _coordinates(place)
    if coordinates is None or not str(place.get("name", "")).strip():
        raise ValueError("A named place with valid latitude and longitude is required")
    lat, lon = coordinates
    identity = f"{place.get('name')}|{lat:.7f}|{lon:.7f}"
    identifier = "real_shop_" + hashlib.sha256(identity.encode()).hexdigest()[:10]
    x, y = project_latlon_to_norm(city_map, lat, lon)
    return dict(poi_id=identifier, name=place["name"], category=place.get("category") or "other", norm_x=x, norm_y=y, lat=lat, lon=lon, tags=["真实街区"], is_indoor=bool(place.get("is_indoor", True)), open_hours=place.get("open_hours") or "08:00-22:00", note="📍 真实街区 · " + str(place.get("address") or place.get("source") or "本地地点"))


def blend_realworld_and_ai_shops(conn, city_map, target_date, ai_shops, *, amap_web_key="", real_ratio=0.5) -> list:
    shops = list(ai_shops)
    ratio = float(real_ratio)
    if not math.isfinite(ratio) or not 0 <= ratio <= 1:
        raise ValueError("real_ratio must be between zero and one")
    pool = {}
    for place in _realworld_pool(conn, city_map, amap_web_key):
        poi = sync_place_to_main_poi(city_map, place)
        pool[poi["poi_id"]] = poi
    candidates = sorted(pool.values(), key=lambda p: p["poi_id"])
    rng = random.Random(f"{_get(city_map, 'city_name', '')}|{target_date}")
    rng.shuffle(candidates)
    count = min(len(candidates), int(len(shops) * ratio + 0.5) if shops else int(ratio > 0))
    real = [DailyShop(shop_id=p["poi_id"], date=str(target_date), name=p["name"], category=p["category"], anchor_poi_id=p["poi_id"], norm_x=p["norm_x"], norm_y=p["norm_y"], is_indoor=p["is_indoor"], note=p["note"]) for p in candidates[:count]]
    # Keep every remaining generated slot when the real-world pool is small.
    result = real + shops[count:]
    if not result:
        city = str(_get(city_map, "city_name", ""))
        identifier = hashlib.sha256(f"{city}|{target_date}|fallback".encode()).hexdigest()[:10]
        result.append(DailyShop(shop_id="ai_shop_" + identifier, date=str(target_date),
                                name="街角生活小铺", category="other", anchor_poi_id="",
                                norm_x=500.0, norm_y=500.0, note="AI 烟火小店 · 今日街角补给"))
    return result
