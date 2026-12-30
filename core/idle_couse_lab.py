"""Cohesive 5.9 Idle Co-use controller packaged inside astrbot_plugin_city_life.

Zero hardcoded user paths:
- Broker runs via `sys.executable -m core.desktop_couse.runner`
- Runtime sandbox/notes/logs live under `engine.data_dir / "idle_couse"`
- AI autonomous mode calls parent loopback proxy (`decide`) backed by 5.8.0 `engine.cloud_models`
  so the child Desktop Broker never sees API keys.
- Never registers any LLM tool (daily chat remains 0 desktop-control tools).
"""

from __future__ import annotations

import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time
from typing import Any

from . import digital_echo
from .desktop_couse.ai_decider import AI_SYSTEM_PROMPT, build_decision_prompt
from .desktop_couse.custom_cursor import save_custom_cursor_base64
from .desktop_couse.rotation import build_weekly_digest

SETTING_KEY = "idle_couse_lab:v1:cfg"
PLUGIN_ROOT = Path(__file__).resolve().parent.parent

PETS = {
    "hajimi": "哈基米",
    "feiyu": "澜",
    "gpt": "龙娘GPT",
    "mang": "芒",
}
STYLES = ("arrow", "ring", "custom")
TARGETS = ("notepad", "edge", "paint", "music", "auto")
DEFAULTS = {
    "pet_id": "hajimi",
    "target": "auto",
    "cursor_style": "arrow",
    "cursor_color": "#7DD3FC",
    "cursor_size": 32,
    "idle_min": 5,
    "rotate": False,
    "ai_mode": True,
}

_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_LOCK = threading.Lock()
_PROC: subprocess.Popen | None = None
_MODE = "idle"
_STARTED_AT = 0.0
_LAST_EXIT: int | None = None
_SESSION_TOKEN = ""


def _data_root(engine) -> Path:
    base = Path(getattr(engine, "data_dir", PLUGIN_ROOT / "data"))
    root = base / "idle_couse"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _paths(engine) -> dict[str, Path]:
    root = _data_root(engine)
    return {
        "root": root,
        "cursor": root / "sandbox" / "custom_cursor.rgba",
        "notes": root / "sandbox" / "pet_sticky_notes.jsonl",
        "rotation": root / "sandbox" / "rotation_state.json",
        "log": root / "logs" / "actions.jsonl",
    }


def _get_cfg(engine) -> dict[str, Any]:
    saved = engine.storage.get_setting(SETTING_KEY, {})
    cfg = dict(DEFAULTS)
    if isinstance(saved, dict):
        if saved.get("pet_id") in PETS:
            cfg["pet_id"] = saved["pet_id"]
        if saved.get("target") in TARGETS:
            cfg["target"] = saved["target"]
        if saved.get("cursor_style") in STYLES:
            cfg["cursor_style"] = saved["cursor_style"]
        color = str(saved.get("cursor_color") or "")
        if _HEX_RE.match(color):
            cfg["cursor_color"] = color.upper()
        try:
            cfg["cursor_size"] = max(24, min(56, int(saved.get("cursor_size", DEFAULTS["cursor_size"]))))
        except (TypeError, ValueError):
            pass
        try:
            cfg["idle_min"] = max(3, min(15, int(saved.get("idle_min", DEFAULTS["idle_min"]))))
        except (TypeError, ValueError):
            pass
        if isinstance(saved.get("rotate"), bool):
            cfg["rotate"] = saved["rotate"]
        if isinstance(saved.get("ai_mode"), bool):
            cfg["ai_mode"] = saved["ai_mode"]
    return cfg


def _reap_locked() -> bool:
    global _PROC, _MODE, _LAST_EXIT, _SESSION_TOKEN
    if _PROC is None:
        return False
    code = _PROC.poll()
    if code is None:
        return True
    _LAST_EXIT = int(code)
    _PROC = None
    _MODE = "idle"
    _SESSION_TOKEN = ""
    return False


def _recent_logs(log_path: Path, limit: int = 5) -> list[dict[str, Any]]:
    if not log_path.exists():
        return []
    try:
        lines = log_path.read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    items: list[dict[str, Any]] = []
    for raw in reversed(lines):
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        items.append({
            "ts": str(obj.get("ts") or "")[11:19],
            "event": str(obj.get("event") or ""),
            "pet_id": obj.get("pet_id") or obj.get("prev_pet") or "",
            "reason": str(obj.get("reason") or ""),
            "action": str(obj.get("action") or ""),
        })
    return items


def _sticky_notes(notes_path: Path, limit: int = 6) -> list[dict[str, Any]]:
    if not notes_path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for raw in notes_path.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            obj = json.loads(raw)
            if isinstance(obj, dict) and obj.get("id"):
                rows.append({
                    "id": str(obj["id"])[:16],
                    "at": str(obj.get("at") or "")[:16],
                    "pet_name": str(obj.get("pet_name") or "")[:24],
                    "summary": str(obj.get("summary") or "")[:80],
                    "discovery": str(obj.get("discovery") or "")[:80],
                })
    except (OSError, ValueError):
        return []
    return list(reversed(rows[-limit:]))


def _delete_sticky_note(notes_path: Path, note_id: str) -> bool:
    if not isinstance(note_id, str) or not note_id.strip() or not notes_path.exists():
        return False
    rows: list[dict[str, Any]] = []
    for raw in notes_path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("id") != note_id:
            rows.append(obj)
    notes_path.write_text(
        ("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n") if rows else "",
        encoding="utf-8",
    )
    return True


def _ai_ready(engine) -> bool:
    routes = getattr(engine, "cloud_models", None)
    if routes is None:
        return False
    try:
        return bool(routes.identity("leisure"))
    except Exception:
        return False


def state(engine) -> dict[str, Any]:
    p = _paths(engine)
    with _LOCK:
        running = _reap_locked()
        mode = _MODE if running else "idle"
        elapsed = round(max(0.0, time.monotonic() - _STARTED_AT), 1) if running else 0.0
        last_exit = _LAST_EXIT
    return {
        "available": sys.platform == "win32",
        "ai_ready": _ai_ready(engine),
        "running": running,
        "mode": mode,
        "elapsed_sec": elapsed,
        "last_exit": last_exit,
        "has_custom_cursor": p["cursor"].is_file(),
        "config": _get_cfg(engine),
        "pets": [{"id": k, "name": v} for k, v in PETS.items()],
        "digest": build_weekly_digest(p["notes"]),
        "notes": _sticky_notes(p["notes"], 6),
        "recent": _recent_logs(p["log"], 5),
    }


def _launch(
    engine,
    cfg: dict[str, Any],
    *,
    mode: str,
    target_override: str | None = None,
    server=None,
) -> dict[str, Any]:
    global _PROC, _MODE, _STARTED_AT, _SESSION_TOKEN
    if sys.platform != "win32":
        raise ValueError("桌面借用功能仅支持 Windows 本地会话")
    p = _paths(engine)
    target = target_override if target_override in TARGETS else cfg["target"]
    session_token = secrets.token_urlsafe(24)
    cmd = [
        sys.executable,
        "-m",
        "core.desktop_couse.runner",
        "--pet", cfg["pet_id"],
        "--target", target,
        "--style", cfg["cursor_style"],
        "--color", cfg["cursor_color"],
        "--size", str(cfg["cursor_size"]),
    ]
    if mode == "overlay_demo":
        cmd.append("--overlay-only")
    elif mode == "idle_watcher":
        cmd.extend(["--watch", "--idle-min", str(cfg["idle_min"])])
        if cfg.get("rotate"):
            cmd.append("--rotate")

    env = os.environ.copy()
    env["CITYLIFE_COUSE_DATA_DIR"] = str(p["root"])
    env["CITYLIFE_COUSE_SESSION_TOKEN"] = session_token
    if server is not None and getattr(server, "port", None):
        base = f"http://127.0.0.1:{server.port}"
        env["CITYLIFE_COUSE_SERVER_ID"] = str(getattr(server, "server_id", ""))
        if mode != "overlay_demo":
            cmd.extend(["--complete-url", f"{base}/api/v2/presence/couse/complete"])
            if cfg.get("ai_mode") and _ai_ready(engine):
                cmd.extend(["--ai-mode", "--decision-url", f"{base}/api/v2/presence/couse/decide"])

    with _LOCK:
        if _reap_locked():
            raise ValueError("当前已有演示或守候正在运行，请先点『立即收回』")
        _SESSION_TOKEN = session_token
        _PROC = subprocess.Popen(cmd, cwd=str(PLUGIN_ROOT), env=env)
        _MODE = mode
        _STARTED_AT = time.monotonic()
    return {"started": True, "mode": _MODE}


def shutdown() -> dict[str, Any]:
    """Terminate any active Broker/Watcher child process cleanly (used by Stop & plugin terminate)."""
    global _PROC, _MODE, _SESSION_TOKEN
    with _LOCK:
        proc = _PROC
        _SESSION_TOKEN = ""
        if proc is None or proc.poll() is not None:
            _reap_locked()
            return {"stopped": False}
        proc.terminate()
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()
        _reap_locked()
        _MODE = "idle"
    return {"stopped": True}


def verify_session_token(supplied: str) -> bool:
    with _LOCK:
        active = _reap_locked()
        expected = _SESSION_TOKEN
    return bool(active and expected and supplied and hmac.compare_digest(supplied, expected))


def decide(engine, token: str, data: dict[str, Any]) -> dict[str, Any]:
    """Internal loopback AI decision proxy using 5.8.0 API Center (child never sees API keys)."""
    if not verify_session_token(token):
        raise PermissionError("invalid_session_token")
    routes = getattr(engine, "cloud_models", None)
    if routes is None:
        raise ValueError("cloud_models_unavailable")
    pet_id = str(data.get("pet_id") or "hajimi")
    if pet_id not in PETS:
        raise ValueError("unknown_pet")
    target_kind = str(data.get("target_kind") or "notepad")
    if target_kind not in TARGETS:
        raise ValueError("unknown_target")
    controls = data.get("controls") if isinstance(data.get("controls"), list) else []
    history = data.get("history") if isinstance(data.get("history"), list) else []
    prompt = build_decision_prompt(
        pet_id=pet_id,
        target_kind=target_kind,
        step_index=int(data.get("step_index") or 0),
        max_steps=max(1, min(10, int(data.get("max_steps") or 5))),
        controls=controls[:20],
        history=[str(h)[:40] for h in history[-4:]],
    )
    reply = routes.sync(
        "leisure",
        prompt,
        lambda: not verify_session_token(token),
        system=AI_SYSTEM_PROMPT,
        tokens=220,
        timeout=14,
    )
    return {"reply": reply}


def complete(engine, token: str, data: dict[str, Any]) -> dict[str, Any]:
    """Internal loopback completion hook: emits redacted Emotion Memory 1.7 echo."""
    if not verify_session_token(token):
        raise PermissionError("invalid_session_token")
    pet_id = str(data.get("pet_id") or "")
    note_id = str(data.get("note_id") or "")[:32]
    if pet_id in PETS and note_id:
        digital_echo.emit(engine, pet_id, "idle_couse", note_id)
        return {"echoed": True}
    return {"echoed": False}


def action(engine, data: dict[str, Any], *, server=None) -> dict[str, Any]:
    op = str(data.get("action") or "")
    p = _paths(engine)
    if op == "save_cursor":
        cur = _get_cfg(engine)
        patch = data.get("config") or {}
        if not isinstance(patch, dict):
            raise ValueError("配置格式无效")
        if "pet_id" in patch:
            if patch["pet_id"] not in PETS:
                raise ValueError("未知伙伴")
            cur["pet_id"] = patch["pet_id"]
        if "target" in patch:
            if patch["target"] not in TARGETS:
                raise ValueError("未知活动区")
            cur["target"] = patch["target"]
        if "cursor_style" in patch:
            if patch["cursor_style"] not in STYLES:
                raise ValueError("未知光标样式")
            cur["cursor_style"] = patch["cursor_style"]
        if "cursor_color" in patch:
            c = str(patch["cursor_color"]).strip()
            if not _HEX_RE.match(c):
                raise ValueError("颜色需为 #RRGGBB 格式")
            cur["cursor_color"] = c.upper()
        if "cursor_size" in patch:
            size = int(patch["cursor_size"])
            if not 24 <= size <= 56:
                raise ValueError("光标大小须在 24–56px 之间")
            cur["cursor_size"] = size
        if "idle_min" in patch:
            mins = int(patch["idle_min"])
            if not 3 <= mins <= 15:
                raise ValueError("闲置触发时间须在 3–15 分钟之间")
            cur["idle_min"] = mins
        if "rotate" in patch:
            if type(patch["rotate"]) is not bool:
                raise ValueError("轮值开关须为布尔值")
            cur["rotate"] = patch["rotate"]
        if "ai_mode" in patch:
            if type(patch["ai_mode"]) is not bool:
                raise ValueError("AI 自主模式须为布尔值")
            cur["ai_mode"] = patch["ai_mode"]
        engine.storage.set_setting(SETTING_KEY, cur)
        return state(engine)
    if op == "upload_cursor":
        cur = _get_cfg(engine)
        save_custom_cursor_base64(str(data.get("base64") or ""), target_size=cur["cursor_size"], out_path=p["cursor"])
        cur["cursor_style"] = "custom"
        engine.storage.set_setting(SETTING_KEY, cur)
        return state(engine)
    if op == "clear_cursor":
        if p["cursor"].exists():
            p["cursor"].unlink(missing_ok=True)
        cur = _get_cfg(engine)
        if cur["cursor_style"] == "custom":
            cur["cursor_style"] = "arrow"
            engine.storage.set_setting(SETTING_KEY, cur)
        return state(engine)
    if op == "delete_note":
        _delete_sticky_note(p["notes"], str(data.get("note_id") or ""))
        return state(engine)
    if op == "demo_overlay":
        _launch(engine, _get_cfg(engine), mode="overlay_demo", server=server)
        return state(engine)
    if op == "demo_sandbox":
        _launch(engine, _get_cfg(engine), mode="sandbox_demo", target_override="notepad", server=server)
        return state(engine)
    if op == "demo_edge":
        _launch(engine, _get_cfg(engine), mode="edge_demo", target_override="edge", server=server)
        return state(engine)
    if op == "demo_paint":
        _launch(engine, _get_cfg(engine), mode="paint_demo", target_override="paint", server=server)
        return state(engine)
    if op == "demo_music":
        _launch(engine, _get_cfg(engine), mode="music_demo", target_override="music", server=server)
        return state(engine)
    if op == "start_watch":
        _launch(engine, _get_cfg(engine), mode="idle_watcher", server=server)
        return state(engine)
    if op == "stop":
        shutdown()
        return state(engine)
    raise ValueError("未知操作")
