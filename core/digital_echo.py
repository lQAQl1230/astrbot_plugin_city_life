"""Post-commit, at-most-once local digital life events. Never import message text."""
import hashlib
import json
from urllib.parse import urlencode
from . import invites, video_feedback

EVENTS={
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
    cid,kind,token,day=job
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
                status="未确认，不重试"
                result=video_feedback._local(base,"/actions/life_event"+suffix,
                    dict(character_id=cid,event_type="digital_"+kind,reason=reason,memory_note=reason,
                         deltas=[dict(axis=axis,dir="up",tier="low")]))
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

