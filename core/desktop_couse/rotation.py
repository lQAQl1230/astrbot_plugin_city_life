"""P3 four-pet single-lease rotation, personality preferences, and redacted weekly digest."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from typing import Any

from .config import PET_PROFILES, SANDBOX_DIR, STICKY_NOTES_PATH
from .sticky_notes import list_notes

ROTATION_ORDER = ("hajimi", "feiyu", "gpt", "mang")
ROTATION_STATE_PATH = SANDBOX_DIR / "rotation_state.json"

# Personality-flavored default activity preferences & friendly voice lines (strictly cosmetic;
# all four pets share the exact same hard safety guardrails).
PET_STYLE = {
    "hajimi": {
        "favorite_target": "paint",
        "borrow_hint": "本喵先借一下沙盒画板盖两个爪印哦",
        "done_summary": "在沙盒画板盖了几个淡蓝小猫爪",
        "done_discovery": "回来记得看我留的小涂鸦～",
    },
    "feiyu": {
        "favorite_target": "music",
        "borrow_hint": "借沙盒音乐小站巡检一下顺便听首歌",
        "done_summary": "在沙盒音乐小站试听了歌并记了一笔",
        "done_discovery": "切歌顺手，没误点，质检过关。",
    },
    "gpt": {
        "favorite_target": "edge",
        "borrow_hint": "按单租约借用独立沙盒页做一次轻巡游",
        "done_summary": "在独立 Edge 沙盒页完成了挥爪与滚动巡游",
        "done_discovery": "权限边界清晰，控制权已完整归还。",
    },
    "mang": {
        "favorite_target": "notepad",
        "borrow_hint": "借沙盒便条本记两句简洁提醒",
        "done_summary": "在沙盒便条本整理了一条简短便签",
        "done_discovery": "步骤少、落点稳，已收工。",
    },
}


def _load_rotation(path: Path = ROTATION_STATE_PATH) -> dict[str, Any]:
    p = Path(path)
    if p.is_file():
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                return obj
        except (OSError, ValueError):
            pass
    return {"next_index": 0, "turns": 0, "last_pet": ""}


def peek_next_pet(path: Path = ROTATION_STATE_PATH) -> str:
    st = _load_rotation(path)
    idx = int(st.get("next_index", 0)) % len(ROTATION_ORDER)
    return ROTATION_ORDER[idx]


def advance_rotation(path: Path = ROTATION_STATE_PATH) -> tuple[str, str]:
    """Select next pet in round-robin order and persist state. Returns (pet_id, favorite_target)."""
    st = _load_rotation(path)
    idx = int(st.get("next_index", 0)) % len(ROTATION_ORDER)
    pet_id = ROTATION_ORDER[idx]
    st["next_index"] = (idx + 1) % len(ROTATION_ORDER)
    st["turns"] = int(st.get("turns", 0)) + 1
    st["last_pet"] = pet_id
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    return pet_id, PET_STYLE[pet_id]["favorite_target"]


def build_weekly_digest(notes_path: Path = STICKY_NOTES_PATH) -> dict[str, Any]:
    """Build a strictly redacted co-use weekly digest from sandbox sticky notes (no raw screen text)."""
    notes = list_notes(notes_path, limit=30)
    by_pet = Counter(n.get("pet_name") or PET_PROFILES.get(n.get("pet_id", ""), {}).get("name", "伙伴") for n in notes)
    by_app = Counter(n.get("app") or "sandbox" for n in notes)
    highlights = [
        f"{n.get('at', '')} {n.get('pet_name', '')}：{n.get('summary', '')}"
        for n in notes[:4]
    ]
    return {
        "total_sessions": len(notes),
        "by_pet": dict(by_pet),
        "by_app": dict(by_app),
        "next_pet_id": peek_next_pet(),
        "next_pet_name": PET_PROFILES[peek_next_pet()]["name"],
        "highlights": highlights,
    }
