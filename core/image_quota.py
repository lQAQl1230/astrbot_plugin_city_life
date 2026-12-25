"""Atomic per-character image & comic quota ledger (reserved -> committed / released)."""

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Any

_LEDGER_LOCK = threading.RLock()
_RESERVE_TTL_SEC = 600.0
DEFAULT_DAILY_QUOTA = 2
DEFAULT_WEEKLY_COMIC_QUOTA = 2
MAX_DAILY_QUOTA = 6
MAX_WEEKLY_COMIC_QUOTA = 7


def period_key_for(date_str: str, kind: str) -> str:
    if kind == "comic":
        d = date.fromisoformat(date_str[:10])
        iso_year, iso_week, _ = d.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"
    return date_str[:10]


def resolve_quota_limit(settings: dict[str, Any], character_id: str, kind: str = "daily") -> int:
    if kind == "comic":
        raw_map = settings.get("character_weekly_comic_quotas") or {}
        val = raw_map.get(character_id, DEFAULT_WEEKLY_COMIC_QUOTA) if isinstance(raw_map, dict) else DEFAULT_WEEKLY_COMIC_QUOTA
        try:
            return max(0, min(MAX_WEEKLY_COMIC_QUOTA, int(val)))
        except (TypeError, ValueError):
            return DEFAULT_WEEKLY_COMIC_QUOTA
    raw_map = settings.get("character_daily_image_quotas") or {}
    val = raw_map.get(character_id, DEFAULT_DAILY_QUOTA) if isinstance(raw_map, dict) else DEFAULT_DAILY_QUOTA
    try:
        return max(0, min(MAX_DAILY_QUOTA, int(val)))
    except (TypeError, ValueError):
        return DEFAULT_DAILY_QUOTA


class ImageQuotaLedger:
    """File-backed atomic quota ledger scoped by (character_id, period_key, kind)."""

    def __init__(self, cache_dir: Path | str):
        self.path = Path(cache_dir) / "image_quota_ledger.json"

    def _load(self) -> dict[str, list[dict[str, Any]]]:
        if not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def _save(self, data: dict[str, list[dict[str, Any]]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def _prune(rows: list[dict[str, Any]], now_ts: float) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for r in rows:
            st = r.get("status")
            if st == "committed":
                out.append(r)
            elif st == "reserved" and (now_ts - float(r.get("created_at") or 0)) < _RESERVE_TTL_SEC:
                out.append(r)
        return out

    def reserve(
        self,
        character_id: str,
        date_str: str,
        kind: str,
        limit: int,
        source_id: str = "",
        now_ts: float | None = None,
    ) -> tuple[bool, str | None, str]:
        now = time.time() if now_ts is None else float(now_ts)
        cap = max(0, int(limit))
        if cap <= 0:
            return False, None, f"该角色{('漫画' if kind == 'comic' else '日常配图')}配额为 0"
        bucket = f"{character_id}:{period_key_for(date_str, kind)}:{kind}"
        with _LEDGER_LOCK:
            data = self._load()
            rows = self._prune(list(data.get(bucket) or []), now)
            if len(rows) >= cap:
                data[bucket] = rows
                self._save(data)
                return False, None, f"已达配额上限（{len(rows)}/{cap}）"
            token = uuid.uuid4().hex[:12]
            rows.append({
                "token": token, "status": "reserved", "source_id": str(source_id),
                "created_at": now,
            })
            data[bucket] = rows
            self._save(data)
            return True, token, "已预占配额"

    def commit(self, character_id: str, date_str: str, kind: str, token: str, asset_id: str = "") -> None:
        if not token:
            return
        bucket = f"{character_id}:{period_key_for(date_str, kind)}:{kind}"
        with _LEDGER_LOCK:
            data = self._load()
            rows = list(data.get(bucket) or [])
            found = False
            for r in rows:
                if r.get("token") == token:
                    r["status"] = "committed"
                    r["asset_id"] = str(asset_id)
                    r["committed_at"] = time.time()
                    found = True
                    break
            if not found:
                rows.append({
                    "token": token, "status": "committed", "asset_id": str(asset_id),
                    "created_at": time.time(), "committed_at": time.time(),
                })
            data[bucket] = rows
            self._save(data)

    def release(self, character_id: str, date_str: str, kind: str, token: str) -> None:
        if not token:
            return
        bucket = f"{character_id}:{period_key_for(date_str, kind)}:{kind}"
        with _LEDGER_LOCK:
            data = self._load()
            rows = [r for r in (data.get(bucket) or []) if r.get("token") != token]
            data[bucket] = rows
            self._save(data)

    def usage_snapshot(self, character_id: str, date_str: str, settings: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        with _LEDGER_LOCK:
            data = self._load()
            d_rows = self._prune(list(data.get(f"{character_id}:{period_key_for(date_str, 'daily')}:daily") or []), now)
            c_rows = self._prune(list(data.get(f"{character_id}:{period_key_for(date_str, 'comic')}:comic") or []), now)
        d_lim = resolve_quota_limit(settings, character_id, "daily")
        c_lim = resolve_quota_limit(settings, character_id, "comic")
        return {
            "daily_used": sum(1 for r in d_rows if r.get("status") == "committed"),
            "daily_reserved": sum(1 for r in d_rows if r.get("status") == "reserved"),
            "daily_limit": d_lim,
            "daily_remaining": max(0, d_lim - len(d_rows)),
            "comic_used": sum(1 for r in c_rows if r.get("status") == "committed"),
            "comic_limit": c_lim,
            "comic_remaining": max(0, c_lim - len(c_rows)),
        }
