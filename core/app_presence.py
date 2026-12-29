"""Local presence. Only normalized sessions and quarter-hour totals reach SQLite."""
from datetime import datetime, timedelta
import json
import importlib.util
import sys
import re
import secrets
import time

from . import digital, digital_echo
from .app_registry import APPS
from .app_probe_win import probe_foreground

PREFIX = "presence:v1:"
CFG = PREFIX + "cfg"
DAY = PREFIX + "????-??-??"
LIMITS = dict(idle_timeout_min=(3,15), min_receipt_min=(5,60),
              quiet_start_hour=(0,23), quiet_end_hour=(0,23))


def config(engine):
    return dict(enabled=False, auto_peek=False, idle_timeout_min=5, quiet_start_hour=23, quiet_end_hour=7,
                apps=dict.fromkeys(APPS, False), emotion_link=False, min_receipt_min=15) | engine.storage.get_setting(CFG, {})


def _now(engine, now=None):
    return (now or datetime.fromisoformat(engine.storage._now())).replace(microsecond=0)


def _days(db, now, prune=False):
    first = PREFIX + str(now.date()-timedelta(days=6))
    if prune:
        db.execute("DELETE FROM meta WHERE key GLOB ? AND key<?", (DAY, first))
    return {k[len(PREFIX):]:json.loads(v) for k,v in db.execute(
        "SELECT key,value FROM meta WHERE key GLOB ? AND key BETWEEN ? AND ? ORDER BY key",
        (DAY, first, PREFIX+str(now.date())))}


def _day(days, now):
    key = str(now.date())
    if key not in days:
        days[key] = dict(day=key, buckets=[None]*96, sessions=[], manual=None)
    return days[key]


def _current(days):
    for day in reversed(days.values()):
        if day["sessions"] and not day["sessions"][-1]["ended_at"]:
            return day, day["sessions"][-1]
    return None, None


def _save(engine, db, day):
    engine.storage.set_setting(PREFIX+day["day"], day, transaction=db)


def _quiet(cfg, now):
    a, b = cfg["quiet_start_hour"], cfg["quiet_end_hour"]
    return a <= now.hour < b if a < b else now.hour >= a or now.hour < b


def _label(value):
    if not isinstance(value,str) or not re.fullmatch(r"[^/\\\x00-\x1f]{1,80}",value.strip()):
        raise ValueError("invalid label")
    if re.search(r"(?i)\.(?:docx?|xlsx?|pptx?|pdf|psd|kra|blend|py|js|txt|exe)$",value.strip()):
        raise ValueError("file label")
    return value.strip()


def _add(days, session, start, end):
    while start < end:
        cells = _day(days,start)["buckets"]
        i = start.hour*4 + start.minute//15
        boundary = start.replace(minute=start.minute//15*15, second=0)+timedelta(minutes=15)
        stop = min(boundary,end)
        sec = int((stop-start).total_seconds())
        session["active_sec"] += sec
        cell = cells[i]
        if not cell or cell["app_id"] != session["app_id"] or cell["category"] != session["category"]:
            cell = cells[i] = dict(category=session["category"],app_id=session["app_id"],
                                   sec=cell["sec"] if cell else 0)
        cell["sec"] = min(900,cell["sec"]+sec)
        start = stop


def _pets(engine, now):
    pets = []
    for p in engine.storage.list_profiles():
        peek_allowed = False
        try:
            prefs = engine.storage.get_setting("digital:v1:"+p.character_id,{})
            peek_allowed = prefs.get("enabled") is not False
            if prefs.get("task") or prefs.get("video_queue"):
                slot = None
            else:
                slot, _ = digital.window(engine,p.character_id,now)
        except Exception:
            slot = None
        pets.append(dict(cid=p.character_id,name=p.display_name,free=bool(slot),
                         peek_allowed=peek_allowed))
    return pets


def _role(cid, name):
    aliases = {"gpt": ("GPT", "龙娘"), "mang": ("芒",), "hajimi": ("哈基米",), "dafeiyu": ("大肥鱼",)}
    if cid in aliases:
        return cid
    return next((key for key, names in aliases.items() if any(n in name for n in names)), "")


def _peek_line(name, s, cid=""):
    # Never echo a free-form manual label into a partner's message.
    label = s["label"] if s["source"] == "auto" else ""
    scene = {
        "creative": f"你在用{label}创作呀" if label else "你在创作呀",
        "study": f"你在用{label}学习呀" if label else "你在专心学习呀",
        "game": f"来围观《{label}》" if label else "来围观这局游戏",
        "media": "你在看教程呀",
    }[s["category"]]
    game = s["category"] == "game"
    voices = {
        "dafeiyu": ("点开投屏探了个头", "这局稳了！" if game else "我潜水陪你。"),
        "hajimi": ("偷偷点开手机投屏瞄了一眼", "本喵给你加油！" if game else "本喵乖乖趴好，不打扰你～"),
        "gpt": ("打开手机投屏看了一眼", "我守着后方！" if game else "茶给你温着，慢慢来。"),
        "mang": ("点开投屏瞧了瞧", "等你的好消息！" if game else "我把手机调静音啦。"),
    }
    intro, ending = voices.get(_role(cid, name),
                         ("打开手机投屏瞄了一眼", "加油，我不打扰你～"))
    return f"{intro}，{scene}，{ending}"


def _maybe_peek(days, s, now, cfg, pets, silent):
    if (silent or not cfg["enabled"] or not cfg["auto_peek"] or s.get("peek")
            or s["active_sec"] < 180):
        return
    counts = {}
    for day in days.values():
        for session in day["sessions"]:
            peek = session.get("peek")
            if not peek:
                continue
            at = datetime.fromisoformat(peek["at"])
            if now - at < timedelta(minutes=45):
                return
            if at.date() == now.date():
                cid = peek["cid"]
                counts[cid] = counts.get(cid, 0) + 1
    preferred = {"game": ("dafeiyu", "hajimi"), "creative": ("gpt", "mang"),
                 "study": ("gpt", "mang")}.get(s["category"], ())
    eligible = (p for p in pets if p["free"] and p.get("peek_allowed", True)
                and counts.get(p["cid"], 0) < 2)
    pet = min(eligible, key=lambda p: (counts.get(p["cid"], 0),
              _role(p["cid"], p["name"]) not in preferred), default=None)
    if pet:
        s["peek"] = dict(cid=pet["cid"], name=pet["name"], at=now.isoformat(),
                         line=_peek_line(pet["name"], s, pet["cid"]))


def _finish(db, s, end, cfg, pets, silent):
    s["ended_at"] = end.isoformat()
    if silent or s["active_sec"] < cfg["min_receipt_min"]*60:
        return
    game = s["category"] == "game"
    preferred = ("dafeiyu","hajimi") if game else ("gpt","mang")
    free = [p for p in pets if p["free"]]
    pet = max(free, key=lambda p:_role(p["cid"], p["name"]) in preferred, default=None)
    minutes = s["active_sec"]//60
    line = f"游玩了 {minutes} 分钟" if game else f"专注了 {minutes} 分钟"
    s.update(receipt_sent=True, summary=line)
    if not pet:
        return
    cid = pet["cid"]
    endings = {"dafeiyu":"，伸个懒腰，歇会儿吧。","hajimi":"，我陪你放松一会儿。","gpt":"，辛苦啦，喝口水吧。","mang":"，先让眼睛休息一下吧。"}
    s.update(companion_cid=cid, summary=line+endings.get(_role(cid, pet["name"]),"，辛苦啦。"))
    if cfg["emotion_link"]:
        kind = "game_companion" if game else "focus_companion"
        job = digital_echo.reserve(db,cid,digital_echo.invites.load(db,cid),kind,s["id"],end)
        if job:
            return (*job,s["id"])


def authorized(engine, job):
    cfg = config(engine)
    if not cfg["enabled"] or not cfg["emotion_link"]:
        return False
    data = engine.storage.get_setting(PREFIX+job[3],{})
    return any(s["id"] == job[4] and s["companion_cid"] == job[0] and
               (s["source"] == "manual" or cfg["apps"].get(s["app_id"]))
               for s in data.get("sessions",[]))


def probe_once(engine):
    cfg = config(engine)
    return probe_foreground({k for k,v in cfg["apps"].items() if v and cfg["enabled"]})


def _runtime(engine):
    return vars(engine.storage).setdefault("_presence",{})


def _reset(engine):
    engine.storage._presence = {}


def update_config(engine, patch, now=None):
    now = _now(engine,now)
    with engine._mutation_thread_lock:
        cfg = config(engine)
        if not isinstance(patch,dict) or patch.keys()-cfg.keys():
            raise ValueError()
        for k,v in patch.items():
            if k == "apps":
                if not isinstance(v,dict) or v.keys()-APPS.keys() or any(type(b)!=bool for b in v.values()):
                    raise ValueError()
                cfg[k].update(v)
            elif k in LIMITS:
                if type(v)!=int or not LIMITS[k][0]<=v<=LIMITS[k][1]:
                    raise ValueError()
                cfg[k]=v
            elif type(v)==bool:
                cfg[k]=v
            else:
                raise ValueError()
        with engine.storage._connect(immediate=True) as db:
            days = _days(db,now,True)
            day,s = _current(days)
            if s and (not cfg["enabled"] or s["source"]=="auto" and not cfg["apps"][s["app_id"]]):
                s["ended_at"]=now.isoformat()
                day["manual"]=None
                _save(engine,db,day)
                _reset(engine)
            engine.storage.set_setting(CFG,cfg,transaction=db)
        if _runtime(engine).get("status")=="pending_hit":
            _reset(engine)
        return cfg


def _new(day, now, category, key, label):
    session = dict(id=secrets.token_hex(16), category=category, app_id=key, label=label,
                   started_at=now.isoformat(), ended_at=None, active_sec=0,
                   source="manual" if key=="manual" else "auto", companion_cid=None,
                   summary="", receipt_sent=False, peek=None)
    day["sessions"].append(session)
    return session


def manual_start(engine, category, label, duration_min=45, *, now=None):
    if category not in ("creative","study","game","media") or type(duration_min)!=int or not 15<=duration_min<=120:
        raise ValueError()
    label = _label(label)
    now = _now(engine,now)
    with engine._mutation_thread_lock, engine.storage._connect(immediate=True) as db:
        if not config(engine)["enabled"]:
            raise ValueError()
        days = _days(db,now,True)
        old,s = _current(days)
        if s:
            if old["manual"]:
                raise ValueError()
            s["ended_at"]=now.isoformat()
            _save(engine,db,old)
        day = _day(days,now)
        day["manual"]=dict(category=category,label=label,started_at=now.isoformat(),
                           expires_at=(now+timedelta(minutes=duration_min)).isoformat())
        _new(day,now,category,"manual",label)
        _save(engine,db,day)
        engine.storage._presence=dict(status="active",at=now)
        return day["manual"]


def manual_stop(engine, *, now=None, probe_fn=None):
    return tick(engine,now=now,probe_fn=probe_fn,stop=True)

def tick(engine, *, now=None, probe_fn=None, stop=False):
    before = _runtime(engine)
    cfg = config(engine)
    if not cfg["enabled"]:
        return {"status":"disabled"}
    sample = probe_fn() if probe_fn else probe_once(engine)
    now = _now(engine,now)
    hit = sample.get("active") if sample["available"] and not sample["locked"] else None
    key = hit and hit["app_id"]
    identity = None
    idle = False
    if key and cfg["apps"].get(key):
        app = APPS[key]
        game = app["category"]=="game"
        identity = (key, _label(hit["label"]) if game else app["name"])
        idle = not game and (sample.get("idle_sec") is None or sample["idle_sec"]>=cfg["idle_timeout_min"]*60)
    silent = (not sample["available"] or sample["locked"] or sample.get("fullscreen") is not False
              or _quiet(cfg,now))
    finish_silent = silent or bool(identity)

    # Defer roster reads until receipt or peek thresholds and cooldowns pass.
    def candidates():
        yield from _pets(engine, now)

    job = None
    runtime = dict(at=now,status="idle",available=sample["available"],fullscreen=sample.get("fullscreen",True),
                   locked=sample["locked"])
    with engine._mutation_thread_lock:
        if cfg!=config(engine) or before is not _runtime(engine):
            return {"status":"superseded"}
        with engine.storage._connect(immediate=True) as db:
            days = _days(db,now,True)
            old,s = _current(days)
            manual = old and old["manual"]
            if stop and not manual:
                return {"status":"idle"}
            last = before.get("at",now)
            gap = (now-last).total_seconds()
            if gap<0:
                return {"status":"superseded"}
            if manual:
                expiry = datetime.fromisoformat(manual["expires_at"])
                end = min(now,expiry)
                start = datetime.fromisoformat(s["started_at"])+timedelta(seconds=s["active_sec"])
                _add(days,s,start,end)
                if stop or now>=expiry:
                    old["manual"]=None
                    job = _finish(db,s,end,cfg,candidates(),finish_silent or _quiet(cfg,end) or now-expiry>timedelta(seconds=20))
                else:
                    runtime["status"]="active"
            else:
                if s and (identity!=(s["app_id"],s["label"]) or gap>20 or not before):
                    job = _finish(db,s,last,cfg,candidates(),finish_silent or gap>20 or not before or _quiet(cfg,last))
                    s = None
                if identity:
                    runtime["identity"]=identity
                    if idle:
                        runtime["status"]="paused_idle"
                    elif s:
                        if before.get("status")=="active":
                            _add(days,s,last,now)
                        runtime["status"]="active"
                    elif before.get("identity")==identity and before.get("status")=="pending_hit" and 0<gap<=20:
                        s = _new(_day(days,now),now,app["category"],*identity)
                        runtime["status"]="active"
                    else:
                        runtime["status"]="pending_hit"
                elif sample["locked"]:
                    runtime["status"]="locked"
                elif not sample["available"]:
                    runtime["status"]="unavailable"
            if runtime["status"] == "active":
                _maybe_peek(days, s, now, cfg, candidates(), silent)
            if old and s and not s["ended_at"] and s in old["sessions"] and old["day"]!=str(now.date()):
                today = _day(days,now)
                today["sessions"].append(old["sessions"].pop())
                today["manual"],old["manual"]=old["manual"],None
            for day in days.values():
                if day is old or (day["day"]==str(now.date()) and (s or manual)):
                    _save(engine,db,day)
        engine.storage._presence=runtime
    if job and authorized(engine,job) and digital_echo.eligible(engine.storage.get_setting("digital:v1:"+job[0],{}),job[1]):
        digital_echo.deliver(engine,job)
    return {"status":runtime["status"]}


def _live_session(day, s, run, now):
    if not s or s.get("ended_at"):
        return None
    if day["manual"]:
        if now.timestamp() >= datetime.fromisoformat(day["manual"]["expires_at"]).timestamp():
            return None
    elif (run.get("status") != "active" or not run.get("at")
          or not 0 <= now.timestamp() - run["at"].timestamp() <= 20):
        return None
    category, label = s["category"], s["label"]
    activity = {
        "game": f"正在玩《{label}》",
        "creative": f"正在用{label}创作",
        "study": "正在专注学习" if s["app_id"] == "manual" else f"正在用{label}学习",
        "media": "正在看教程",
    }[category]
    return dict(active=True, app_id=s["app_id"], label=label, category=category,
                activity=activity, mood="放松" if category in ("game", "media") else "专注",
                active_sec=int(s.get("active_sec") or 0), started_at=s["started_at"],
                manual=bool(day["manual"]), peek=s.get("peek"))


def presence_owner_live(engine, now) -> dict | None:
    if not config(engine)["enabled"]:
        return None
    with engine.storage._connect() as db:
        day, session = _current(_days(db, now))
    return _live_session(day, session, vars(engine.storage).get("_presence", {}), now)


def presence_owner_hint(engine, now):
    live = presence_owner_live(engine, now)
    return live["activity"] if live else ""


def request_audit_token(engine):
    with engine._mutation_thread_lock:
        token = secrets.token_urlsafe(24)
        engine._presence_nonce = token,time.monotonic()+60
        return token


def export_privacy_audit(engine, token):
    with engine._mutation_thread_lock:
        expected,expires = getattr(engine,"_presence_nonce",("",0))
        if time.monotonic()>=expires or not isinstance(token,str) or not token.isascii() or not secrets.compare_digest(token,expected):
            raise ValueError()
        engine._presence_nonce=("",0)
        with engine.storage._connect() as db:
            return {k:json.loads(v) for k,v in db.execute("SELECT key,value FROM meta WHERE key GLOB ?",(PREFIX+"*",))}


def clear_all_data(engine):
    with engine._mutation_thread_lock,engine.storage._connect(immediate=True) as db:
        db.execute("DELETE FROM meta WHERE key GLOB ?",(DAY,))
        _reset(engine)
        engine._presence_nonce=("",0)
    return {"cleared":True}


def _music_overlay(listening, today, now):
    """Project the existing live lease onto the response only. Never pulse or persist it."""
    if listening is None or not listening.lock.acquire(blocking=False):
        return False
    try:
        room = listening.lease
        if not room:
            return False
        seconds = int(max(room.get("seconds",{}).values(),default=0))
    finally:
        listening.lock.release()
    end = now
    start = max(now-timedelta(seconds=seconds),now.replace(hour=0,minute=0,second=0))
    while start < end:
        i = start.hour*4+start.minute//15
        stop = min(end,start.replace(minute=start.minute//15*15,second=0)+timedelta(minutes=15))
        if not today["buckets"][i]:
            today["buckets"][i]=dict(category="music",app_id="music",sec=int((stop-start).total_seconds()))
        start = stop
    return seconds>0


def state(engine, now=None, *, listening=None):
    now = _now(engine,now)
    cfg = config(engine)
    run = _runtime(engine)
    with engine.storage._connect() as db:
        days = _days(db,now)
        today = _day(days,now)
        day,current = _current(days)
        receipts = [s for d in days.values() for s in d["sessions"] if s["receipt_sent"]][::-1]
        # A session can migrate to a later day after midnight.
        first = str(now.date() - timedelta(days=6))
        peeks = [dict(s["peek"], label=s["label"], category=s["category"])
                 for d in reversed(days.values()) for s in reversed(d["sessions"])
                 if s.get("peek") and s["peek"]["at"][:10] >= first]
        counts = dict(listening=0,reading=0,music=0)
        for (raw,) in db.execute("SELECT value FROM meta WHERE key GLOB 'phone_auto:v1:*'"):
            activity=json.loads(raw)
            if activity.get("daily_day")==today["day"]:
                counts["reading"]+=activity.get("novel_today",0)
                counts["music"]+=activity.get("music_today",0)
        for (raw,) in db.execute("SELECT value FROM meta WHERE key GLOB 'city:echo:v1:*'"):
            data=json.loads(raw)
            if data.get("day")==today["day"]:
                counts["listening"]+=sum(r["kind"]=="listening" for r in data["rows"])
        for (raw,) in db.execute("SELECT value FROM meta WHERE key GLOB 'digital:v1:*'"):
            counts["reading"]+=sum(datetime.fromtimestamp(t,now.tzinfo).date()==now.date()
                                   for _,t in json.loads(raw).get("recent",[]))
    counts["live"] = _music_overlay(listening,today,now)
    pets = _pets(engine,now)
    for p in pets:
        p["count"]=sum(s["companion_cid"]==p["cid"] for s in receipts)
    return dict(config=cfg,registry=list(APPS.values()),available=run.get("available",sys.platform=="win32" and importlib.util.find_spec("psutil") is not None),
                status=run.get("status","idle") if cfg["enabled"] else "disabled",
                presence_live=_live_session(day, current, run, now) if cfg["enabled"] else None,
                fullscreen=run.get("fullscreen"),locked=run.get("locked"),current=current,peeks=peeks,
                manual=day and day["manual"],buckets=today["buckets"],receipts=receipts,pets=pets,counts=counts)


def action(engine, data):
    op=data["action"]
    if op=="update_config":
        return update_config(engine,data["config"])
    if op=="manual_start":
        return manual_start(engine,data["category"],data["label"],data.get("duration_min",45))
    if op=="export_audit_request":
        return dict(token=request_audit_token(engine))
    if op=="export_audit_confirm":
        return export_privacy_audit(engine,data["token"])
    return {"clear_data":clear_all_data,"manual_stop":manual_stop,"tick":tick}[op](engine)


def poll(engine, stopped):
    try:
        from astrbot.api import logger
    except ImportError:
        logger = None
    while not stopped.wait(12):
        try:
            if config(engine)["enabled"]:
                tick(engine)
        except Exception:
            if logger:
                logger.warning("应用陪伴采样暂不可用")

