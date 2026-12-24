"""Character-local listening state and lyric practice. No media fetching."""
import json
import threading
import uuid
from concurrent.futures import CancelledError
from copy import deepcopy

from . import growth, memo

_providers = {}
_render_lock = threading.Lock()


def view(db, cid):
    row = db.execute("SELECT value FROM meta WHERE key=?", ("music:v1:" + cid,)).fetchone()
    return json.loads(row[0]) if row else dict(tracks=[], songs=[], sessions=[])


def _save(db, cid, state):
    for key, limit in (("tracks", 40), ("songs", 30), ("sessions", 30)):
        state[key] = state[key][-limit:]
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
               ("music:v1:" + cid, json.dumps(state, ensure_ascii=False, allow_nan=False)))


def clear_all(db, cid):
    db.execute("DELETE FROM meta WHERE key=?", ("music:v1:" + cid,))
    growth.clear_lyric_revisions(db, cid)


def _find(rows, key):
    for row in rows:
        if row["id"] == key:
            return row
    raise ValueError("unknown music item")


def _seconds(value, limit=2**31-1):
    if type(value) not in (int, float) or not 0 <= value <= limit:
        raise ValueError("invalid playback time")
    return value


def _title(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 240:
        raise ValueError("invalid title")
    return value.strip()


def add_track(db, cid, title, artist="", source_kind="local", source_ref="", duration_sec=0, now_iso=""):
    if source_kind not in ("local", "public_domain", "bilibili"):
        raise ValueError("invalid source")
    state = view(db, cid)
    track = dict(id=uuid.uuid4().hex, title=_title(title), artist=artist,
                 source_kind=source_kind, source_ref=source_ref, duration_sec=_seconds(duration_sec),
                 position_sec=0, playing=False, created_at=now_iso)
    state["tracks"].append(track)
    _save(db, cid, state)
    return track


def update_playback(db, cid, track_id, position_sec=0, playing=False, now_iso=""):
    state = view(db, cid)
    track = _find(state["tracks"], track_id)
    if type(playing) is not bool:
        raise ValueError("invalid playing state")
    _seconds(position_sec, track["duration_sec"])
    if playing:
        for other in state["tracks"]:
            other["playing"] = False
    track.update(position_sec=position_sec, playing=playing and position_sec < track["duration_sec"],
                 updated_at=now_iso)
    _save(db, cid, state)
    return track


def save_inspiration(db, cid, track_id, quote, note="", now_iso=""):
    track = _find(view(db, cid)["tracks"], track_id)
    return memo.add_excerpt(db, cid, quote, "music", track["title"], ref=track_id, note=note, now_iso=now_iso)


def _lines(lines):
    if not isinstance(lines, list) or not 1 <= len(lines) <= 64:
        raise ValueError("invalid lyrics")
    if any(not isinstance(x, str) or not x.strip() or len(x) > 500 or len(x.splitlines()) != 1
           or x.endswith(("\n", "\r")) for x in lines):
        raise ValueError("invalid line")
    return [x.strip() for x in lines]


def create_song(db, cid, title, lines, style="", now_iso=""):
    state = view(db, cid)
    song = dict(id=uuid.uuid4().hex, title=_title(title), lines=_lines(lines),
                style=style, created_at=now_iso)
    state["songs"].append(song)
    _save(db, cid, state)
    return song


def revise_lyrics(db, cid, song_id, new_lines, blocker="", next_try="", now_iso=""):
    from itertools import zip_longest
    state = view(db, cid)
    song = _find(state["songs"], song_id)
    lines = _lines(new_lines)
    diffs = [dict(line_index=i, before=a, after=b)
             for i, (a, b) in enumerate(zip_longest(song["lines"], lines, fillvalue=""))
             if "".join(a.split()) != "".join(b.split())]
    entry = growth.record_lyric_revision(db, cid, song["title"], len(diffs), diffs, blocker, next_try, now_iso)
    song["lines"] = lines
    song["changed_count"] = len(diffs)
    _save(db, cid, state)
    return dict(changed_count=len(diffs), diffs=diffs, song=song,
                status=entry["status"], verified=entry["verified"])


def record_vocal_practice(db, cid, song_id, mode="spoken_tts", note="", range_hint="", now_iso=""):
    labels = {"spoken_tts": "念白试词 · 非真唱", "rehearsal": "练唱中 · 尚未出歌"}
    if mode not in labels:
        raise ValueError("invalid mode")
    state = view(db, cid)
    _find(state["songs"], song_id)
    session = dict(id=uuid.uuid4().hex, song_id=song_id, mode=mode, label=labels[mode],
                   is_real_singing=False, note=note, range_hint=range_hint, at=now_iso)
    state["sessions"].append(session)
    _save(db, cid, state)
    return session


def register_provider(name, fn):
    _providers[name] = fn


def clear_providers():
    _providers.clear()


def request_song_render(db, cid, song_id, provider_name="", voice_model="", now_iso="",
                        cancel_event=None, vram_busy_fn=None, provider_fn=None):
    song = song_for_render(db, cid, song_id)
    session = render_session(song, provider_name, voice_model, now_iso,
                             cancel_event, vram_busy_fn, provider_fn)
    save_render_session(db, cid, session)
    return session


def song_for_render(db, cid, song_id):
    state = view(db, cid)
    return _find(state["songs"], song_id)


def render_session(song, provider_name="", voice_model="", now_iso="",
                   cancel_event=None, vram_busy_fn=None, provider_fn=None):
    session = dict(id=uuid.uuid4().hex, song_id=song["id"], mode="rehearsal",
                   is_real_singing=False, at=now_iso, provider=provider_name)
    provider = provider_fn if provider_fn is not None else _providers.get(provider_name)

    def cancelled():
        return cancel_event is not None and cancel_event.is_set()

    try:
        if cancelled():
            session.update(status="cancelled")
        elif vram_busy_fn and vram_busy_fn():
            session.update(status="vram_busy")
        elif provider is None:
            session.update(status="provider_unconfigured")
        elif not _render_lock.acquire(blocking=False):
            session.update(status="vram_busy")
        else:
            try:
                out = provider(deepcopy(song), voice_model)
                if cancelled() or (isinstance(out, dict) and out.get("status") == "cancelled"):
                    session.update(status="cancelled")
                elif isinstance(out, dict) and out.get("status") in ("vram_busy", "provider_unconfigured", "timeout"):
                    session.update(status=out["status"])
                elif (not isinstance(out, dict) or out.get("status") not in (None, "rendered", "success")
                      or not all(isinstance(out.get(k), str) and out[k].strip()
                                 for k in ("audio_path", "model_name"))):
                    session.update(status="failed")
                else:
                    session.update(status="rendered", mode="sung", is_real_singing=True,
                                   audio_path=out["audio_path"], model_name=out["model_name"],
                                   voice_model=out.get("voice_model", voice_model))
                    if isinstance(out.get("audio_file"), str) and out["audio_file"].strip():
                        session["audio_file"] = out["audio_file"]
            finally:
                _render_lock.release()
    except CancelledError:
        session.update(status="cancelled")
    except Exception:
        session.update(status="cancelled" if cancelled() else "failed")
    return session


def save_render_session(db, cid, session):
    state = view(db, cid)
    _find(state["songs"], session["song_id"])
    state["sessions"].append(session)
    _save(db, cid, state)
