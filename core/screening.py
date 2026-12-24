"""A single muted player, independently authorised seats, one atomic receipt."""
from uuid import uuid4
from . import invites
from .reading import busy
from .intervals import merge


from . import film_book

def eligible(engine, cid, state, now):
    day = now.date().isoformat()
    return (invites.mode(state) != "off" and invites.online(engine,cid,now.timestamp())
            and not busy(engine,cid) and not state.get("video_queue")
            and not state.get("manual_page") and not state.get("pc",{}).get("queue")
            and (state.get("day") != day or film_book.used(state) < film_book.limit(state)))


def start(engine, db, cid, state, now, block):
    from .digital import window, transition
    stamp=int(now.timestamp())
    card=invites.active(state,stamp)
    if not card or not card.get("screen") or card["status"]!="accepted":
        return
    reader=engine.reader
    if reader.job or reader.closed:
        return
    host=getattr(engine,"_digital_host",engine)
    group=card.get("members")
    if group:
        from .party import available
        if set(group)!=set(card["accepted"]) or not available(host,db,card,now):
            return
    ids=group or [card["sender"],card["to"]]
    states={cid:state}
    slots={cid:block}
    for k in ids:
        if k==cid:
            continue
        peer=invites.load(db,k)
        if card.get("automatic"):
            from .cinema import opt
            if invites.active(peer,stamp) or not opt(peer,card["room"]):
                return
        elif peer.get("invite")!=card:
            return
        if invites.occupied(peer,stamp):
            return
        slot,_=window(host,k,now)
        if not slot:
            return
        states[k]=transition(peer,stamp,slot,"tick")
        slots[k]=slot
    if not all(s.get("task") and eligible(host,k,s,now) for k,s in states.items()):
        return
    seconds=min(film_book.seconds(s) for s in states.values())
    if (stamp+seconds+15 >= card["at"]+invites.DAY
            or not all(invites.overlap(block,slot,stamp,seconds+16) for slot in slots.values())):
        return
    token=uuid4().hex
    day=now.date().isoformat()
    card=dict(card,status="screening")
    for k,s in states.items():
        count=s.get("attempts",0) if s.get("day")==day else 0
        if card.get("automatic"):
            s["cinema_day"]=day
        s["web_used"]=s.get("web_used",min(2,count)) if s.get("day")==day else 0
        s.update(day=day,attempts=count+1,invite=card)
        s.pop("deferred",None)
        s["task"].update(activity="video",video_seconds=seconds,video=card["key"],screen=card["id"],
            token=token,seats=ids,leader=cid,revision=slots[k]["revision"],session=engine.digital_session)
        if k!=cid:
            invites.save(db,k,s)
    return state["task"]


def valid(engine,cid,task,now):
    from .digital import window
    host=getattr(engine,"_digital_host",engine)
    stamp=int(now.timestamp())
    ids=task.get("seats") or [cid,task["partner"]]
    if len(ids)>2:
        from .party import available
        current=engine.storage.get_setting("digital:v1:"+cid,{}).get("invite") or {}
        if current.get("quiet") and current.get("id")==task["screen"]:
            remaining=current.get("members",[])
            if len(remaining)!=3 or not set(remaining)<=set(ids) or cid not in remaining:
                return False
            ids=remaining
        with engine.storage._connect() as db:
            if current.get("members")!=ids or not available(host,db,current,now):
                return False
    for k in ids:
        state=engine.storage.get_setting("digital:v1:"+k,{})
        seat=state.get("task") or {}
        card=invites.active(state,stamp) or {}
        if (not card.get("screen") or card.get("id")!=task["screen"]
                or card.get("status")!="screening" or card.get("key")!=task["video"]
                or seat.get("token")!=task["token"] or seat.get("session")!=engine.digital_session
                or seat.get("video")!=task["video"] or seat.get("screen")!=task["screen"]
                or invites.mode(state)=="off" or not invites.online(host,k,stamp) or busy(host,k)):
            return False
        slot,_=window(host,k,now)
        if (not slot or slot["key"]!=seat["block_key"] or slot["revision"]!=seat["revision"]
                or not seat["started_at"]<=stamp<min(seat["ends_at"],seat["started_at"]+film_book.duration(seat)+15)):
            return False
    return True


def settle(engine,db,cid,state,old,now,answer=None,erase=False):
    from .digital import video_result
    stamp=int(now.timestamp())
    ids=old.get("seats") or [cid,old["partner"]]
    states={k:invites.load(db,k) for k in ids if k!=cid}
    card=state.get("invite") or {}
    matched=(card.get("id")==old["screen"] and all(s.get("invite")==card and
             (s.get("task") or {}).get("token")==old["token"] for s in states.values()))
    states[cid]=state
    for k,s in states.items():
        if k==cid or (s.get("task") or {}).get("token")==old["token"]:
            s["task"]=None
    if not matched:
        for k,s in states.items():
            if (s.get("invite") or {}).get("id")==old["screen"]:
                s.pop("invite",None)
                if k!=cid:invites.save(db,k,s)
        return
    pending=None
    ranges=[]
    if answer and old["leader"]==cid and not answer.get("error") and valid(engine,cid,old,now):
        ranges=merge(answer.get("ranges") or [])
        if sum(b-a for a,b in ranges)>min(film_book.duration(old)+.01,stamp-old["started_at"]+1):
            ranges=[]
    if erase or not invites.active(state,stamp):
        for s in states.values():s.pop("invite",None)
    else:
        card=dict(card,status="ended_early")
        if ranges:
            for s in states.values():
                video_result(s,old,{"ranges":ranges},stamp)
                film_book.remember(s,stamp,True)
            common=ranges
            for s in states.values():
                common=intersect_intervals(common,s["video_record"]["last"])
            card.update(status="together",segments=[list(span) for span in common],seconds=round(sum(b-a for a,b in common),2),finished=stamp)
            from .watch_chat import Conversation
            chat=answer.get("watch_chat")
            if not card.get("quiet") and isinstance(chat,Conversation) and chat.token==old["token"]:
                card["talk"]=chat.finish(sum(b-a for a,b in common))
            from .watch_diary import record
            pending=record(states,card,stamp, getattr(chat,"topics",()) if "talk" in card else ()) or None
        for s in states.values():s["invite"]=card
    for k,s in states.items():
        if k!=cid:invites.save(db,k,s)
    return pending


def intersect_intervals(left, right):
    intersections = []
    i = j = 0

    while i < len(left) and j < len(right):
        left_start, left_end = left[i]
        right_start, right_end = right[j]

        start = max(left_start, right_start)
        end = min(left_end, right_end)
        if start < end:
            intersections.append((start, end))

        if left_end < right_end:
            i += 1
        elif right_end < left_end:
            j += 1
        else:
            i += 1
            j += 1

    return intersections

