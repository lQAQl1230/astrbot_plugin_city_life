"""Local invitations. All pair writes share the device transaction."""
from copy import deepcopy
import json
from uuid import uuid4
from . import pc_games, shelf
from .video import canonical

ACTIONS = ("diary_mode","cinema_mode","cinema_leave","party_send","party_watch","invite_watch","invite_send","invite_accept","invite_decline","invite_cancel","invite_mode")
DAY = 86400


def overlap(a,b,now,need):
    if not a or not b:
        return None
    end = min(a["end"], b["end"])
    if max(a["start"],b["start"]) <= now and end-now >= need:
        return end


def load(db, cid):
    row = db.execute("SELECT value FROM meta WHERE key=?",("digital:v1:"+cid,)).fetchone()
    return json.loads(row[0]) if row else {}


def save(db,cid,data):
    data["version"] = data.get("version",0)+1
    db.execute("UPDATE meta SET value=? WHERE key=?",(json.dumps(data,ensure_ascii=False),"digital:v1:"+cid))


def active(state,stamp):
    card=state.get("invite")
    return card if card and 0 <= stamp-card["at"] < DAY else None


def mode(state):
    return state.get("invite_mode","manual") if state.get("enabled") else "off"


def willing(engine,cid,state,game):
    profile=engine.storage.load_profile(cid)
    text=(getattr(profile,"persona_summary","") or "")+" "+state.get("interests","")
    if pc_games.refuses(text):
        return False
    pc=state.get("pc",{})
    return (pc.get("favorite")==game or any(t in text for t in pc_games.LIBRARY[game][3])
            or "喜欢游戏" in text or "游戏玩家" in text)


def view(engine,db,cid,state,stamp):
    names={p.character_id:p.display_name or p.character_id for p in engine.storage.list_profiles()}
    card=active(state,stamp)
    peers=[]
    if mode(state)!="off":
        for k,name in names.items():
            if k!=cid and mode(load(db,k))!="off":
                peers.append(dict(id=k,name=name))
    if card and card.get("members"):
        card=dict(card,peer=names.get(card["sender"],card["sender"]),
                  incoming=cid!=card["sender"],names=[names.get(k,k) for k in card["members"]])
    elif card:
        other=card["to"] if cid==card["sender"] else card["sender"]
        card=dict(card,peer=names.get(other,other),incoming=cid==card["to"])
    if card and card.get("screen") and card["status"] in ("screening","together"):
        ids=card.get("members") or [card["sender"],card["to"]]
        rows=card.get("talk",[]) if card["status"]=="together" else []
        if card["status"]=="screening":
            task=state.get("task") or {}
            snap=getattr(engine.reader,"watch_snapshot",None)
            if not card.get("quiet") and isinstance(snap,tuple) and snap[0]==task.get("token") and task.get("screen")==card["id"]:
                rows=snap[1]
        card=dict(card,talk=[dict(r,name=names.get(r["cid"],r["cid"]),
                  target=names.get(r["reply"],r["reply"])) for r in rows if cid in ids and r["cid"] in ids])
    can_leave=bool(card and card.get("status")=="screening" and len(card.get("members",[]))==4
                   and cid not in (card["sender"],(state.get("task") or {}).get("leader")))
    return dict(mode=mode(state),peers=peers,card=card,cinema=state.get("cinema","off"),can_leave=can_leave,
                shareable=bool(shelf.item(state,"video",stamp)))


def online(engine,cid,stamp):
    from .local_peers import _fresh
    host=getattr(engine,"_digital_host",engine)
    view=host._local_peer_views.get(cid,host)
    if view.social_cid and (view.social_cid!=cid or not view.social_enabled):
        return False
    return not hasattr(view,"_digital_heartbeat") or _fresh(view._digital_heartbeat,stamp)


def occupied(state, stamp):
    task = state.get("task")
    if not task:
        return False
    # The peer may have missed the last tick of an offline album session.
    return not (task.get("activity") == "organize_phone_album"
                and not task.get("token") and not task.get("joint")
                and stamp >= task["ends_at"])


def join(engine,cid,state,other,peer,block,now,stamp,card):
    from .digital import window,transition
    if not online(engine,cid,stamp) or not online(engine,other,stamp):
        return False
    second,_=window(getattr(engine,"_digital_host",engine),other,now)
    if not overlap(block,second,stamp,420) or occupied(peer,stamp):
        return False
    a=deepcopy(state)
    b=transition(peer,stamp,second,"tick")
    pc_games.update(b,"tick",None,stamp)
    for k,s,slot in ((cid,a,block),(other,b,second)):
        task=s.get("task")
        pc=s.setdefault("pc",{})
        if not task or pc.get("queue") or s.get("video_queue") or s.get("manual_page"):
            return False
        task.update(session=engine.digital_session,revision=slot["revision"])
        pc["queue"]=card["game"]
        host=getattr(engine,"_digital_host",engine)
        pc_games.begin(host._local_peer_views.get(k,host),k,s,task,now)
        if not task.get("game"):
            return False
        task["joint"]=card["id"]
        s.pop("deferred",None)
    state.update(a)
    peer.update(b)
    return True


def update(engine,db,cid,state,action,arg,now,stamp,block,fresh,group=None):
    card=active(state,stamp)
    if action!="read" and not card:
        state.pop("invite",None)
    if action=="invite_mode":
        if not state.get("enabled") or arg not in ("manual","off","auto"):
            raise ValueError("invalid mode")
        state["invite_mode"]=arg
    if action=="disable":
        state.pop("invite_mode",None)
    if action in ("disable","offline","forget") or mode(state)=="off":
        state.pop("cinema",None)
    if action=="diary_mode":
        from .watch_diary import configure
        configure(state,arg)
        return
    if action=="cinema_mode":
        if arg=="off":
            state.pop("cinema",None)
        elif (state.get("online") and mode(state)!="off" and arg in ("tv","pc","both")
              and not (card and card.get("status")=="screening")):
            state["cinema"]=arg
        else:
            raise ValueError("invalid cinema consent")
        return
    if action=="cinema_leave":
        return
    if fresh and not card and state.get("cinema") and (not group or group["kind"]=="group_movie"):
        from .cinema import proposal
        offered=proposal(engine,db,cid,state,now,block,group["members"]) if group else proposal(engine,db,cid,state,now,block)
        if offered:
            state["invite"]=offered
            return
    if (action.startswith("party_") or (card and card.get("members") and not (
            action=="invite_send" and card["status"] not in ("pending","accepted","screening")))):
        from .party import respond
        return respond(engine,db,cid,state,card,action,arg,stamp)
    if group and group["kind"]=="group_movie":
        return
    if fresh and not card and online(engine,cid,stamp) and mode(state)=="auto" and state.get("pc",{}).get("enabled",True):
        games=[g for g in pc_games.LIBRARY if willing(engine,cid,state,g)]
        day=now.date().isoformat()
        sample=pc_games.trial(engine,cid,state,day)
        if not games and sample:
            games=[sample]
        favorite=state.get("pc",{}).get("favorite")
        if games and not state.get("video_queue") and not state.get("pc",{}).get("queue"):
            from .digital import window
            for profile in engine.storage.list_profiles():
                target=profile.character_id
                if (group and target not in group["members"]) or cid==target or not online(engine,target,stamp):
                    continue
                candidate=load(db,target)
                if group and (candidate.get("video_queue") or candidate.get("pc",{}).get("queue")):
                    continue
                if (mode(candidate)!="auto" or active(candidate,stamp) or occupied(candidate,stamp)
                        or not candidate.get("pc",{}).get("enabled",True)):
                    continue
                slot,_=window(getattr(engine,"_digital_host",engine),target,now)
                chosen=favorite if favorite in games else games[0]
                if not willing(engine,target,candidate,chosen) and not pc_games.trial(engine,target,candidate,day,.50):
                    continue
                if overlap(block,slot,stamp,420):
                    action="invite_send"
                    arg=dict(to=target,game=chosen)
                    break
    if action=="read" or (not card and action not in ACTIONS):
        return
    if action=="invite_send":
        if not isinstance(arg,dict) or mode(state)=="off":
            raise ValueError("bad invite")
        other=arg.get("to")
        game=arg.get("game")
        if (not isinstance(other,str) or other==cid or not engine.storage.load_profile(other)
                or not isinstance(game,str) or game not in (*pc_games.LIBRARY,"video")):
            raise ValueError("unknown invitation")
        peer=load(db,other)
        for s in (state,peer):
            if mode(s)=="off" or (active(s,stamp) or {}).get("status") in ("pending","accepted","started","finishing","screening"):
                raise ValueError("busy")
            if game!="video" and not s.get("pc",{}).get("enabled",True):
                raise ValueError("computer disabled")
        card=dict(id=uuid4().hex,sender=cid,to=other,game=game,at=stamp,status="pending")
        if game=="video":
            if not shelf.item(state,"video",stamp):
                raise ValueError("no verified video")
            card["key"]=canonical(state["video_record"]["key"])
            if arg.get("screen") is True:
                if arg.get("key") != card["key"]:
                    raise ValueError("video changed")
                card["screen"]=True
    else:
        if not card:
            if action!="invite_mode":
                raise ValueError("expired")
            return
        other=card["to"] if card["sender"]==cid else card["sender"]
        peer=load(db,other)
        if peer.get("invite")!=card:
            if action in ACTIONS and action!="invite_mode" and card["status"] in ("pending","accepted"):
                raise ValueError("stale invite")
            if action!="read":
                state.pop("invite",None)
            return
        card=dict(card)
        video=card["game"]=="video"
        if card["status"] in ("started","finishing") and action == "stop":
            return  # reconcile both tasks in settle_joint below
        if card.get("screen") and card["status"]=="accepted" and action=="video_cancel":
            card["status"]="cancelled"
        if (action in ("disable","forget","stop") or mode(state)=="off"
                or (not video and action in ("pc_reset","pc_off"))
                or (video and action=="offline")):
            detach(engine,other,peer,card)
            detach(engine,cid,state,card)
            state.pop("invite",None)
            peer.pop("invite",None)
            save(db,other,peer)
            return
        if action in ("invite_cancel","invite_accept","invite_decline","invite_watch"):
            if action in ("invite_accept","invite_watch") and bool(card.get("screen"))!=(action=="invite_watch"):
                raise ValueError("explicit screening consent required")
            if arg!=card["id"] or card["status"] not in ("pending","accepted"):
                raise ValueError("stale invite")
            if action=="invite_cancel":
                card["status"]="cancelled"
            elif card["to"]!=cid or card["status"]!="pending":
                raise ValueError("not recipient")
            else:
                card["status"]="accepted" if action in ("invite_accept","invite_watch") else "declined"
        if action=="finish" and video and not card.get("screen") and card["status"]=="accepted" and cid==card["to"]:
            rec=state.get("video_record",{})
            if rec.get("key")==card["key"] and shelf.item(state,"video",stamp):
                card["status"]="watched"

    if (card["status"]=="pending" and card["game"]!="video" and mode(peer)=="auto"
            and action=="invite_send" and online(engine,other,stamp)):
        card["status"]="accepted" if (willing(engine,other,peer,card["game"])
            or pc_games.trial(engine,other,peer,now.date().isoformat(),.50)) else "declined"
    if fresh and card["game"]!="video" and card["status"]=="accepted":
        if join(engine,cid,state,other,peer,block,now,stamp,card):
            card["status"]="started"
    if peer.get("invite")!=card:
        state["invite"]=peer["invite"]=card
        save(db,other,peer)


def detach(engine, cid, state, card):
    task = state.get("task") or {}
    if task.get("joint") != card["id"]:
        return
    task.pop("joint")
    if not willing(engine, cid, state, card["game"]):
        state["task"] = None


def joint_status(done, left):
    if left:
        return "interrupted"
    return ("started", "finishing", "completed")[done]


def settle_joint(engine, db, cid, state, old, stamp, finished):
    # Called under the same immediate transaction as the local save.
    token = (old or {}).get("joint")
    if not token or (state.get("task") or {}).get("joint") == token:
        return
    card = active(state, stamp)
    if not card or card["id"] != token or card["status"] not in ("started","finishing"):
        return
    other = card["to"] if cid == card["sender"] else card["sender"]
    peer = load(db, other)
    if peer.get("invite") != card:
        state.pop("invite", None)
        return
    done = list(card.get("done", []))
    if finished and cid not in done:
        done.append(cid)
    missing = other not in done and (peer.get("task") or {}).get("joint") != token
    status = joint_status(len(done), not finished or missing)
    if status == "interrupted":
        detach(engine, other, peer, card)
    state["invite"] = peer["invite"] = dict(card, status=status, done=done)
    save(db, other, peer)
