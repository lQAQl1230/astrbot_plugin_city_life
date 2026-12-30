"""City-only, structured conversations. Never forward raw personal text."""
import json
from . import invites, pc_games, pocket

ACTIONS = ("note_add", "note_delete", "mail_read", "mail_mode", "auto_mail", "auto_note", "multi_chat","mail_daily_limit","group_on","group_off","group_read","digital_echo")


def edit(engine, cid, op, value, stamp, expected):
    if not isinstance(cid, str) or not engine.storage.load_profile(cid):
        raise ValueError("unknown owner")
    with engine._mutation_thread_lock, engine.storage._connect(immediate=True) as db:
        state = invites.load(db, cid)
        version = state.get("version", 0)
        if expected is not None and version != expected:
            raise ValueError("stale phone")
        if op=="digital_echo":
            if type(value) is not bool:
                raise ValueError("invalid digital echo")
            state["digital_echo"]=value
        elif op in ("group_on","group_off","group_read"):
            from . import pocket_group
            pocket_group.edit(engine,db,cid,state,op,value)
        elif op in ("auto_mail","auto_note"):
            routes=getattr(engine,"cloud_models",None)
            identity=routes.identity("leisure") if routes else ""
            if type(value) is not bool:
                raise ValueError("invalid preference")
            if value:
                if (not state.get("enabled") or not state.get("online") or not identity
                        or cid not in getattr(engine,"leisure_ai_ids",())
                        or (op=="auto_mail" and not state.get("mail_mode"))):
                    raise ValueError("enable AI leisure first")
                if identity!=state.get("pocket_scope"):
                    state.pop("group_epoch",None)
                    state.pop("auto_mail",None)
                    state.pop("auto_note",None)
                state["pocket_scope"]=identity
            state[op]=value
        elif op=="multi_chat":
            if type(value) is not bool or value and not (state.get("mail_mode") and state.get("enabled")):
                raise ValueError("enable virtual chat first")
            state["multi_chat"]=value
        elif op=="mail_daily_limit":
            if isinstance(value, bool) or not isinstance(value, (int, str)):
                raise ValueError("invalid mail daily limit")
            try:
                limit = int(value)
            except (TypeError, ValueError):
                raise ValueError("invalid mail daily limit")
            if not 1 <= limit <= 30:
                raise ValueError("mail daily limit out of range")
            state["mail_daily_limit"] = limit
        elif op == "mail_mode":
            if type(value) is not bool or value and not state.get("enabled"):
                raise ValueError("enable phone first")
            state["mail_mode"] = value
            if not value:
                state.pop("auto_mail",None)
                state.pop("multi_chat",None)
        else:
            if not isinstance(value, str) or len(value) > 240:
                raise ValueError("invalid pocket input")
            if not pocket.action(db, cid, op, value, stamp):
                raise ValueError("duplicate or stale item")
        if not state.get("auto_mail") or state.get("work_share",{}).get("model")!=state.get("pocket_scope"):
            state.pop("work_share",None)
        if not state.get("auto_mail"):
            state.pop("group_epoch",None)
        state["version"] = version + 1
        db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                   ("digital:v1:" + cid, json.dumps(state, ensure_ascii=False)))


def panel(db, cid, state, identity="", day=""):
    box = pocket.view(db, cid)
    box["enabled"] = bool(state.get("enabled") and state.get("mail_mode"))
    shared=pocket._load(db).get("shared",{}).get(cid,[])
    from . import pocket_threads
    box.update(shared=shared,multi_chat=bool(state.get("multi_chat")),
               mail_daily_limit=pocket_threads.daily_limit(state),
               sent_count=sum(m["sender"]==cid and m["id"].startswith("chat:"+day+":") for m in box["messages"]))
    box.update(auto_mail=bool(state.get("auto_mail")),auto_note=bool(state.get("auto_note")),
               model_changed=bool(state.get("pocket_scope") and state["pocket_scope"]!=identity),
               sent_today=state.get("mail_day")==day,noted_today=state.get("note_day")==day)
    from . import pocket_group
    box["group"]=pocket_group.panel(db,cid,state,identity)
    from . import digital_echo
    box["echo"]=digital_echo.panel(db,cid,state,day)
    return box


def invitation(db, cid, before, card, stamp):
    if not card or card == before:
        return
    host, key = card["sender"], card["id"]
    group = card.get("members") or [host, card["to"]]
    if not before or before["id"] != key:
        if card.get("screen"):
            text = {"tv":"客厅电视", "pc":"卧室电脑"}.get(card.get("room"), "放映室")
            text = ("一起看吧，已经在" if card.get("automatic") else "要不要一起看？地点在") + text + "。"
        elif card["game"] == "video":
            text = "我收藏了一段视频，想分享给你。"
        else:
            text = "要不要一起玩《" + pc_games.LIBRARY[card["game"]][0] + "》？"
        for peer in group:
            if peer != host:
                pocket.send(db,host,peer,key + ":ask:" + peer,text,stamp)
        if card.get("automatic"):
            return
    if card.get("automatic") or (before and before["id"] == key and before.get("status") not in ("pending","accepted")):
        return
    status = card["status"]
    if status == "cancelled":
        for other in group:
            if other != cid:
                pocket.send(db,cid,other,key + ":cancel:" + other,"这次邀约取消啦，下次再约。",stamp)
    elif status == "declined" or status in ("accepted","started") or cid in card.get("accepted",[]):
        who = cid if card.get("members") else card["to"]
        if who != host and (not card.get("members") or status=="declined" or who in card["accepted"]):
            text = "这次先不了，下次再约吧。" if status == "declined" else "好呀，算我一个。"
            pocket.send(db,who,host,key + ":answer:" + who,text,stamp,reply_to=key+":ask:"+who)


def available(db, cid, state):
    if not state.get("enabled") or not state.get("mail_mode") or invites.mode(state) == "off":
        return False
    row = db.execute("SELECT door_state FROM home_zone_states WHERE character_id=?", (cid,)).fetchone()
    return not row or row[0] not in ("sleeping","closed","dnd")


def chat(engine, db, cid, state, now):
    from . import pocket_ai, pocket_threads
    stamp=int(now.timestamp())
    day=now.date().isoformat()
    history=pocket.view(db,cid)["messages"]
    peers=pocket_ai.candidates(engine,db,cid,state,now)
    if not peers:
        return
    last = {k:max((m["at"] for m in history if k in (m["sender"],m["to"])),default=0) for k in peers}
    peer=min(peers,key=lambda k:(not peers[k][0],last[k],k))
    reply,context=peers[peer]
    if reply:
        topics=context["来信话题"]
        if context.get("本日最后一句"):
            chain=context.get("本轮话题",[])
            themes={t for _,items in chain for t in items}
            if len(chain)>=3:
                text="好，等有空再碰面。" if "观影" in themes else "好呀，那回头见。"
            elif "绘画" in themes or "阅读" in themes:
                text="等我挑到喜欢的，再和你聊聊。"
            elif "观影" in themes:
                text="我先把想看的片子记下来，回头再挑。"
            elif "游戏" in themes:
                text="那我先去练练手，下回一起玩。"
            else:
                text="那我先去忙啦，回头再聊。" if "休息" not in topics else "嗯，慢慢歇会儿，回头聊。"
        elif "绘画" in topics:
            text="听着就很有意思，你最近喜欢什么画风？"
        elif "阅读" in topics:
            text="有哪本书特别想看吗？"
        elif "旅行" in topics:
            text="听起来很想出门走走呀，你想去哪儿？"
        elif "休息" in topics:
            text="正好有空！我也想歇一会儿。"
        elif "观影" in topics:
            text="有点好奇你最近都在看什么。"
        elif "游戏" in topics:
            text="听起来好玩，等有空再约一局吧。"
        else:
            text="我在听呢，你接着说呀。"
        pocket_threads.deliver(db,cid,state,peer,day,stamp,text,reply,engine=engine)
        return
    game = state.get("pc",{}).get("favorite")
    if game in pc_games.LIBRARY:
        text = "最近想玩《"+pc_games.LIBRARY[game][0]+"》，你有兴趣吗？"
    elif state.get("video_record",{}).get("ranges"):
        text = "上次看的片段还挺有意思，下回要一起看吗？"
    else:
        lines = ("终于有空放松一下了，你在忙什么？","今天想怎么放松？我准备歇一会儿。","有空聊聊吗？一起放松一下。")
        text = lines[(now.date().toordinal()+sum(map(ord,cid)))%len(lines)]
    pocket_threads.deliver(db,cid,state,peer,day,stamp,text,"",engine=engine)

