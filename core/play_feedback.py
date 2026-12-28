"""Post-commit table feedback. Only template keys and opaque identifiers enter jobs."""
import json
from datetime import date
from threading import Thread
from urllib.parse import urlencode

from . import mind_link, tavern, trpg, video_feedback

KEY = "play_echo:v1:"
JOY = ("valence", "up")
CALM = ("calmness", "up")
EVENTS = {
    "group": ("digital_tavern", "在迷你酒馆和大家玩了一局角色扮演，聊得很开心。", [JOY]),
    "solo": ("digital_tavern", "一个人在迷你酒馆放松演了一小段故事。", [CALM]),
    "chapter": ("digital_trpg_chapter", "和同伴推进了一章长线跑团战役，留下了新的冒险记忆。", [JOY]),
    "highlight": ("digital_trpg_highlight", "在跑团桌打出高光表现，冒险格外尽兴。", [JOY, ("energy", "up")]),
    "fumble": ("digital_trpg_fumble", "在跑团桌经历了惊险又好笑的大翻车，心里还有点扑通跳。",
               [("calmness", "down"), JOY]),
    "normal": ("digital_trpg", "完成了一场跑团冒险，收获了不错的结团战报。", [JOY, CALM]),
}


def _read(conn, cid):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (KEY + cid,)).fetchone()
    return json.loads(row[0]) if row else {}


def _save(conn, cid, ledger):
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                 (KEY + cid, json.dumps(ledger, ensure_ascii=False)))


def recent_status(conn, app, day=""):
    day = day or date.today().isoformat()
    result = []
    for key, value in conn.execute("SELECT key,value FROM meta WHERE key GLOB ?", (KEY + "*",)):
        rows = json.loads(value).get(app, {})
        result.extend(dict(character_id=key[len(KEY):], status=row["status"])
                      for row in rows.values() if row["day"] == day)
    return result


def reserve(conn, cid, app, source_id, kind, day):
    # Keep source IDs across day boundaries, including ambiguous timeouts.
    ledger = _read(conn, cid)
    rows = ledger.setdefault(app, {})
    if source_id in rows or sum(r["day"] == day for r in rows.values()) >= 2:
        return
    rows[source_id] = dict(day=day, status="待确认")
    _save(conn, cid, ledger)
    return cid, app, source_id, kind


def _send(host, cid, app, kind):
    view = getattr(host, "_local_peer_views", {}).get(cid, host)
    base = getattr(view, "emotion_engine_url", "")
    status = "情绪接口未就绪"
    if not base or getattr(view, "social_cid", "") != cid:
        return status
    suffix = "?" + urlencode({"character_id": cid})
    try:
        hint = video_feedback._local(base, "/mood_prompt_hint" + suffix)
        if hint.get("enabled") is not True:
            return "情绪中枢关闭"
        if hint.get("character_id") != cid:
            return status
        settings = (tavern if app == "tavern" else trpg).get_settings(host.storage)
        if settings["emotion_link"] is not True:
            return "情绪中枢关闭"
        event, reason, axes = EVENTS[kind]
        body = dict(character_id=cid, event_type=event, reason=reason, memory_note=reason,
                    deltas=[dict(axis=axis, dir=direction, tier="low") for axis, direction in axes])
        status = "未确认，不重试"
        reply = video_feedback._local(base, "/actions/life_event" + suffix, body)
        if reply.get("enabled") is True and reply.get("character_id") == cid:
            return "已接收"
    except Exception:
        pass
    return status


def deliver(engine, jobs):
    for cid, app, source, kind in jobs:
        try:
            status = _send(engine, cid, app, kind)
            with engine.storage._connect(immediate=True) as conn:
                ledger = _read(conn, cid)
                ledger[app][source]["status"] = status
                _save(conn, cid, ledger)
        except Exception:
            # Even if the receipt cannot be saved, never replay a reserved event.
            continue


def _after_unlock(host, jobs):
    # Autonomous play may still hold the outer scheduler lock.
    with host._mutation_thread_lock:
        pass
    deliver(host, jobs)


def _emit(engine, app, source, events):
    host = getattr(engine, "_digital_host", engine)
    jobs = []
    with host.storage._connect(immediate=True) as conn:
        settings = tavern._settings(conn) if app == "tavern" else trpg.get_settings(conn)
        if settings["emotion_link"] is not True:
            return
        day = host.storage._now()[:10]
        for cid, kind in events.items():
            if cid and cid not in ("owner", "ai"):
                job = reserve(conn, cid, app, source, kind, day)
                if job:
                    jobs.append(job)
    if jobs:
        Thread(target=_after_unlock, args=(host, jobs), daemon=True, name="play-feedback").start()


def _deliver_mind(host, bridge, events, card_id):
    try:
        with host._mutation_thread_lock:
            pass
        for event in events:
            cid = event["cid"]
            if host.mind_bridge is not bridge or host.social_cid != cid:
                return
            with host.storage._connect(immediate=True) as conn:
                settings = (tavern._settings(conn) if event["kind"].startswith("tavern_")
                            else trpg.get_settings(conn))
                if settings["emotion_link"] is not True:
                    return
                if event["kind"] == "tavern_first_card" and (
                        not card_id or tavern._read(conn, "first_card:" + cid, None) != card_id):
                    return
                # Independent of the two daily emotion slots. Claim before calling out.
                if not conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES (?, '1')",
                                    ("play_mind:v1:" + event["event_id"],)).rowcount:
                    continue
            try:
                bridge.record_play_milestone(**event)
            except Exception:
                continue
    except Exception:
        pass


def _emit_mind(engine, source, milestones, *, card_id=None):
    try:
        # Peer views are shallow copies and may inherit another pet's bridge.
        host = getattr(engine, "_digital_host", engine)
        bridge = getattr(host, "mind_bridge", None)
        if not callable(getattr(bridge, "record_play_milestone", None)):
            return
        cid = host.social_cid
        if not cid or cid in ("ai", "owner", "npc"):
            return
        if "tavern_multiplayer" in milestones:
            companions = milestones["tavern_multiplayer"] - {cid, "ai", "npc"}
            known = {"owner", *tavern._STORIES, *getattr(host, "social_peers", ()),
                     *getattr(host, "_local_peer_views", {})}
            if companions.isdisjoint(known):
                return
        events = [mind_link.play_event(cid, kind, source)
                  for kind, players in milestones.items() if cid in players]
        if events:
            Thread(target=_deliver_mind, args=(host, bridge, events, card_id),
                   daemon=True, name="play-mind").start()
    except Exception:
        pass


def emit_tavern_card(engine, cid, card_id):
    _emit_mind(engine, "first", {"tavern_first_card": {cid}}, card_id=card_id)


def emit_tavern_session(engine, session):
    if session.get("status") == "finished":
        players = set(session["participants"])
        kind = "group" if len(players) > 1 else "solo"
        if kind == "group" and session.get("round_count", 1) > 0:
            _emit_mind(engine, session["session_id"], {"tavern_multiplayer": players})
        _emit(engine, "tavern", session["session_id"], dict.fromkeys(players, kind))


def emit_trpg_event(engine, session, *, chapter_archived=False):
    if not chapter_archived and session.get("status") != "finished":
        return
    players = set(session["participants"])
    if session.get("kp_mode") == "pet":
        players.add(session["kp_id"])
    source = session["session_id"]
    if chapter_archived:
        source += ":chapter:" + str(session["chapters"][-1]["chapter"])
        if session.get("campaign_mode") == "campaign":
            _emit_mind(engine, source, {"trpg_campaign_milestone": players})
        _emit(engine, "trpg", source, dict.fromkeys(players, "chapter"))
        return

    highlights = {(session.get("report") or {}).get("mvp_id")}
    fumbles = set()
    for check in session.get("audit_log", []):
        if check["grade"] == "crit_success":
            highlights.add(check["player_id"])
        elif check["grade"] == "crit_fail":
            fumbles.add(check["player_id"])
    if session.get("round_count", 1) > 0:
        milestones = {"trpg_highlight": players & highlights, "trpg_fumble": players & fumbles}
        if session.get("campaign_mode") == "campaign":
            milestones["trpg_campaign_milestone"] = players
        _emit_mind(engine, source, milestones)
    if session.get("ruleset") == "coc":
        for cid, card in session.get("sheets", {}).items():
            if card["san"] < card["max_san"] * 0.7:
                fumbles.add(cid)
    events = {cid: "highlight" if cid in highlights else "fumble" if cid in fumbles else "normal"
              for cid in players}
    _emit(engine, "trpg", source, events)
