import math
from typing import Any


class NetEaseSession:
    """Small state tracker for one trusted Windows media session."""

    _APP_IDS = frozenset({
        "cloudmusic.exe",
        "网易云音乐",
        "neteasecloudmusic",
        "neteasecloudmusic.exe",
    })
    _MAX_GAP = 5.0
    _SEEK_TOLERANCE = 2.0

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._key: tuple[str, str] | None = None
        self._state = "unavailable"
        self._position: float | None = None
        self._duration: float | None = None
        self._stamp: float | None = None
        self._now: float | None = None
        self._elapsed = 0.0

    @staticmethod
    def _number(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        try:
            value = float(value)
        except OverflowError:
            return None
        return value if math.isfinite(value) and value >= 0 else None

    @staticmethod
    def _text(value: Any) -> str:
        return value.strip() if isinstance(value, str) else ""

    @classmethod
    def _matches(cls, row: dict[str, Any]) -> bool:
        app = cls._text(row.get("app")).casefold()
        return app in cls._APP_IDS

    @staticmethod
    def _status(value: Any) -> str:
        if not isinstance(value, str):
            return "stopped"
        value = value.strip().casefold()
        if value in {"playing", "play", "播放"}:
            return "playing"
        if value in {"paused", "pause", "暂停"}:
            return "paused"
        return "stopped"

    def _result(
        self,
        state: str,
        title: str = "",
        artist: str = "",
        position: float | None = None,
        duration: float | None = None,
        event: str = "",
    ) -> dict[str, Any]:
        return {
            "state": state,
            "title": title,
            "artist": artist,
            "position": position,
            "duration": duration,
            "elapsed": round(self._elapsed, 3),
            "event": event,
        }

    def update(self, rows: Any, now: float) -> dict[str, Any]:
        now_value = self._number(now)
        if now_value is None or (self._now is not None and now_value < self._now):
            self.reset()
            return self._result("unavailable")

        matches = [
            row for row in rows
            if isinstance(row, dict) and self._matches(row)
        ] if isinstance(rows, (list, tuple)) else []

        if len(matches) > 1:
            self._key = None
            self._state = "ambiguous"
            self._position = self._duration = self._stamp = self._now = None
            self._elapsed = 0.0
            return self._result("ambiguous")

        if not matches:
            self._key = None
            self._state = "unavailable"
            self._position = self._duration = self._stamp = self._now = None
            self._elapsed = 0.0
            return self._result("unavailable")

        row = matches[0]
        title = self._text(row.get("title"))
        artist = self._text(row.get("artist"))
        if not title:
            self.reset()
            return self._result("unavailable")
        key = (title, artist)
        state = self._status(row.get("status"))

        position = self._number(row.get("position"))
        duration = self._number(row.get("duration"))
        stamp = self._number(row.get("stamp"))

        if duration is not None and duration <= 0:
            duration = None
        if position is not None and duration is not None and position > duration:
            position = None

        events: list[str] = []
        changed = self._key is not None and key != self._key
        if changed:
            events.append("track_change")
            self._elapsed = 0.0

        if (
            not changed
            and state == "playing"
            and self._state == "playing"
            and position is not None
            and self._position is not None
            and self._now is not None
        ):
            dt = now_value - self._now
            delta = position - self._position
            if 0 <= dt <= self._MAX_GAP:
                if delta < -0.5 or abs(delta - dt) > self._SEEK_TOLERANCE:
                    if delta < -0.5 or abs(delta) > self._SEEK_TOLERANCE:
                        events.append("seek")
                elif (dt > 0 and delta > 0 and stamp is not None
                      and self._stamp is not None and stamp > self._stamp):
                    self._elapsed += min(dt, delta)

        if not changed and state == "playing" and self._state == "paused":
            events.append("resume")
        elif not changed and state == "paused" and self._state == "playing":
            events.append("pause")

        self._key = key
        self._state = state
        self._position = position
        self._duration = duration
        self._stamp = stamp
        self._now = now_value

        return self._result(
            state,
            title,
            artist,
            position,
            duration,
            ",".join(events),
        )
