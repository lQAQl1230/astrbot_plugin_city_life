"""Room-bound screenings. All replies are serialised by the device transaction."""
from uuid import uuid4
from . import invites, shelf
from .video import canonical
from .day_ideas import homes

def members(host, guests):
    """校验同屏成员并返回主办方在前的成员列表。"""
    if not isinstance(host, str) or not host.strip():
        raise ValueError("host must be a non-empty string")

    if not isinstance(guests, (list, tuple)):
        raise ValueError("guests must be a list or tuple")

    if not 2 <= len(guests) <= 3:
        raise ValueError("guests must contain 2 or 3 members")

    if any(not isinstance(guest, str) or not guest.strip() for guest in guests):
        raise ValueError("each guest must be a non-empty string")

    result = [host, *guests]
    if len(set(result)) != len(result):
        raise ValueError("member IDs must be unique")

    return result


def venue(card):
    return "living_room" if card["room"]=="tv" else "bedroom:"+card["sender"]


def available(engine, db, card, now):
    host=card["sender"]
    if card["room"] not in ("tv","pc"):
        return False
    if card["room"]=="pc" and not invites.load(db,host).get("pc",{}).get("enabled",True):
        return False
    home_ids=homes(engine)
    for k in card["members"]:
        _,b,_=engine.get_current_block(k,now)
        if not b or b.poi_id not in home_ids:
            return False
        row=db.execute("SELECT is_home,door_state FROM home_zone_states WHERE character_id=?",(k,)).fetchone()
        if row and (not row[0] or row[1] in ("sleeping","dnd","closed")):
            return False
    return True


def respond(engine,db,cid,state,card,action,arg,stamp):
    if action=="read":
        return
    if action=="party_send":
        if not isinstance(arg,dict) or arg.get("room") not in ("tv","pc"):
            raise ValueError("invalid device")
        ids=members(cid,arg.get("guests"))
        if not shelf.item(state,"video",stamp):
            raise ValueError("no verified video")
        key=canonical(state["video_record"]["key"])
        if arg.get("key")!=key or (arg["room"]=="pc" and not state.get("pc",{}).get("enabled",True)):
            raise ValueError("screen unavailable")
        peers={k:invites.load(db,k) for k in ids[1:]}
        for k,s in {cid:state,**peers}.items():
            if (not engine.storage.load_profile(k) or invites.mode(s)=="off"
                    or (invites.active(s,stamp) or {}).get("status") in ("pending","accepted","started","finishing","screening")):
                raise ValueError("unavailable member")
        new=dict(id=uuid4().hex,sender=cid,members=ids,accepted=[cid],game="video",
                 screen=True,key=key,room=arg["room"],at=stamp,status="pending")
    else:
        if not card or cid not in card["members"]:
            raise ValueError("expired")
        clear=action in ("forget","disable","offline") or invites.mode(state)=="off"
        cancel=action in ("stop","video_cancel") or (action=="pc_off" and card["room"]=="pc" and cid==card["sender"])
        if not clear and not cancel and action not in invites.ACTIONS:
            return
        peers={k:invites.load(db,k) for k in card["members"] if k!=cid}
        peers={k:s for k,s in peers.items() if s.get("invite")==card}
        new=dict(card)
        if clear:
            new=None
        elif cancel:
            if card["status"] not in ("pending","accepted"):
                return
            new["status"]="cancelled"
        else:
            if (arg!=card["id"] or card["status"] not in ("pending","accepted")
                    or len(peers)!=len(card["members"])-1):
                raise ValueError("stale screening")
            if action=="invite_cancel":
                new["status"]="cancelled"
            elif action=="invite_decline" and cid not in card["accepted"]:
                new["status"]="declined"
            elif action=="party_watch" and cid not in card["accepted"]:
                new["accepted"]=card["accepted"]+[cid]
                if set(new["accepted"])==set(card["members"]):
                    new["status"]="accepted"
            else:
                raise ValueError("invalid reply")
    for k,s in {cid:state,**peers}.items():
        if new:
            s["invite"]=new
        else:
            s.pop("invite",None)
        if k!=cid:
            invites.save(db,k,s)


def overlay(db, states, stamp):
    """Room membership is a view only. Never rewrite normal home positions."""
    from .film_book import duration
    for k,view in states.items():
        s=invites.load(db,k)
        card=invites.active(s,stamp) or {}
        task=s.get("task") or {}
        if (not card.get("members") or card.get("status")!="screening"
                or task.get("screen")!=card["id"] or stamp>=task["started_at"]+duration(task)+15):
            continue
        tv=card["room"]=="tv"
        view.update(is_home=True,scope="public" if tv else "private",zone_id=venue(card),
                    activity=("客厅电视" if tv else "卧室电脑")+f" · {len(card['members'])} 人共同观影")
