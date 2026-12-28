"""Post-commit, at-most-once local digital life events. Never import message text."""
import hashlib
import json
from urllib.parse import urlencode
from . import invites, video_feedback

EVENTS={
    "reading":("自主阅读","读到喜欢的题材，想继续探索同类作品。","valence"),
    "listening":("音乐同听","空闲时一起听了音乐，收到了一次喜欢的反馈。","valence"),
    "revision":("专栏改稿","完成了一次专栏改稿，练习有了成果。","valence"),
    "review":("读到点评","读到了伙伴对自己作品的点评，停下来想了想。","calmness"),
    "circle":("小群交流","和几位伙伴一起聊了一个话题。","valence"),
}
KEY="city:echo:v1:"


def read(db,cid):
    row=db.execute("SELECT value FROM meta WHERE key=?",(KEY+cid,)).fetchone()
    return json.loads(row[0]) if row else {}


def save(db,cid,data):
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",(KEY+cid,json.dumps(data)))


def panel(db,cid,state,day):
    ledger=read(db,cid)
    rows=ledger.get("rows",[]) if ledger.get("day")==day else []
    return dict(enabled=state.get("digital_echo",True) is True,
                today=[dict(label=EVENTS[r["kind"]][0],status=r["status"]) for r in rows])


def eligible(state,kind):
    if not state.get("enabled") or state.get("digital_echo",True) is not True:
        return False
    if kind in ("listening","reading"):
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
    rows=ledger["rows"]
    token=hashlib.sha256(json.dumps([cid,kind,source]).encode()).hexdigest()
    if len(rows)>=2 or token in ledger["seen"] or any(r["kind"]==kind for r in rows):
        return
    rows.append(dict(kind=kind,id=token,status="待确认"))
    ledger["seen"]=(ledger["seen"]+[token])[-32:]
    save(db,cid,ledger)
    return cid,kind,token,day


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
    cid,kind,token,day=job[:4]
    host=getattr(engine,"_digital_host",engine)
    view=getattr(host,"_local_peer_views",{}).get(cid,host)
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
                status="未确认，不重试" 
                result=video_feedback._local(base,"/actions/life_event"+suffix,
                    dict(character_id=cid,event_type="digital_"+kind,reason=reason,memory_note=reason,
                         deltas=[dict(axis=axis,dir=direction,tier="low")]))
                if result.get("character_id")==cid and result.get("enabled") is True:
                    status="已接收"
    except Exception:
        pass
    try:
        with host._mutation_thread_lock,host.storage._connect(immediate=True) as db:
            ledger=read(db,cid)
            if ledger.get("day")==day:
                for row in ledger["rows"]:
                    if row["id"]==token:
                        row["status"]=status
                        save(db,cid,ledger)
    except Exception:
        pass
    return status
