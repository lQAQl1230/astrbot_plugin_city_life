"""Local optional next-day ideas. No fetched text, model request or extra device tick."""
from datetime import datetime, timedelta
import json
import math
from . import shelf, life_ideas
from .models import parse_iso_dt

IDEAS = {
    "cat": "画一只猫的表情速写",
    "moon": "整理一页月相观察笔记",
    "mars": "给想象中的火星旅行画张地图",
    "python": "在纸上写个小程序的思路",
    "html": "给自己的小主页画张草图",
    "ocean": "画一张鲸类小卡片",
    "art": "试着搭配一组水彩色板",
    "music": "哼一段喜欢的旋律",
    "book": "给喜欢的小说人物写两句短评",
}



def pick_topic(weights, allowed, recent):
    best_topic, best_score = None, 0
    for topic in allowed:
        if topic in recent:
            score = weights.get(topic, 0)
            if type(score) in (float,int) and math.isfinite(score) and score > best_score:
                best_topic, best_score = topic, score
    return best_topic


def allowed(engine, cid, state):
    view = engine._local_peer_views.get(cid, engine)
    return (state.get("enabled") and state.get("day_ideas") and
            getattr(view, "social_cid", "") in ("", None, cid) and
            view.daily_enabled and view.social_autonomy_enabled and
            engine.get_panel_settings().get("enable_ai_autonomy", True))


def topic(state, now, target, at):
    if target not in (now.date(), now.date()+timedelta(days=1)):
        return None
    if state.get("idea_used") == target.isoformat():
        return None
    previous = target - timedelta(days=1)
    cutoff = now.replace(hour=0,minute=0,second=0,microsecond=0) + (target-now.date())
    stamp = min(now.timestamp(),cutoff.timestamp()-.001)
    recent = set()
    for item in state.get("shelf",[]):
        for ts in [item["at"], *item.get("returns",[])]:
            if (ts <= stamp and 0 <= at.timestamp()-ts < shelf.DAY and
                    datetime.fromtimestamp(ts,now.tzinfo).date()==previous):
                recent.add(item["topic"])
    for item,w in shelf.trained(state,stamp):
        ts=item["at"]
        if w>0 and 0<=at.timestamp()-ts<shelf.DAY and datetime.fromtimestamp(ts,now.tzinfo).date()==previous:
            recent.add(item["topic"])
    keys = [k for k in shelf.active(state,now.timestamp()) if k in IDEAS]
    return pick_topic(shelf.weights(state,stamp),keys,recent)


def next_plan_hint(engine, cid, now, day):
    # The planner receives no personal topic or article. Keep the block optional.
    if day != (now.date()+timedelta(days=1)).isoformat():
        return ""
    state = engine.storage.get_setting("digital:v1:"+cid,{})
    if not allowed(engine,cid,state):
        return ""
    earliest = (now+timedelta(days=1)).replace(hour=7,minute=0,second=0,microsecond=0)
    if topic(state,now,earliest.date(),earliest):
        return "若原有安排允许，可留一段白天在家自由放松的时间（至少十分钟），不挤占工作、旅行、约会或休息，不安排联网或消费。"
    return ""


def homes(engine):
    city = engine.storage.load_city_map()
    return {"home"} | ({p.poi_id for p in city.pois if p.category=="home"} if city else set())


def slot(plan, state, now, tz, home_ids):
    if not plan or plan.date not in (now.date().isoformat(),(now.date()+timedelta(days=1)).isoformat()):
        return None
    from .digital import leisure
    for block in sorted(plan.blocks,key=lambda b:b.start_at):
        start = parse_iso_dt(block.start_at,tz)
        end = parse_iso_dt(block.end_at,tz)
        if getattr(block,"free_time",None) is not None:
            from .free_time import bounds
            span = bounds(block,tz)
            if not span:
                continue
            start,end = span
        if (not leisure(block,start) or block.status=="cancelled" or block.poi_id not in home_ids
                or block.activity_cost
                or start.date().isoformat()!=plan.date or end.date()!=start.date()
                or end > end.replace(hour=23,minute=0,second=0,microsecond=0)
                or (end-start).total_seconds()<600
                or any(word in block.activity for word in ("健康休息","生病","用药","陪伴","聚会","会议","健身","学习","游戏","购物","观影","看电影"))):
            continue
        # In the planner, a travel time can describe the commute *before*
        # the leisure block. Only use it if it fits entirely in the gap.
        if block.travel_minutes or block.travel_cost:
            previous = [parse_iso_dt(p.end_at,tz) for p in plan.blocks
                        if p is not block and p.status!="cancelled" and p.start_at<block.start_at]
            if not previous or (start-max(previous)).total_seconds()<max(3,block.travel_minutes)*60:
                continue
        if any(other is not block and other.status!="cancelled"
               and parse_iso_dt(other.start_at,tz)<end and parse_iso_dt(other.end_at,tz)>start
               for other in plan.blocks):
            continue
        # Do not move the idea later when the first eligible block has passed.
        if (end-now).total_seconds()<60 or block.status=="completed":
            return None
        key = json.dumps([plan.date,block.block_id,block.start_at])
        if key in state.get("used_blocks",[]):
            return None
        chosen = topic(state,now,start.date(),max(start,now))
        if chosen:
            return key, chosen
        return None
    return None


def annotate(engine,cid,now,pairs):
    state = engine.storage.get_setting("digital:v1:"+cid,{})
    if not allowed(engine,cid,state):
        return
    home_ids = homes(engine)
    for plan,rows in pairs:
        if not plan or plan.character_id!=cid:
            continue
        idea=slot(plan,state,now,engine.tz_name,home_ids)
        if idea:
            for row in rows:
                if json.dumps([plan.date,row["block_id"],row["start_at"]])==idea[0]:
                    start = parse_iso_dt(row["start_at"],engine.tz_name)
                    kind = life_ideas.pick(engine,cid,state,idea[1],now,max(now,start))
                    if kind and (state.get("video_queue") or (state.get("online") and state.get("manual_page"))):
                        break
                    row["interest_idea"] = (life_ideas.ACTIONS[idea[1]][kind] if kind else IDEAS[idea[1]])
                    break


def begin(engine,cid,state,now,block,task,previous):
    if (not state.get("day_ideas") or state.get("video_queue") or not block
            or block["end"]-now.timestamp()<60):
        return
    plan=engine.storage.load_plan(cid,now.date().isoformat())
    if not plan or plan.character_id!=cid:
        return
    idea=slot(plan,previous,now,engine.tz_name,homes(engine))
    if idea and block["key"]==idea[0]:
        state["idea_used"]=plan.date
        task["idea"]=idea[1]
        kind = life_ideas.pick(engine,cid,previous,idea[1],now,now)
        if kind and not (state.get("online") and state.get("manual_page")):
            task["life_kind"] = kind
            last = previous.get("life_hint") or {}
            same = (last.get("topic")==idea[1] and last.get("kind")==kind
                    and 0 <= now.timestamp()-last.get("at",0) < 7*shelf.DAY)
            state["life_hint"] = dict(topic=idea[1], kind=kind, day=plan.date,
                                      repeat=2 if same else 1, at=now.timestamp())
