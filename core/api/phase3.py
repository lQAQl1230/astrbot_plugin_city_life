"""Local map and onboarding endpoints behind the common v2 request checks."""
import json
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
from uuid import uuid4

from ..comfy_bridge import safe_media_path
from ..models import now_in_tz
from ..owner_observer import OwnerObserverService

from ..engine import MAP_DEFAULTS, validate_map_settings
from ..place_service import MAX_PHOTO_BYTES


def fetch(url, *, timeout):
    with urlopen(url, timeout=timeout) as response:
        return response.read(MAX_PHOTO_BYTES + 1)


def number(value, low, high):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError("Invalid map parameter")
    return value


def coordinates(data):
    return dict(lat=number(data.get("lat"), -90, 90),
                lon=number(data.get("lon"), -180, 180))


class Phase3:
    def __init__(self, engine, places, fetcher=None):
        self.engine = engine
        self.places = places
        self.owner = OwnerObserverService(engine.storage)
        self.fetcher = fetcher or fetch

    def route(self, method, parts, data):
        if method == "GET" and parts == ["owner", "state"]:
            return 200, self.owner.get_owner_state()
        if method == "GET" and parts == ["map", "client-config"]:
            return 200, self.client_config()
        if method != "POST":
            return 405, "Method not allowed"
        if parts == ["owner", "state"]:
            if set(data) == {"text"} and isinstance(data["text"], str):
                if not self.engine.get_panel_settings()["enable_owner_observation"]:
                    return 200, None
                return 200, self.owner.observe_chat_message(data["text"])
            if not data or data.keys() - {"is_home", "location", "activity", "mood", "note"}:
                raise ValueError("Invalid owner fields")
            return 200, self.owner.update_owner_state(**data)
        if parts == ["today", "photo"]:
            return 200, self.today_photo(**data)
        if parts == ["map", "reverse-geocode"]:
            return 200, self.reverse(**coordinates(data))
        if parts == ["onboarding", "complete"]:
            return 200, self.complete(data)
        if len(parts) == 3 and parts[0] == "places" and parts[2] == "capture-streetview":
            return self.capture(parts[1], data)
        return 404, "Unknown map route"

    def today_photo(self, character_id=None, place_id=None, force=False):
        settings = self.engine.get_panel_settings()
        cid = character_id if character_id is not None else settings.get("character_id", "hajimi")
        if (not isinstance(cid, str) or not cid or cid not in settings["companion_profiles"]
                or type(force) is not bool or (place_id is not None and (not isinstance(place_id, str) or not place_id))):
            raise ValueError("Invalid photo request")
        now = now_in_tz(self.engine.tz_name)
        date = now.date().isoformat()
        _, active, _ = self.engine.get_current_block(cid, now)
        block = active.to_dict() if active else dict(block_id="today", poi_id="home", is_indoor=True)
        if place_id is not None:
            block = dict(block_id="place-" + place_id, place_id=place_id)
        place = self.places.block_place(block)
        reference = ""
        if place:
            pid = place["id"]
            block.update(place_id=pid, poi_id=place["poi_id"] or "city", poi_name=place["name"])
            photo_id, _ = self.places.latest_reference(pid)
            if photo_id and settings["send_dual_real_place_photo"]:
                reference = f"/api/v2/places/{pid}/photos/{photo_id}"
            block["scene_prompt"] = place["scene_prompt"] or self.engine.scenes.get_scene_prompt(
                pid, ref_photo_id=photo_id or "")["scene_prompt"]
        # A fresh cache identity still respects the configured rendering policy.
        if force:
            block["block_id"] = "snapshot-" + uuid4().hex
        weather = self.engine.storage.load_weather(date)
        result = self.engine.comfy.ensure_block_image_result(
            cid, date, block, weather.condition if weather else "", settings=settings, now_dt=now)
        url = ""
        if result.get("path"):
            path = Path(result["path"]).resolve()
            if safe_media_path(self.engine.data_dir, date, cid, path.name) == path:
                url = "/media?" + urlencode(dict(date=date, character_id=cid, file=path.name))
        return dict(character_id=cid, place_id=place["id"] if place else None,
                    render_status=result["render_status"], reason=result["reason"],
                    character_photo_url=url, real_place_photo_url=reference, dual_mode=bool(reference))

    def client_config(self):
        settings = self.engine._private_panel_settings()
        config = {key: settings[key] for key in MAP_DEFAULTS}
        points = [p for p in self.places.list_places() if p["lat"] is not None]
        if points:
            home_id = settings.get("home_place_id")
            point = min(points, key=lambda p: (p["id"] != home_id, p["kind"] != "resident"))
            center = coordinates(point)
        else:
            city = self.engine.ensure_default_city_map()
            center = dict(lat=city.center_lat, lon=city.center_lon)
        # Only the legacy SDK wizard has a browser-readable credential contract.
        # Never turn this route into a read API for center or environment secrets.
        from ..api_center import CFG
        shared = self.engine.storage.get_setting("panel_settings", {})
        overrides = self.engine.storage.get_setting(CFG, {})
        has_js, has_ak = bool(config["amap_js_key"]), bool(config["baidu_ak"])
        for key in ("amap_js_key", "amap_js_security_code", "baidu_ak"):
            if key in overrides or key not in shared or shared[key].strip().startswith("env:"):
                config.pop(key)
            else:
                config[key] = shared[key]
        return dict(config, has_amap_js=has_js,
                    has_baidu_ak=has_ak, center=center,
                    center_lat=center["lat"], center_lon=center["lon"])

    def reverse(self, lat, lon):
        fallback = dict(name=f"坐标点 ({lat:.4f}, {lon:.4f})", address="", district="",
                        city="", source="fallback")
        key = self.engine._private_panel_settings().get("amap_web_key")
        if not key:
            return fallback
        query = urlencode(dict(key=key, location=f"{lon},{lat}", extensions="all"))
        try:
            raw = self.fetcher("https://restapi.amap.com/v3/geocode/regeo?" + query, timeout=5)
            result = json.loads(raw)
            if str(result.get("status")) != "1":
                return fallback
            geo = result["regeocode"]
            area = geo.get("addressComponent") or {}
            address = geo.get("formatted_address") or ""
            poi = (geo.get("pois") or [{}])[0]
            name = poi.get("name") or address
            if not name:
                return fallback
            return dict(name=name, address=address, district=area.get("district") or "",
                        city=area.get("city") or area.get("province") or "", source="amap")
        except (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError, IndexError):
            return fallback

    def capture(self, place_id, data):
        place = self.places.get_place(place_id)
        if place["lat"] is None or place["lon"] is None:
            return 400, "请先为地点设置经纬度"
        ak = self.engine._private_panel_settings()["baidu_ak"]
        if not ak:
            return 400, "请先在设置中填写百度地图 AK，或直接手动上传实景照片"
        query = urlencode(dict(
            ak=ak, width=960, height=540, location=f"{place['lon']},{place['lat']}",
            coordtype="wgs84ll", heading=number(data.get("heading", 0), 0, 360),
            pitch=number(data.get("pitch", 10), -90, 90),
            fov=number(data.get("fov", 90), 1, 180),
        ))
        try:
            raw = self.fetcher("https://api.map.baidu.com/panorama/v2?" + query, timeout=5)
        except (OSError, HTTPException, ValueError):
            return 502, "百度街景请求失败，请稍后重试"
        try:
            photo = self.places.add_photo(place_id, raw)
        except ValueError:
            return 502, "无法处理街景图片，请检查街景覆盖、AK 或图片处理环境"
        scene = self.engine.scenes.get_scene_prompt(place_id, ref_photo_id=photo["id"])
        return 200, dict(photo=photo, scene_prompt=scene["scene_prompt"])

    def complete(self, data):
        name = data.get("home_name", "")
        if not isinstance(name, str):
            raise ValueError("Invalid home name")
        name = name.strip()
        coords = coordinates(data) if {"lat", "lon"} & data.keys() else {}
        patch = {k: data[k] for k in MAP_DEFAULTS if k in data}
        patch["onboarding_done"] = True
        validate_map_settings(patch)
        with self.engine.storage._connect(immediate=True) as db:
            settings = self.engine._merge_panel_settings(db, patch)
            home = None
            if name:
                home = self.places.upsert_home(db, name, coords, settings.get("home_radius_m", 500))
                self.engine._merge_panel_settings(db, {"home_place_id": home["id"]})
        return dict(onboarding_done=True, home=home)
