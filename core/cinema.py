"""Optional, per-character consent for a verified home screening."""
from random import Random
from uuid import uuid4
from . import invites, party, shelf, screening
from .video import canonical

def willing(bio, interests, topic, roll):
    import math
    import re
    from numbers import Real

    if not all(isinstance(value, str) for value in (bio, interests, topic)):
        return False
    if isinstance(roll, bool) or not isinstance(roll, Real):
        return False
    try:
        if not math.isfinite(roll) or not 0 <= roll <= 1:
            return False
    except (TypeError, ValueError, OverflowError):
        return False

    bio, interests, topic = (
        value.strip().casefold() for value in (bio, interests, topic)
    )
    if not topic:
        return False

    preferences = f"{bio} {interests}"
    refusals = (
        "拒绝合看", "拒绝一起看", "不愿合看", "不愿一起看",
        "不想合看", "不想一起看", "不喜欢合看", "不喜欢一起看",
        "不接受合看", "不接受一起看", "只想独自看", "只想一个人看",
        "只喜欢独自看", "只喜欢一个人看", "不要邀请我",
        "do not invite me", "don't invite me", "prefer watching alone",
    )
    if any(phrase in preferences for phrase in refusals):
        return False

    if any(word in preferences for word in ("不爱看视频","不喜欢看视频","拒绝看视频")):
        return False
    if any(term in topic for term in re.findall(r"(?:讨厌|不喜欢|不想看|不爱看)([^，、。；,;\s]+)",preferences)):
        return False
    score = 0.5
    outgoing = any(word in bio for word in ("外向", "健谈", "爱社交", "extrovert"))
    reserved = any(word in bio for word in ("内向", "慢热", "怕生", "introvert"))
    score += 0.2 * (int(outgoing) - int(reserved))

    interest_terms = [
        term.strip()
        for term in re.split(r"[,，、;；|/\n]+", interests)
        if term.strip()
    ]
    topic_terms = [
        term for term in re.split(r"[\s,，、;；|/]+", topic) if term
    ]
    matched = any(
        term in topic or topic in term
        for term in interest_terms
    ) or any(
        len(term) >= 2 and term in interests
        for term in topic_terms
    )
    if matched:
        score += 0.25

    return roll < min(0.95, max(0.05, score))


def opt(state,room):
    return (state.get("online") is True and invites.mode(state)!="off"
            and state.get("cinema") in (room,"both"))


def proposal(engine,db,cid,state,now,block,members=None):
    from .digital import window
    stamp=int(now.timestamp())
    day=now.date().isoformat()
    host=getattr(engine,"_digital_host",engine)
    if (not state.get("cinema") or not shelf.item(state,"video",stamp)
            or engine.reader.job or engine.reader.closed):
        return
    record=state["video_record"]
    key=canonical(record["key"])
    topic=record.get("query") or record.get("title") or "视频"

    def accepts(k,s,room):
        if (not opt(s,room) or s.get("cinema_day")==day or invites.active(s,stamp)
                or not screening.eligible(host,k,s,now)):
            return False
        profile=host.storage.load_profile(k)
        if not profile:
            return False
        bio=getattr(profile,"persona_summary","") or ""
        roll=Random(f"{day}:{key}:{k}").random()
        from . import shelf
        if s.get("film_learning") and record.get("category"):
            cat=record["category"]
            if cat not in shelf.active(s,stamp) or shelf.weights(s,stamp).get(cat,0)<0:
                return False
            roll=max(0,roll-min(.15,shelf.weights(s,stamp).get(cat,0)*.05))
        return willing(bio,s.get("interests",""),topic,roll)

    best=None
    for room in ("tv","pc"):
        if not accepts(cid,state,room):
            continue
        card=dict(id=uuid4().hex,sender=cid,members=[cid],game="video",screen=True,
                  key=key,room=room,at=stamp,status="accepted",automatic=True)
        if not party.available(host,db,card,now):
            continue
        for profile in host.storage.list_profiles():
            k=profile.character_id
            if k==cid or (members and k not in members):
                continue
            peer=invites.load(db,k)
            if invites.occupied(peer,stamp) or not accepts(k,peer,room):
                continue
            slot,_=window(host,k,now)
            from .film_book import seconds
            if (not invites.overlap(block,slot,stamp,16+min(seconds(state),seconds(peer)))
                    or slot["key"] in peer.get("used_blocks",[])):
                continue
            candidate=dict(card,members=card["members"]+[k])
            if party.available(host,db,candidate,now):
                card=candidate
            if len(card["members"])==4:
                break
        if len(card["members"])>=3 and (not best or len(card["members"])>len(best["members"])):
            best=dict(card,accepted=list(card["members"]))
    return best


def leave(db,cid,state,old,arg):
    card=state.get("invite") or {}
    ids=card.get("members",[])
    if (not old or card.get("status")!="screening" or len(ids)!=4 or cid not in ids
            or cid in (card["sender"],old["leader"]) or arg!=card["id"]
            or old.get("screen")!=arg):
        raise ValueError("cannot leave screening")
    remaining=[k for k in ids if k!=cid]
    updated=dict(card,members=remaining,accepted=remaining,quiet=True)
    for k in remaining:
        peer=invites.load(db,k)
        if peer.get("invite")!=card or (peer.get("task") or {}).get("token")!=old["token"]:
            raise ValueError("stale screening")
        peer["task"]["seats"]=remaining
        peer["invite"]=updated
        invites.save(db,k,peer)
    state["task"]=None
    state["invite"]=dict(card,status="left")
