"""Owner sessions. Callers hold the household write transaction, including trace writes."""
import json
from datetime import datetime, timedelta
from uuid import uuid4

TRACE_LIFETIME = timedelta(minutes=25)
KEY = "home_sessions_v1"
SESSION_SPECS = {
    "study": dict(zone_id="study", object_id="study_desk", duration_min=35, max_pets=3,
                  owner_pose="study", pet_activity="陪主人在二层书房书桌安静自习",
                  end_traces=[("study", "open_book", "书房桌上的两本摊开的书"),
                              ("study", "warm_mug", "书桌旁还温着的热饮")]),
    "watch": dict(zone_id="living_room", object_id="tv", duration_min=45, max_pets=3,
                  owner_pose="sit", pet_activity="和主人挨着坐在客厅沙发一起看剧",
                  end_traces=[("living_room", "warm_mug", "茶几上没收的看剧饮料杯")]),
    "supper": dict(zone_id="kitchen", object_id="kitchen_island", duration_min=25, max_pets=2,
                   owner_pose="sit", pet_activity="和主人在中岛一起吃热乎乎的宵夜",
                   end_traces=[("kitchen", "supper_bowls", "中岛留着两副没洗的宵夜碗筷")]),
    "game": dict(zone_id="bedroom:owner", object_id="owner_pc", duration_min=40, max_pets=2,
                 owner_pose="computer", pet_activity="在主人电脑旁窝着围观打游戏加油",
                 end_traces=[("bedroom:owner", "warm_mug", "电脑桌旁留着温热饮料杯")]),
}


def read_meta(db, key):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    try:
        value = json.loads(row[0]) if row else {}
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def _save(db, data):
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
               (KEY, json.dumps(data, ensure_ascii=False)))


def available(state):
    return (state.get("is_home") and state.get("door_state") not in ("sleeping", "dnd")
            and not state.get("busy"))


def _finish(data, now):
    active = data.pop("active", None)
    if not active:
        return dict(ended_session=None, end_traces=[])
    data["revision"] += 1
    ended_at = min(now, datetime.fromisoformat(active["expires_at"]))
    traces = SESSION_SPECS[active["session_type"]]["end_traces"]
    return dict(ended_session=dict(active, ended_at=ended_at.isoformat()),
                end_traces=traces if ended_at + TRACE_LIFETIME > now else [])


def start_session(db, *, session_type, participants=None, idempotency_key="", now, members, states):
    if not isinstance(session_type, str) or session_type not in SESSION_SPECS:
        raise ValueError("Unknown session type")
    if participants is not None and (not isinstance(participants, (list, tuple))
                                     or not all(isinstance(c, str) for c in participants)):
        raise ValueError("Invalid participants")
    if not isinstance(idempotency_key, str) or len(idempotency_key) > 256:
        raise ValueError("Invalid idempotency key")
    data = read_meta(db, KEY)
    keys = data.get("keys", {})
    if idempotency_key and idempotency_key in keys:
        active = data.get("active")
        if (active and active["id"] == keys[idempotency_key]
                and datetime.fromisoformat(active["expires_at"]) > now):
            return dict(session=active, replayed=True, ended_session=None, end_traces=[])
        return dict(session=None, replayed=True, stale=True, ended_session=None, end_traces=[])
    spec = SESSION_SPECS[session_type]
    pets = sorted(c for c in set(members if participants is None else participants) if c != "owner" and c in members
                  and available(states.get(c, {})))[:spec["max_pets"]]
    if not pets:
        raise ValueError("当前没有可参与共处的在家伙伴")
    result = _finish(data, now)
    data["revision"] = data.get("revision", 0) + 1
    session = dict(id=uuid4().hex, session_type=session_type, participants=["owner", *pets],
                   revision=data["revision"], started_at=now.isoformat(),
                   expires_at=(now + timedelta(minutes=spec["duration_min"])).isoformat(),
                   **{k: spec[k] for k in ("zone_id", "object_id", "owner_pose", "pet_activity")})
    data["active"] = session
    if idempotency_key:
        keys[idempotency_key] = session["id"]
        data["keys"] = dict(list(keys.items())[-64:])
    _save(db, data)
    return dict(result, session=session, replayed=False)


def end_session(db, session_id="", *, now):
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("Missing session_id")
    data = read_meta(db, KEY)
    if session_id != data.get("active", {}).get("id"):
        return dict(ended_session=None, end_traces=[])
    result = _finish(data, now)
    if result["ended_session"]:
        _save(db, data)
    return result


def get_active_session(db, *, now, states):
    data = read_meta(db, KEY)
    active = data.get("active")
    traces, expired_at = [], None
    if active:
        if datetime.fromisoformat(active["expires_at"]) <= now:
            expired_at = datetime.fromisoformat(active["expires_at"])
            traces = _finish(data, now)["end_traces"]
            active = None
            _save(db, data)
        else:
            seats = [c for c in active["participants"] if c == "owner" or available(states.get(c, {}))]
            if seats != active["participants"]:
                data["revision"] += 1
                active.update(participants=seats, revision=data["revision"])
                _save(db, data)
    return dict(active_session=active, expired_traces=traces, expired_at=expired_at, revision=data.get("revision", 0))


def overlay_session(states, session):
    if session:
        zone = session["zone_id"]
        for cid in session["participants"]:
            if cid != "owner" and available(states.get(cid, {})):
                states[cid].update(zone_id=zone, activity=session["pet_activity"],
                                   scope="private" if zone.startswith("bedroom:") else "public")
    return states
