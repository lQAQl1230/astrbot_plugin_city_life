"""Bounded per-place prompt cache. Vision callbacks run outside the write lock."""
import json
import re

from .models import now_in_tz
from .place_service import PlaceService


def _tags(text):
    return ", ".join(filter(None, (re.sub(r"[^a-zA-Z0-9 -]+", " ", tag).strip()
                                    for tag in text.split(","))))[:600]


def _context(db, place_id, photo):
    place = db.execute("SELECT id,name,kind FROM places WHERE id=?", (place_id,)).fetchone()
    if not place or (photo and not db.execute(
            "SELECT 1 FROM place_photos WHERE place_id=? AND id=?", (place_id, photo)).fetchone()):
        raise KeyError(place_id)
    row = db.execute("SELECT value FROM meta WHERE key=?", ("scene:" + place_id,)).fetchone()
    return dict(place), json.loads(row[0]) if row else {}


class SceneCache:
    def __init__(self, storage, extractor=None, vision_fn=None):
        self.storage = storage
        self.extractor = extractor
        self.vision_fn = vision_fn

    def lookup(self, block):
        if not (block.get("place_id") or block.get("poi_id")):
            return ""
        with self.storage._connect() as db:
            if block.get("place_id"):
                row = db.execute("SELECT scene_prompt FROM places WHERE id=?", (block["place_id"],)).fetchone()
            else:
                row = db.execute("SELECT scene_prompt FROM places WHERE map_id=? AND poi_id=?",
                                 (block.get("map_id", "default"), block["poi_id"])).fetchone()
            return row[0] if row else ""

    def get_scene_prompt(self, place_id, ref_photo_id="", weather_bucket="", time_bucket="", *, vision_fn=None):
        now = now_in_tz(self.storage.tz_name)
        if not weather_bucket:
            weather = self.storage.load_weather(now.date().isoformat())
            weather_bucket = weather.severity if weather else "natural light"
        if not time_bucket:
            time_bucket = ("night", "morning", "afternoon", "evening")[now.hour // 6]
        if not all(isinstance(v, str) and len(v) <= 80 for v in (ref_photo_id, weather_bucket, time_bucket)):
            raise ValueError("Invalid scene bucket")
        vision = (vision_fn or self.vision_fn) if ref_photo_id else None
        if vision is not None and not callable(vision):
            raise ValueError("Invalid vision callback")
        key = json.dumps([ref_photo_id, weather_bucket, time_bucket] + (["vision"] if vision else []))
        with self.storage._connect() as db:
            place, cache = _context(db, place_id, ref_photo_id)
        prompt = cache.get(key)
        if not prompt:
            name = place["name"]
            label = _tags(name) or next((tag for word, tag in (
                ("咖啡", "coffee shop"), ("书", "bookstore"), ("家", "cozy home"),
                ("公园", "park"), ("餐", "restaurant")) if word in name), "city scenery")
            kind = "familiar location" if place["kind"] == "resident" else "urban location"
            extra = ""
            try:
                if vision:
                    photos = PlaceService(self.storage, self.storage.db_path.parent)
                    path = photos.get_photo_file(place_id, ref_photo_id)
                    extra = _tags(vision(path, place.copy()) or "")
                elif self.extractor and ref_photo_id:
                    extra = self.extractor(place, ref_photo_id) or ""
            except Exception:
                extra = ""
            prompt = _tags(", ".join((label, kind, extra, weather_bucket, time_bucket)))
        with self.storage._connect(immediate=True) as db:
            current, cache = _context(db, place_id, ref_photo_id)
            if current != place:
                raise ValueError("Place changed")
            hit = key in cache
            prompt = cache.setdefault(key, prompt)
            if not hit:
                if len(cache) > 64:
                    del cache[next(iter(cache))]
                db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", ("scene:" + place_id, json.dumps(cache)))
            db.execute("UPDATE places SET scene_prompt=? WHERE id=? AND scene_prompt<>?", (prompt, place_id, prompt))
            return dict(place_id=place_id, scene_prompt=prompt, cache_hit=hit)
