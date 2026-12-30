"""Sandbox sticky notes left by pets after a clean idle borrow session."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any
import uuid

from .config import STICKY_NOTES_PATH

MAX_NOTES = 20


def list_notes(path: Path = STICKY_NOTES_PATH, limit: int = 10) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for raw in p.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("id"):
            rows.append(obj)
    return list(reversed(rows[-max(1, limit):]))


def add_note(
    pet_id: str,
    pet_name: str,
    app: str,
    summary: str,
    discovery: str = "",
    *,
    path: Path = STICKY_NOTES_PATH,
) -> dict[str, Any]:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    existing = list(reversed(list_notes(p, limit=MAX_NOTES)))
    entry = {
        "id": uuid.uuid4().hex[:10],
        "at": datetime.now().strftime("%m-%d %H:%M"),
        "pet_id": str(pet_id)[:24],
        "pet_name": str(pet_name)[:24],
        "app": str(app)[:32],
        "summary": str(summary)[:80],
        "discovery": str(discovery)[:80],
    }
    existing.append(entry)
    trimmed = existing[-MAX_NOTES:]
    p.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in trimmed) + "\n",
        encoding="utf-8",
    )
    return entry


def delete_note(note_id: str, *, path: Path = STICKY_NOTES_PATH) -> bool:
    p = Path(path)
    if not p.is_file():
        return False
    existing = list(reversed(list_notes(p, limit=MAX_NOTES * 2)))
    kept = [r for r in existing if r.get("id") != note_id]
    if len(kept) == len(existing):
        return False
    p.write_text(
        ("\n".join(json.dumps(r, ensure_ascii=False) for r in kept) + "\n") if kept else "",
        encoding="utf-8",
    )
    return True
