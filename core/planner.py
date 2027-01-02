"""Character self-filled routine bootstrap, joint script planner, and review/reschedule."""

from __future__ import annotations

import hashlib
import json
import random
from bisect import bisect_left
from copy import deepcopy
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from math import isfinite
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from .career_travel import JOB_CATALOG, TRAVEL_DESTINATIONS, Job, TravelTrip
from .guards import (
    check_reject_allowed,
    check_replan_allowed,
    clamp_character_profile,
    validate_and_repair_plan,
)
from .map_importer import estimate_travel_minutes, extract_json_block
from .models import (
    COMMITMENT_BLOCK_KINDS,
    DEFAULT_MAX_DAILY_REPLANS,
    DEFAULT_MAX_REJECT_ROUNDS,
    TRANSIT_CATEGORIES,
    CharacterProfile,
    CityMap,
    CityPOI,
    DailyPlan,
    DailyShop,
    PlanBlock,
    SharedMeetup,
    WeatherSnapshot,
    get_tz,
    now_in_tz,
    parse_iso_dt,
)

TextLLMFn = Callable[[str], Awaitable[str]]
OWNER_POI_TAG = "用户创建或编辑"


_WORKPLACE_CATEGORY_HINTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "office": (("workplace", "office", "meeting_room"), ("行政", "写字楼", "办公", "公司")),
    "programmer": (("office", "workplace", "other"), ("VR", "科技", "写字楼", "公司", "办公")),
    "designer": (("office", "workplace", "mall", "other"), ("设计", "文创", "写字楼", "办公", "广场")),
    "media_editor": (("office", "workplace", "other", "mall"), ("VR", "传媒", "写字楼", "办公", "广场")),
    "bookseller": (("other", "mall", "campus", "office"), ("书", "文创", "广场", "校园")),
    "barista": (("cafe", "restaurant", "mall", "food_street"), ("咖啡", "手冲", "广场", "街区")),
    "baker": (("restaurant", "mall", "food_street"), ("甜点", "烘焙", "美食", "广场", "街区")),
    "chef_assist": (("restaurant", "food_street", "mall"), ("小馆", "面馆", "食堂", "美食", "街")),
    "florist": (("mall", "park", "other"), ("花", "广场", "街区", "公园")),
    "museum_guide": (("other", "park", "mall"), ("馆", "博览", "市民中心")),
    "vet_nurse": (("other", "mall", "park", "store"), ("宠", "便利", "广场")),
}


def resolve_workplace_poi(
    city_map: CityMap | None, job_id: str, job_name: str = "",
) -> tuple[str, str]:
    """将工作岗位映射到城市地图上真实存在的 POI，保证上班期间能在地图标出位置。"""
    fallback_id = f"workplace:{job_id}" if job_id else "workplace:office"
    fallback_name = job_name or "办公地点"
    if city_map is None or not getattr(city_map, "pois", None):
        return fallback_id, fallback_name

    pois = list(city_map.pois)
    clean_id = job_id.split(":", 1)[1] if job_id.startswith("workplace:") else job_id
    preferred_cats, keywords = _WORKPLACE_CATEGORY_HINTS.get(
        clean_id, (("workplace", "office", "mall", "other"), ("办公", "写字楼", "广场")),
    )

    for kw in keywords:
        for poi in pois:
            if kw in (poi.name or ""):
                return poi.poi_id, poi.name
    for cat in preferred_cats:
        for poi in pois:
            if poi.category == cat:
                return poi.poi_id, poi.name
    for cat in ("workplace", "office", "mall", "restaurant", "other"):
        for poi in pois:
            if poi.category == cat:
                return poi.poi_id, poi.name
    home = next((p for p in pois if p.category == "home" or p.poi_id == "home"), pois[0])
    return home.poi_id, home.name


def schedule_work_shift(
    plan: DailyPlan, profile: CharacterProfile, job_id: str, tz_name: str,
    job: Job | None = None, city_map: CityMap | None = None,
    holiday_day_off: bool = True,
) -> PlanBlock | None:
    """工作日优先从九点开始，必要时提前以保证八小时整班；法定节假日正常放假不排班。"""
    from .city_calendar import is_statutory_holiday
    job = job or JOB_CATALOG.get(job_id)
    day = parse_iso_dt(f"{plan.date}T00:00:00", tz_name)
    if not job or not job.weekly or day.weekday() >= 5:
        return None
    if holiday_day_off and is_statutory_holiday(day.date()):
        return None
    latest_start = min(15, profile.sleep_hour - job.hours)
    if latest_start < profile.wake_hour:
        return None
    start = day + timedelta(hours=max(profile.wake_hour, min(9, latest_start)))
    activity = f"上班：{job.name}"
    if job.activity_hint:
        activity = f"上班 · {job.name}：{job.activity_hint}"
    wp_id, wp_name = resolve_workplace_poi(city_map, job_id, job.name)
    poi_label = wp_name if wp_name == job.name else f"{wp_name}（{job.name}）"
    return PlanBlock(
        f"work:{plan.date}", start.isoformat(),
        (start + timedelta(hours=job.hours)).isoformat(),
        wp_id, poi_label, True, activity,
        scene_hint_en=job.scene_hint_en, block_kind="work", job_id=job_id,
    )


def planning_weather(weather: WeatherSnapshot, *, hour=None) -> str:
    summary = weather.summary_text(hour=hour)
    if weather.temp_min_c <= 5:
        summary += "。天气偏冷，出门记得多添件外套保暖"
    if weather.temp_max_c >= 33:
        summary += "。天气偏热，出门记得注意防晒补水"
    return summary


def schedule_travel_blocks(
    plan: DailyPlan, city_map: CityMap, trip: TravelTrip, tz_name: str,
) -> list[PlanBlock]:
    """按实际时间切分去程、游览和返程，跨午夜时保留各自的日期片段。"""
    day = parse_iso_dt(f"{plan.date}T00:00:00", tz_name)
    day_end = day + timedelta(days=1)
    destination = TRAVEL_DESTINATIONS.get(trip.destination_id)
    destination_name = trip.destination_name or (destination.name if destination else trip.destination_id)
    attraction = trip.attraction or (destination.attraction if destination else "") or destination_name
    souvenir = trip.souvenir or (destination.souvenir if destination else "")
    visit_activity = f"游览{attraction}，当地天气：{trip.local_weather}"
    if souvenir:
        visit_activity += f"，可以留意当地纪念品：{souvenir}"
    hub_kind, hub_name, mode_name = (
        ("train_station", "火车站", "火车") if trip.mode == "train"
        else ("airport", "机场", "飞机")
    )
    hub = next((poi for poi in city_map.pois if poi.category == hub_kind), None)
    hub_id, hub_name = (hub.poi_id, hub.name) if hub else (hub_kind, hub_name)
    travel_scene = (
        "high-speed train interior with a view through the window of passing countryside"
        if trip.mode == "train" else
        "airport terminal and airplane window above the clouds"
    )
    visit_scene = trip.scene_hint_en or (destination.scene_hint_en if destination else "")
    visit_scene = visit_scene or "scenic local landmarks and open-world urban streets"
    weather = trip.local_weather
    if any(word in weather for word in ("雨", "rain", "降水")):
        visit_scene += ", rainy skies and wet streets"
    elif any(word in weather for word in ("雪", "snow")):
        visit_scene += ", snowy streets and falling snow"
    elif any(word in weather for word in ("晴", "sun", "clear")):
        visit_scene += ", sunny sky and warm daylight"
    elif any(word in weather for word in ("云", "阴", "cloud")):
        visit_scene += ", soft cloudy daylight"
    phases = (
        ("outbound", trip.departure_at, trip.arrival_at, hub_id, hub_name,
         f"乘{mode_name}前往{destination_name}", True, travel_scene),
        ("visit", trip.arrival_at, trip.return_at, f"destination:{trip.destination_id}",
         attraction, visit_activity, False, visit_scene),
        ("return", trip.return_at, trip.completed_at, hub_id, hub_name,
         f"从{destination_name}乘{mode_name}返程", True, travel_scene),
    )
    blocks = []
    for phase, start_at, end_at, poi_id, name, activity, transit, scene_hint_en in phases:
        start = max(day, parse_iso_dt(start_at, tz_name))
        end = min(day_end, parse_iso_dt(end_at, tz_name))
        if start >= end:
            continue
        if phase == "visit" and end - start >= timedelta(hours=6):
            afternoon = f"下午慢游{destination_name}街头巷尾"
            if souvenir:
                afternoon += f"，可以留意当地纪念品：{souvenir}"
            periods = (
                (510, "sleep", "在当地住处睡个好觉，养足精神"),
                (750, "morning", f"上午逛逛{attraction}，感受当地清晨气息，当地天气：{weather}"),
                (1080, "afternoon", afternoon),
                (1350, "evening", f"晚上品尝{destination_name}当地特色小吃、看看夜色"),
                (1440, "rest", "回到住处洗漱休息，整理今日旅行照片"),
            )
            cursor = start
            for minute, key, description in periods:
                stop = min(end, day + timedelta(minutes=minute))
                if stop <= cursor:
                    continue
                indoor = key in ("sleep", "rest")
                blocks.append(PlanBlock(
                    f"travel:{trip.trip_id}:{plan.date}:visit:{key}", cursor.isoformat(),
                    stop.isoformat(), poi_id, destination_name + "住处" if indoor else name,
                    indoor, description, block_kind="travel", trip_id=trip.trip_id,
                    is_highlight=not indoor, scene_hint_en="quiet hotel bedroom" if indoor else visit_scene,
                ))
                cursor = stop
            continue
        if transit:
            activity += f"（全程 {trip.transit_hours:g} 小时，预计 {end_at[11:16]} 抵达）"
        blocks.append(PlanBlock(
            f"travel:{trip.trip_id}:{plan.date}:{phase}", start.isoformat(),
            end.isoformat(), poi_id, name, transit, activity,
            block_kind="travel", trip_id=trip.trip_id,
            transport_mode=trip.mode if transit else "",
            is_highlight=phase == "visit", scene_hint_en=scene_hint_en,
        ))
    return blocks


def overlay_commitments(plan: DailyPlan, blocks: list[PlanBlock], tz_name: str) -> None:
    """固定班次及旅行时段优先于相交的未完成日程。"""
    for fixed in blocks:
        start = parse_iso_dt(fixed.start_at, tz_name)
        end = parse_iso_dt(fixed.end_at, tz_name)
        remaining = []
        for block in plan.blocks:
            if block.block_id == fixed.block_id:
                fixed = block
                continue
            overlaps = (
                parse_iso_dt(block.start_at, tz_name) < end
                and parse_iso_dt(block.end_at, tz_name) > start
            )
            if not overlaps or block.status in {"completed", "cancelled"}:
                remaining.append(block)
            elif parse_iso_dt(block.start_at, tz_name) < start and block.block_kind == "leisure":
                block.end_at = start.isoformat()
                remaining.append(block)
        plan.blocks = [*remaining, fixed]
    plan.blocks.sort(key=lambda block: parse_iso_dt(block.start_at, tz_name))


def generate_daily_shops(city_map: CityMap, target_date: str) -> list[DailyShop]:
    """按城市和日期稳定生成接地气的烟火小店，供当天所有角色共享。"""
    from .shop_registry import generate_realistic_shop_name

    anchors = [p for p in city_map.pois if p.category in {"mall", "food_street", "campus"}]
    if not anchors:
        return []
    rng = random.Random(f"daily-shops:{city_map.city_name}:{target_date}")
    styles = [
        ("cafe", "hand drip coffee bar, warm window light"),
        ("tea", "fresh fruit tea shop, colorful drinks"),
        ("bookstore", "cozy secondhand bookstore, wooden shelves"),
        ("dessert", "small handmade dessert shop, pastries"),
        ("snack", "local street snack stall, warm steam, lively alley"),
    ]
    rng.shuffle(styles)
    shops = []
    used_names: set[str] = set()
    for index, (category, scene) in enumerate(styles[:rng.randint(3, 4)], 1):
        anchor = rng.choice(anchors)
        name = generate_realistic_shop_name(
            city_map.city_name, category, f"daily-shop:{city_map.city_name}:{target_date}:{index}"
        )
        if name in used_names:
            name = generate_realistic_shop_name(
                city_map.city_name, category, f"daily-shop-alt:{city_map.city_name}:{target_date}:{index}"
            )
        used_names.add(name)
        stable_slug = hashlib.sha256(f"{city_map.city_name}|{category}|{name}".encode("utf-8")).hexdigest()[:10]
        shops.append(DailyShop(
            shop_id=f"daily_shop_{stable_slug}",
            date=target_date, name=name, category=category,
            anchor_poi_id=anchor.poi_id,
            norm_x=round(max(0, min(1000, anchor.norm_x + rng.uniform(-12, 12))), 2),
            norm_y=round(max(0, min(1000, anchor.norm_y + rng.uniform(-12, 12))), 2),
            scene_anchor_en=scene, note=f"今日街角小店，位于{anchor.name}附近",
        ))
    return shops


async def bootstrap_character_profile(
    character_id: str,
    display_name: str,
    persona_summary: str,
    llm_fn: TextLLMFn | None = None,
    tz_name: str = "Asia/Shanghai",
) -> CharacterProfile:
    """Let the AI character fill its own daily routine & POI preferences based on its persona."""
    if llm_fn is None:
        return clamp_character_profile(
            CharacterProfile(
                character_id=character_id,
                display_name=display_name,
                persona_summary=persona_summary,
                daily_habits=["起床后慢悠悠喝水", "傍晚散步看看天色"],
                updated_at=now_in_tz(tz_name).isoformat(),
            )
        )

    prompt = (
        f"请以角色【{display_name}】的性格与第一人称生活习惯，为自己填写一份真实城市日常作息画像，"
        "严格输出 JSON：\n"
        "{\n"
        '  "wake_hour": 6到12之间的整数,\n'
        '  "sleep_hour": 20到24之间的整数,\n'
        '  "nap_window": "如 13:30-14:30 或 none",\n'
        '  "outing_willingness": 0.2到0.9之间的数字（越宅越低）,\n'
        '  "max_daily_outings": 1到4之间的整数,\n'
        '  "preferred_categories": ["从 park, cafe, bookstore, mall, food_street, campus, home 中选2~4个"],\n'
        '  "disliked_weather": ["rain", "severe"],\n'
        '  "daily_habits": ["2~3条符合人设的小习惯"]\n'
        "}\n"
        f"你的性格人设：{persona_summary}"
    )
    raw = await llm_fn(prompt)
    parsed = extract_json_block(raw)
    profile = CharacterProfile(
        character_id=character_id,
        display_name=display_name,
        persona_summary=persona_summary,
        wake_hour=int(parsed.get("wake_hour", 9)),
        sleep_hour=int(parsed.get("sleep_hour", 23)),
        nap_window=str(parsed.get("nap_window", "13:30-14:30")),
        outing_willingness=float(parsed.get("outing_willingness", 0.6)),
        max_daily_outings=int(parsed.get("max_daily_outings", 3)),
        preferred_categories=[
            str(x) for x in (parsed.get("preferred_categories") or ["cafe", "bookstore"])
        ],
        disliked_weather=[
            str(x) for x in (parsed.get("disliked_weather") or ["rain", "severe"])
        ],
        daily_habits=[str(x) for x in (parsed.get("daily_habits") or [])],
        updated_at=now_in_tz(tz_name).isoformat(),
    )
    return clamp_character_profile(profile)


def _select_candidate_pois(
    city_map: CityMap,
    profile: CharacterProfile,
    weather: WeatherSnapshot,
) -> list[CityPOI]:
    """Filter POIs matching weather and preferences without leaving home completely empty."""
    bad_weather = weather.severity in set(profile.disliked_weather)
    pool: list[CityPOI] = []
    for poi in city_map.pois:
        if bad_weather and not poi.is_indoor:
            continue
        if poi.category in profile.preferred_categories or poi.category == "home" or poi.category in TRANSIT_CATEGORIES:
            pool.append(poi)
    if len([p for p in pool if p.category != "home"]) == 0:
        # Include any indoor spots when raining, else all spots
        pool = [p for p in city_map.pois if (not bad_weather or p.is_indoor)]
    return pool or city_map.pois


def _outing_activity(
    poi: CityPOI,
    weather: WeatherSnapshot,
    favorite: bool,
    age_days: float | None,
    variant: int,
) -> str:
    """出门文案：三种开头结构轮换，避免一天里两段都从天气说起。"""
    rainy = weather.severity in {"rain", "severe"}
    actions = {
        "cafe": (
            "点杯冰饮，找个靠窗的位置坐坐"
            if weather.temp_max_c >= 30 else "点杯热的，找个靠窗的位置坐坐"
        ),
        "park": "沿小路走一圈，看看树叶变了没",
        "mall": "挑两家店逛逛，看看最近上了什么",
        "food_street": "挑两样顺眼的小食，趁热尝尝",
        "bookstore": "翻几本刚上架的书，遇到喜欢的再买",
        "gym": "踩会儿单车，再练几个熟悉的动作",
    }
    hopes = {
        "cafe": "正好放空一小会儿",
        "park": "说不定能发现点新变化",
        "mall": "说不定能碰见合眼缘的",
        "food_street": "没准能发现一家新摊子",
        "bookstore": "说不定能挑到今晚的读物",
        "gym": "回来肩背也能松快点",
    }
    action = actions.get(poi.category, "找个顺眼的位置待会儿")
    hope = hopes.get(poi.category, "也算给今天换个环境")
    name = poi.name

    if variant == 1:
        if age_days is not None and age_days <= 1:
            lead = "想起昨天才去过的"
        elif favorite:
            lead = "想起平时就爱去的"
        elif age_days is None:
            lead = "忽然惦记起这几天没去的"
        else:
            lead = "想起前几天去过的"
        tail = "今天还想" if age_days is not None else "正好"
        return f"{lead}{name}，{tail}{action}。"

    if variant == 2:
        return f"去{name}，{action}，{hope}。"

    if rainy:
        lead = "外面下雨，正好去"
    elif weather.temp_max_c >= 30:
        lead = "今天有点热，想进屋歇歇，去" if poi.is_indoor else "今天有点热，等凉快些再去"
    elif weather.temp_max_c <= 8:
        lead = "今天有点冷，想找个暖和的地方，去" if poi.is_indoor else "今天有点冷，穿暖和点再去"
    else:
        lead = "今天不冷不热，正好去"
    return f"{lead}{name}，{action}。"


def _feedback_matches_poi(poi: CityPOI, feedback: str) -> bool:
    clean = feedback.strip()
    if not clean:
        return False
    if poi.name in clean or clean in poi.name:
        return True
    haystack = f"{poi.name} {poi.category} {' '.join(poi.services)} {poi.note}"
    rules = [
        (("安静", "看书", "书店", "图书", "阅读", "自习"), ("bookstore", "书", "阅读", "自习", "书屋")),
        (("咖啡", "拿铁", "下午茶", "甜品", "发呆"), ("cafe", "咖啡", "茶", "甜品")),
        (("公园", "散步", "晒太阳", "透气", "散心"), ("park", "公园", "绿地", "散步")),
        (("吃", "小吃", "美食", "夜宵", "宵夜"), ("food_street", "小吃", "美食", "餐饮")),
        (("逛街", "商场", "广场", "购物"), ("mall", "商场", "广场", "购物")),
    ]
    for triggers, targets in rules:
        if any(t in clean for t in triggers) and any(x in haystack for x in targets):
            return True
    return ("室内" in clean or "躲雨" in clean or "避雨" in clean) and poi.is_indoor


def _build_deterministic_schedule(
    profile: CharacterProfile,
    city_map: CityMap,
    weather: WeatherSnapshot,
    target_date: str,
    tz_name: str = "Asia/Shanghai",
    seed_offset: int = 0,
    memories: list[dict[str, Any]] | None = None,
    visit_history: list[dict[str, Any]] | None = None,
    feedback: str = "",
    mood_context: dict[str, Any] | None = None,
) -> list[PlanBlock]:
    """Build a reliable ~50-70 min variable-rhythm schedule honoring travel times."""
    clean_feedback = feedback.strip()
    rng = random.Random(f"{profile.character_id}:{target_date}:{seed_offset}:{clean_feedback}")
    tz = get_tz(tz_name)
    day_base = datetime.strptime(target_date, "%Y-%m-%d").replace(tzinfo=tz)
    home_poi = next((p for p in city_map.pois if p.category == "home"), city_map.pois[0])
    candidates = _select_candidate_pois(city_map, profile, weather)
    if any(k in clean_feedback for k in ("室内", "躲雨", "避雨")):
        indoor_only = [p for p in candidates if p.is_indoor]
        if indoor_only:
            candidates = indoor_only
    non_home = [] if any(k in clean_feedback for k in ("不出门", "在家", "宅在家里")) else [
        p for p in candidates if p.poi_id != home_poi.poi_id
    ]

    # 结合记忆和到访记录，避开三天内去过但并非常去的地点。
    counts: dict[str, int] = {}
    last_seen: dict[str, float] = {}
    for item in (memories or []) + (visit_history or []):
        poi_id = str(item.get("poi_id") or "")
        if not poi_id:
            continue
        if "visit_count" in item:
            # 到访记录和长期记忆可能描述同一次拜访。
            counts[poi_id] = max(counts.get(poi_id, 0), item["visit_count"])
        else:
            counts[poi_id] = counts.get(poi_id, 0) + 1
        created = str(item.get("created_at") or "")[:10]
        try:
            age = (day_base.date() - datetime.strptime(created, "%Y-%m-%d").date()).days
        except ValueError:
            continue
        if age >= 0:
            last_seen[poi_id] = min(last_seen.get(poi_id, float("inf")), float(age))
    favorites = {poi_id for poi_id, times in counts.items() if times >= 2}
    non_home = [
        poi for poi in non_home
        if not (last_seen.get(poi.poi_id, 99) <= 3 and poi.poi_id not in favorites)
    ] or non_home

    blocks: list[PlanBlock] = []
    curr_dt = day_base.replace(hour=profile.wake_hour, minute=rng.randint(0, 20))
    end_limit = day_base.replace(hour=min(23, profile.sleep_hour), minute=0)
    prev_poi = home_poi
    outings_done = 0
    idx = 1
    used_pois: set[str] = set()
    used_categories: set[str] = set()
    variant_offset = rng.randint(0, 2)

    tendency = str((mood_context or {}).get("tendency") or "balanced")
    outing_prob = profile.outing_willingness + 0.15
    if tendency == "indoor_rest":
        outing_prob = max(0.15, profile.outing_willingness - 0.25)
    elif tendency == "explore":
        outing_prob = min(0.95, profile.outing_willingness + 0.25)

    while curr_dt + timedelta(minutes=50) <= end_limit:
        hour = curr_dt.hour
        choose_outing = (
            non_home
            and outings_done < profile.max_daily_outings
            and 10 <= hour <= 20
            and idx % 2 == 0
            and rng.random() <= outing_prob
        )
        if choose_outing:
            pool = [poi for poi in non_home if poi.poi_id not in used_pois]
            if not pool:
                # 今天没新地方可去了就回家，不再重复同一个地点。
                next_poi = home_poi
            else:
                weights = []
                for poi in pool:
                    age = last_seen.get(poi.poi_id)
                    weight = 1.0
                    if age is not None and age <= 7:
                        weight *= 0.65
                    if poi.poi_id in favorites:
                        weight *= 1.8
                    if poi.category in used_categories:
                        weight *= 0.6
                    if tendency == "indoor_rest":
                        if poi.is_indoor:
                            weight *= 1.8
                        if poi.category in {"cafe", "food_street", "bookstore"}:
                            weight *= 1.3
                    elif tendency == "explore" and not poi.is_indoor:
                        weight *= 1.3
                    if clean_feedback and _feedback_matches_poi(poi, clean_feedback):
                        weight *= 6.0
                    weights.append(weight)
                total = sum(weights)
                ticket = rng.random() * total
                next_poi = pool[-1]
                for poi, weight in zip(pool, weights):
                    ticket -= weight
                    if ticket < 0:
                        next_poi = poi
                        break
                used_pois.add(next_poi.poi_id)
                used_categories.add(next_poi.category)
                outings_done += 1
        else:
            next_poi = home_poi

        travel = estimate_travel_minutes(city_map, prev_poi, next_poi)
        start_dt = curr_dt + timedelta(minutes=travel)
        span = rng.randint(50, 70)
        end_dt = start_dt + timedelta(minutes=span)
        if end_dt > end_limit:
            break

        if next_poi.poi_id == home_poi.poi_id:
            activity = (
                "刚睡醒磨蹭着吃点早饭、看看天气"
                if idx == 1
                else rng.choice(["在家窝着摸鱼、听歌发呆", "回来整理桌面、喝杯热饮", "歇着翻手机、写几行随想",
                                 "在二层共享书房翻书、整理笔记", "在一楼餐厨中岛煮碗热汤、泡杯热饮"]
                                + (["在三层洗漱间泡泡澡、做个睡前护肤"] if start_dt.hour >= 20 else []))
            )
            mood = rng.choice(["慵懒", "安稳", "放松"])
        elif next_poi.category in TRANSIT_CATEGORIES:
            activity = f"路过{next_poi.name}，查看线路、等车接驳后继续出门"
            mood = "轻快"
        else:
            activity = _outing_activity(
                next_poi,
                weather,
                next_poi.poi_id in favorites,
                last_seen.get(next_poi.poi_id),
                (outings_done + variant_offset) % 3,
            )
            mood = "安稳" if tendency == "indoor_rest" else rng.choice(["轻快", "好奇", "舒展"])

        blocks.append(
            PlanBlock(
                block_id=f"b_{target_date.replace('-', '')}_{idx:02d}",
                start_at=start_dt.isoformat(),
                end_at=end_dt.isoformat(),
                poi_id=next_poi.poi_id,
                poi_name=next_poi.name,
                is_indoor=next_poi.is_indoor,
                activity=activity,
                mood=mood,
                is_highlight=(next_poi.poi_id != home_poi.poi_id),
                scene_hint_en=next_poi.scene_anchor_en,
            )
        )
        prev_poi = next_poi
        curr_dt = end_dt
        idx += 1

    return blocks


def _add_script_pois(city_map: CityMap, items: Any, limit: int = 2) -> None:
    """新地点按名称与标识去重，且不能覆盖已有地点。"""
    if not isinstance(items, list):
        return
    ids = {poi.poi_id.casefold() for poi in city_map.pois}
    names = {poi.name.strip().casefold() for poi in city_map.pois}
    added = 0
    for item in items:
        if added >= limit:
            break
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        name = item["name"].strip()
        poi_id = str(item.get("poi_id") or "").strip() or f"script:{uuid5(NAMESPACE_URL, name.casefold()).hex}"
        if not name or name.casefold() in names or poi_id.casefold() in ids:
            continue
        try:
            x, y = (float(item.get(key, 500)) for key in ("norm_x", "norm_y"))
            if not all(isfinite(value) for value in (x, y)):
                continue
            category = str(item.get("category") or "other")
            poi = CityPOI.from_dict({
                "poi_id": poi_id, "name": name,
                "category": "other" if category == "home" else category,
                "norm_x": max(120, min(880, x)), "norm_y": max(120, min(880, y)),
                "is_indoor": item.get("is_indoor", False),
                "open_hours": item.get("open_hours") or "08:00-22:00",
                "scene_anchor_en": item.get("scene_anchor_en") or "",
                "note": str(item.get("note") or "").strip() or "剧本动态生成",
            })
        except (TypeError, ValueError, OverflowError):
            continue
        city_map.pois.append(poi)
        ids.add(poi_id.casefold())
        names.add(name.casefold())
        added += 1


class DraftUnavailable(ValueError):
    """Model failed; keep a previously built schedule unchanged."""


async def generate_daily_plan(
    profile: CharacterProfile,
    city_map: CityMap,
    weather: WeatherSnapshot,
    target_date: str,
    memories: dict[str, list[dict[str, Any]]],
    llm_fn: TextLLMFn | None = None,
    feedback: str = "",
    reject_round: int = 0,
    tz_name: str = "Asia/Shanghai",
    *,
    seed_offset: int = 0,
    visit_history: list[dict[str, Any]] | None = None,
    mood_context: dict[str, Any] | None = None,
    career_summary: str = "",
    festival_hint: str = "",
    allow_dynamic_pois: bool = False,
    keep_existing_on_failure: bool = False,
) -> tuple[DailyPlan, list[str]]:
    """Generate a single-character schedule anchored on POI map, weather, and retrieved memories."""
    profile = clamp_character_profile(profile)
    blocks: list[PlanBlock] = []
    mood_line = ""
    if isinstance(mood_context, dict) and mood_context.get("hint"):
        note = str(mood_context.get("tendency_note") or "").strip()
        mood_line = f"当前情绪底色（仅供参考安排明天倾向，不必生硬）：{mood_context['hint']}" + (
            f"；{note}\n" if note else "\n"
        )

    if llm_fn is not None:
        owner_pois = [p for p in city_map.pois if OWNER_POI_TAG in p.tags]
        candidates = owner_pois + [
            p for p in _select_candidate_pois(city_map, profile, weather) if p not in owner_pois
        ]
        poi_summary = [
            {
                "poi_id": p.poi_id,
                "name": p.name,
                "category": p.category,
                "is_indoor": p.is_indoor,
                "open_hours": p.open_hours,
                "note": p.note,
                **({"来源": OWNER_POI_TAG} if p in owner_pois else {}),
            }
            for p in candidates
        ]
        prompt = (
            f"请为角色【{profile.display_name}】规划 {target_date} 的城市生活剧本。\n"
            f"角色作息：{profile.wake_hour}:00 起床 ~ {profile.sleep_hour}:00 休息，性格：{profile.persona_summary}\n"
            f"当天天气：{planning_weather(weather)}（恶劣/下雨天少排室外）\n"
            + mood_line
            + (festival_hint + "\n" if festival_hint else "")
            + (f"职业与梦想近况：{career_summary}\n" if career_summary else "")
            + f"可用地点 JSON：{json.dumps(poi_summary, ensure_ascii=False)}\n"
            "天气和营业时间允许时，优先自然融入标记为「用户创建或编辑」的地点。\n"
            "metro 和 bus_stop 是室外或半开放交通接驳点，可安排等车、中转或路过。\n"
            f"相关长期记忆引子（可自然呼应，不强行）：{json.dumps(memories, ensure_ascii=False)}\n"
            + (f"上一轮驳回修改意见（务必采纳）：{feedback}\n" if feedback else "")
            + "每段必填 free_time。没有可自由支配的时间就填 null。根据性格和当天节奏，若有余裕，可留一两段自主时间，不要硬凑。"
            "仅在普通休闲活动内标一段 07:00 至 23:00 的当地时间，至少 5 分钟，建议 15 到 40 分钟。"
            "工作、通勤、旅行、约见、吃饭、洗漱、睡眠、就医、训练和重要事件一律填 null。"
            "不要挤掉已安排的活动。例如 20:00 到 21:00 先听歌 40 分钟再放空，只标最后 20 分钟。\n"
            + "请严格输出 JSON：\n"
            '{"blocks": [{"start_hhmm": "09:15", "end_hhmm": "10:15", "poi_id": "已有或新增地点标识", '
            '"activity": "自然口语化的当下动作（50~70分钟一段）", "mood": "两字心情", "is_highlight": false, "free_time": {"start":"09:55","end":"10:15"}}]}'
            '\n日程也可用 poi_name 指定地点。需要新场景时可添加 new_pois 数组（最多两个），'
            '填写 name、category、norm_x、norm_y（120 至 880）、is_indoor，可选 poi_id、open_hours、scene_anchor_en、note。'
        )
        if seed_offset > 0:
            prompt += f"\n本次为刷新重排（第 {seed_offset} 次），请尽量更换与刚才不同的地点组合或活动节奏。\n"
        original_count = len(city_map.pois)
        try:
            raw = await llm_fn(prompt)
            parsed = extract_json_block(raw)
            tz = get_tz(tz_name)
            day_base = datetime.strptime(target_date, "%Y-%m-%d").replace(tzinfo=tz)
            _add_script_pois(city_map, parsed.get("new_pois"))
            for idx, item in enumerate(parsed.get("blocks") or [], start=1):
                if not isinstance(item, dict):
                    continue
                poi = city_map.get_poi(str(item.get("poi_id", ""))) or city_map.find_poi_by_name(
                    str(item.get("poi_name") or "")
                )
                if not poi:
                    continue
                sh, sm = [int(x) for x in str(item["start_hhmm"]).split(":")]
                eh, em = [int(x) for x in str(item["end_hhmm"]).split(":")]
                start_dt = day_base.replace(hour=sh, minute=sm)
                end_dt = day_base.replace(hour=eh, minute=em)
                blocks.append(
                    PlanBlock(
                        block_id=f"b_{target_date.replace('-', '')}_{idx:02d}",
                        start_at=start_dt.isoformat(),
                        end_at=end_dt.isoformat(),
                        poi_id=poi.poi_id,
                        poi_name=poi.name,
                        is_indoor=poi.is_indoor,
                        activity=str(item.get("activity", f"在{poi.name}待着")),
                        mood=str(item.get("mood", "平静")),
                        is_highlight=bool(item.get("is_highlight", False)),
                        free_time=item.get("free_time") or {},
                        scene_hint_en=poi.scene_anchor_en,
                    )
                )
        except Exception:
            blocks = []
        if not blocks:
            del city_map.pois[original_count:]
            if keep_existing_on_failure:
                raise DraftUnavailable("未生成有效日程")

    model_fallback = not blocks and llm_fn is not None

    if not blocks:
        if allow_dynamic_pois and len(city_map.pois) < 6:
            _add_script_pois(city_map, [
                {"name": "社区阅览室", "category": "library", "norm_x": 530,
                 "norm_y": 490, "is_indoor": True},
                {"name": "河畔步道", "category": "park", "norm_x": 470, "norm_y": 530,
                 "open_hours": "06:00-22:00"},
            ], limit=min(2, 6 - len(city_map.pois)))
        flat_memories = [
            item
            for items in (memories or {}).values()
            for item in (items or [])
        ]
        blocks = _build_deterministic_schedule(
            profile, city_map, weather, target_date, tz_name=tz_name,
            seed_offset=reject_round + seed_offset,
            memories=flat_memories,
            visit_history=visit_history,
            feedback=feedback,
            mood_context=mood_context,
        )

    plan = DailyPlan(
        character_id=profile.character_id,
        date=target_date,
        weather_summary=planning_weather(weather),
        blocks=blocks,
        reject_round=reject_round,
        review_feedback=feedback,
        generated_at=now_in_tz(tz_name).isoformat(),
    )
    plan, warnings = validate_and_repair_plan(plan, profile, city_map, tz_name=tz_name)
    if model_fallback:
        warnings.append("模型未返回有效剧本，已采用本地安排")
    from .free_time import bounds, overlaps
    for b in plan.blocks:
        if b.free_time:
            span = bounds(b, tz_name)
            if (not span or span[0].hour < profile.wake_hour
                    or (span[1].hour * 60 + span[1].minute) > profile.sleep_hour * 60
                    or overlaps(plan, b, span, tz_name)):
                b.free_time = {}
                warnings.append(f"{b.block_id} 自主时间与原安排不符，已忽略标记")
    return plan, warnings


def schedule_joint_meetup(
    plans: dict[str, DailyPlan],
    city_map: CityMap,
    weather: WeatherSnapshot,
    target_date: str,
    primary_poster: str,
    tz_name: str = "Asia/Shanghai",
) -> SharedMeetup | None:
    """Coordinate one afternoon/evening shared encounter across two active character plans."""
    char_ids = sorted(plans.keys())
    if len(char_ids) < 2:
        return None
    bad_weather = weather.severity in {"rain", "severe"}
    candidates = [
        p
        for p in city_map.pois
        if p.category != "home" and (not bad_weather or p.is_indoor)
    ]
    if not candidates:
        candidates = [p for p in city_map.pois if p.is_indoor]
    if not candidates:
        return None

    rng = random.Random(f"meetup:{target_date}:{'+'.join(char_ids)}")
    spot = rng.choice(candidates)
    tz = get_tz(tz_name)
    start_dt = datetime.strptime(target_date, "%Y-%m-%d").replace(hour=15, minute=10, tzinfo=tz)
    end_dt = start_dt + timedelta(minutes=65)
    if any(
        block.block_kind in COMMITMENT_BLOCK_KINDS
        and block.status != "cancelled"
        and parse_iso_dt(block.start_at, tz_name) < end_dt
        and parse_iso_dt(block.end_at, tz_name) > start_dt
        for plan in plans.values() for block in plan.blocks
    ):
        return None
    meetup_id = f"meetup_{target_date.replace('-', '')}_01"
    poster = primary_poster if primary_poster in char_ids else char_ids[0]

    meetup = SharedMeetup(
        meetup_id=meetup_id,
        date=target_date,
        start_at=start_dt.isoformat(),
        end_at=end_dt.isoformat(),
        poi_id=spot.poi_id,
        poi_name=spot.name,
        participants=char_ids,
        primary_poster=poster,
        description=f"下午刚好在{spot.name}碰见，顺便凑一块歇会儿聊几句",
        status="scheduled",
    )

    for cid in char_ids:
        plan = plans[cid]
        others = [c for c in char_ids if c != cid]
        replaced = False
        for blk in plan.blocks:
            if blk.block_kind in COMMITMENT_BLOCK_KINDS:
                continue
            b_start = parse_iso_dt(blk.start_at, tz_name)
            b_end = parse_iso_dt(blk.end_at, tz_name)
            if b_start <= start_dt < b_end or abs((b_start - start_dt).total_seconds()) <= 1800:
                blk.poi_id = spot.poi_id
                blk.poi_name = spot.name
                blk.is_indoor = spot.is_indoor
                blk.activity = f"在{spot.name}逛着逛着刚好撞见了 {'、'.join(others)}"
                blk.is_highlight = True
                blk.meetup_id = meetup_id
                blk.meetup_note = meetup.description
                blk.scene_hint_en = spot.scene_anchor_en
                replaced = True
                break
        if not replaced:
            plan.blocks.append(
                PlanBlock(
                    block_id=f"b_{target_date.replace('-', '')}_m1",
                    start_at=start_dt.isoformat(),
                    end_at=end_dt.isoformat(),
                    poi_id=spot.poi_id,
                    poi_name=spot.name,
                    is_indoor=spot.is_indoor,
                    activity=f"去{spot.name}碰巧撞见了 {'、'.join(others)}",
                    mood="开心",
                    is_highlight=True,
                    scene_hint_en=spot.scene_anchor_en,
                    meetup_id=meetup_id,
                    meetup_note=meetup.description,
                )
            )
            plan.blocks.sort(key=lambda b: parse_iso_dt(b.start_at, tz_name))

        # Every participant uses the exact shared window; then run the same
        # travel and routine guards used for ordinary plans.
        for blk in plan.blocks:
            if blk.meetup_id == meetup_id:
                blk.start_at = start_dt.isoformat()
                blk.end_at = end_dt.isoformat()
        validate_and_repair_plan(
            plan,
            CharacterProfile(character_id=cid, display_name=cid, persona_summary=""),
            city_map,
            tz_name=tz_name,
        )

    return meetup


async def review_and_maybe_rewrite_plan(
    plan: DailyPlan,
    profile: CharacterProfile,
    city_map: CityMap,
    weather: WeatherSnapshot,
    memories: dict[str, list[dict[str, Any]]],
    llm_fn: TextLLMFn | None = None,
    max_reject_rounds: int = DEFAULT_MAX_REJECT_ROUNDS,
    tz_name: str = "Asia/Shanghai",
    *,
    visit_history: list[dict[str, Any]] | None = None,
    mood_context: dict[str, Any] | None = None,
    career_summary: str = "",
    festival_hint: str = "",
    strict_review: bool = False,
) -> tuple[DailyPlan, bool, str]:
    """Let the AI character inspect its script draft; reject/rewrite at most max_reject_rounds."""
    allowed, reason = check_reject_allowed(plan, max_rounds=max_reject_rounds)
    if not allowed:
        plan.locked = True
        return plan, False, reason

    if llm_fn is None:
        plan.locked = True
        return plan, False, "剧本核对通过并已锁定"

    from .free_time import bounds
    summary_lines = []
    for b in plan.blocks:
        span = bounds(b,tz_name)
        label = f"（自主时间 {span[0]:%H:%M}–{span[1]:%H:%M}）" if span else ""
        summary_lines.append(f"{b.start_at[11:16]}-{b.end_at[11:16]} @ {b.poi_name}：{b.activity}{label}")
    prompt = (
        f"你是【{profile.display_name}】（人设：{profile.persona_summary}）。\n"
        f"这是为你排好的 {plan.date} 剧本草稿（当前第 {plan.reject_round + 1} 轮审阅，最多可驳回 {max_reject_rounds} 次）：\n"
        + (festival_hint + "\n" if festival_hint else "")
        + "\n".join(summary_lines)
        + "\n如果自主时间挤占正事、不符合你的作息或看着离谱，可驳回并给出具体修改意见；觉得合理就通过。"
        '严格输出 JSON：{"approve": true或false, "feedback": "修改意见或通过感想"}'
    )
    raw = await llm_fn(prompt)
    parsed = extract_json_block(raw)
    if strict_review and (not isinstance(parsed, dict) or not isinstance(parsed.get("approve"), bool)):
        raise ValueError("缺少审阅决定")
    approve = bool(parsed.get("approve", True))
    feedback = str(parsed.get("feedback", "")).strip()

    if approve:
        plan.locked = True
        plan.review_feedback = feedback or "认可当前安排"
        return plan, False, plan.review_feedback

    next_round = plan.reject_round + 1
    new_plan, _ = await generate_daily_plan(
        keep_existing_on_failure=True,
        profile=profile,
        city_map=city_map,
        weather=weather,
        target_date=plan.date,
        memories=memories,
        llm_fn=llm_fn,
        feedback=feedback or "请调整得更贴合作息",
        reject_round=next_round,
        tz_name=tz_name,
        visit_history=visit_history,
        mood_context=mood_context,
        career_summary=career_summary, festival_hint=festival_hint,
    )
    if next_round >= max_reject_rounds:
        new_plan.locked = True
    return new_plan, True, feedback


def adjust_remaining_plan(
    plan: DailyPlan,
    profile: CharacterProfile,
    city_map: CityMap,
    target_poi: CityPOI,
    new_activity: str,
    now: datetime,
    max_daily_replans: int = DEFAULT_MAX_DAILY_REPLANS,
    tz_name: str = "Asia/Shanghai",
) -> tuple[bool, str, DailyPlan, list[str]]:
    """Apply daytime schedule modification from chat or sudden weather change within daily limit."""
    allowed, reason = check_replan_allowed(plan, max_replans=max_daily_replans)
    if not allowed:
        return False, reason, plan, []

    active_poi: CityPOI | None = None
    updated = False
    adj_block_id = f"b_adj_{int(now.timestamp())}"
    adj_start = now + timedelta(minutes=10)
    adj_end = adj_start + timedelta(minutes=60)
    protected = [
        (parse_iso_dt(block.start_at, tz_name), parse_iso_dt(block.end_at, tz_name))
        for block in plan.blocks
        if block.block_kind in COMMITMENT_BLOCK_KINDS and block.status != "cancelled"
    ]

    def conflicts(start: datetime, end: datetime) -> bool:
        return any(start < finish and end > begin for begin, finish in protected)

    conflict_message = "这段时间已有工作或旅行安排，暂时无法改约"

    for blk in plan.blocks:
        if blk.status == "cancelled":
            continue
        b_start = parse_iso_dt(blk.start_at, tz_name)
        b_end = parse_iso_dt(blk.end_at, tz_name)
        if b_start <= now < b_end:
            if blk.block_kind in COMMITMENT_BLOCK_KINDS:
                return False, conflict_message, plan, []
            active_poi = city_map.get_poi(blk.poi_id)
            if active_poi and active_poi.poi_id != target_poi.poi_id:
                need = estimate_travel_minutes(city_map, active_poi, target_poi)
                adj_start = now + timedelta(minutes=need)
                adj_end = adj_start + timedelta(minutes=60)
                if conflicts(adj_start, adj_end):
                    return False, conflict_message, plan, []
                blk.end_at = now.isoformat()
                blk.status = "completed"
                new_block = PlanBlock(
                    block_id=adj_block_id,
                    start_at=adj_start.isoformat(),
                    end_at=adj_end.isoformat(),
                    poi_id=target_poi.poi_id,
                    poi_name=target_poi.name,
                    is_indoor=target_poi.is_indoor,
                    activity=new_activity or f"临时改去{target_poi.name}",
                    mood="随性",
                    is_highlight=True,
                    scene_hint_en=target_poi.scene_anchor_en,
                    status="modified",
                )
                idx = plan.blocks.index(blk) + 1
                plan.blocks.insert(idx, new_block)
            else:
                adj_start, adj_end = b_start, b_end
                adj_block_id = blk.block_id
                blk.poi_id = target_poi.poi_id
                blk.poi_name = target_poi.name
                blk.is_indoor = target_poi.is_indoor
                blk.activity = new_activity or f"临时改约：{target_poi.name}"
                blk.status = "modified"
                blk.meetup_id = None
            updated = True
            break

    if not updated:
        if conflicts(adj_start, adj_end):
            return False, conflict_message, plan, []
        plan.blocks.append(
            PlanBlock(
                block_id=adj_block_id,
                start_at=adj_start.isoformat(),
                end_at=adj_end.isoformat(),
                poi_id=target_poi.poi_id,
                poi_name=target_poi.name,
                is_indoor=target_poi.is_indoor,
                activity=new_activity or f"临时安排去{target_poi.name}",
                mood="随性",
                is_highlight=True,
                scene_hint_en=target_poi.scene_anchor_en,
                status="modified",
            )
        )

    # Cancel any other planned/active block overlapping the newly scheduled window
    for blk in plan.blocks:
        if blk.block_id == adj_block_id or blk.status in {"completed", "cancelled"}:
            continue
        b_start = parse_iso_dt(blk.start_at, tz_name)
        b_end = parse_iso_dt(blk.end_at, tz_name)
        if b_end > now and b_start < adj_end:
            blk.status = "cancelled"
            blk.meetup_id = None

    plan.replan_count += 1
    repaired, warnings = validate_and_repair_plan(plan, profile, city_map, tz_name=tz_name)
    return True, f"已改写今日后续日程（今日第 {repaired.replan_count}/{max_daily_replans} 次）", repaired, warnings


def adapt_plan_to_weather(
    plan: DailyPlan,
    profile: CharacterProfile,
    city_map: CityMap,
    weather: WeatherSnapshot,
    now: datetime,
    max_daily_replans: int = DEFAULT_MAX_DAILY_REPLANS,
    tz_name: str = "Asia/Shanghai",
) -> tuple[bool, str, DailyPlan, set[str]]:
    """雨天就近改室内；保留已发生的历史，优先沿用原时段并预留通勤。"""
    allowed, reason = check_replan_allowed(plan, max_replans=max_daily_replans)
    if not allowed:
        return False, reason, plan, set()
    if weather.severity not in {"rain", "severe"}:
        return False, "当前天气无需改室内", plan, set()
    indoor = [p for p in city_map.pois if p.is_indoor]
    if not indoor:
        return False, "地图暂无可用室内地点", plan, set()

    updated = deepcopy(plan)
    result: list[PlanBlock] = []
    changes: list[str] = []
    affected_meetups: set[str] = set()
    previous_poi = next((p for p in city_map.pois if p.category == "home"), None)
    previous_end = now
    sleep = parse_iso_dt(f"{plan.date}T00:00:00", tz_name) + timedelta(hours=profile.sleep_hour)

    def is_open(poi: CityPOI, start: datetime, end: datetime) -> bool:
        if poi.category == "home":
            return True
        try:
            opening, closing = poi.open_hours.split("-")
            oh, om = map(int, opening.split(":"))
            ch, cm = map(int, closing.split(":"))
            lo, hi = oh * 60 + om, ch * 60 + cm
            a, b = start.hour * 60 + start.minute, end.hour * 60 + end.minute
            if end.date() > start.date():
                b += 1440
            return lo <= a and b <= hi if hi > lo else a >= lo or b <= hi
        except (ValueError, TypeError):
            return False

    for block in sorted(updated.blocks, key=lambda b: parse_iso_dt(b.start_at, tz_name)):
        start = parse_iso_dt(block.start_at, tz_name)
        end = parse_iso_dt(block.end_at, tz_name)
        source = city_map.get_poi(block.poi_id)
        if block.block_kind in COMMITMENT_BLOCK_KINDS and block.status != "cancelled":
            result.append(block)
            previous_poi, previous_end = source, max(now, end)
            continue
        if block.status == "cancelled":
            result.append(block)
            continue
        if block.status == "completed" or end <= now:
            result.append(block)
            previous_poi = source or previous_poi
            continue
        if start <= now:
            previous_poi = source or previous_poi
            if block.is_indoor:
                result.append(block)
                previous_end = end
                continue
        if block.is_indoor:
            target = source
        else:
            ranked = sorted(indoor, key=lambda p: (
                p.category != (source.category if source else ""),
                p.category not in profile.preferred_categories,
                p.category == "home",
                estimate_travel_minutes(city_map, previous_poi, p) if previous_poi else 0,
                p.poi_id,
            ))
            target = None
            for candidate in ranked:
                travel = estimate_travel_minutes(city_map, previous_poi, candidate) if previous_poi else 0
                arrival = max(start, previous_end + timedelta(minutes=travel))
                finish = end if end > arrival else arrival + (end - max(start, now))
                if finish <= sleep and is_open(candidate, arrival, finish):
                    target = candidate
                    break
            if target is None:
                return False, "没有满足营业时间和通勤条件的室内安排，保留原计划", plan, set()
            changes.append(f"已把【{block.poi_name}】换成【{target.name}】")
            if start < now:
                history = deepcopy(block)
                history.end_at = now.isoformat()
                history.status = "completed"
                result.append(history)
                block.block_id += "_rain"
            if block.meetup_id:
                affected_meetups.add(block.meetup_id)
                block.meetup_id = None
                block.meetup_note = "天气转雨，原定室外碰面改为各自在室内歇歇，之后再约。"
            block.poi_id = target.poi_id
            block.poi_name = target.name
            block.is_indoor = True
            block.scene_hint_en = target.scene_anchor_en
            indoor_activity = {
                "cafe": "喝杯热饮、听歌歇歇", "bookstore": "翻翻书、找点灵感",
                "mall": "逛逛室内店铺", "home": "去二层外挑小书吧听雨发呆",
            }.get(target.category, "在室内自在安排")
            block.activity = f"因天气转为{weather.condition}，在{target.name}{indoor_activity}"
            block.status = "modified"
        travel = estimate_travel_minutes(city_map, previous_poi, target) if previous_poi and target else 0
        # 只推迟必要的部分；有余量时保留原结束时间，不把整天重新生成。
        arrival = max(start, previous_end + timedelta(minutes=travel))
        finish = end if end > arrival else arrival + (end - max(start, now))
        if finish > sleep:
            return False, "通勤调整将超出休息时间，保留原计划", plan, set()
        if arrival > start:
            block.start_at = arrival.isoformat()
            block.end_at = finish.isoformat()
            if block.meetup_id:
                affected_meetups.add(block.meetup_id)
                block.meetup_id = None
                block.meetup_note = "避雨转场稍有耽搁，原来的碰面改天再约。"
        result.append(block)
        previous_poi, previous_end = target or previous_poi, finish
    if not changes:
        return False, "没有需要改动的室外行程", plan, set()
    updated.blocks = result
    updated.weather_summary = planning_weather(weather)
    updated.replan_count += 1
    message = (f"今天改室内了：因天气转为【{weather.condition}】，"
               + "；".join(changes) + "。如果不合适可以在聊天里直接让我改。")
    return True, message, updated, affected_meetups


def apply_life_constraints(
    plan: DailyPlan,
    city_map: CityMap,
    wallet_balance: float,
    modes: list,
    weather_severity: str = "clear",
    owner_status_at: Callable | None = None,
    now: datetime | None = None,
    protected: set[str] | None = None,
) -> DailyPlan:
    """所有排期入口共享预算和真实交通校验，无法远行就留在当前片区。"""
    from .transport import plan_trip, distance_km
    previous = next((p for p in city_map.pois if p.category == "home"), None)
    previous_end = None
    balance = wallet_balance
    fixed_starts = sorted(
        parse_iso_dt(block.start_at) for block in plan.blocks
        if (block.block_kind in COMMITMENT_BLOCK_KINDS or (protected and block.block_id in protected))
        and block.status != "cancelled"
    )
    for block in sorted(plan.blocks, key=lambda b: parse_iso_dt(b.start_at)):
        if protected and block.block_id in protected:
            if block.status != "cancelled":
                previous = city_map.get_poi(block.poi_id)
                previous_end = parse_iso_dt(block.end_at)
                if now and parse_iso_dt(block.start_at)>now:
                    balance -= block.travel_cost + block.activity_cost
            continue
        if block.block_kind in COMMITMENT_BLOCK_KINDS:
            block.activity_cost = block.travel_cost = 0.0
            if block.status != "cancelled":
                previous = city_map.get_poi(block.poi_id)
                previous_end = parse_iso_dt(block.end_at)
            continue
        if block.status == "cancelled":
            continue
        target = city_map.get_poi(block.poi_id)
        if target is None:
            continue
        if block.status == "completed" or (now and parse_iso_dt(block.start_at) <= now):
            previous = target
            previous_end = parse_iso_dt(block.end_at)
            continue
        trip = plan_trip(city_map, previous or target, target, weather_severity, balance, modes)
        cost = float(target.price_min)
        if trip is None or cost + trip["travel_cost"] > balance:
            nearby = sorted(
                [p for p in city_map.pois if p.category not in TRANSIT_CATEGORIES],
                key=lambda p: (
                    distance_km(city_map, previous or target, p) > 1.5,
                    float(p.price_min),
                    p.category == "home",
                    distance_km(city_map, previous or target, p),
                ),
            )
            for candidate in nearby:
                candidate_trip = plan_trip(city_map, previous or target, candidate, weather_severity, balance, modes)
                if candidate_trip and float(candidate.price_min) + candidate_trip["travel_cost"] <= balance:
                    target, trip = candidate, candidate_trip
                    break
            else:
                block.status = "cancelled"
                continue
            block.poi_id, block.poi_name = target.poi_id, target.name
            block.is_indoor = target.is_indoor
            block.scene_hint_en = target.scene_anchor_en
            block.activity = f"预算和距离合适，在{target.name}自在待一会儿"
            block.meetup_id = None
            block.meetup_note = ""
            cost = float(target.price_min)
        start, end = parse_iso_dt(block.start_at), parse_iso_dt(block.end_at)
        fixed_index = bisect_left(fixed_starts, start)
        if previous_end and start < previous_end + timedelta(minutes=trip["travel_minutes"]):
            duration = end - start
            start = previous_end + timedelta(minutes=trip["travel_minutes"])
            end = end if end > start else start + duration
        if fixed_index < len(fixed_starts):
            end = min(end, fixed_starts[fixed_index])
            if end <= start:
                block.status = "cancelled"
                block.meetup_id = None
                continue
        if start != parse_iso_dt(block.start_at):
            block.start_at = start.isoformat()
        if end != parse_iso_dt(block.end_at):
            block.end_at = end.isoformat()
        for key, value in trip.items():
            setattr(block, key, value)
        block.activity_cost = cost
        balance = round(balance - cost - trip["travel_cost"], 2)
        if owner_status_at:
            status = owner_status_at(start)
            hint = status["interaction_hint"]
            if hint and hint not in block.activity:
                if block.free_time:
                    block.activity = block.base_activity()
                    block.owner_hint = hint
                block.activity += " · " + hint
        previous, previous_end = target, parse_iso_dt(block.end_at)
    return plan
