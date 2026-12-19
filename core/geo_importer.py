"""通过官方高德或开放地图导入真实地点，仅依赖标准库。"""

from __future__ import annotations

import json
import math
from typing import Any, Callable
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .map_importer import ensure_home_poi
from .models import CityMap, CityPOI

HTTPFn = Callable[[str], Any]
AMAP_TYPES = {
    "metro": "150500", "bus_stop": "150700", "park": "110101",
    "mall": "060100", "food_street": "050000", "museum": "140100",
    "campus": "141201",
}


def _http_json(url: str) -> Any:
    request = Request(url, headers={"User-Agent": "AstrBot-CityLife/1.0 (local map importer)"})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def _osm_category(tags: dict[str, str]) -> str:
    if tags.get("station") == "subway" or tags.get("railway") == "subway_entrance":
        return "metro"
    if tags.get("highway") == "bus_stop" or tags.get("amenity") == "bus_station" or tags.get("bus") == "yes":
        return "bus_stop"
    if tags.get("leisure") == "park":
        return "park"
    if tags.get("shop") == "mall":
        return "mall"
    if tags.get("amenity") in {"university", "college"}:
        return "campus"
    if tags.get("tourism") in {"museum", "gallery"}:
        return "museum"
    return "food_street"


def auto_import_city_map(
    address_or_city: str, radius_km: float = 4.0, amap_web_key: str = "",
    http_fn: HTTPFn | None = None,
) -> CityMap:
    """按地址及半径抓取地点；HTTP 函数接收完整 URL，返回解析后的 JSON。"""
    address = str(address_or_city).strip()
    radius = float(radius_km)
    if not address or not math.isfinite(radius) or not 0 < radius <= 50:
        raise ValueError("请填写中心地址，半径须大于 0 且不超过 50 公里")
    http = http_fn or _http_json
    records: list[tuple[str, str, str, float, float]] = []
    key = str(amap_web_key).strip()
    try:
        if key:
            def amap(endpoint: str, **params: Any) -> dict[str, Any]:
                result = http("https://restapi.amap.com/v3/" + endpoint + "?" + urlencode({"key": key, **params}))
                if str(result.get("status")) != "1":
                    raise ValueError("高德服务拒绝请求，请检查 Web 服务 Key 和配额")
                return result

            centers = amap("geocode/geo", address=address).get("geocodes", [])
            if not centers:
                raise ValueError("未找到中心地址")
            lon, lat = map(float, centers[0]["location"].split(","))
            for category, type_code in AMAP_TYPES.items():
                for page in range(1, 41):
                    params = {"keywords": "美食街"} if category == "food_street" else {}
                    result = amap("place/around", location=f"{lon},{lat}", radius=int(radius * 1000),
                                  types=type_code, offset=25, page=page, extensions="base", **params)
                    items = result.get("pois", [])
                    for item in items:
                        x, y = map(float, item["location"].split(","))
                        records.append(("amap_" + str(item["id"]), item["name"], category, x, y))
                    if len(items) < 25:
                        break
            source = "amap_web"
        else:
            centers = http("https://nominatim.openstreetmap.org/search?" + urlencode({"q": address, "format": "jsonv2", "limit": 1}))
            if not centers:
                raise ValueError("未找到中心地名，请填写更详细的地址")
            lat, lon = float(centers[0]["lat"]), float(centers[0]["lon"])
            selectors = ['["station"="subway"]', '["railway"="subway_entrance"]',
                         '["highway"="bus_stop"]', '["amenity"="bus_station"]',
                         '["public_transport"="platform"]["bus"="yes"]', '["leisure"="park"]',
                         '["shop"="mall"]', '["amenity"~"^(university|college|food_court)$"]',
                         '["tourism"~"^(museum|gallery)$"]', '["highway"="pedestrian"]["cuisine"]',
                         '["highway"="pedestrian"]["name"~"美食|小吃|food street",i]']
            query = "[out:json][timeout:25];(" + "".join(
                f"nwr{selector}(around:{int(radius * 1000)},{lat},{lon});" for selector in selectors
            ) + ");out center tags;"
            result = http("https://overpass-api.de/api/interpreter?" + urlencode({"data": query}))
            if result.get("remark"):
                raise ValueError("开放地图查询未完成，请稍后重试")
            for item in result.get("elements", []):
                tags = item.get("tags", {})
                center = item.get("center", item)
                records.append((f"osm_{item['type']}_{item['id']}", tags.get("name", "附近地点"),
                                _osm_category(tags), float(center["lon"]), float(center["lat"])))
            source = "openstreetmap"
    except Exception:
        # 不将含 Key 的请求 URL 或服务端异常文本传给调用者。
        raise ValueError("地图导入失败，请检查中心地址、网络或地图服务配置后重试") from None

    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("地图服务返回了无效的中心坐标")
    city_map = CityMap(address, lat, lon, map_width_km=radius * 2 / 0.9, source=source)
    seen: set[str] = set()
    for poi_id, name, category, x, y in records:
        if not all(math.isfinite(v) for v in (x, y)) or poi_id in seen:
            continue
        dx = ((x - lon + 180) % 360 - 180) * 111.32 * math.cos(math.radians(lat))
        dy = (y - lat) * 111.32
        if math.hypot(dx, dy) > radius * 1.01:
            continue
        seen.add(poi_id)
        city_map.pois.append(CityPOI(
            poi_id, name, category, max(50, min(950, 500 + dx / radius * 450)),
            max(50, min(950, 500 - dy / radius * 450)),
            is_indoor=category in {"mall", "museum"},
            open_hours="00:00-24:00" if category in {"metro", "bus_stop"} else "08:00-22:00",
        ))
    city_map = ensure_home_poi(city_map)
    if not any(p.category != "home" for p in city_map.pois):
        raise ValueError("该区域未检索到可用生活地点，已保留原地图")
    return city_map
