"""Post-commit, at-most-once local digital life events. Never import message text."""
import hashlib
import json
import time
from threading import Thread, Lock, current_thread

from urllib.parse import urlencode
from . import invites, video_feedback
from .models import now_in_tz

_workers_lock = Lock()

EVENTS={
    "drawing":("灵感画室","在画室完成了一幅画，很有成就感。","valence"),
    "open_read":("开放阅读","在网上读到一篇有意思的文章，收获了新灵感。","valence"),
    "creator":("创作工坊","独立完成了一部创作作品，期待主人的审片。","valence"),
    "focus_companion":("专注陪伴","陪主人完成了一段专注时光。","calmness"),
    "game_companion":("游戏陪伴","陪主人度过了一段游戏时光。","valence"),
    "reading":("自主阅读","读到喜欢的题材，想继续探索同类作品。","valence"),
    "listening":("音乐同听","空闲时一起听了音乐，收到了一次喜欢的反馈。","valence"),
    "revision":("专栏改稿","完成了一次专栏改稿，练习有了成果。","valence"),
    "review":("读到点评","读到了伙伴对自己作品的点评，停下来想了想。","calmness"),
    "circle":("小群交流","和几位伙伴一起聊了一个话题。","valence"),
    "idle_couse":("闲置借电脑","空闲时借用电脑在沙盒活动区玩了一会儿，留下了小便条。","valence"),
}
KEY="city:echo:v1:"
# Keep the latest diagnostic per kind for the panel, outside the daily quota.
_SKIPPED = {"情绪接口未就绪", "情绪中枢关闭", "角色未匹配", "已取消"}


def read(db,cid):
    row=db.execute("SELECT value FROM meta WHERE key=?",(KEY+cid,)).fetchone()
    return json.loads(row[0]) if row else {}


def save(db,cid,data):
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",(KEY+cid,json.dumps(data)))


def panel(db,cid,state,day):
    ledger=read(db,cid)
    rows=ledger.get("rows",[]) if ledger.get("day")==day else []
    today, skipped = [], []
    for r in rows:
        group = skipped if r["status"] in _SKIPPED else today
        group.append(dict(label=EVENTS[r["kind"]][0],status=r["status"]))
    return dict(enabled=state.get("digital_echo",True) is True,
                today=today, used=len(today), skipped=skipped)


def eligible(state,kind):
    if not state.get("enabled") or state.get("digital_echo",True) is not True:
        return False
    if kind in ("listening","reading","focus_companion","game_companion","drawing","open_read","creator","idle_couse"):
        return True
    if kind=="circle":
        return bool(state.get("group_epoch") and state.get("auto_mail"))
    if kind=="review":
        return bool(state.get("work_share") and state.get("auto_mail"))
    return kind=="revision" and bool(state.get("writing_scope"))


def reserve(db,cid,state,kind,source,now):
    if not source or not eligible(state,kind):
        return
    day=now.date().isoformat()
    ledger=read(db,cid)
    if ledger.get("day","")>day:
        return
    if ledger.get("day")!=day:
        ledger=dict(day=day,rows=[],seen=ledger.get("seen",[]))
    rows=[r for r in ledger["rows"] if r["status"] not in _SKIPPED]
    token=hashlib.sha256(json.dumps([cid,kind,source]).encode()).hexdigest()
    if len(rows)>=2 or token in ledger["seen"] or any(r["kind"]==kind for r in rows):
        return
    ledger["rows"] = [r for r in ledger["rows"] if r["kind"] != kind]
    ledger["rows"].append(dict(kind=kind,id=token,status="待确认"))
    ledger["seen"]=(ledger["seen"]+[token])[-32:]
    save(db,cid,ledger)
    return cid,kind,token,day


def _stopped(engine):
    host = getattr(engine, "_digital_host", engine)
    return any(getattr(item, "_shutdown_event", None) and item._shutdown_event.is_set()
               for item in (engine, host))


def shutdown(engine, timeout=3.0):
    # Delivery uses bounded HTTP. Late responses must never commit.
    engine._shutdown_event.set()
    deadline = time.monotonic() + timeout
    with _workers_lock:
        workers = tuple(getattr(engine, "_echo_workers", ()))
    for worker in workers:
        if worker is not current_thread():
            worker.join(max(0, deadline - time.monotonic()))


def emit(engine, cid, kind, source, now=None):
    """Reserve after the business commit, then keep local HTTP off the caller."""
    try:
        host = getattr(engine, "_digital_host", engine)
        now = now or now_in_tz(host.tz_name)
        with host._mutation_thread_lock, host.storage._connect(immediate=True) as db:
            if _stopped(engine):
                return
            job = reserve(db, cid, invites.load(db, cid), kind, source, now)
        if job and not _stopped(engine):
            with _workers_lock:
                if _stopped(engine):
                    return
                worker = Thread(target=_deliver_quietly, args=(engine, job), daemon=True)
                worker.start()
                if not hasattr(host, "_echo_workers"):
                    host._echo_workers = set()
                host._echo_workers.add(worker)
    except Exception:
        pass


def _deliver_quietly(engine, job):
    try:
        deliver(engine, job)
    except Exception:
        pass
    finally:
        with _workers_lock:
            host = getattr(engine, "_digital_host", engine)
            getattr(host, "_echo_workers", set()).discard(current_thread())


def group(db,now):
    from . import pocket
    thread=pocket._load(db).get("circle",{})
    if thread.get("day")!=str(now.date()):
        return []
    senders=list(dict.fromkeys(r["sender"] for r in thread["rows"]))
    if len(senders)<3:
        return []
    jobs=[]
    # The third distinct speaker makes this a group conversation. Later
    # arrivals only trigger for themselves; consent changes cannot replay it.
    if len(senders)>3 or len(thread["rows"])>3:
        latest=thread["rows"][-1]["sender"]
        if any(r["sender"]==latest for r in thread["rows"][:-1]):
            return []
        senders=[latest]
    for cid in senders:
        state=invites.load(db,cid)
        if state.get("group_epoch")==thread["roster"].get(cid):
            job=reserve(db,cid,state,"circle",thread["rows"][0]["id"],now)
            if job:
                jobs.append(job)
    return jobs


def deliver(engine,job):
    if _stopped(engine):
        return
    cid,kind,token,day=job[:4]
    host=getattr(engine,"_digital_host",engine)
    view = host if cid == getattr(host, "social_cid", None) else getattr(host, "_local_peer_views", {}).get(cid)
    base=getattr(view,"emotion_engine_url","")
    status="情绪接口未就绪"
    try:
        if getattr(view,"social_cid","")==cid and base:
            suffix="?"+urlencode(dict(character_id=cid))
            hint=video_feedback._local(base,"/mood_prompt_hint"+suffix)
            if hint.get("enabled") is not True:
                status="情绪中枢关闭"
            elif hint.get("character_id",cid)!=cid:
                status="角色未匹配"
            elif not eligible(host.storage.get_setting("digital:v1:"+cid,{}),kind):
                status="已取消"
            else:
                if kind in ("focus_companion","game_companion"):
                    from .app_presence import authorized
                    if not authorized(engine,job):
                        status="已取消"
                        raise ValueError("revoked")
                _,reason,axis=EVENTS[kind]
                direction='up'
                if kind=='reading' and len(job)==7:
                    from . import reading_review
                    if not reading_review.valid(engine,cid,job[4],job[5]):
                        status='已取消'
                        raise ValueError('revoked')
                    _,reason,axis,direction=reading_review.FEELINGS[job[6]]
                elif kind=='reading':
                    from .book_reactions import still_allowed
                    from . import phone_autonomy
                    with host.storage._connect() as db:
                        active=phone_autonomy.view(db,cid)['novel_auto']
                    if not active or not still_allowed(host.storage,cid,job[4]):
                        status='已取消'
                        raise ValueError('consent revoked')
                if kind=='listening' and len(job)==7:
                    from .listening_choices import feedback
                    prefs=host.storage.get_setting('listen:v1:'+cid,{})
                    if not (prefs.get('echo') and prefs.get('independent') and (cid==job[6] or prefs.get('join'))):
                        status='已取消'
                        raise ValueError('consent revoked')
                    reason,axis,direction=feedback(job[4],job[5])
                if kind=='listening' and len(job)==5:
                    reason={'varied':'一起听歌时，播放器输出强弱有明显变化，收到了喜欢的反馈。',
                            'steady':'一起听歌时，播放器输出强弱较平稳，收到了喜欢的反馈。',
                            'signal':'同听时检测到播放器有声音，收到了喜欢的反馈。'}.get(job[4],reason)
                if _stopped(engine):
                    return
                status="未确认，不重试"
                result=video_feedback._local(base,"/actions/life_event"+suffix,
                    dict(character_id=cid,event_type="digital_"+kind,reason=reason,memory_note=reason,
                         deltas=[dict(axis=axis,dir=direction,tier="low")]))
                if result.get("character_id")==cid and result.get("enabled") is True:
                    status="已接收"
    except Exception:
        pass
    try:
        if _stopped(engine):
            return
        with host._mutation_thread_lock,host.storage._connect(immediate=True) as db:
            if _stopped(engine):
                return
            ledger=read(db,cid)
            if ledger.get("day") == day:
                row = next((r for r in ledger["rows"] if r["id"] == token), None)
                if not row or row["status"] != "待确认":
                    return status
                row["status"] = status
            if status in _SKIPPED:
                ledger["seen"] = [t for t in ledger.get("seen", []) if t != token]
            save(db,cid,ledger)
    except Exception:
        pass
    return status
