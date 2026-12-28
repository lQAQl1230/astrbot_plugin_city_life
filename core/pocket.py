"""Internal mail and private notes stored inside the caller's transaction.

Mutations return whether state changed. No function commits or rolls back the
caller's transaction. Event IDs must be globally stable and unique.
"""

import json
import math
import uuid


_KEY = "city_life.pocket.v1"
_LIMIT = 50


def _load(db):
    row = db.execute("SELECT value FROM meta WHERE key = ?", (_KEY,)).fetchone()
    return json.loads(row[0]) if row else {"messages": {}, "notes": {}, "seen": []}


def _save(db, state):
    db.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_KEY, json.dumps(state, ensure_ascii=False)),
    )


def _identity(value):
    if value is None or not str(value).strip():
        raise ValueError("An identity is required")
    return str(value)


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Text must be a nonempty string")
    return value.strip()[:240]


def _stamp(value):
    stamp = float(value)
    if not math.isfinite(stamp):
        raise ValueError("Timestamp must be finite seconds")
    return stamp


def _trim(items):
    # Stable ordering puts the latest insertion first for equal timestamps.
    items.sort(key=lambda item: item["at"], reverse=True)
    del items[_LIMIT:]


def send(db, sender, to, event_id, text, stamp, *, reply_to=None, automatic=False, work=None, sticker=None):
    """Store a sent copy and an unread recipient copy once per event ID."""
    sender, to = _identity(sender), _identity(to)
    if sender == to:
        raise ValueError("Cannot send mail to yourself")
    event_id, text, stamp = _identity(event_id), _text(text), _stamp(stamp)
    state = _load(db)
    if event_id in state["seen"]:
        return False
    message = {"id": event_id, "sender": sender, "to": to,
               "text": text, "at": stamp, "read": False}
    if sticker:
        message["sticker"] = sticker
    if work is not None:
        message["work"]=work
    if automatic:
        message["automatic"]=True
    if reply_to:
        original=next((m for m in state["messages"].get(sender, [])
                       if m["id"]==reply_to and m["sender"]==to and m["to"]==sender), None)
        if original:
            message["reply_to"]=original["id"]
    for cid in (sender, to):
        items = state["messages"].setdefault(cid, [])
        items.insert(0, dict(message, read=cid == sender))
        _trim(items)
    state["seen"].append(event_id)
    del state["seen"][:-2048]
    _save(db, state)
    return True


def view(db, cid):
    """Return this character's newest mail, notes and incoming unread count."""
    cid = _identity(cid)
    state = _load(db)
    messages = state["messages"].get(cid, [])
    for row in messages:
        if "work" in row:
            row["work"].pop("epochs",None)
    notes = state["notes"].get(cid, [])
    return {"messages": messages, "notes": notes,
            "unread": sum(m["to"] == cid and not m["read"] for m in messages)}


def action(db, cid, op, value, stamp, *, automatic=False):
    """Add/delete an owned note or mark an incoming message as read."""
    cid, stamp = _identity(cid), _stamp(stamp)
    state = _load(db)
    if op == "note_add":
        text = _text(value)
        notes = state["notes"].setdefault(cid, [])
        if any(note["text"] == text for note in notes):
            return False
        notes.insert(0, {"id": uuid.uuid4().hex, "text": text, "at": stamp})
        if automatic:
            notes[0]["automatic"]=True
        _trim(notes)
    elif op == "note_delete":
        notes = state["notes"].get(cid, [])
        remaining = [note for note in notes if note["id"] != str(value)]
        if len(remaining) == len(notes):
            return False
        state["notes"][cid] = remaining
    elif op == "mail_read":
        messages = state["messages"].get(cid, [])
        incoming = next((m for m in messages
                         if m["id"] == str(value) and m["to"] == cid), None)
        if incoming is None or incoming["read"]:
            return False
        incoming["read"] = True
    else:
        raise ValueError("Unknown pocket operation")
    _save(db, state)
    return True
