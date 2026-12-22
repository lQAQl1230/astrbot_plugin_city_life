"""Time-windowed transit interpolation and one-shot travel incidents (v2.3.0)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import hypot
from typing import Any, Callable, Mapping, Sequence

try:
    from astrbot.api import logger
except ImportError:  # pragma: no cover - standalone tests
    class _NullLogger:
        def __getattr__(self, _name: str):
            return lambda *args, **kwargs: None

    logger = _NullLogger()


@dataclass(frozen=True)
class TransitState:
    in_transit: bool
    origin_poi: str
    destination_poi: str
    transport_name: str
    progress: float
    eta_minutes: int
    interp_x: float
    interp_y: float
    interp_lat: float | None
    interp_lon: float | None
    status_text: str
    started_at: datetime | None = None
    arrival_at: datetime | None = None
    incident_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "in_transit": self.in_transit,
            "origin_poi": self.origin_poi,
            "destination_poi": self.destination_poi,
            "transport_name": self.transport_name,
            "progress": round(float(self.progress), 3),
            "eta_minutes": int(self.eta_minutes),
            "interp_x": round(float(self.interp_x), 2),
            "interp_y": round(float(self.interp_y), 2),
            "interp_lat": round(float(self.interp_lat), 6) if self.interp_lat is not None else None,
            "interp_lon": round(float(self.interp_lon), 6) if self.interp_lon is not None else None,
            "status_text": self.status_text,
            "started_at": self.started_at.isoformat() if self.started_at else "",
            "arrival_at": self.arrival_at.isoformat() if self.arrival_at else "",
            "incident_id": self.incident_id,
        }


def _get(value: Any, key: str, default: Any = None) -> Any:
    return value.get(key, default) if isinstance(value, Mapping) else getattr(value, key, default)


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        f = float(val)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def _block_time(block: Any, key: str, now_dt: datetime) -> datetime | None:
    value = _get(block, key)
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=now_dt.tzinfo)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=now_dt.tzinfo)
        except ValueError:
            try:
                hour, minute = (int(part) for part in value.split(":")[:2])
                return now_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
            except (ValueError, TypeError):
                return None
    return None


def _poi(city_map: Any, identifier: str) -> Any | None:
    pois = _get(city_map, "pois", []) or []
    target = str(identifier)
    return next(
        (poi for poi in pois if str(_get(poi, "poi_id", _get(poi, "shop_id", _get(poi, "id", "")))) == target),
        None,
    )


def compute_transit_state(blocks: Sequence[Any], city_map: Any, transports: Sequence[Any],
                          now_dt: datetime) -> TransitState | None:
    """Compute real in-transit interpolation between consecutive blocks at different POIs.

    Supports both gapped schedules (transit inside the gap) and contiguous schedules
    (transit carved cleanly from the opening 3..25 min of the following block, <=40% of its length).
    """
    valid_blocks = [b for b in (blocks or []) if _block_time(b, "start_at", now_dt) is not None]
    if len(valid_blocks) < 2:
        return None
    ordered = sorted(valid_blocks, key=lambda block: _block_time(block, "start_at", now_dt) or now_dt)
    map_width_km = max(1.0, _safe_float(_get(city_map, "map_width_km", 7.0), 7.0))
    for previous, following in zip(ordered, ordered[1:]):
        prev_start = _block_time(previous, "start_at", now_dt)
        prev_end = _block_time(previous, "end_at", now_dt)
        next_start = _block_time(following, "start_at", now_dt)
        next_end = _block_time(following, "end_at", now_dt)
        if prev_end is None or next_start is None:
            continue
        if prev_start is not None and prev_end < prev_start:
            prev_end = prev_end + timedelta(days=1)
        if next_end is not None and next_end < next_start:
            next_end = next_end + timedelta(days=1)
        raw_gap_min = (next_start - prev_end).total_seconds() / 60.0
        if raw_gap_min < -1.0:
            # Overlapping schedules: skip synthetic transit to avoid false motion
            continue
        origin_id = str(_get(previous, "poi_id") or _get(previous, "location_id") or "")
        destination_id = str(_get(following, "poi_id") or _get(following, "location_id") or "")
        if not origin_id or not destination_id or origin_id == destination_id:
            continue
        origin, destination = _poi(city_map, origin_id), _poi(city_map, destination_id)
        if origin is None or destination is None:
            continue

        x1, y1 = _safe_float(_get(origin, "norm_x"), 500.0), _safe_float(_get(origin, "norm_y"), 500.0)
        x2, y2 = _safe_float(_get(destination, "norm_x"), 500.0), _safe_float(_get(destination, "norm_y"), 500.0)
        distance_km = max(0.3, hypot(x2 - x1, y2 - y1) / 1000.0 * map_width_km)
        gap_min = max(0.0, raw_gap_min)
        follow_min = max(0.0, (next_end - next_start).total_seconds() / 60.0) if next_end else 60.0
        if gap_min >= 3.0:
            max_window = min(25.0, gap_min)
        else:
            if follow_min < 8.0:
                continue
            max_window = min(25.0, max(3.0, follow_min * 0.4))

        candidates = []
        for mode in transports or [{"name": "步行", "speed_kmh": 4.8, "enabled": True}]:
            enabled = bool(_get(mode, "enabled", True))
            raw_speed = _get(mode, "speed_kmh", 4.8)
            speed = _safe_float(raw_speed, 4.8)
            raw_max = _get(mode, "max_distance_km", _get(mode, "max_walk_km", 999.0))
            max_distance = _safe_float(raw_max, 999.0)
            if enabled and speed > 0 and distance_km <= max_distance:
                raw_dur = max(3, min(25, round(distance_km / speed * 60)))
                dur = min(raw_dur, max(3, int(max_window)))
                candidates.append((dur, str(_get(mode, "name") or _get(mode, "mode_id") or "步行")))
        if not candidates:
            candidates = [(min(10, max(3, int(max_window))), "步行")]
        duration, mode_name = min(candidates)

        start = prev_end if gap_min >= 3.0 else next_start
        end = start + timedelta(minutes=duration)
        if not (start <= now_dt < end):
            continue

        progress = min(1.0, max(0.0, (now_dt - start).total_seconds() / (duration * 60)))
        lat1, lon1 = _get(origin, "lat"), _get(origin, "lon")
        lat2, lon2 = _get(destination, "lat"), _get(destination, "lon")
        lat = _safe_float(lat1) + (_safe_float(lat2) - _safe_float(lat1)) * progress if lat1 is not None and lat2 is not None else None
        lon = _safe_float(lon1) + (_safe_float(lon2) - _safe_float(lon1)) * progress if lon1 is not None and lon2 is not None else None
        eta = max(1, round((end - now_dt).total_seconds() / 60))
        identity = f"{origin_id}:{destination_id}:{start.isoformat()}"
        incident_id = hashlib.sha256(identity.encode()).hexdigest()[:16]
        dest_name = str(_get(destination, "name") or destination_id)
        return TransitState(
            True,
            str(_get(origin, "name") or origin_id),
            dest_name,
            mode_name,
            progress,
            eta,
            x1 + (x2 - x1) * progress,
            y1 + (y2 - y1) * progress,
            lat,
            lon,
            f"{mode_name}前往{dest_name} · 约 {eta} 分钟",
            start,
            end,
            incident_id,
        )
    return None


def roll_transit_incident(character_id: str, transit_state: TransitState,
                          check_fn: Callable[..., Any], weather_rain: bool = False,
                          online_peers: Sequence[Any] | None = None,
                          force_trigger: bool = False) -> dict[str, Any] | None:
    """Choose a deterministic one-shot incident (hidden trigger chance) and route its check through check_fn."""
    if not transit_state.in_transit or not transit_state.incident_id:
        return None
    digest = hashlib.sha256(f"{character_id}:{transit_state.incident_id}".encode()).digest()
    # Hidden trigger probability: ~55% in rain, ~38% in normal weather (deterministic per trip)
    trigger_threshold = 55 if weather_rain else 38
    if not force_trigger and (digest[1] % 100) >= trigger_threshold:
        return None
    options = [
        ("traffic", "前面车流慢了下来，赶路节奏被打乱。", "commute"),
        ("delay", "路上临时停了一会儿，只好重新估算到达时间。", "commute"),
        ("snack", "路过的街角小摊飘来香味，脚步不由慢了下来。", "food"),
    ]
    tname = (transit_state.transport_name or "").casefold()
    if any(k in tname for k in ("自行", "单车", "滑板", "电驴", "bike", "bicycle", "scooter", "ebike")):
        options.append(("bike", "车链条或电量忽然有点小状况，得在路边停下检查。", "commute"))
    if weather_rain:
        options = [("shelter", "雨点忽然密起来，只能先到屋檐下避一避。", "rain")]
    elif online_peers:
        options.append(("companion", "恰好遇见同路的熟人，一起走了一段。", "social"))

    incident_type, text, domain = options[digest[0] % len(options)]
    outcome = check_fn(character_id, domain)
    pub = outcome.to_public_dict() if hasattr(outcome, "to_public_dict") else {}
    return {
        "trip_id": transit_state.incident_id,
        "incident_type": incident_type,
        "text": text,
        "domain": domain,
        "tier": getattr(outcome, "tier", "success"),
        "causal_text": getattr(outcome, "causal_text", text),
        "cost_delta": float(getattr(outcome, "cost_delta", 0.0) or 0.0),
        "sick_trigger": bool(getattr(outcome, "sick_trigger", False)),
        "lost_item": getattr(outcome, "lost_item", None),
        "peer": online_peers[0] if incident_type == "companion" and online_peers else None,
        "outcome": pub,
    }
