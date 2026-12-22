"""伙伴社交接线；共享板只通过本机回调访问本机生活数据。"""

from __future__ import annotations

import ntpath
import os
import threading
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from astrbot.api import logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
    logger = _NullLogger()


_TERMINAL = frozenset({"done", "rejected", "expired"})
_KINDS = frozenset({"meal_aa", "meal_treat", "gift", "game", "visit"})
_INIT_LOCK = threading.Lock()


class _Runtime:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.boards: dict[str, Any] = {}
        self.last_run: float | None = None
        self.signature: tuple[Any, ...] | None = None
        self.restored_cids: set[str] = set()


def _runtime(engine: Any) -> _Runtime:
    with _INIT_LOCK:
        state = getattr(engine, "_city_social_runtime", None)
        if state is None:
            state = _Runtime()
            engine._city_social_runtime = state
        return state


def _allowed(engine: Any, cid: str) -> bool:
    """每次回调重新检查插件开关和面板自主开关。"""
    if not (
        str(cid) == str(getattr(engine, "social_cid", ""))
        and bool(getattr(engine, "social_enabled", False))
        and bool(getattr(engine, "daily_enabled", False))
        and bool(getattr(engine, "social_autonomy_enabled", False))
    ):
        return False
    try:
        panel = engine.get_panel_settings()
        return isinstance(panel, Mapping) and bool(
            panel.get("enable_ai_autonomy", True)
        )
    except Exception as exc:
        logger.error("CityLife 社交自主开关读取失败 (%s): %s", cid, exc)
        return False


def _board_path(engine: Any, raw: str) -> str:
    """只接受本机盘符绝对路径，防止误用城市数据库或网络文件。"""
    raw = raw.strip()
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
        or any(part.endswith((" ", ".")) for part in tail.replace("/", "\\").split("\\") if part)
    ):
        raise ValueError("社交邀请板必须使用本机盘符绝对路径，不能使用 UNC 网络路径")
    if not raw.lower().endswith(".city-social.sqlite3"):
        raise ValueError("社交邀请板文件名必须以 .city-social.sqlite3 结尾")

    path = Path(raw).resolve()
    resolved_drive, resolved_tail = ntpath.splitdrive(str(path))
    if (
        len(resolved_drive) != 2
        or not resolved_drive[0].isascii()
        or not resolved_drive[0].isalpha()
        or resolved_drive[1] != ":"
        or not resolved_tail.startswith(("\\", "/"))
        or ":" in resolved_tail
        or not str(path).lower().endswith(".city-social.sqlite3")
    ):
        raise ValueError("社交邀请板解析后必须仍为本机盘符绝对路径")
    local_db = Path(engine.storage.db_path).resolve()
    if ntpath.normcase(str(path)) == ntpath.normcase(str(local_db)):
        raise ValueError("社交邀请板不能使用本机城市数据库")
    if path.exists():
        if not path.is_file():
            raise ValueError("社交邀请板路径必须指向文件")
        if local_db.exists() and os.path.samefile(path, local_db):
            raise ValueError("社交邀请板不能指向本机城市数据库")
    return str(path)


def _meal_open(slot: str, now: datetime) -> bool:
    minute = now.hour * 60 + now.minute
    return (
        slot == "lunch" and 630 <= minute <= 655
    ) or (
        slot == "dinner" and 990 <= minute <= 1015
    )


def _meal_unexpired(event: Mapping[str, Any], now: datetime) -> bool:
    if event.get("day") != now.date().isoformat():
        return False
    minute = now.hour * 60 + now.minute
    slot = event.get("slot")
    return (
        slot == "lunch" and 630 <= minute < 660
    ) or (
        slot == "dinner" and 990 <= minute < 1020
    )


def _belongs(event: Any, cid: str) -> bool:
    return (
        isinstance(event, dict)
        and bool(event.get("id"))
        and cid in (event.get("a"), event.get("b"))
        and event.get("a") != event.get("b")
    )


def _step(
    engine: Any,
    cid: str,
    board: Any,
    now: datetime,
    enabled: bool,
) -> None:
    from . import social_local, social_rules

    if enabled:
        # 情绪取自本机资料；本接线不请求情绪服务。
        me = dict(social_local.profile(
            engine,
            cid,
            str(getattr(engine, "social_name", cid)),
            str(getattr(engine, "social_city", "")),
            list(getattr(engine, "social_peers", []) or []),
            now,
        ))
    else:
        # 撤回在线资格，但继续重试终态清算，不读取或推进日常生活。
        me = {
            "cid": cid,
            "name": str(getattr(engine, "social_name", cid)),
            "city": str(getattr(engine, "social_city", "")),
            "peers": [],
            "busy": True,
            "sick": False,
            "health_enabled": False,
            "home": False,
            "console": False,
            "mood": "neutral",
            "balance": 0.0,
            "fullness": 0.0,
            "relations": {},
            "meal_slot": "",
        }

    me["cid"] = cid
    me["name"] = str(getattr(engine, "social_name", cid))
    me["city"] = str(getattr(engine, "social_city", ""))
    configured_peers = {
        str(peer).strip()
        for peer in (getattr(engine, "social_peers", []) or [])
        if str(peer).strip() and str(peer).strip() != cid
    }
    me["peers"] = sorted(configured_peers) if enabled else []

    def permitted() -> bool:
        return enabled and _allowed(engine, cid)

    def eligible(other: Any) -> bool:
        return (
            isinstance(other, dict)
            and other.get("cid") in me["peers"]
            and cid in (other.get("peers") or [])
            and other.get("city") == me["city"]
        )

    def propose(
        current: dict[str, Any],
        others: list[dict[str, Any]],
        at: datetime,
    ) -> dict[str, Any] | None:
        if not permitted() or current.get("busy"):
            return None
        candidates = [other for other in others if eligible(other)]
        proposal = social_rules.propose(current, candidates, at)
        if not isinstance(proposal, dict):
            return None
        if proposal.get("peer") not in {p.get("cid") for p in candidates}:
            return None
        kind = proposal.get("kind")
        slot = proposal.get("slot", "")
        if kind not in _KINDS:
            return None
        if kind in {"meal_aa", "meal_treat"}:
            if slot != current.get("meal_slot") or not _meal_open(slot, at):
                return None
        elif slot != "":
            return None
        return proposal

    def decide(
        current: dict[str, Any],
        other: dict[str, Any],
        event: dict[str, Any],
        at: datetime,
    ) -> bool:
        if (
            not permitted()
            or current.get("busy")
            or not eligible(other)
            or not _belongs(event, cid)
            or event.get("b") != cid
            or event.get("kind") not in _KINDS
        ):
            return False
        if event.get("kind") in {"meal_aa", "meal_treat"}:
            if (
                event.get("slot") != current.get("meal_slot")
                or not _meal_unexpired(event, at)
            ):
                return False
        return bool(social_rules.decide(current, other, event, at))

    def reserve(event: dict[str, Any]) -> bool:
        if (
            not permitted()
            or not _belongs(event, cid)
            or event.get("status") != "accepted"
            or event.get("kind") not in _KINDS
        ):
            return False
        if event.get("kind") in {"meal_aa", "meal_treat"}:
            if not _meal_unexpired(event, now):
                return False
        return bool(social_local.reserve(engine, cid, event, now))

    def finish(event: dict[str, Any]) -> None:
        if _belongs(event, cid) and event.get("status") in _TERMINAL:
            social_local.finish(engine, cid, event, now)

    # 此处只持有接线专用锁，不持有引擎锁或本机数据库事务。
    board.step(me, now, propose, decide, reserve, finish)


_BOARD_HISTORY_LIMIT = 16


def _history_key(cid: str) -> str:
    return f"city_social_verified_boards:{cid}"


def _restore_boards(engine: Any, cid: str, state: _Runtime) -> bool:
    """只恢复本机记录过的有限旧板；缺失文件不重新创建。"""
    if cid in state.restored_cids:
        return True
    try:
        saved = engine.storage.get_setting(_history_key(cid), default=None)
        if saved is None:
            saved = []
        if (
            not isinstance(saved, list)
            or len(saved) > _BOARD_HISTORY_LIMIT
            or any(not isinstance(path, str) for path in saved)
        ):
            raise ValueError("本机已验证社交邀请板记录格式异常")
        from .social_board import Board

        for raw_path in dict.fromkeys(saved):
            path = _board_path(engine, raw_path)
            if ntpath.normcase(path) != ntpath.normcase(raw_path):
                raise ValueError("旧社交邀请板解析目标已变化")
            if not Path(path).is_file():
                continue
            if path not in state.boards:
                state.boards[path] = Board(path)
        state.restored_cids.add(cid)
        return True
    except Exception as exc:
        logger.error("CityLife 旧社交邀请板恢复失败 (%s): %s", cid, exc)
        return False


def _remember_board(engine: Any, cid: str, state: _Runtime) -> None:
    """只持久化经过路径检查并已成功打开的邀请板。"""
    paths = list(state.boards)
    if len(paths) > _BOARD_HISTORY_LIMIT:
        raise ValueError("社交邀请板历史超过安全上限")
    engine.storage.set_setting(_history_key(cid), paths)


def tick(engine: Any, cid: str, now: datetime) -> None:
    """由本机 scheduler 在线程中调用；每三分钟维护一次邀请板。"""
    cid = str(cid).strip()
    if cid != str(getattr(engine, "social_cid", "")):
        return
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("伙伴社交 tick 必须传入带时区的 datetime")

    state = _runtime(engine)
    if not state.lock.acquire(blocking=False):
        return
    try:
        restored = _restore_boards(engine, cid, state)
        raw = str(getattr(engine, "social_board_path", "") or "").strip()
        enabled = _allowed(engine, cid)
        signature = (
            enabled,
            raw,
            str(getattr(engine, "social_city", "")),
            tuple(str(p) for p in (getattr(engine, "social_peers", []) or [])),
        )
        stamp = now.timestamp()
        if (
            restored
            and signature == state.signature
            and state.last_run is not None
            and 0 <= stamp - state.last_run < 180
        ):
            return

        current_path = ""
        validation_error: ValueError | OSError | None = None
        if enabled:
            try:
                current_path = _board_path(engine, raw)
            except (ValueError, OSError) as exc:
                validation_error = exc

        # 关闭功能、清空路径或切换邀请板后，旧板仅继续拒绝/过期及清算。
        for path, board in tuple(state.boards.items()):
            if path == current_path:
                continue
            try:
                _step(engine, cid, board, now, enabled=False)
            except Exception as exc:
                logger.error("CityLife 旧社交邀请板清算失败 (%s): %s", cid, exc)

        if validation_error is not None:
            raise validation_error
        if not restored:
            return

        if current_path:
            board = state.boards.get(current_path)
            if board is None:
                if len(state.boards) >= _BOARD_HISTORY_LIMIT:
                    raise ValueError("社交邀请板历史已达安全上限，暂不接入新板")
                from .social_board import Board

                board = Board(current_path)
                state.boards[current_path] = board
            # 在产生邀请或扣款之前保存旧板恢复信息；保存失败则不推进。
            _remember_board(engine, cid, state)
            _step(engine, cid, board, now, enabled=True)

        state.signature = signature
        state.last_run = stamp
    finally:
        state.lock.release()


def snapshot(engine: Any, cid: str, now: datetime) -> dict[str, Any]:
    """只读取本机本人社交事实，不触发心跳、邀请或清算。"""
    result: dict[str, Any] = {
        "enabled": False,
        "events": [],
        "active": "",
        "relations": {},
        "gifts": [],
    }
    cid = str(cid).strip()
    if cid != str(getattr(engine, "social_cid", "")):
        return result

    result["enabled"] = _allowed(engine, cid) and bool(
        str(getattr(engine, "social_board_path", "") or "").strip()
    )
    if not result["enabled"]:
        return result
    try:
        from . import social_local

        local = social_local.snapshot(engine, cid, now)
        if not isinstance(local, Mapping):
            return result
        events = local.get("events", [])
        if isinstance(events, list):
            result["events"] = [
                {
                    "text": str(event.get("text", "")),
                    "time": event.get("time", ""),
                    "kind": str(event.get("kind", "")),
                    "status": str(event.get("status", "")),
                }
                for event in events
                if isinstance(event, Mapping)
            ]
        result["active"] = str(local.get("active") or "")
        relations = local.get("relations")
        if isinstance(relations, Mapping):
            result["relations"] = dict(relations)
        gifts = local.get("gifts")
        if isinstance(gifts, list):
            result["gifts"] = list(gifts)
    except Exception as exc:
        logger.error("CityLife 本机社交近况读取失败 (%s): %s", cid, exc)
    return result


def context_note(engine: Any, cid: str, now: datetime) -> str:
    """聊天仅引用当前活动与已完成事实，避免把邀请当作既成事实。"""
    state = snapshot(engine, cid, now)

    def compact(value: Any) -> str:
        return " ".join(str(value or "").split())[:240]

    lines: list[str] = []
    active = compact(state["active"])
    if active:
        lines.append(f"- 当前伙伴活动：{active}")
    completed = [
        event for event in state["events"]
        if event.get("status") == "done" and compact(event.get("text"))
    ]
    for event in completed[:2]:
        text = compact(event.get("text"))
        when = compact(event.get("time"))
        lines.append(f"- 已完成的伙伴互动（{when}）：{text}")
    return "\n".join(lines)
