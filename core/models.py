"""Core domain models, constants, and time utilities for City Life."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]
    ZoneInfoNotFoundError = Exception  # type: ignore[assignment]

SCHEMA_VERSION = 4


@dataclass
class WishGoal:
    id: str
    character_id: str
    title: str
    place_id: str | None = None
    target_amount: float = 0
    progress: float = 0
    status: str = "active"
    note: str = ""
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self):
        return asdict(self)


@dataclass
class TimelineEvent:
    id: str
    place_id: str | None
    character_id: str
    event_type: str
    occurred_at: str
    summary: str
    weather: dict = field(default_factory=dict)
    companions: list = field(default_factory=list)
    payload: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)

@dataclass
class HomeZoneState:
    character_id: str
    is_home: bool = True
    scope: str = "public"
    zone_id: str = "living_room"
    door_state: str = "open"
    activity: str = "窝在沙发上听歌"
    ongoing_task: str = ""
    ongoing_progress: int = 0
    updated_at: str = ""


@dataclass
class HomeItem:
    id: str
    name: str
    category: str = "misc"
    scope: str = "public"
    zone_id: str = "living_room"
    owner_character_id: str = ""
    source_place_id: str = ""
    status: str = "kept"
    note: str = ""
    created_at: str = ""
    updated_at: str = ""


@dataclass
class Place:
    id: str
    name: str
    kind: str
    lat: float | None = None
    lon: float | None = None
    radius_m: float = 500.0
    map_id: str = "default"
    poi_id: str = ""
    scene_prompt: str = ""
    privacy_level: str = "private"
    source: str = ""
    crs: str = ""
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

@dataclass
class PlacePhoto:
    id: str
    place_id: str
    filename: str
    mime_type: str
    size_bytes: int
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

TRANSIT_CATEGORIES = frozenset({"metro", "bus_stop"})
HUB_CATEGORIES = frozenset({"train_station", "airport"})
DEFAULT_DAILY_ALLOWANCE = 20.0
COMMITMENT_BLOCK_KINDS = frozenset({"work", "part_time", "travel"})

# Five strict long-term memory entry classes; routine events stay in visit logs/snapshots.
ALLOWED_MEMORY_CLASSES = frozenset(
    {
        "new_exploration",
        "meetup",
        "owner_interaction",
        "mood_spike",
        "habit_preference",
    }
)

MEMORY_CATEGORIES = frozenset({"location", "relation", "mood"})

DEFAULT_TEA_HOUSE_MAX_DAILY = 2
DEFAULT_TEA_HOUSE_COOLDOWN_MINUTES = 90
DEFAULT_MAX_DAILY_REPLANS = 3
DEFAULT_MAX_REJECT_ROUNDS = 2
DEFAULT_MEETUP_PRECHECK_MINUTES = 15
DEFAULT_HABIT_THRESHOLD_DAYS = 14
DEFAULT_HABIT_THRESHOLD_VISITS = 3


def get_tz(tz_name: str = "Asia/Shanghai"):
    """Return requested timezone, falling back safely to UTC+8 on Windows without tzdata."""
    if ZoneInfo is not None:
        try:
            return ZoneInfo(tz_name)
        except ZoneInfoNotFoundError:
            pass
    return timezone(timedelta(hours=8), name="Asia/Shanghai")


def now_in_tz(tz_name: str = "Asia/Shanghai") -> datetime:
    """Return timezone-aware current datetime."""
    return datetime.now(get_tz(tz_name))


def parse_iso_dt(value: str, tz_name: str = "Asia/Shanghai") -> datetime:
    """Parse an ISO-8601 timestamp string and ensure timezone awareness."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=get_tz(tz_name))
    return dt


@dataclass
class CityPOI:
    """Structured point of interest anchored on a city map."""

    poi_id: str
    name: str
    category: str
    norm_x: float
    norm_y: float
    open_hours: str = "08:00-22:00"
    is_indoor: bool = False
    scene_anchor_en: str = ""
    tags: list[str] = field(default_factory=list)
    note: str = ""

    services: list[str] = field(default_factory=list)
    price_min: float | None = None
    price_max: float | None = None
    gift_candidates: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        from .economy import building_defaults
        defaults = building_defaults(self.category)
        if self.price_min is None:
            self.price_min = defaults[0]
        if self.price_max is None:
            self.price_max = defaults[1]
        import math
        self.price_min, self.price_max = float(self.price_min), float(self.price_max)
        if not all(math.isfinite(v) and v >= 0 for v in (self.price_min, self.price_max)) or self.price_min > self.price_max:
            raise ValueError("建筑价格范围无效")
        if not isinstance(self.services, list) or not isinstance(self.gift_candidates, list):
            raise ValueError("建筑服务和礼物须为列表")
        if not self.services:
            self.services = list(defaults[2])
        if not self.gift_candidates:
            self.gift_candidates = list(defaults[3])

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CityPOI:
        return cls(
            poi_id=str(data["poi_id"]),
            name=str(data["name"]),
            category=str(data.get("category", "other")),
            norm_x=float(data.get("norm_x", 500.0)),
            norm_y=float(data.get("norm_y", 500.0)),
            open_hours=str(data.get("open_hours", "08:00-22:00")),
            is_indoor=False if data.get("category") in TRANSIT_CATEGORIES else bool(data.get("is_indoor", False)),
            scene_anchor_en=str(data.get("scene_anchor_en", "")),
            tags=[str(t) for t in (data.get("tags") or [])],
            note=str(data.get("note", "")),
            services=list(data.get("services") or []),
            price_min=data.get("price_min"), price_max=data.get("price_max"),
            gift_candidates=list(data.get("gift_candidates") or []),
        )


@dataclass
class DailyShop:
    """每日生成的小店，坐标依托主地图地点。"""

    shop_id: str
    date: str
    name: str
    category: str
    anchor_poi_id: str
    norm_x: float
    norm_y: float
    is_indoor: bool = True
    scene_anchor_en: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_poi(self) -> CityPOI:
        return CityPOI(
            poi_id=self.shop_id, name=self.name, category=self.category,
            norm_x=self.norm_x, norm_y=self.norm_y, is_indoor=self.is_indoor,
            scene_anchor_en=self.scene_anchor_en, note=self.note,
        )


@dataclass
class CityMap:
    """City geography snapshot imported from Gaode screenshots or edited POI lists."""

    city_name: str
    center_lat: float
    center_lon: float
    map_width_km: float = 6.0
    source: str = "gaode_screenshot"
    pois: list[CityPOI] = field(default_factory=list)

    def get_poi(self, poi_id: str) -> CityPOI | None:
        for poi in self.pois:
            if poi.poi_id == poi_id:
                return poi
        return None

    def find_poi_by_name(self, name: str) -> CityPOI | None:
        needle = name.strip().lower()
        for poi in self.pois:
            if poi.name.strip().lower() == needle or poi.poi_id.lower() == needle:
                return poi
        for poi in self.pois:
            if needle and needle in poi.name.strip().lower():
                return poi
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "city_name": self.city_name,
            "center_lat": self.center_lat,
            "center_lon": self.center_lon,
            "map_width_km": self.map_width_km,
            "source": self.source,
            "pois": [p.to_dict() for p in self.pois],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CityMap:
        return cls(
            city_name=str(data.get("city_name", "未知城市")),
            center_lat=float(data.get("center_lat", 31.2304)),
            center_lon=float(data.get("center_lon", 121.4737)),
            map_width_km=float(data.get("map_width_km", 6.0)),
            source=str(data.get("source", "gaode_screenshot")),
            pois=[CityPOI.from_dict(p) for p in (data.get("pois") or [])],
        )


@dataclass
class WeatherSnapshot:
    """Weather forecast or calibrated condition for a city date/hour."""

    date: str
    condition: str
    severity: str  # clear | cloudy | rain | severe
    temp_min_c: float
    temp_max_c: float
    precip_prob_max: int
    hourly: list[dict[str, Any]] = field(default_factory=list)
    fetched_at: str = ""
    calibrated_at: str = ""
    weather_changed: bool = False

    def summary_text(self, hour: int | None = None) -> str:
        if hour is not None and self.hourly:
            for item in self.hourly:
                if item.get("hour") == hour:
                    return (
                        f"{item.get('condition', self.condition)} "
                        f"{item.get('temp_c', self.temp_max_c)}°C "
                        f"(降水概率 {item.get('precip_prob', self.precip_prob_max)}%)"
                    )
        return (
            f"{self.condition} {self.temp_min_c:.0f}~{self.temp_max_c:.0f}°C "
            f"(最高降水概率 {self.precip_prob_max}%)"
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WeatherSnapshot:
        return cls(
            date=str(data["date"]),
            condition=str(data.get("condition", "晴")),
            severity=str(data.get("severity", "clear")),
            temp_min_c=float(data.get("temp_min_c", 15.0)),
            temp_max_c=float(data.get("temp_max_c", 22.0)),
            precip_prob_max=int(data.get("precip_prob_max", 0)),
            hourly=list(data.get("hourly") or []),
            fetched_at=str(data.get("fetched_at", "")),
            calibrated_at=str(data.get("calibrated_at", "")),
            weather_changed=bool(data.get("weather_changed", False)),
        )


@dataclass
class CharacterProfile:
    """Self-filled routine & personality schedule preferences for an AI companion."""

    character_id: str
    display_name: str
    persona_summary: str
    wake_hour: int = 8
    sleep_hour: int = 23
    nap_window: str = "13:30-14:30"
    outing_willingness: float = 0.65
    max_daily_outings: int = 3
    preferred_categories: list[str] = field(
        default_factory=lambda: ["cafe", "park", "bookstore"]
    )
    disliked_weather: list[str] = field(default_factory=lambda: ["rain", "severe"])
    daily_habits: list[str] = field(default_factory=list)
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CharacterProfile:
        return cls(
            character_id=str(data["character_id"]),
            display_name=str(data.get("display_name", data["character_id"])),
            persona_summary=str(data.get("persona_summary", "")),
            wake_hour=int(data.get("wake_hour", 8)),
            sleep_hour=int(data.get("sleep_hour", 23)),
            nap_window=str(data.get("nap_window", "13:30-14:30")),
            outing_willingness=float(data.get("outing_willingness", 0.65)),
            max_daily_outings=int(data.get("max_daily_outings", 3)),
            preferred_categories=[
                str(x) for x in (data.get("preferred_categories") or ["cafe", "park"])
            ],
            disliked_weather=[
                str(x) for x in (data.get("disliked_weather") or ["rain", "severe"])
            ],
            daily_habits=[str(x) for x in (data.get("daily_habits") or [])],
            updated_at=str(data.get("updated_at", "")),
        )


@dataclass
class PlanBlock:
    """Single ~50-70 min activity block inside a character's daily script."""

    block_id: str
    start_at: str
    end_at: str
    poi_id: str
    poi_name: str
    is_indoor: bool
    activity: str
    mood: str = "平静"
    is_highlight: bool = False
    scene_hint_en: str = ""
    meetup_id: str | None = None
    meetup_note: str = ""
    transport_mode: str = ""
    travel_minutes: int = 0
    travel_cost: float = 0.0
    activity_cost: float = 0.0
    transit_stops: list[str] = field(default_factory=list)
    status: str = "planned"  # planned | active | completed | modified | cancelled
    block_kind: str = "leisure"
    job_id: str = ""
    trip_id: str = ""
    free_time: dict[str,str] | None = None
    owner_hint: str = ""
    remote_work: bool = False

    def __post_init__(self):
        # A repaired or replaced activity cannot inherit a previous free interval.
        self._free_origin = (self.start_at, self.end_at, self.poi_id, self.base_activity())

    def base_activity(self):
        return self.activity.removesuffix(" · " + self.owner_hint) if self.owner_hint else self.activity

    def to_dict(self) -> dict[str, Any]:
        from .free_time import bounds
        row = asdict(self)
        if not self.remote_work:
            row.pop("remote_work",None)
        if not self.owner_hint:
            row.pop("owner_hint",None)
        if self.free_time is None:
            row.pop("free_time", None)
        elif bounds(self) is None:
            row["free_time"] = None
        return row

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PlanBlock:
        return cls(
            block_id=str(data["block_id"]),
            remote_work=data.get("remote_work") is True,
            owner_hint=str(data.get("owner_hint") or ""),
            free_time=(data.get("free_time") or {}) if "free_time" in data else None,
            start_at=str(data["start_at"]),
            end_at=str(data["end_at"]),
            poi_id=str(data["poi_id"]),
            poi_name=str(data["poi_name"]),
            is_indoor=bool(data.get("is_indoor", False)),
            activity=str(data.get("activity", "")),
            mood=str(data.get("mood", "平静")),
            is_highlight=bool(data.get("is_highlight", False)),
            scene_hint_en=str(data.get("scene_hint_en", "")),
            meetup_id=data.get("meetup_id"),
            meetup_note=str(data.get("meetup_note", "")),
            transport_mode=str(data.get("transport_mode", "")),
            travel_minutes=int(data.get("travel_minutes", 0)),
            travel_cost=float(data.get("travel_cost", 0)),
            activity_cost=float(data.get("activity_cost", 0)),
            transit_stops=list(data.get("transit_stops") or []),
            status=str(data.get("status", "planned")),
            block_kind=str(data.get("block_kind") or "leisure"),
            job_id=str(data.get("job_id") or ""),
            trip_id=str(data.get("trip_id") or ""),
        )


@dataclass
class DailyPlan:
    """Complete daily life script for a single character on a given date."""

    character_id: str
    date: str
    weather_summary: str
    blocks: list[PlanBlock] = field(default_factory=list)
    reject_round: int = 0
    replan_count: int = 0
    locked: bool = False
    review_feedback: str = ""
    generated_at: str = ""
    replan_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "character_id": self.character_id,
            "date": self.date,
            "weather_summary": self.weather_summary,
            "blocks": [b.to_dict() for b in self.blocks],
            "reject_round": self.reject_round,
            "replan_count": self.replan_count,
            "replan_reasons": self.replan_reasons,
            "locked": self.locked,
            "review_feedback": self.review_feedback,
            "generated_at": self.generated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DailyPlan:
        return cls(
            character_id=str(data["character_id"]),
            date=str(data["date"]),
            weather_summary=str(data.get("weather_summary", "")),
            blocks=[PlanBlock.from_dict(b) for b in (data.get("blocks") or [])],
            reject_round=int(data.get("reject_round", 0)),
            replan_count=int(data.get("replan_count", 0)),
            replan_reasons=list(data.get("replan_reasons") or []),
            locked=bool(data.get("locked", False)),
            review_feedback=str(data.get("review_feedback", "")),
            generated_at=str(data.get("generated_at", "")),
        )


@dataclass
class SharedMeetup:
    """Jointly scheduled encounter shared across two AstrBot instances."""

    meetup_id: str
    date: str
    start_at: str
    end_at: str
    poi_id: str
    poi_name: str
    participants: list[str]
    primary_poster: str
    description: str
    status: str = "scheduled"  # scheduled | confirmed | cancelled | adjusted
    prechecked_at: str = ""
    cancel_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SharedMeetup:
        return cls(
            meetup_id=str(data["meetup_id"]),
            date=str(data["date"]),
            start_at=str(data["start_at"]),
            end_at=str(data["end_at"]),
            poi_id=str(data["poi_id"]),
            poi_name=str(data["poi_name"]),
            participants=[str(x) for x in (data.get("participants") or [])],
            primary_poster=str(data.get("primary_poster", "")),
            description=str(data.get("description", "")),
            status=str(data.get("status", "scheduled")),
            prechecked_at=str(data.get("prechecked_at", "")),
            cancel_reason=str(data.get("cancel_reason", "")),
        )


@dataclass
class OwnerScheduleSlot:
    """老板的一个日常时段，跨午夜时段归属于开始日期。"""

    start_hhmm: str
    end_hhmm: str
    state: str = "free"
    poi_id: str = ""
    note: str = ""
    override_date: str = ""

    def __post_init__(self) -> None:
        for value in (self.start_hhmm, self.end_hhmm):
            datetime.strptime(value, "%H:%M")
        if self.state not in {"busy", "free", "sleep"}:
            raise ValueError("时段状态无效")
        if self.override_date:
            datetime.strptime(self.override_date, "%Y-%m-%d")


@dataclass
class OwnerSchedule:
    """工作日、周末及按日期覆盖的临时安排。"""

    weekday: list[OwnerScheduleSlot] = field(default_factory=list)
    weekend: list[OwnerScheduleSlot] = field(default_factory=list)
    overrides: dict[str, list[OwnerScheduleSlot]] = field(default_factory=dict)
    city_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OwnerSchedule:
        overrides = dict(data.get("overrides", {}))
        for slot in data.get("override_date", []):
            day = str(slot["override_date"])
            overrides.setdefault(day, []).append(slot)
        for day in overrides:
            datetime.strptime(day, "%Y-%m-%d")
        return cls(
            weekday=[OwnerScheduleSlot(**s) for s in data.get("weekday", [])],
            weekend=[OwnerScheduleSlot(**s) for s in data.get("weekend", [])],
            overrides={day: [OwnerScheduleSlot(**s) for s in slots] for day, slots in overrides.items()},
            city_name=str(data.get("city_name", "")),
        )
