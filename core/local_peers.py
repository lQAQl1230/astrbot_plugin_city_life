from __future__ import annotations

import copy
import json
try:
    from astrbot.api import logger as _plugin_logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
    _plugin_logger = _NullLogger()
import math
import ntpath
import os
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

logger = _plugin_logger

ALLOWED_REMOTE_ROLES = frozenset({"gpt", "dafeiyu", "mang"})
REMOTE_PORTS = {"gpt": 8768, "dafeiyu": 8767, "mang": 8769}

def _default_board_path():
    try:
        from astrbot.api.star import StarTools
        return str(StarTools.get_data_dir("astrbot_plugin_city_life") / "companions.city-social.sqlite3")
    except (ImportError, RuntimeError, AttributeError, TypeError):
        return ""


DEFAULT_BOARD_PATH = _default_board_path()


def board_path(value: str | None) -> str:
    return str(value or "").strip() or DEFAULT_BOARD_PATH



HEARTBEAT_TTL = 420.0
TRIO_IDS = ("hajimi", "gpt", "dafeiyu", "mang")
PEER_NAMES = {"gpt": "龙娘", "dafeiyu": "大肥鱼", "mang": "芒"}

_INIT_LOCK = threading.Lock()


def allowed_endpoint(url: str) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
        return (
            parsed.scheme in {"http", "https"}
            and parsed.hostname in {"127.0.0.1", "localhost"}
            and parsed.port == 8765
            and parsed.username is None
            and parsed.password is None
        )
    except (TypeError, ValueError):
        return False


def _timestamp(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _local_absolute_path(raw: str) -> bool:
    drive, tail = ntpath.splitdrive(raw)
    if (
        not raw
        or raw.startswith(("\\", "/"))
        or len(drive) != 2
        or not drive[0].isascii()
        or not drive[0].isalpha()
        or drive[1] != ":"
        or not tail.startswith(("\\", "/"))
        or ":" in tail
        or any(ord(char) < 32 for char in raw)
        or any(char in tail for char in '<>"|?*')
    ):
        return False

    for part in tail.replace("/", "\\").split("\\"):
        if not part:
            continue
        if part.endswith((" ", ".")):
            return False
        name = part.split(".", 1)[0].upper()
        if name in {"CON", "PRN", "AUX", "NUL"}:
            return False
        if len(name) == 4 and name[:3] in {"COM", "LPT"} and name[3] in "123456789":
            return False
    return True


def _board_file(board_path: str) -> Path:
    raw = str(board_path or "").strip()
    if (
        not _local_absolute_path(raw)
        or not raw.lower().endswith(".city-social.sqlite3")
    ):
        raise ValueError(
            "社交邀请板必须使用本机盘符绝对路径，"
            "且文件名以 .city-social.sqlite3 结尾"
        )

    path = Path(raw).resolve()
    resolved = str(path)
    if (
        not _local_absolute_path(resolved)
        or not resolved.lower().endswith(".city-social.sqlite3")
    ):
        raise ValueError("社交邀请板解析后必须仍为本机盘符绝对路径及指定后缀")
    if not path.parent.is_dir():
        raise ValueError("社交邀请板父目录必须已经存在")
    if path.exists() and not path.is_file():
        raise ValueError("社交邀请板路径必须指向文件")
    return path


def heartbeat_path(board_path: str, character_id: str) -> Path:
    cid = str(character_id).strip()
    if cid not in ALLOWED_REMOTE_ROLES:
        raise ValueError("不支持的远端角色")
    base = _board_file(board_path)
    return base.with_name(f"{base.stem}.{cid}.json")


def write_heartbeat(
    board_path: str,
    character_id: str,
    engine_url: str,
    *,
    enable_ai_autonomy: bool,
    enable_daily_life: bool,
    enable_health: bool,
    enable_social: bool,
    care_at: float | None = None,
) -> None:
    cid = str(character_id).strip()
    if cid not in ALLOWED_REMOTE_ROLES or not allowed_endpoint(engine_url):
        return

    target = heartbeat_path(board_path, cid)
    payload = {
        "character_id": cid,
        "heartbeat_at": time.time(),
        "enable_ai_autonomy": bool(enable_ai_autonomy),
        "enable_daily_life": bool(enable_daily_life),
        "enable_health": bool(enable_health),
        "enable_social": bool(enable_social),
        "care_at": _timestamp(care_at) or 0.0,
    }
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(
                payload,
                handle,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def read_heartbeats(board_path: str) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for cid in ALLOWED_REMOTE_ROLES:
        try:
            path = heartbeat_path(board_path, cid)
            with path.open("r", encoding="utf-8") as handle:
                item = json.load(handle)
            if (
                isinstance(item, dict)
                and item.get("character_id") == cid
                and _timestamp(item.get("heartbeat_at")) is not None
            ):
                result[cid] = item
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            continue
    return result


class _PulseState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.remote_care_at: dict[str, float] = {}
        self.host_started_at: float | None = None
        self.processed_care_at: dict[str, float] = {}


def _pulse_state(plugin: Any) -> _PulseState:
    with _INIT_LOCK:
        state = getattr(plugin, "_local_trio_pulse_state", None)
        if state is None:
            state = _PulseState()
            plugin._local_trio_pulse_state = state
        return state


def _fresh(timestamp: Any, now: float) -> bool:
    value = _timestamp(timestamp)
    return value is not None and -5.0 <= now - value <= HEARTBEAT_TTL


def _peer_view(engine: Any, peer_id: str) -> Any:
    views = getattr(engine, "_local_peer_views", None)
    if not isinstance(views, dict):
        views = {}
        engine._local_peer_views = views

    view = views.get(peer_id)
    if view is None or view is engine:
        view = copy.copy(engine)
        view._digital_host = engine
        if hasattr(view, "_city_social_runtime"):
            delattr(view, "_city_social_runtime")
        views[peer_id] = view
    return view


def _tick_peer(
    engine: Any,
    peer_id: str,
    heartbeat: dict[str, Any],
    now: datetime,
    state: _PulseState,
) -> None:
    try:
        view = _peer_view(engine, peer_id)
        view._digital_heartbeat = heartbeat.get("heartbeat_at")
        view.social_cid = peer_id
        view.social_name = PEER_NAMES[peer_id]
        view.social_peers = [cid for cid in TRIO_IDS if cid != peer_id]
        view.emotion_engine_url = f"http://127.0.0.1:{REMOTE_PORTS[peer_id]}"
        view.social_autonomy_enabled = (
            heartbeat.get("enable_ai_autonomy") is True
        )
        view.daily_enabled = heartbeat.get("enable_daily_life") is True
        view.health_enabled = heartbeat.get("enable_health") is True
        view.social_enabled = heartbeat.get("enable_social") is True
        view.social_board_path = engine.social_board_path
    except Exception:
        logger.exception("CityLife 本地同伴视图更新失败 (%s)", peer_id)
        return

    autonomous_life = view.social_autonomy_enabled and view.daily_enabled
    now_timestamp = now.timestamp()

    try:
        from . import social

        social.tick(view, peer_id, now)
    except Exception:
        logger.exception("CityLife 本地同伴社交执行失败 (%s)", peer_id)

    if not autonomous_life:
        return

    care_at = _timestamp(heartbeat.get("care_at"))
    started_at = state.host_started_at
    pending_care = bool(
        view.health_enabled
        and care_at is not None
        and care_at > 0
        and started_at is not None
        and care_at >= started_at
        and now_timestamp is not None
        and _fresh(care_at, now_timestamp)
        and care_at > state.processed_care_at.get(peer_id, 0.0)
    )

    # 先认领关怀，避免执行中抛错后重复触发具有副作用的关怀。
    if pending_care and care_at is not None:
        state.processed_care_at[peer_id] = care_at

    try:
        view.run_daily_life_tick(peer_id, now, care=pending_care)
    except Exception:
        logger.exception("CityLife 本地同伴自主生活执行失败 (%s)", peer_id)


def _shared_encounters(views: dict, now: datetime) -> None:
    """只对已确认在线、共享同一张地图的空闲伙伴记一次偶遇。"""
    from .social import _allowed
    from .social_local import _hard_block
    from itertools import combinations

    if len(views) < 2:
        return
    present = {}
    for cid, view in views.items():
        if not _allowed(view, cid):
            continue
        _, block, _ = view.get_current_block(cid, now=now)
        if (not block or not block.poi_id or not block.poi_name or block.block_kind != "leisure"
                or _hard_block(block) or block.status not in {"planned", "active", "modified"}
                or any(word in block.activity for word in ("入睡", "睡觉", "午睡", "偶遇", "碰面", "撞见"))):
            continue
        profile = view.storage.load_profile(cid)
        names = view.get_panel_settings().get("companion_profiles") or {}
        name = (names.get(cid) or {}).get("name") or getattr(profile, "display_name", "") or view.social_name
        present[cid] = (block, " ".join(str(name).split())[:24])
    for left, right in combinations(present, 2):
        if present[left][0].poi_id != present[right][0].poi_id:
            continue
        for cid, partner in ((left, right), (right, left)):
            view = views[cid]
            block = present[cid][0]
            note = f"在{block.poi_name[:48]}偶遇了同城的{present[partner][1]}"
            delivery = json.dumps(["encounter", now.date().isoformat(), partner, block.start_at], ensure_ascii=False)
            added, _ = view.memory.record_long_term_memory(
                cid, "relation", "meetup", note, block.poi_id, delivery,
            )
            if added and 7 <= now.hour < 23:
                view._push_emotion_life_event(cid, "meetup", note[:40], [
                    {"axis": "social_drive", "dir": "up", "tier": "mid"},
                    {"axis": "valence", "dir": "up", "tier": "low"},
                ], note)


def pulse(plugin: Any, cid: str, now: datetime, care: bool = False) -> None:
    """同步入口，由调用方放入 to_thread；不修改配置或扩展 HTTP。"""
    try:
        if not bool(plugin._cfg("local_trio", False)):
            return

        character_id = str(cid).strip()
        engine = getattr(plugin, "engine", None)
        if engine is None:
            if character_id not in ALLOWED_REMOTE_ROLES:
                return
            engine_url = str(
                plugin._cfg("shared_engine_url", "http://127.0.0.1:8765")
            ).strip()
            if not allowed_endpoint(engine_url):
                return
        elif character_id != "hajimi":
            return

        if (
            not isinstance(now, datetime)
            or now.tzinfo is None
            or now.utcoffset() is None
        ):
            raise ValueError("本地同伴 pulse 时间必须带时区")
        current_time = now
        current_timestamp = now.timestamp()

        state = _pulse_state(plugin)
        with state.lock:
            if engine is not None and state.host_started_at is None:
                # 不回放主机本次启动前的关怀，避免重启重复消费心跳文件。
                state.host_started_at = current_timestamp

            board = _board_file(
                board_path(plugin._cfg("social_board_path", ""))
            )

            if engine is None:
                if care:
                    state.remote_care_at[character_id] = max(
                        current_timestamp,
                        state.remote_care_at.get(character_id, 0.0),
                    )
                write_heartbeat(
                    str(board),
                    character_id,
                    engine_url,
                    enable_ai_autonomy=bool(
                        plugin._cfg("enable_ai_autonomy", True)
                    ),
                    enable_daily_life=bool(
                        plugin._cfg("enable_daily_life", True)
                    ),
                    enable_health=bool(plugin._cfg("enable_health", False)),
                    enable_social=bool(plugin._cfg("enable_social", True)),
                    care_at=state.remote_care_at.get(character_id, 0.0),
                )
                return

            local_db = Path(engine.storage.db_path).resolve()
            if ntpath.normcase(str(board)) == ntpath.normcase(str(local_db)):
                raise ValueError("社交邀请板不能使用本机城市数据库")
            if board.exists() and local_db.exists():
                if os.path.samefile(board, local_db):
                    raise ValueError("社交邀请板不能使用本机城市数据库")

            engine.social_peers = ["gpt", "dafeiyu", "mang"]
            online = {character_id: engine}
            heartbeats = read_heartbeats(str(board))
            for peer_id in ("gpt", "dafeiyu", "mang"):
                heartbeat = heartbeats.get(peer_id)
                if heartbeat is None or not _fresh(
                    heartbeat.get("heartbeat_at"), current_timestamp
                ):
                    continue
                try:
                    _tick_peer(engine, peer_id, heartbeat, current_time, state)
                    if all(heartbeat.get(key) is True for key in ("enable_ai_autonomy", "enable_daily_life", "enable_social")):
                        view = getattr(engine, "_local_peer_views", {}).get(peer_id)
                        if view is not None:
                            online[peer_id] = view
                except Exception:
                    logger.exception(
                        "CityLife 本地同伴处理失败 (%s)", peer_id
                    )
            _shared_encounters(online, current_time)
    except Exception:
        logger.exception("CityLife 本地三人协同 pulse 失败 (%s)", cid)
