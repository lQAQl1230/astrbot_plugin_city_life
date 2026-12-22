"""基于真实地图距离、天气和余额的交通规划。"""
from dataclasses import asdict, dataclass
from math import ceil, isfinite
from .map_importer import estimate_distance_km


@dataclass
class TransportMode:
    mode_id: str
    name: str
    speed_kmh: float
    max_distance_km: float
    base_cost: float = 0
    cost_per_km: float = 0
    wait_minutes: float = 0
    rain_allowed: bool = True
    enabled: bool = True
    preferred_station: str = ""

    def __post_init__(self):
        if not self.mode_id or not self.name:
            raise ValueError("交通名称不能为空")
        for name in ("speed_kmh", "max_distance_km", "base_cost", "cost_per_km", "wait_minutes"):
            value = float(getattr(self, name))
            if not isfinite(value) or value < 0:
                raise ValueError("交通参数须为非负有限数")
            setattr(self, name, value)
        if not self.speed_kmh or not self.max_distance_km:
            raise ValueError("速度与距离上限须大于零")

    def to_dict(self):
        return asdict(self)


DEFAULT_MODES = [
    TransportMode("walk", "步行", 4.5, 1.5),
    TransportMode("bike", "共享单车", 12, 4, 1.5, rain_allowed=False),
    TransportMode("bus", "公交", 18, 15, 2, wait_minutes=6, preferred_station="bus_stop"),
    TransportMode("metro", "地铁", 32, 40, 2, .3, 8, preferred_station="metro"),
    TransportMode("taxi", "打车", 30, 50, 10, 2.5),
]


OWNED_VEHICLE_MODES = {
    "自行车": TransportMode("owned_bike", "自有自行车", 14, 6, 0, 0, 0, rain_allowed=False),
    "折叠滑板车": TransportMode("owned_scooter", "折叠滑板车", 16, 5, 0, 0, 0, rain_allowed=False),
    "小电驴": TransportMode("owned_ebike", "自有小电驴", 22, 12, 0.2, 0, 0, rain_allowed=False),
}


def effective_modes_for_assets(base_modes, owned_asset_names):
    owned = set(owned_asset_names)
    reserved = {mode.mode_id for mode in OWNED_VEHICLE_MODES.values()}
    modes = [m for m in base_modes
             if (m.get("mode_id") if isinstance(m, dict) else m.mode_id) not in reserved]
    return modes + [TransportMode(**mode.to_dict()) for name, mode in OWNED_VEHICLE_MODES.items()
                    if name in owned]


def distance_km(city_map, origin, target):
    return estimate_distance_km(city_map, origin, target)


def plan_trip(city_map, from_poi, to_poi, weather_severity, wallet_balance, modes=None):
    """选择可负担的交通，无法到达时返回 None。"""
    distance = distance_km(city_map, from_poi, to_poi)
    if from_poi.poi_id == to_poi.poi_id:
        return {"transport_mode": "walk", "travel_minutes": 0, "travel_cost": 0, "transit_stops": []}
    candidates = []
    for mode in DEFAULT_MODES if modes is None else modes:
        if isinstance(mode, dict):
            mode = TransportMode(**mode)
        if not mode.enabled or distance > mode.max_distance_km:
            continue
        if weather_severity in {"rain", "severe"} and not mode.rain_allowed:
            continue
        route_distance = distance
        access_distance = 0.0
        stops = []
        stations = [p for p in city_map.pois if p.category == mode.preferred_station]
        if stations:
            endpoints = []
            for endpoint in (from_poi, to_poi):
                station = min(stations, key=lambda p: distance_km(city_map, endpoint, p))
                access = distance_km(city_map, endpoint, station)
                if access > 1.5:
                    stops = None
                    break
                access_distance += access
                endpoints.append(station)
                if station.name not in stops:
                    stops.append(station.name)
            if stops is None:
                continue
            route_distance = distance_km(city_map, endpoints[0], endpoints[1])
        if route_distance + access_distance > mode.max_distance_km:
            continue
        cost = round(mode.base_cost + route_distance * mode.cost_per_km, 2)
        if cost > wallet_balance:
            continue
        minutes = max(5, ceil(route_distance / mode.speed_kmh * 60 + access_distance / 4.5 * 60 + mode.wait_minutes))
        candidates.append((cost + minutes * .25, cost, minutes, mode.mode_id, stops))
    if not candidates:
        return None
    _, cost, minutes, mode_id, stops = min(candidates)
    return {"transport_mode": mode_id, "travel_minutes": minutes, "travel_cost": cost, "transit_stops": stops}
