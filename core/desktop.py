from .pc_clock import checkpoint
from . import day_ideas
from copy import deepcopy
from datetime import date
from random import Random


def _valid_day(day):
    try:
        return date.fromisoformat(day).isoformat() == day
    except (TypeError, ValueError):
        return False


def garden(old, day, seed):
    state = deepcopy(old or {})
    if not _valid_day(day) or day <= state.get("day", ""):
        return state
    pending = state.get("pending")
    flower = "白雏菊"
    customer = "小满"
    if pending:
        state["last_delivery"] = {
            "day": day, "order_id": pending["id"], "flower": pending["flower"],
            "customer": pending["customer"], "restocked": 1, "delivered": 1,
        }
        customer = Random(seed).choice([n for n in ("小满","青禾","阿遥") if n != pending["customer"]])
        flower = Random(seed+"flower").choice([n for n in ("白雏菊","洋桔梗","小苍兰") if n != pending["flower"]])
    state["pending"] = {"id": day, "customer":customer, "flower": flower, "missing": 1}
    state["day"] = day
    return state


def mix(old, day, seed):
    state = deepcopy(old or {})
    if not _valid_day(day) or day <= state.get("day",""):
        return state
    rng = Random(seed)
    state.setdefault("name", "窗边的雨")
    state.setdefault("rain_volume", rng.randint(55, 80))
    state.setdefault("synth_volume", 100-state["rain_volume"])
    if state.get("sessions"):
        state["rain_volume"] = max(15,min(90,state["rain_volume"]+rng.choice([-5,5])))
        state["synth_volume"] = 100-state["rain_volume"]
    state["sessions"] = state.get("sessions", 0) + 1
    state["day"] = day
    return state


THEMES = ("sea","forest","dusk")
ACTIONS = ("desk_theme","mix_on","mix_off","mix_reset")


def update(state, action, arg):
    if action=="forget":
        state.pop("studio",None)
        return
    if action not in ACTIONS:
        return
    studio = dict(state.get("studio",{}))
    if action=="desk_theme":
        if arg not in ("auto",*THEMES):
            raise ValueError("unknown wallpaper")
        studio["theme"]=arg
    elif action=="mix_reset":
        studio.pop("draft",None)
        studio.pop("progress",None)
    else:
        studio["enabled"]=action=="mix_on"
    if action in ("mix_off","mix_reset") and (state.get("task") or {}).get("mix"):
        state["task"]=None
    state["studio"]=studio


def eligible(engine,cid,state,now,task,*,feature="studio"):
    studio=state.get(feature,{})
    if (not studio.get("enabled") or studio.get("day","")>=now.date().isoformat()
            or state.get("video_queue") or state.get("manual_page") or state.get("pc",{}).get("queue")
            or state.get("topic","auto") not in ("auto","explore")
            or task["ends_at"]-task["started_at"]<300):
        return False
    plan,b,_=engine.get_current_block(cid,now)
    if not b or b.poi_id not in day_ideas.homes(engine) or any(
            w in b.activity for w in ("生病","健康休息","会议","照顾","复习","养病","办公","工作")):
        return False
    if getattr(engine,"health_enabled",False) and engine.storage.get_setting(
            "daily_life:"+cid,{}).get("health",{}).get("sick"):
        return False
    return not any(x is not b and x.status!="cancelled" and x.start_at<b.end_at
                   and x.end_at>b.start_at for x in plan.blocks)


def begin(engine,cid,state,task,now,chosen=False):
    if not eligible(engine,cid,state,now,task):
        return
    studio=dict(state["studio"])
    day=now.date().isoformat()
    if not chosen:
        text=(getattr(engine.storage.load_profile(cid),"persona_summary","") or "")+" "+state.get("interests","")
        rain="雨" in (engine.get_current_block(cid,now)[0].weather_summary or "")
        likes=any(w in text for w in ("音乐","混音","雨声","钢琴","作曲","白噪音"))
        if any(w in text for w in ("讨厌雨声","不喜欢音乐","讨厌音乐","不想混音")):
            return
        chance=.12+.32*likes+.24*rain+.1*bool(studio.get("draft"))
        if Random(cid+task["block_key"]+"studio").random()>=chance:
            return
    studio["day"]=day
    state["studio"]=studio
    task.update(activity="rain_mix",mix=True,checkpoint=task["started_at"])


def advance(state,cid,task,stamp,now):
    studio=dict(state["studio"])
    studio=dict(state["studio"])
    elapsed=checkpoint(state,task,stamp,day=studio.get("day"),now=now)
    if not elapsed:
        return
    studio["progress"]=studio.get("progress",0)+elapsed
    if studio["progress"]>=180:
        studio["draft"]=mix(studio.get("draft"),studio["day"],cid+studio["day"])
        studio["progress"]=0
        state["task"]=None
    state["studio"]=studio


def view(state,cid):
    studio=state.get("studio",{})
    theme=studio.get("theme","auto")
    return dict(theme=theme,wallpaper=Random(cid).choice(THEMES) if theme=="auto" else theme,
                active=bool((state.get("task") or {}).get("mix")),enabled=bool(studio.get("enabled")),
                progress=studio.get("progress",0),draft=studio.get("draft"),
                garden=state.get("pc",{}).get("garden"))
