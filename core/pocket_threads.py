DEFAULT_MAIL_LIMIT = 6
MIN_MAIL_LIMIT = 1
MAX_MAIL_LIMIT = 30


def daily_limit(state):
    """Per-character daily private-chat limit (user-configurable 1..30)."""
    val = (state or {}).get("mail_daily_limit")
    if type(val) is int and MIN_MAIL_LIMIT <= val <= MAX_MAIL_LIMIT:
        return val
    return DEFAULT_MAIL_LIMIT if (state or {}).get("multi_chat") else 2


def turn(history, cid, peer, day, stamp, multi, limit=None):
    if cid == peer:
        return None

    cap = limit if (type(limit) is int and limit >= 1) else (DEFAULT_MAIL_LIMIT if multi else 2)
    prefix = f"chat:{day}:"
    sent = []
    latest = None
    for msg in history:
        mid = msg["id"]
        if not mid.startswith("chat:"):
            continue
        sender, target = msg["sender"], msg["to"]
        if sender == cid and mid.startswith(prefix):
            sent.append(msg)
        if latest is None and ((sender, target) in ((cid, peer), (peer, cid))):
            latest = msg

    if len(sent) >= cap:
        return None
    if latest is None:
        recent = any(peer in (m["sender"], m["to"]) and stamp - m["at"] < 7200 for m in history)
        return "" if not recent else None

    if latest["at"] > stamp:
        return None
    if latest["id"].startswith(prefix):
        if latest["sender"] == peer:
            if not sent:
                return latest["id"]
            if (multi or cap > 1) and stamp - sent[0]["at"] >= 180:
                return latest["id"]
            return None
        # We spoke last today: avoid double-texting the same peer too quickly.
        if (multi or cap > 1) and stamp - latest["at"] >= 4 * 3600:
            return ""
        return None
    # Previous day's conversation: allow starting a fresh chat after 2 hours.
    return "" if stamp - latest["at"] >= 7200 else None


from itertools import combinations
from . import invites, pocket, social_local


def enabled(state):
    return bool(state.get("enabled") and state.get("mail_mode")
                and state.get("multi_chat") and invites.mode(state)!="off")


def remember(db, a, b, token, kind, stamp, topic=""):
    """Both snapshots and any relationship change belong to the caller's transaction."""
    if a==b:
        return
    state=pocket._load(db)
    book=state.setdefault("shared",{})
    if any(x["id"]==token and x["peer"]==b for x in book.get(a,[])):
        return
    for owner,peer in ((a,b),(b,a)):
        gained=False
        if kind=="闲聊":
            local=social_local._load(db,owner)
            scores=local["relations"]
            previous=scores.get(peer,0)
            if previous<100 and (peer in scores or len(scores)<social_local._MAX_RELATIONS):
                scores[peer]=previous+1
                social_local._save(db,owner,local)
                gained=True
        rows=book.setdefault(owner,[])
        rows.insert(0,dict(id=token,peer=peer,at=stamp,kind=kind,topic=topic,gained=gained))
        del rows[30:]
    pocket._save(db,state)


def completed(db,cid,state,before,stamp):
    card=state.get("invite")
    if not card or card==before:
        return
    if card["status"]=="completed":
        kind="一起游戏"
    elif card["status"]=="together" and card.get("seconds",0)>0:
        kind="共同观影"
    else:
        return
    ids=card.get("members") or [card["sender"],card["to"]]
    ids=[k for k in ids if enabled(state if k==cid else invites.load(db,k))]
    for a,b in combinations(ids,2):
        remember(db,a,b,card["id"],kind,stamp)


def deliver(db,cid,state,peer,day,stamp,text,reply,automatic=False,*,plan=False,engine=None):
    from .pocket_ai import tags
    history=pocket.view(db,cid)["messages"]
    other=invites.load(db,peer)
    multi=enabled(state) and enabled(other)
    cap=daily_limit(state)
    if turn(history,cid,peer,day,stamp,multi,limit=cap)!=reply:
        return False
    previous=next((m for m in history if m["id"]==reply),None)
    sent_today=[m for m in history if m["sender"]==cid and m["id"].startswith("chat:"+day+":")]
    seq=len(sent_today)+1
    suffix="reply" if previous else ("follow" if sent_today else "open")
    event=f"chat:{day}:{cid}:{seq}:{suffix}"
    from . import stickers
    if event in pocket._load(db)["seen"]:
        return False
    image = stickers.automatic(engine,db,cid,text,[peer])
    if not pocket.send(db,cid,peer,event,text,stamp,reply_to=reply,automatic=automatic,sticker=image):
        return False
    state["mail_day"]=day
    if previous and multi and not plan:
        label=(tags(previous["text"]) or tags(text) or ["日常"])[0]
        remember(db,cid,peer,"chat:"+day,"闲聊",stamp,label)
    return True
