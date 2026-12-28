"""Optional public reading. The city scheduler is the only producer of device activity."""
import json
from .models import parse_iso_dt
from .transit import compute_transit_state
from .web_reader import PAGES, QUERIES
from .video import canonical, merge
from .discover import AUTO, SEARCH
from . import phone_autonomy, pc_autonomy, pocket_life
from . import video_feedback, shelf, day_ideas, pc_games, workplace, starpost_status, letters, materials, portfolio, column_ai, pc_scheduler, column, desktop, invites, screening

LINK = ("video_link","video_auto_link")
QUEUE = ("video_once","video_review","video_auto","video_auto_review",*LINK)
ANALYZE = ("video_review","video_auto_review",*LINK)


from . import film_book

def timeout(task):
    if not task.get("video"):
        return 50 if task.get("reflect") else 25
    overhead=15 + (25 if task["video"]==AUTO else 0)
    if task.get("review_pid"):
        overhead+=35
        if task.get("local_media") or task.get("cloud_frame"):
            overhead+=100
    return film_book.duration(task)+overhead


def video_result(result, task, answer, stamp):
    key = task["video"]
    chosen = None
    if key == AUTO:
        chosen = answer.get("chosen")
        key = canonical(chosen["bvid"]) if chosen else ""
        if not chosen:
            answer = {"error":answer.get("error") or "未选到合适的视频"}
    prior = result.get("video_record", {})
    old = prior.get("ranges", []) if prior.get("key") == key else []
    ranges = merge(answer.get("ranges", []))
    if sum(b-a for a,b in ranges) > film_book.duration(task)+.01 or answer.get("error"):
        ranges = []
    result["video_record"] = dict(key=key, at=stamp, ranges=merge(old + ranges)[-256:],
        last=ranges, error=None if ranges else answer.get("error") or "无可验证播放区间")
    if task.get("category"):
        result["video_record"].update(category=task["category"], query=SEARCH[task["category"]], why=task["why"],
            title=chosen["title"] if chosen else "", matches=chosen["matches"] if chosen else 0)
    if ranges:
        result["video_seen"] = (result.get("video_seen",[]) + [[task.get("category"),key.split("?")[0],stamp]])[-8:]
    if ranges and task.get("review_pid") and answer.get("note"):
        result["video_record"]["note"] = answer["note"]


def transition(state, now, block, action):
    """纯离线状态转换，返回新状态，不修改输入。

    enabled 默认 False。
    task 为 None 或包含 block_key、activity、started_at、ends_at 的字典。
    used_blocks 保存已启动或已停止的块标识，块 key 须全局唯一。
    block 的 end 为排他截止时间，now >= end 时该块已过期。
    """
    if action not in ("enable", "disable", "stop", "tick", "read"):
        raise ValueError("unsupported action")
    if not isinstance(now, int) or isinstance(now, bool):
        raise ValueError("now must be an integer Unix timestamp")

    result = dict(state)
    result["enabled"] = bool(state.get("enabled", False))
    used_blocks = list(state.get("used_blocks", []))
    result["used_blocks"] = used_blocks
    previous_task = state.get("task")
    task = dict(previous_task) if previous_task is not None else None

    block_key = None
    block_end = None
    if block is not None:
        block_key = block["key"]
        block_end = block["end"]
        if block_key is None:
            raise ValueError("block key must not be None")
        if not isinstance(block_end, int) or isinstance(block_end, bool):
            raise ValueError("block end must be an integer Unix timestamp")

    # 活动任务即使来自旧状态，也必须占用原块，防止再次触发。
    if task is not None:
        previous_key = task["block_key"]
        if previous_key not in used_blocks:
            used_blocks.append(previous_key)
        if (
            not result["enabled"]
            or block is None
            or previous_key != block_key
            or now >= block_end
            or now >= task["ends_at"]
        ):
            task = None
        else:
            task["ends_at"] = min(
                task["ends_at"], task["started_at"] + 600, block_end
            )
            if now >= task["ends_at"]:
                task = None

    if action == "enable":
        result["enabled"] = True
    elif action == "disable":
        result["enabled"] = False
        task = None
    elif action == "stop":
        task = None
        if block is not None and block_key not in used_blocks:
            used_blocks.append(block_key)
    elif (
        action == "tick"
        and result["enabled"]
        and task is None
        and block is not None
        and now < block_end
        and block_key not in used_blocks
    ):
        used_blocks.append(block_key)
        task = {
            "block_key": block_key,
            "activity": "organize_phone_album",
            "started_at": now,
            "ends_at": min(now + 600, block_end),
        }

    result["task"] = task
    result["used_blocks"] = used_blocks[-64:]
    return result


def leisure(b,now):
    if b and getattr(b,"free_time",None) is not None:
        from .free_time import bounds
        span = bounds(b)
        return bool(span and span[0] <= now < span[1])
    return legacy_leisure(b, now)


def legacy_leisure(b, now):
    return not (not b or not b.block_id or b.block_kind != "leisure" or b.meetup_id
            or b.job_id or b.trip_id or b.is_highlight or not 7 <= now.hour < 23
            or any(s in b.activity for s in ("睡", "午休", "打盹", "吃饭", "早餐", "午餐", "晚餐", "上班", "通勤", "约会", "出发", "洗澡", "就医", "看病", "做饭"))
            or not any(s in b.activity for s in ("空闲", "自由", "休息", "放松", "发呆", "闲暇", "手机", "摸鱼", "无所事事")))


def peer_fresh(view, now):
    from .local_peers import _fresh
    return not hasattr(view, "_digital_heartbeat") or _fresh(view._digital_heartbeat, now.timestamp())


def window(engine, cid, now, *, existing=None):
    view = engine._local_peer_views.get(cid, engine)
    if not peer_fresh(view, now):
        return None, "等待角色重新上线"
    if (view.social_cid and view.social_cid != cid) or not view.daily_enabled or not view.social_autonomy_enabled:
        return None, "等待角色在线并开启日常生活与自主行动"
    if not engine.get_panel_settings().get("enable_ai_autonomy", True):
        return None, "城市自主行动已关闭"
    if hasattr(engine, "is_character_sleeping") and engine.is_character_sleeping(cid, now):
        return None, "正在卧室睡觉休息"
    plan, b, _ = engine.get_current_block(cid, now)
    if workplace.active(plan,now,engine.tz_name):
        return None,"居家办公中，卧室电脑已占用"
    status=starpost_status.snapshot(engine,cid)
    if starpost_status.blocked(status):
        if not (existing and b and existing.get("block_key")==json.dumps([plan.date,b.block_id,b.start_at])
                and existing.get("session")==engine.digital_session and existing.get("ends_at",0)>now.timestamp()):
            return None,"星邮正在使用设备，稍后再安排"
    span = None
    if b and getattr(b,"free_time",None) is not None:
        from .free_time import bounds, overlaps
        span = bounds(b,engine.tz_name)
        if not span or overlaps(plan,b,span,engine.tz_name):
            return None, "当前活动未安排自主时间"
        if now < span[0]:
            return None, f"等待 {span[0]:%H:%M}–{span[1]:%H:%M} 自主时间"
        if now >= span[1]:
            return None, "本段自主时间已结束"
    elif not leisure(b,now):
        return None, "等待白天的自由时段"
    # Do not call city_map_for_date here. It seeds shops and maps on first read.
    if len(plan.blocks) > 1:
        city_map = engine.storage.load_city_map()
        if not city_map:
            return None, "等待城市地图就绪"
        # A temporary shop may not exist on the permanent map. Allow the
        # maximum transit interval before assuming the character has arrived.
        previous = max((p for p in plan.blocks if p.status != "cancelled" and p.start_at < b.start_at),
                       key=lambda p: p.start_at, default=None)
        if (previous and previous.poi_id != b.poi_id
                and (not city_map.get_poi(previous.poi_id) or not city_map.get_poi(b.poi_id))
                and (now - parse_iso_dt(b.start_at, engine.tz_name)).total_seconds() < 1500):
            return None, "等待确认到达临时地点"
        transit = compute_transit_state(plan.blocks, city_map, engine.character_modes(cid), now)
        if transit and transit.in_transit:
            return None, "正在路上"
    end = min(parse_iso_dt(b.end_at, engine.tz_name), now.replace(hour=23, minute=0, second=0, microsecond=0))
    start = parse_iso_dt(b.start_at, engine.tz_name)
    revision = [b.end_at, b.activity, b.poi_id]
    if span:
        start, end = span
        revision.extend([start.isoformat(), end.isoformat()])
    return {"key": json.dumps([plan.date, b.block_id, b.start_at]),
            "start": int(start.timestamp()), "end": int(end.timestamp()), "revision": revision}, "等待下一次城市调度"


def device(engine, cid, now, action="read", expected=None, *, topic=None, delivery=None, local_media=False, cloud_frame=False, combined=False,model_scope=None):
    if action in pocket_life.ACTIONS:
        pocket_life.edit(engine,cid,action,topic,int(now.timestamp()),expected)
        action, topic, expected = "read", None, None
    notifications = []
    phone_tick = []
    intent = None
    deciding = action == "tick" and cid in getattr(engine, "leisure_ai_ids", ())
    if deciding:
        owner = getattr(engine, "_digital_host", engine)
        with engine._mutation_thread_lock:
            pending = vars(owner).setdefault("_leisure_pending", set())
            if cid in pending:
                return None
            pending.add(cid)
    try:
        if deciding:
            from .leisure_ai import suggest
            intent, now = suggest(engine, cid, now)
        result = _device(engine,cid,now,action,expected,topic,delivery,local_media,cloud_frame,combined,notifications,model_scope,intent,phone_tick)
        if action=="tick" and not intent and not phone_tick:
            from . import side_activity
            try:
                side_activity.tick(engine,cid,now)
            except Exception as error:
                import logging
                logging.getLogger(__name__).warning("虚拟 QQ 本轮未回信 %s",type(error).__name__)
    finally:
        if deciding:
            with engine._mutation_thread_lock:
                pending.discard(cid)
    if phone_tick:
        block, state = phone_tick[0]
        phone_autonomy.auto_tick(engine, cid, now, block, state)
        pc_autonomy.auto_tick(engine, cid, now, block, state)
        try:
            from . import book_watch
            book_watch.tick(engine,cid,state)
        except Exception as error:
            import logging
            logging.getLogger(__name__).warning("追更检查跳过 %s",type(error).__name__)
    for record in notifications:
        if isinstance(record,tuple) and len(record)==4 and record[1] in ("circle","review"):
            from . import digital_echo
            digital_echo.deliver(engine,record)
        else:
            pc_games.notify(engine,cid,record)
    return result


def _device(engine,cid,now,action,expected,topic,delivery,local_media,cloud_frame,combined,notifications,model_scope,intent,phone_tick):
    if type(combined) is not bool or (combined and (cloud_frame or local_media)):
        raise ValueError("conflicting video modes")
    if combined:
        local_media = cloud_frame = True
    from .cloud_frame import available
    routes=getattr(engine,"cloud_models",None)
    vision_scope=routes.identity("video_vision") if routes else ""
    read_scope=routes.identity("web_read") if routes else ""
    cloud_ready=bool(vision_scope) if routes else available(getattr(engine,"starpost_directory",""))
    if type(cloud_frame) is not bool or (cloud_frame and (not cloud_ready or action not in ANALYZE)):
        raise ValueError("invalid frame option")
    if type(local_media) is not bool or (local_media and action not in ANALYZE):
        raise ValueError("invalid media option")
    if not isinstance(cid, str) or not cid.strip() or action not in ("read", "tick", "enable", "disable", "stop", "online", "offline", "topic", "forget", "finish", "interests", "reflect_on", "reflect_off", "video_once", "video_review", "video_auto", "video_auto_review", *LINK, *film_book.ACTIONS, *shelf.ACTIONS, "work_mode", *letters.ACTIONS,*materials.ACTIONS,*column_ai.ACTIONS,*pc_scheduler.ACTIONS, *invites.ACTIONS, "video_cancel"):
        raise ValueError("invalid device request")
    key = "digital:v1:" + cid
    stamp = int(now.timestamp())
    with engine._mutation_thread_lock:
        bili_batch = None
        store = engine.storage
        state = store.get_setting(key, {})
        reader = engine.reader
        launch = pending = None
        if action == "finish" and not state.get("task"):
            return
        if action in ("online","topic","interests","reflect_on") and not state.get("enabled"):
            raise ValueError("disabled")
        owner = getattr(engine,"video_owner","")
        # AstrBot registers providers after loading plugins. Resolve again on access.
        if routes:
            active_pid=routes.identity("video_review")
            if active_pid!=getattr(engine,"video_pid","") or (active_pid and not getattr(engine,"video_ask",None)):
                engine.video_ask=routes.reviewer() if active_pid else None
                engine.video_pid=active_pid if engine.video_ask else ""
        pid = getattr(engine,"video_pid","") if not owner or owner == cid else ""
        if routes and action in ANALYZE and (model_scope!=[pid,vision_scope if cloud_frame else ""] or pid!=routes.identity("video_review")):
            raise ValueError("reconfirm video model")
        if action in ANALYZE and not pid:
            raise ValueError("no video model")
        if action in QUEUE:
            if state.get("day") == now.date().isoformat() and film_book.used(state) >= film_book.limit(state):
                raise ValueError("daily limit")
            if not state.get("enabled") or state.get("video_queue") or (state.get("task") or {}).get("video"):
                raise ValueError("not available")
            if action.startswith("video_auto"):
                if topic is not None:
                    raise ValueError("no custom query")
                topic = AUTO
            else:
                topic = canonical(topic)
        if action == "topic" and topic not in ("auto", "explore", *PAGES):
            raise ValueError("bad source")
        if action == "tick" and not state.get("enabled"):
            return
        if action != "tick" and not store.load_profile(cid) and not store.load_plan(cid, now.date().isoformat()):
            raise ValueError("unknown character")
        if action == "interests" and (not isinstance(topic,str) or len(topic)>60 or not topic.isprintable()):
            raise ValueError("invalid interest")
        if action=="reflect_on" and routes and (not read_scope or topic!=read_scope):
            raise ValueError("confirm selected reading provider")
        if action == "reflect_on" and not state.get("online"):
            raise ValueError("offline")
        block, reason = None, "数字生活已关闭"
        if action not in ("disable","offline","forget","stop","reflect_off") and (state.get("enabled") or action == "enable"):
            block, reason = window(engine, cid, now,existing=state.get("task"))
        choice = ""
        if intent:
            snapshot, slot, identity, choice, extra = intent
            if (state != snapshot or block != slot or not routes
                    or routes.identity("leisure") != identity
                    or cid not in getattr(engine, "leisure_ai_ids", ())):
                raise ValueError("stale leisure choice")
        with store._connect(immediate=action != "read") as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            current = json.loads(row[0]) if row else {}
            if current != state or (expected is not None and expected != current.get("version", 0)):
                raise ValueError("stale device state")
            old = current.get("task")
            if action=="cinema_leave" and not (old and old.get("screen")):
                raise ValueError("no active room")
            if action == "video_cancel" and old and old.get("video"):
                current["task"] = None
            if old and (old.get("session") != engine.digital_session or not block
                        or old.get("revision") != block["revision"] or stamp < old["started_at"]):
                current["task"] = None
            base = action if action in ("enable","disable","stop","tick") else "read"
            result = transition(current, stamp, block, base)
            film_book.update(result,action,topic)
            shelf.update(result,action,topic,stamp,now.date().isoformat())
            materials.update(engine,cid,result,action,topic)
            if action=="work_mode":
                workplace.configure(engine,cid,result,topic)
            pc_scheduler.update(result,action,topic,stamp)
            column_ai.configure(engine,cid,result,action,topic)
            letters.configure(engine,cid,result,action,topic)
            from . import watch_diary
            watch_diary.trim(result,stamp,action in ("forget","offline","disable"))
            video_feedback.trim(result,stamp,action in ("forget","offline","disable"))
            if action in QUEUE:
                result["vision_scope"]=vision_scope if cloud_frame else ""
                result.update(video_queue=topic, video_at=stamp, video_link=action in LINK,
                              review_pid=pid if action in ANALYZE else "",local_media=local_media,cloud_frame=cloud_frame,combined=combined)
            if "video_seen" in result:
                result["video_seen"] = [row for row in result["video_seen"] if 0 <= stamp-row[2] < 86400]
            if action in ("disable","offline","forget","stop","video_cancel") or not 0 <= stamp-result.get("video_at",0) < 86400:
                result.pop("vision_scope",None)
                result.pop("review_pid",None)
                result.pop("local_media",None)
                result.pop("cloud_frame",None)
                result.pop("combined",None)
                result.pop("video_link",None)
                result.pop("video_queue",None)
                result.pop("video_at",None)
            if action in ("disable","offline","forget") or not 0 <= stamp-result.get("video_record",{}).get("at",0) < 86400:
                result.pop("video_record",None)
            if action in ("online","offline","disable"):
                result["online"] = action == "online"
            if action == "topic":
                result["topic"] = topic
            if action == "interests":
                result["interests"] = topic.strip()
            if action in ("reflect_on","reflect_off","disable","offline"):
                result["reflect"] = action == "reflect_on"
                result["read_scope"]=read_scope if result["reflect"] else ""
            if routes and (not read_scope or result.get("read_scope")!=read_scope):
                result["reflect"]=False
            if action in ("forget","disable","offline"):
                for field in ("recent","turns","cursor","explore_count","video_seen","video_turn"):
                    result.pop(field,None)
            if action == "reflect_off":
                result.pop("article",None)
            if "recent" in result:
                result["recent"] = [[k,t] for k,t in result["recent"] if 0 <= stamp-t < 86400]
            if action in ("forget","disable","offline") or stamp - result.get("article",{}).get("at",0) >= 86400:
                result.pop("article",None)
            if action in ("forget","disable","offline","stop","reflect_off"):
                result["task"] = None
                result.pop("deferred",None)
            task = result["task"]
            if task:
                task.update(session=engine.digital_session, revision=block["revision"])
            if old and old.get("screen") and action != "read":
                if action=="cinema_leave":
                    from .cinema import leave
                    leave(db,cid,result,old,topic)
                elif action == "finish":
                    if not delivery or old["token"] != delivery[0] or old["leader"]!=cid or reader.closed:
                        return
                    pending=screening.settle(engine,db,cid,result,old,now,delivery[1] if task else None)
                elif (not task or task.get("screen")!=old["screen"] or stamp-old["started_at"]>=timeout(old)
                      or action in ("video_cancel","stop","forget","offline","disable")
                      or action=="pc_off" and (state.get("invite") or {}).get("room")=="pc" and state["invite"]["sender"]==cid
                      or action=="invite_mode" and topic=="off"
                      or action=="cinema_mode" and topic=="off" and (state.get("invite") or {}).get("automatic")):
                    erase=action in ("forget","offline","disable","invite_mode")
                    screening.settle(engine,db,cid,result,old,now,erase=erase)
                task=result["task"]
            elif action == "finish":
                if (not delivery or not task or stamp - task["started_at"] >= timeout(task)
                        or task.get("token") != delivery[0]
                        or not (task.get("video") or result.get("online")) or reader.closed):
                    return
                if task.get("video"):
                    video_result(result,task,delivery[1],stamp)
                    if result["video_record"]["last"] and delivery[1].get("bili_stickers"):
                        bili_batch = (result["video_record"]["key"],delivery[1]["bili_stickers"])
                    film_book.remember(result,stamp)
                    if task.get("video_link") and pid and task.get("review_pid")==pid:
                        pending = video_feedback.remember(result,task,stamp)
                else:
                    result["article"] = dict(delivery[1], at=stamp, page=task["page"])
                if task.get("search") and delivery[1].get("excerpt"):
                    result["recent"] = (result.get("recent",[]) + [[task["search"], stamp]])[-4:]
                shelf.revisit(result,task,stamp,now.date().isoformat())
                task["activity"] = "failed" if "error" in delivery[1] else "article"
                task.pop("token")
                if task.get("video") or task["activity"] == "failed":
                    task = result["task"] = None
            fresh = action == "tick" and task and (not old or task["block_key"] != old["block_key"])
            organized=None
            if fresh and choice:
                if choice in ("group_game","group_movie"):
                    from . import pocket_group
                    organized=pocket_group.organize(engine,db,cid,result,now,extra or {})
                    choice="invite" if organized else "rest"
                elif choice=="group":
                    from . import pocket_group
                    if not extra or not pocket_group.settle(engine,db,cid,result,now,extra):
                        choice="rest"
                    else:
                        from . import digital_echo
                        notifications.extend(digital_echo.group(db,now))
                elif choice=="letter" and extra:
                    if not letters.settle(engine,db,cid,result,now,extra):
                        choice="rest"
                elif extra and extra.get("read_only"):
                    if letters.reviewed(engine,db,cid,result,now,extra) and extra.get("reading"):
                        from . import digital_echo
                        job=digital_echo.reserve(db,cid,result,"review",extra["source"],now)
                        if job:
                            notifications.append(job)
                elif intent and extra:
                    from .pocket_ai import settle
                    settle(engine,db,cid,result,now,extra)
                result["last_leisure"] = {"at": stamp, "activity": choice, "slot": block["key"]}
                if choice in ("rest","letter","group"):
                    result["task"] = task = None
                    fresh = False
            if action in ("offline","disable","forget"):
                result.pop("last_leisure",None)
                result.pop("bili_personal",None)
            invites.update(engine,db,cid,result,action,topic,now,stamp,block,
                           fresh and choice in ("","invite"),**({"group":organized} if organized else {}))
            task=result["task"]
            if fresh and not task.get("joint"):
                if choice in ("", "invite"):
                    launch=screening.start(engine,db,cid,result,now,block)
                offer=result.get("invite") or {}
                if not launch and offer.get("automatic") and offer["status"]=="accepted":
                    result.pop("invite",None)
            if organized:
                if pocket_group.announce(db,cid,result,organized,stamp):
                    result["last_leisure"]["activity"]=organized["kind"]
                elif not launch and not task.get("joint"):
                    result["last_leisure"]["activity"]="rest"
                    result["task"]=task=None
                    fresh=False
            if fresh and not launch and not task.get("joint"):
                result.pop("deferred",None)
                if result.get("mail_mode") and not result.get("auto_mail") and not result.get("invite") and not result.get("video_queue"):
                    pocket_life.chat(engine,db,cid,result,now)
                pc_scheduler.begin(engine,cid,result,task,now,choice,block,current)
                if choice in ("","read","video") and not pc_scheduler.owner(task) and not task.get("life_kind") and (result.get("video_queue") or result.get("online")) and task["ends_at"] - stamp > (50 if result.get("reflect") else 20):
                    reader.prepare(engine, cid, result, now)
                    if task.get("token"):
                        if not task.get("video"):
                            result.pop("article", None)
                        if task.get("video") and result.get("bili_personal"):
                            task["bili_personal"]=True
                        launch = task
            finished_joint=False
            if action=="tick" and task:
                finished_joint,notice=pc_scheduler.advance(result,cid,stamp,now)
                if notice:
                    notifications.append(notice)
                task=result["task"]
            if action!="read":
                column.interrupted(result,old,action)
                portfolio.sync(db,cid,state,result,action)
            if task and task.get("token") and not launch and stamp - task["started_at"] >= timeout(task):
                if task.get("video"):
                    video_result(result,task,{"error":"试播超时"},stamp)
                else:
                    result["article"] = dict(error="网页加载超时", at=stamp, page=task["page"])
                result["task"] = task = None
            if action != "read":
                invites.settle_joint(engine,db,cid,result,old,stamp,finished_joint)
                task=result["task"]
            if action in ("disable","offline","forget"):
                for flag in ("auto_mail","auto_note","pocket_scope","group_epoch"):
                    result.pop(flag,None)
            if action == "forget":
                from . import novel, memo
                novel.clear_all(db, cid)
                memo.clear_all(db, cid)
                phone_autonomy.clear_all(db, cid)
                from .local_books import revoke_all
                revoke_all(db,store.db_path.with_name("local_books.sqlite"),cid)
                pc_autonomy.clear_all(db, cid)
                from . import music_room, douyin_video
                old_audio = [s['audio_file'] for s in music_room.view(db, cid)['sessions']
                             if s.get('is_real_singing') is True and s.get('audio_file')]
                music_room.clear_all(db, cid)
                douyin_video.clear_all(db, cid)
                from . import takeout_market, game_store, game_lobby, paper_trade
                takeout_market.clear_all_db(db, cid)
                game_store.clear_preferences_db(db, cid)
                game_lobby.clear_lobby_db(db, cid)
                paper_trade.clear_preferences_db(db, cid)
            if action == "disable":
                result.pop("mail_mode",None)
                result.pop("multi_chat",None)
            if action != "read":
                pocket_life.invitation(db,cid,state.get("invite"),result.get("invite"),stamp)
                from .pocket_threads import completed
                completed(db,cid,result,state.get("invite"),stamp)
            mailbox=None
            if action not in ("tick","finish"):
                mailbox=pocket_life.panel(db,cid,result,routes.identity("leisure") if routes else "",now.date().isoformat())
            social=invites.view(engine,db,cid,result,stamp) if action not in ("tick","finish") else None
            if action != "read" and result != state:
                result["version"] = state.get("version", 0) + 1
                db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                           (key, json.dumps(result, ensure_ascii=False)))
        if bili_batch:
            # The reader still holds the city mutation lock until device returns.
            # Keep CDN latency outside that lock and the playback transaction.
            def collect_images():
                try:
                    from . import stickers
                    stickers.collect_from_bili(engine,cid,*bili_batch,now.date().isoformat())
                except Exception:
                    pass
            try:
                from threading import Thread
                Thread(target=collect_images,name="city-bili-stickers",daemon=True).start()
            except RuntimeError:
                pass
        from . import douyin_browse
        if action in ("forget", "stop", "offline", "disable"):
            douyin_browse.cancel_browse(engine, cid, forget=action == "forget")
            phone_autonomy.cancel_active(engine, cid, forget=action == "forget")
        elif action == "tick" and block and not task:
            douyin_browse.auto_tick(engine, cid, now, block, result)
            phone_tick.append((block, result))
        if action == "forget":
            if old_audio:
                from .song_engine import remove_song_files
                remove_song_files(engine.data_dir, cid, old_audio)
            from . import takeout_market
            takeout_market.clear_all_files(engine.data_dir, cid)
        if action != "read":
            if action=="tick" and task and task.get("writing_job") and not (old or {}).get("writing_job"):
                column_ai.launch(engine,cid,dict(task),now)
            if old and old.get("token") and not (task and task.get("token") == old.get("token")):
                if action=="cinema_leave":
                    reader.quiet_token=old["token"]
                    reader.watch_snapshot=None
                else:
                    reader.cancel(old.get("leader",cid))
            if launch:
                reader.launch(engine,cid,launch)
        if task:
            reason = {"trip_plan":"卧室电脑 · 比较旅行方案","write":"卧室电脑 · 起草城市专栏","study":"卧室电脑 · 练习改稿","rain_mix":"卧室电脑 · 调试雨声与合成器","video":"试播与整理观后感" if task.get("review_pid") else "正在静音试播 B 站视频","reading":"正在打开网页","article":"阅读网页片段"}.get(task["activity"], "整理虚拟相册")
            if task.get("idea") in day_ideas.IDEAS and task["activity"]=="organize_phone_album":
                from .life_ideas import ACTIONS
                key = task["idea"]
                reason = "兴趣小休 · " + ACTIONS.get(key,{}).get(task.get("life_kind"),day_ideas.IDEAS[key])
            if task.get("game"):
                reason=("结伴开局 · " if task.get("joint") else "模拟游戏 · ")+pc_games.LIBRARY[task["game"]][0]
            if task.get("screen"):
                reason="共同观影 · 同屏静音试播"
            if task.get("category"):
                reason = "自主选片 · " + SEARCH[task["category"]]
            if result.get("deferred"):
                reason = "阅读暂缓，整理虚拟相册"
        elif not result["enabled"]:
            reason = "数字生活已关闭"
        elif action == "reflect_off":
            reason = "云端读后感已关闭"
        elif action in ("stop","forget","offline"):
            reason = {"stop":"本时段已结束，等待下次空闲", "forget":"阅读记录已清除", "offline":"已停止联网，等待下次空闲"}[action]
        elif block and block["key"] in result["used_blocks"]:
            reason = "本时段已结束，等待下次空闲"
        last = result.get("last_leisure") or {}
        if not block or last.get("slot") != block["key"]:
            last = {}
        if last.get("activity")=="letter" and not task and result.get("work_day")==str(now.date()):
            reason="自主选择 · 虚拟 QQ 作品交流"
        if last.get("activity") == "rest" and not task:
            reason = "自主选择 · 休息一会儿"
        article = result.get("article")
        if article and article["page"] in PAGES:
            article = dict(article, url=PAGES[article["page"]][1])
        if action == "finish":
            return pending
        view = engine._local_peer_views.get(cid,engine)
        routed = cid in getattr(engine,"leisure_ai_ids",())
        work=workplace.view(engine,cid,result,now) if action!="tick" else None
        if work and work["occupied"]:
            reason="居家办公中，卧室电脑已占用"
        return dict(work_share=letters.panel(engine,cid,result,now) if action!="tick" else None,writing=column_ai.view(engine,cid,result,now) if action!="tick" else None,starpost_status=starpost_status.snapshot(engine,cid) if action!="tick" else None,material_auto=bool(result.get("material_auto")),material_refs=result.get("materials",{}),workplace=work,trip_planning=bool((task or {}).get("planning")),trip_enabled=bool(result.get("trip_desk",{}).get("enabled")),trip_saved=result.get("trip_desk",{}).get("saved"),leisure_selected=routed, leisure_model_ready=bool(routed and routes and routes.identity("leisure")),
                    leisure_peer_fresh=bool((not view.social_cid or view.social_cid==cid) and peer_fresh(view,now)),
                    leisure_choice=last.get("activity",""),review_scope=pid,vision_scope=vision_scope,read_scope=read_scope,active_seconds=film_book.duration(task) if task and task.get("video") else None,film=film_book.view(result,now.date().isoformat()),social=social,pocket=mailbox,column=column.view(result),desktop=desktop.view(result,cid),pc=pc_games.view(result,now),shelf=shelf.view(result,stamp),character_id=cid, enabled=result["enabled"], online_access=result.get("online", False),
                    combined=bool(result.get("combined") or (task or {}).get("combined")),
                    cloud_ready=bool(cloud_ready and pid),
                    cloud_frame=bool(result.get("cloud_frame") or (task or {}).get("cloud_frame")),
                    local_media=bool(result.get("local_media") or (task or {}).get("local_media")),
                    video_discovery=True,video_configured=bool(pid),video_review=bool(result.get("review_pid") or (task or {}).get("review_pid")),
                    video_queue=result.get("video_queue"), video_active=(task or {}).get("video"),
                    diary_mode=result.get("diary_mode","off"),watch_diary=result.get("watch_diary",[]),
                    video_record=result.get("video_record"),video_memories=result.get("video_memories",[]),
                    video_link=bool(result.get("video_link") or (task or {}).get("video_link")),
                    topic=result.get("topic","auto"), sources={k:v[0] for k,v in PAGES.items()},
                    interests=result.get("interests",""), reflect=result.get("reflect",False),
                    article=article, starpost_guard=bool(getattr(engine,"starpost_directory","")),
                    attempts=result.get("attempts",0) if result.get("day")==now.date().isoformat() else 0,
                    version=result.get("version", 0), status=reason, active=bool(task),
                    remaining=task["ends_at"]-stamp if task else 0,
                    free_seconds=max(0, block["end"]-stamp) if block else 0)
