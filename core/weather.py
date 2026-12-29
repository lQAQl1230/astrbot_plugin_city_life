"""Free weather fetchers with retry and fallback.

Primary source: Open-Meteo (no API key, hourly forecast, WMO codes).
Fallback source: wttr.in (no API key, coarse hourly data, used when
Open-Meteo is unreachable or returns a broken payload).

Both networks fail from time to time (SSL resets behind some proxies,
DNS hiccups on mobile hotspots). A city-life plan only needs a rough
forecast, so a retry plus a second provider is enough to keep the
scheduler alive instead of recording an incident every hour.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from .models import WeatherSnapshot, now_in_tz

# WMO weather interpretation code mapping
_WMO_MAP: dict[int, tuple[str, str]] = {
    0: ("晴", "clear"),
    1: ("大部晴朗", "clear"),
    2: ("多云", "cloudy"),
    3: ("阴", "cloudy"),
    45: ("有雾", "cloudy"),
    48: ("冻雾", "cloudy"),
    51: ("毛毛雨", "rain"),
    53: ("小雨", "rain"),
    55: ("中雨", "rain"),
    61: ("小雨", "rain"),
    63: ("中雨", "rain"),
    65: ("大雨", "severe"),
    66: ("冻雨", "severe"),
    67: ("强冻雨", "severe"),
    71: ("小雪", "rain"),
    73: ("中雪", "severe"),
    75: ("大雪", "severe"),
    80: ("阵雨", "rain"),
    81: ("强阵雨", "rain"),
    82: ("暴雨", "severe"),
    95: ("雷阵雨", "severe"),
    96: ("雷暴伴冰雹", "severe"),
    99: ("强雷暴", "severe"),
}

_USER_AGENT = "astrbot-plugin-city-life/0.1"
_RETRY_DELAYS = (0.0, 0.8, 2.0)
_OPEN_METEO_BASE = "https://api.open-meteo.com/v1/forecast"
_WTTR_BASE = "https://wttr.in"


def decode_wmo(code: int) -> tuple[str, str]:
    """Map numeric WMO weather code to (Chinese condition, severity level)."""
    return _WMO_MAP.get(int(code), ("多云", "cloudy"))


def _request_json(url: str, timeout: int = 12) -> dict[str, Any]:
    """GET a JSON document, raising on any transport or decoding problem."""
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("weather payload is not an object")
    return payload


def _fetch_open_meteo_payload(
    lat: float,
    lon: float,
    tz_name: str = "Asia/Shanghai",
    timeout: int = 12,
) -> dict[str, Any]:
    """Fetch the raw Open-Meteo forecast payload (no parsing)."""
    params = urllib.parse.urlencode(
        {
            "latitude": f"{lat:.5f}",
            "longitude": f"{lon:.5f}",
            "hourly": "temperature_2m,weather_code,precipitation_probability",
            "timezone": tz_name,
            "forecast_days": 3,
        }
    )
    return _request_json(f"{_OPEN_METEO_BASE}?{params}", timeout=timeout)


def fetch_open_meteo_forecast(
    lat: float,
    lon: float,
    target_date: str,
    tz_name: str = "Asia/Shanghai",
    timeout: int = 12,
) -> WeatherSnapshot:
    """Fetch hourly forecast for target_date (YYYY-MM-DD).

    Tries Open-Meteo up to three times (SSL resets are usually transient),
    then falls back to wttr.in. Raises when every source fails so the caller
    can still fall back to the cached snapshot.
    """
    last_error: Exception | None = None

    for delay in _RETRY_DELAYS:
        if delay:
            time.sleep(delay)
        try:
            payload = _fetch_open_meteo_payload(lat, lon, tz_name=tz_name, timeout=timeout)
            return parse_open_meteo_payload(payload, target_date, tz_name=tz_name)
        except Exception as exc:  # noqa: BLE001 - any transport/parse failure is retryable
            last_error = exc

    try:
        return fetch_wttr_forecast(lat, lon, target_date, tz_name=tz_name, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - report the fallback failure, not the first one
        raise RuntimeError(
            f"weather fetch failed (open-meteo: {last_error}; wttr.in: {exc})"
        ) from exc


def parse_open_meteo_payload(
    payload: dict[str, Any],
    target_date: str,
    tz_name: str = "Asia/Shanghai",
) -> WeatherSnapshot:
    """Convert raw Open-Meteo JSON into a WeatherSnapshot for target_date."""
    hourly_raw = payload.get("hourly") or {}
    times = hourly_raw.get("time") or []
    temps = hourly_raw.get("temperature_2m") or []
    codes = hourly_raw.get("weather_code") or []
    probs = hourly_raw.get("precipitation_probability") or []

    hourly_items: list[dict[str, Any]] = []
    severity_rank = {"clear": 0, "cloudy": 1, "rain": 2, "severe": 3}
    worst_sev = "clear"
    worst_cond = "晴"
    temp_vals: list[float] = []
    max_prob = 0

    for idx, ts in enumerate(times):
        if not str(ts).startswith(target_date):
            continue
        hour = datetime.fromisoformat(str(ts)).hour
        temp_c = float(temps[idx]) if idx < len(temps) and temps[idx] is not None else 20.0
        code = int(codes[idx]) if idx < len(codes) and codes[idx] is not None else 0
        prob = int(probs[idx]) if idx < len(probs) and probs[idx] is not None else 0
        cond, sev = decode_wmo(code)
        temp_vals.append(temp_c)
        max_prob = max(max_prob, prob)
        if 7 <= hour <= 22 and severity_rank[sev] >= severity_rank[worst_sev]:
            worst_sev = sev
            worst_cond = cond
        hourly_items.append(
            {
                "hour": hour,
                "temp_c": round(temp_c, 1),
                "condition": cond,
                "severity": sev,
                "precip_prob": prob,
            }
        )

    if not hourly_items:
        raise ValueError(f"Open-Meteo response does not contain date {target_date}")

    now_iso = now_in_tz(tz_name).isoformat()
    return WeatherSnapshot(
        date=target_date,
        condition=worst_cond,
        severity=worst_sev,
        temp_min_c=round(min(temp_vals), 1),
        temp_max_c=round(max(temp_vals), 1),
        precip_prob_max=max_prob,
        hourly=hourly_items,
        fetched_at=now_iso,
        calibrated_at=now_iso,
        weather_changed=False,
    )


# wttr.in speaks English weather descriptions; map the common ones back to the
# same Chinese vocabulary the planner already understands.
_WTTR_CONDITION_MAP: tuple[tuple[str, str, str], ...] = (
    ("thunder", "雷阵雨", "severe"),
    ("hail", "雷暴伴冰雹", "severe"),
    ("heavy rain", "大雨", "severe"),
    ("torrential", "暴雨", "severe"),
    ("snow", "中雪", "severe"),
    ("blizzard", "大雪", "severe"),
    ("sleet", "冻雨", "severe"),
    ("freezing", "冻雨", "severe"),
    ("moderate rain", "中雨", "rain"),
    ("light rain", "小雨", "rain"),
    ("patchy rain", "阵雨", "rain"),
    ("rain", "小雨", "rain"),
    ("drizzle", "毛毛雨", "rain"),
    ("fog", "有雾", "cloudy"),
    ("mist", "有雾", "cloudy"),
    ("overcast", "阴", "cloudy"),
    ("cloudy", "多云", "cloudy"),
    ("partly", "多云", "cloudy"),
    ("clear", "晴", "clear"),
    ("sunny", "晴", "clear"),
)


def decode_wttr_condition(desc: str) -> tuple[str, str]:
    """Map a wttr.in description to (Chinese condition, severity)."""
    text = (desc or "").strip().lower()
    for keyword, condition, severity in _WTTR_CONDITION_MAP:
        if keyword in text:
            return condition, severity
    return "多云", "cloudy"


def fetch_wttr_forecast(
    lat: float,
    lon: float,
    target_date: str,
    tz_name: str = "Asia/Shanghai",
    timeout: int = 12,
) -> WeatherSnapshot:
    """Fallback fetcher using wttr.in's JSON API (coarse hourly resolution)."""
    url = f"{_WTTR_BASE}/{lat:.5f},{lon:.5f}?format=j1"
    payload = _request_json(url, timeout=timeout)
    return parse_wttr_payload(payload, target_date, tz_name=tz_name)


def parse_wttr_payload(
    payload: dict[str, Any],
    target_date: str,
    tz_name: str = "Asia/Shanghai",
) -> WeatherSnapshot:
    """Convert wttr.in j1 JSON into a WeatherSnapshot for target_date."""
    severity_rank = {"clear": 0, "cloudy": 1, "rain": 2, "severe": 3}
    hourly_items: list[dict[str, Any]] = []
    temp_vals: list[float] = []
    max_prob = 0
    worst_sev = "clear"
    worst_cond = "晴"

    for day in payload.get("weather") or []:
        if str(day.get("date")) != target_date:
            continue
        for point in day.get("hourly") or []:
            hour = int(int(point.get("time", "0")) / 100)
            temps = point.get("tempC")
            temp_c = float(temps) if temps not in (None, "") else 20.0
            desc = ""
            descs = point.get("weatherDesc") or []
            if descs and isinstance(descs, list):
                desc = str((descs[0] or {}).get("value") or "")
            cond, sev = decode_wttr_condition(desc)
            probs = point.get("chanceofrain")
            prob = int(probs) if probs not in (None, "") else 0
            temp_vals.append(temp_c)
            max_prob = max(max_prob, prob)
            if 7 <= hour <= 22 and severity_rank[sev] >= severity_rank[worst_sev]:
                worst_sev = sev
                worst_cond = cond
            hourly_items.append(
                {
                    "hour": hour,
                    "temp_c": round(temp_c, 1),
                    "condition": cond,
                    "severity": sev,
                    "precip_prob": prob,
                }
            )

    if not hourly_items:
        raise ValueError(f"wttr.in response does not contain date {target_date}")

    now_iso = now_in_tz(tz_name).isoformat()
    return WeatherSnapshot(
        date=target_date,
        condition=worst_cond,
        severity=worst_sev,
        temp_min_c=round(min(temp_vals), 1),
        temp_max_c=round(max(temp_vals), 1),
        precip_prob_max=max_prob,
        hourly=hourly_items,
        fetched_at=now_iso,
        calibrated_at=now_iso,
        weather_changed=False,
    )


def detect_weather_shift(previous: WeatherSnapshot | None, fresh: WeatherSnapshot) -> bool:
    """Return True when real weather shifted between outdoor-friendly and rainy/severe."""
    if previous is None:
        return False
    outdoor_ok = {"clear", "cloudy"}
    prev_ok = previous.severity in outdoor_ok
    new_ok = fresh.severity in outdoor_ok
    return prev_ok != new_ok
