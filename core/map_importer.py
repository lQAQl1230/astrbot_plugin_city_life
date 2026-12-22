"""Gaode map screenshot vision importer and deterministic travel time calculator."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Awaitable, Callable
from typing import Any

from .models import CityMap, CityPOI

VisionLLMFn = Callable[[str, list[str]], Awaitable[str]]

MAP_IMPORT_PROMPT = """你是一个城市生活地图结构化助手。请识别这张高德地图/街区截图中的主要生活地点，并严格输出 JSON（不要输出多余解释）：
{{
  "pois": [
    {{
      "poi_id": "英文短id，如 central_park",
      "name": "地点中文名",
      "category": "只能选: home, park, cafe, bookstore, mall, food_street, metro, campus, other",
      "norm_x": 0到1000的整数（截图从左到右位置）,
      "norm_y": 0到1000的整数（截图从上到下位置）,
      "open_hours": "如 08:00-22:00",
      "is_indoor": true或false,
      "scene_anchor_en": "预留给后续出图的简洁英文环境特征词（如 sunlit corner cafe, warm wooden tables, coffee cups）",
      "tags": ["标签1", "标签2"],
      "note": "简短特征描述"
    }}
  ]
}}
要求：
1. 识别 8~20 个有代表性的高频生活场所（公园、咖啡店、书店、商圈、小吃街、地铁站等）。
2. 如果图中没有显式“家”，请不用硬编，程序会自动在合理位置补充默认住宅点。
3. 坐标 norm_x/norm_y 务必符合截图里的相对方位。城市参考：{city_name}（图宽约 {map_width_km} 公里）。"""


def extract_json_block(raw_text: str) -> dict[str, Any]:
    """Extract a JSON object from raw LLM output, tolerating markdown code fences."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def estimate_distance_km(city_map: CityMap, poi_a: CityPOI, poi_b: CityPOI) -> float:
    """Estimate real distance (km) between two POIs using normalized coordinates and map width."""
    if poi_a.poi_id == poi_b.poi_id:
        return 0.0
    dx = (poi_a.norm_x - poi_b.norm_x) / 1000.0
    dy = (poi_a.norm_y - poi_b.norm_y) / 1000.0
    # Adjust slightly for screen aspect ratio (~4:3 or ~16:9 average -> ~0.75)
    straight_km = math.hypot(dx, dy * (1.0 if city_map.source in {"amap_web", "openstreetmap"} else 0.75)) * max(city_map.map_width_km, 0.5)
    # Urban road detour factor ~1.25x
    return round(straight_km * 1.25, 2)


def estimate_travel_minutes(city_map: CityMap, poi_a: CityPOI, poi_b: CityPOI) -> int:
    """Estimate realistic travel minutes between two POIs to prevent teleporting."""
    if poi_a.poi_id == poi_b.poi_id:
        return 0
    dist_km = estimate_distance_km(city_map, poi_a, poi_b)
    if dist_km <= 1.2:
        # Walking at ~4.5 km/h
        return max(5, int(math.ceil((dist_km / 4.5) * 60)))
    # Transit / taxi ~24 km/h + 6 min wait/transfer
    return max(12, int(math.ceil((dist_km / 24.0) * 60 + 6)))


def ensure_home_poi(city_map: CityMap) -> CityMap:
    """Guarantee at least one indoor 'home' anchor exists for rest/shelter fallbacks."""
    if any(p.category == "home" for p in city_map.pois):
        return city_map
    home_id = "home"
    while city_map.get_poi(home_id) is not None:
        home_id += "_fallback"
    home = CityPOI(
        poi_id=home_id,
        name="小窝",
        category="home",
        norm_x=500.0,
        norm_y=500.0,
        open_hours="00:00-24:00",
        is_indoor=True,
        scene_anchor_en="cozy apartment desk with warm lamp light, potted plants, soft window curtains",
        tags=["家", "休息", "室内"],
        note="日常居住与避雨的大本营",
    )
    city_map.pois.insert(0, home)
    return city_map


async def import_gaode_screenshot(
    vision_llm_fn: VisionLLMFn,
    image_paths: list[str],
    city_name: str,
    center_lat: float,
    center_lon: float,
    map_width_km: float = 6.0,
) -> CityMap:
    """Use a vision-capable LLM to extract structured CityMap POIs from Gaode screenshots."""
    if not image_paths:
        raise ValueError("请提供至少一张高德地图截图")
    prompt = MAP_IMPORT_PROMPT.format(city_name=city_name, map_width_km=map_width_km)
    raw = await vision_llm_fn(prompt, image_paths)
    parsed = extract_json_block(raw)
    raw_pois = parsed.get("pois") or []
    if not raw_pois:
        raise ValueError("未能从高德截图中识别出有效地点")

    seen_ids: set[str] = set()
    pois: list[CityPOI] = []
    for idx, item in enumerate(raw_pois, start=1):
        raw_id = re.sub(r"[^a-zA-Z0-9_]", "_", str(item.get("poi_id") or f"poi_{idx}")).strip("_")
        poi_id = raw_id or f"poi_{idx}"
        if poi_id in seen_ids:
            poi_id = f"{poi_id}_{idx}"
        seen_ids.add(poi_id)
        item_copy = dict(item)
        item_copy["poi_id"] = poi_id
        item_copy["norm_x"] = min(1000.0, max(0.0, float(item.get("norm_x", 500.0))))
        item_copy["norm_y"] = min(1000.0, max(0.0, float(item.get("norm_y", 500.0))))
        pois.append(CityPOI.from_dict(item_copy))

    city_map = CityMap(
        city_name=city_name,
        center_lat=center_lat,
        center_lon=center_lon,
        map_width_km=map_width_km,
        source="gaode_screenshot",
        pois=pois,
    )
    return ensure_home_poi(city_map)
