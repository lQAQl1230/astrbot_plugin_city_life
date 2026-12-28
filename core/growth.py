"""Evidence-backed practice history. Call writers inside the caller's transaction."""
import hashlib
import json
import uuid
import unicodedata
from . import events
from datetime import datetime


def _load(db, cid):
    row = db.execute("SELECT value FROM meta WHERE key=?", ("growth:v1:"+cid,)).fetchone()
    return json.loads(row[0]) if row else dict(entries=[], pending_obstacle=None)


def _save(db, cid, state):
    state["entries"] = list({row["id"]: row for row in state["entries"]}.values())[-20:]
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
               ("growth:v1:"+cid, json.dumps(state, ensure_ascii=False)))


def _id(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]


def _entry(key, at, day, kind, track, blocker, next_try, status, proof=None):
    return dict(id=key, at=at, day=day, kind=kind, track=track, blocker=blocker,
                next_try=next_try, verified=status in ("verified_change", "breakthrough_ok"),
                status=status, proof=proof)


def _compact(text):
    if not isinstance(text, str):
        return ""
    return "".join(c for c in text if not c.isspace() and unicodedata.category(c) != "Cf")


def valid_revision(row):
    original, revision = row.get("original"), row.get("revision")
    old, new = _compact(original), _compact(revision)
    if not old or not new or old == new:
        return False
    if "evidence" in row and (not _compact(row["evidence"]) or row["evidence"] not in original):
        return False
    if row.get("ai") or row.get("ai_edit") or any(k in row for k in ("before", "after", "evidence")):
        before, after = row.get("before"), row.get("after")
        return (bool(_compact(before) and _compact(after))
                and before in original and after in revision
                and _compact(before) not in new and _compact(after) not in old)
    return True


def _draft_key(row):
    return _id("column_draft", *(row.get(k) for k in ("day", "title", "original", "scene", "topic")))


def _available(state, day):
    window = state.get("event_window")
    if not window:
        return True
    if day > window[1]:
        _clear(state)
        return False
    return window[0] <= day <= window[1]


def sync_column(db, cid, old_log, new_log, now_iso=""):
    pending = new_log.get("pending")
    previous = old_log.get("entries", [])
    rows = [r for r in new_log.get("entries", []) if r.get("edited") and r not in previous]
    if not rows and (not pending or pending == old_log.get("pending")):
        return
    state = _load(db, cid)
    entries = state["entries"]
    at = now_iso or new_log.get("saved") or new_log.get("day", "")
    dirty = False
    # The column permits one publication per day. Keep a watermark beyond the 20-row window.
    for row in sorted(rows, key=lambda r: r["edited"]):
        key = _draft_key(row)
        draft = next((r for r in entries if r["id"] == key), None)
        if (row["edited"] <= state.get("published", "") or (draft and draft["verified"])
                or any(r.get("draft_id") == key and r["verified"] for r in entries)):
            continue
        active = old_log.get("pending")
        if active and _draft_key(active) != key:
            continue
        valid = valid_revision(row)
        proof = {k: row.get(k, "") for k in ("title", "day", "edited", "skill", "before", "after",
                                             "evidence", "original", "revision")} if valid else None
        blocker = (draft or {}).get("blocker") or "对照原稿核验具体修改"
        next_try = row.get("rule") or new_log.get("method") or "换一个题材复用本次技法并保留对照"
        item = _entry(_id("column_revision", key, row["edited"]), at, row["edited"],
                      "column_revision", row.get("skill", "专栏"), blocker, next_try,
                      "verified_change" if valid else "no_change", proof)
        available = _available(state, row["edited"])
        entries.append(dict(item, draft_id=key, obstacle_id=(draft or {}).get("obstacle_id")))
        if valid and draft:
            draft.update(verified=True, status="verified_change", proof=proof)
            if available and state.get("obstacle_id") and draft.get("obstacle_id") == state["obstacle_id"]:
                events.apply_growth(db, cid, entries[-1], consumed=True)
                _clear(state)
        state["published"] = row["edited"]
        dirty = True
    if pending and pending != old_log.get("pending"):
        key = _draft_key(pending)
        if (pending.get("day", "") > state.get("published", "")
                and not any(r["id"] == key for r in entries)):
            obstacle = (state["pending_obstacle"] or {}) if _available(state, pending["day"]) else {}
            item = _entry(key, at, pending["day"], "column_draft", pending.get("skill", "专栏"),
                obstacle.get("blocker") or "原稿尚未完成下一稿对照",
                obstacle.get("next_try") or new_log.get("method") or pending.get("skill") or "下一稿改成具体细节",
                "pending_verification")
            entries.append(dict(item, obstacle_id=state.get("obstacle_id") if obstacle else None))
            events.apply_growth(db, cid, entries[-1])
            dirty = True
    if dirty:
        _save(db, cid, state)


def reset_column(db, cid):
    state = _load(db, cid)
    state.pop("published", None)
    state["entries"] = [r for r in state["entries"] if r["kind"] not in ("column_draft", "column_revision")]
    _save(db, cid, state)


def clear_all(db, cid):
    db.execute("DELETE FROM meta WHERE key=?", ("growth:v1:"+cid,))
    events.clear_all(db, cid)


def record_dream_practice(db, cid, state, hours, now_iso):
    log = _load(db, cid)
    obstacle = (log["pending_obstacle"] or {}) if _available(log, now_iso[:10]) else {}
    track = state.dream_info().name
    if obstacle:
        log["practice_track"] = [state.dream_track, track]
    log["entries"].append(dict(_entry(_id("practice", now_iso, track, state.dream_tier, state.effort, hours),
        now_iso, now_iso[:10], "dream_practice", track,
        obstacle.get("blocker") or f"第 {state.dream_tier} 级练习仅累计时数，成果待核验",
        obstacle.get("next_try") or f"围绕{track}选一个薄弱环节练习，保留下一次作品或挑战结果",
        "pending_verification"), obstacle_id=log.get("obstacle_id") if obstacle else None))
    _save(db, cid, log)
    events.apply_growth(db, cid, log["entries"][-1])


def record_breakthrough(db, cid, before_state, after_state, stake, success, now_iso):
    log = _load(db, cid)
    track = [after_state.dream_track, after_state.dream_info().name]
    obstacle = log["pending_obstacle"] if _available(log, now_iso[:10]) and log.get("practice_track") == track else None
    obstacle = obstacle or {}
    if (before_state.dream_track != after_state.dream_track
            or after_state.dream_tier != before_state.dream_tier + int(success)):
        raise ValueError("突破结果与赛道等级不符")
    proof = dict(tier_before=before_state.dream_tier, tier_after=after_state.dream_tier,
                 effort_spent=before_state.effort-after_state.effort, stake=stake) if success else None
    log["entries"].append(dict(_entry(_id("breakthrough", now_iso, track, before_state.dream_tier, stake, success, uuid.uuid4().hex),
        now_iso, now_iso[:10], "dream_breakthrough", after_state.dream_info().name,
        obstacle.get("blocker") or ("本次挑战完成" if success else "本次挑战未通过，成果仍待验证"),
        obstacle.get("next_try") or "复盘薄弱环节，针对性练习后再尝试",
        "breakthrough_ok" if success else "breakthrough_retry", proof), obstacle_id=log.get("obstacle_id") if obstacle else None))
    if success and obstacle:
        events.apply_growth(db, cid, log["entries"][-1], consumed=True)
        _clear(log)
    _save(db, cid, log)


def switch_track(db, cid):
    state = _load(db, cid)
    for entry in state["entries"]:
        if entry["kind"].startswith("dream_"):
            entry["archived"] = True
    switched = bool(state.get("practice_track"))
    if switched:
        events.supersede(db, cid, state.get("obstacle_id"))
        _clear(state)
    if switched or state["entries"]:
        _save(db, cid, state)
    db.execute("DELETE FROM meta WHERE key=?", ("practice_last:"+cid,))


def _clear(state):
    state["pending_obstacle"] = None
    state.pop("obstacle_id", None)
    state.pop("practice_track", None)
    state.pop("event_window", None)


def _required(value):
    if not _compact(value):
        raise ValueError("角色、来源、卡点与下次尝试须为非空文本")
    return value.strip()


def set_obstacle(db, cid, source, blocker, next_try, at="", *, event_window=None):
    cid = _required(cid)
    fields = dict(source=_required(source), blocker=_required(blocker), next_try=_required(next_try))
    if at != "":
        at = _required(at)
        datetime.fromisoformat(at)
    state = _load(db, cid)
    old = state["pending_obstacle"]
    if not event_window and old and all(old[k] == v for k, v in fields.items()) and (not at or at == old["at"]):
        return
    if old and not event_window:
        events.supersede(db, cid, state.get("obstacle_id"))
    _clear(state)
    if event_window:
        state["event_window"] = event_window
    state["obstacle_id"] = uuid.uuid4().hex
    state["pending_obstacle"] = dict(fields, at=at or datetime.now().astimezone().isoformat())
    _save(db, cid, state)
    if event_window:
        return state["obstacle_id"]


def clear_obstacle(db, cid):
    cid = _required(cid)
    state = _load(db, cid)
    if state["pending_obstacle"]:
        events.supersede(db, cid, state.get("obstacle_id"))
        _clear(state)
        _save(db, cid, state)


def view(db, cid, now=None):
    state = _load(db, cid)
    hidden = state.get("obstacle_id")
    if _available(state, str(now or datetime.now().date())[:10]):
        hidden = None
    else:
        _clear(state)
    entries = [r for r in state["entries"] if not r.get("archived")]
    verified = [r for r in entries if r["verified"] and r["kind"] != "column_draft"]
    current = state["pending_obstacle"] or (entries[-1] if entries else {})
    if hidden and current.get("obstacle_id") == hidden:
        current = {}
    return dict(current_blocker=current.get("blocker", ""), next_try=current.get("next_try", ""),
        verified_changes=len(verified), unverified_practices=sum(not r["verified"] for r in entries),
        pending_obstacle=state["pending_obstacle"], latest_proof=verified[-1]["proof"] if verified else None,
        entries=list(reversed(entries[-10:])), status_label=("已有真实修改或突破核验" if verified else
            "尚无下一稿改稿或突破核验，不虚构进步" if current else ""))

def record_lyric_revision(db, cid, title, changed_count, diffs, blocker="", next_try="", now_iso=""):
    if changed_count != len(diffs) or any(
            "".join(d["before"].split()) == "".join(d["after"].split()) for d in diffs):
        raise ValueError("invalid lyric evidence")
    log = _load(db, cid)
    at = now_iso or datetime.now().astimezone().isoformat()
    status = "verified_change" if changed_count > 0 else "no_change"
    proof = {"title": title, "changed_count": changed_count, "diffs": diffs} if changed_count > 0 else None
    entry = _entry(_id("lyric_revision", cid, title, at, diffs), at, at[:10], "lyric_revision", title,
                   blocker, next_try, status, proof)
    log["entries"].append(entry)
    _save(db, cid, log)
    return entry


def clear_lyric_revisions(db, cid):
    state = _load(db, cid)
    keep = [row for row in state["entries"] if row["kind"] != "lyric_revision"]
    if len(keep) != len(state["entries"]):
        state["entries"] = keep
        _save(db, cid, state)
