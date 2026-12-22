"""Local, per-profile video archive. No independent network or model activity."""
from .video import canonical

ACTIONS=('film_source','film_learning',"journal_on","journal_off","journal_star","journal_edit","journal_delete","journal_clear","video_profile")
CAP={"eco":2,"standard":10,"immersive":40}
def profile(state):
    key=state.get("video_profile")
    return key if isinstance(key,str) and key in CAP else "eco"

def limit(state):
    return CAP[profile(state)]

def score(n):
    return n if type(n) is int and 1<=n<=10 else None

def update(state,action,arg):
    if action in ('disable','forget','offline'):
        state.pop('film_source',None)
    if action in ('disable','forget','journal_off','journal_clear'):
        state.pop('film_learning',None)
    if action in ('journal_clear','journal_delete','journal_off','film_learning'):
        state.pop('life_hint',None)
    if action=="forget":
        state.pop("film_entries",None)
        state.pop("film_enabled",None)
    if action not in ACTIONS:
        return
    if state.get("video_queue") or (state.get("task") or {}).get("video"):
        raise ValueError("busy")
    if action=='film_source':
        from .film_channels import PUBLIC
        if not state.get('enabled') or arg not in PUBLIC:
            raise ValueError('source')
        state['film_source']=arg
        return
    if action=='film_learning':
        if type(arg) is not bool or not state.get('film_enabled') or not state.get('enabled'):
            raise ValueError('consent')
        state['film_learning']=arg
        return
    if action=="video_profile":
        if not state.get("enabled") or not isinstance(arg,str) or arg not in CAP:
            raise ValueError("profile")
        state["video_profile"]=arg
        return
    if action in ("journal_on","journal_off"):
        if action=="journal_on" and not state.get("enabled"):
            raise ValueError("disabled")
        state["film_enabled"]=action=="journal_on"
        return
    if action=="journal_clear":
        state.pop("film_entries",None)
        return
    if not isinstance(arg,dict):
        raise ValueError("entry")
    rows=[dict(v) for v in state.get("film_entries",[])]
    row=next((v for v in rows if v["key"]==arg.get("key")),None)
    if not row:
        raise ValueError("missing")
    if action=="journal_delete":
        rows.remove(row)
    elif action=="journal_star":
        if not row["favorite"] and sum(bool(v["favorite"]) for v in rows)>=50:
            raise ValueError("full")
        row["favorite"]=not row["favorite"]
    else:
        n,m=arg.get("rating"),arg.get("memo")
        if (n is not None and score(n) is None) or not isinstance(m,str) or len(m)>160:
            raise ValueError("feedback")
        row.update(rating=n,memo=m.strip())
    state["film_entries"]=rows

def remember(state,stamp,group=False):
    if not state.get("film_enabled"):
        return
    rec=state.get("video_record") or {}
    seconds=round(sum(b-a for a,b in rec.get("last",[])),2)
    if rec.get("error") or not 6<=seconds<=90.01:
        return
    key=canonical(rec["key"])
    rows=list(state.get("film_entries",[]))
    old=next((row for row in rows if row["key"]==key),{})
    row=dict(old,key=key,at=stamp,group=group,seconds=seconds,
             count=old.get("count",0)+1,favorite=old.get("favorite",False),
             title=(rec.get("title") or old.get("title") or key)[:120],
             topic=rec.get("category") or old.get("topic"))
    for attr in ('thought','score','mood','companions'):
        row.pop(attr,None)
    note=rec.get("note") or {}
    if not group and note.get("thought") and note.get("evidence"):
        row.update(thought=note["thought"][:160],score=score(note.get("score")))
    rows=[row]+[v for v in rows if v["key"]!=key]
    if len(rows)>100:
        rows.pop(max(i for i,v in enumerate(rows) if not v["favorite"]))
    state["film_entries"]=rows

def view(state):
    return dict(source=state.get('film_source','search'),learning=bool(state.get('film_learning')),profile=profile(state),daily=limit(state),enabled=bool(state.get("film_enabled")),entries=state.get("film_entries",[]))
