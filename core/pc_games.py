"""Offline, fictional desktop game sessions."""
from copy import deepcopy
import json
import random
import re
from urllib.parse import urlencode

from .pc_clock import checkpoint
from . import day_ideas, video_feedback, pc_portable

def outcome(seed, skill):
    rng = random.Random(str(seed))
    skill = max(0, min(20, float(skill)))
    score = min(100, rng.randint(0, 85) + round(skill * 0.75))
    return score >= 50, score

LIBRARY = {
    "garden": ("云朵花房","经营","搭配花材，完成小店订单",("花","植物","经营","田园","园艺","自然","种田")),
    "beacon": ("星港信标","解谜","推理航线，点亮归港信标",("解谜","推理","星空","宇宙","天文","逻辑","策略")),
    "beat": ("雨巷节拍","节奏","听着雨声，接住每一个节拍",("节奏","音乐","钢琴","唱歌","音游","吉他")),
}
ACTIONS = ("pc_import","pc_undo","pc_on","pc_off","pc_pick","pc_cancel","pc_link","pc_unlink","pc_reset","pc_auto")
DURATION = 300


def update(state, action, arg, stamp):
    if action not in (*ACTIONS,"stop","disable","forget","tick"):
        return
    if action in ACTIONS and not state.get("enabled") and action not in ("pc_reset","pc_off","pc_unlink","pc_import","pc_undo"):
        raise ValueError("device disabled")
    pc = deepcopy(state.get("pc",{}))
    if action in ("pc_import","pc_undo"):
        if (state.get("task") or {}).get("game"):
            raise ValueError("game busy")
        pc_portable.transfer(pc,action,arg,state.get("enabled",False))
        state["pc"]=pc
        return
    if not 0 <= stamp-pc.get("queued_at",0)<86400:
        pc.pop("queue",None)
        pc.pop("queued_at",None)
    if action in ("pc_reset","forget"):
        pc = dict(enabled=pc.get("enabled",True),day=pc.get("day"),starts=pc.get("starts",0))
    if action in ("pc_off","disable","pc_cancel"):
        pc.pop("queue",None)
        pc.pop("queued_at",None)
    if action in ("pc_on","pc_off"):
        pc["enabled"]=action=="pc_on"
    if action=="pc_unlink" and (state.get("task") or {}).get("game"):
        state["task"]["linked"]=False
    if action in ("pc_off","disable","pc_unlink","pc_link"):
        pc["link"]=action=="pc_link"
    if action in ("pc_reset","pc_off") and (state.get("task") or {}).get("game"):
        state["task"]=None
    if action in ("pc_pick","pc_auto","pc_link"):
        if not pc.get("enabled",True):
            raise ValueError("computer disabled")
        if action=="pc_pick":
            if (state.get("task") or {}).get("game"):
                raise ValueError("game in progress")
            if not isinstance(arg,str) or arg not in LIBRARY:
                raise ValueError("unknown game")
            pc.update(queue=arg,queued_at=stamp)
        if action=="pc_auto":
            if arg not in ("auto",*LIBRARY):
                raise ValueError("unknown preference")
            if pc.get("favorite","auto")!=arg:
                pc.pop("rollback",None)
            pc["favorite"]=arg
    if pc or "pc" in state:
        state["pc"]=pc


def refuses(text):
    return any(word in text for word in ("讨厌游戏","不玩游戏","不喜欢游戏","不爱玩游戏","不喜欢玩游戏","讨厌玩游戏","不想玩游戏","拒绝玩游戏","不爱游戏"))


def explore(cid, day, rate=.20):
    if not isinstance(cid,str) or not cid or not isinstance(day,str) or not day:
        raise ValueError("invalid exploration identity")
    if isinstance(rate,bool) or not isinstance(rate,(float,int)) or not 0 <= rate <= 1:
        raise ValueError("invalid probability")
    seed = f"digital-life:explore:v1:{cid}:{day}"
    return random.Random(seed).random() < rate


def trial(engine, cid, state, day, rate=.20):
    pc=state.get("pc",{})
    if (state.get("invite_mode")!="auto" or not pc.get("enabled",True)
            or pc.get("favorite","auto")!="auto" or pc.get("queue")
            or state.get("manual_page") or state.get("video_queue")
            or pc.get("day")==day and pc.get("starts",0)
            or not explore(cid,day,rate)):
        return None
    profile=engine.storage.load_profile(cid)
    text=(getattr(profile,"persona_summary","") or "")+" "+state.get("interests","")
    if refuses(text):
        return None
    return select(pc,text,f"sample:{cid}:{day}")


def select(pc, text, seed):
    if pc.get("queue"):
        return pc["queue"]
    rng=random.Random(seed)
    def affinity(k):
        save=pc.get("saves",{}).get(k,{})
        taste=sum(word in text for word in LIBRARY[k][3])
        return (1+2*int(k=="garden" and bool(pc.get("garden")))+min(taste,3)*3+int(pc.get("favorite")==k)*9
                +int(bool(save.get("progress")))*6+min(save.get("wins",0),3)
                +max(-.75,min(3,save.get("taste",0))))
    return rng.choices(list(LIBRARY),weights=[affinity(k) for k in LIBRARY])[0]


def begin(engine,cid,state,task,now,*,chosen=False):
    pc=state.get("pc",{})
    day=now.date().isoformat()
    if (not pc.get("enabled",True) or task.get("idea") or state.get("video_queue")
            or state.get("manual_page") or task["ends_at"]-task["started_at"] < 420
            or pc.get("day")==day and pc.get("starts",0)>=2):
        return
    queued=pc.get("queue")
    if state.get("online") and state.get("topic","auto") not in ("auto","explore"):
        return
    plan,b,_=engine.get_current_block(cid,now)
    if not b or b.poi_id not in day_ideas.homes(engine) or any(
            word in b.activity for word in ("生病","健康休息","会议","照顾","复习","养病")):
        return
    daily = engine.storage.get_setting("daily_life:"+cid,{})
    if getattr(engine,"health_enabled",False) and daily.get("health",{}).get("sick"):
        return
    if any(other is not b and other.status!="cancelled"
           and other.start_at<b.end_at and other.end_at>b.start_at for other in plan.blocks):
        return
    profile=engine.storage.load_profile(cid)
    text=(getattr(profile,"persona_summary","") or "")+" "+state.get("interests","")
    seed=json.dumps([cid,task["block_key"]])
    interested=any(s in text for s in ("游戏","电竞","电玩","音游","解谜","种田","玩家","打机"))
    resume=any(v.get("progress") for v in pc.get("saves",{}).values())
    if not queued:
        if refuses(text):
            return
        if not (interested or (pc.get("garden",{}).get("day",day)<day and not (pc.get("day")==day and pc.get("starts"))) or resume or pc.get("favorite","auto")!="auto"):
            sample = trial(engine,cid,state,day)
            if not sample:
                return
            queued = sample
        elif chosen:
            pass
        elif state.get("online") and state.get("day")==day and state.get("attempts",0)<2:
            if random.Random(seed).random() >= .45:
                return
        elif state.get("online") and state.get("day")!=day:
            return
        elif not resume and random.Random(seed).random() >= .75:
            return
    k=queued or select(pc,text,seed)
    if pc.get("day")!=day:
        pc.update(day=day,starts=0)
    pc["starts"]+=1
    pc.pop("queue",None)
    pc.pop("queued_at",None)
    save=pc.setdefault("saves",{}).setdefault(k,dict(rounds=0,wins=0,best=0,progress=0))
    save.setdefault("seed",seed)
    task.update(game=k,activity="pc_game",checkpoint=task["started_at"],
                linked=bool(pc.get("link")),manual=bool(queued))
    state["pc"]=pc


def advance(state,task,stamp):
    """Only scheduler checkpoints count. Never credit overnight or missed sessions."""
    pc=state["pc"]
    k=task["game"]
    save=pc["saves"][k]
    elapsed=checkpoint(state,task,stamp,cap=210)
    if not elapsed:
        return
    save["progress"]+=elapsed
    if save["progress"]<DURATION:
        return
    won,score=outcome(save.pop("seed"),save["rounds"])
    if state.get("invite_mode")=="auto":
        # Small bounded changes after a completed simulation only.
        save["taste"]=max(-3,min(3,save.get("taste",0)+(1 if won else -1)))
    pc.pop("rollback",None)
    save.update(rounds=save["rounds"]+1,wins=save["wins"]+int(won),
                best=max(save["best"],score),progress=0)
    linked=pc.get("link") and task["linked"]
    record=dict(key=k,won=won,score=score,at=stamp,linked=bool(linked))
    pc["history"]=([record]+pc.get("history",[]))[:5]
    state["task"]=None
    return record if linked else None


def view(state,now):
    pc=state.get("pc",{})
    current=(state.get("task") or {}).get("game")
    return dict(enabled=pc.get("enabled",True), link=bool(pc.get("link")),
        portable=pc_portable.export(pc), canUndo=pc_portable.valid(pc.get("rollback")),
        active=current, favorite=pc.get("favorite","auto"),
        queue=pc.get("queue") if 0<=now.timestamp()-pc.get("queued_at",0)<86400 else None,
        duration=DURATION, starts=pc.get("starts",0) if pc.get("day")==now.date().isoformat() else 0,
        history=pc.get("history",[])[:5],
        games=[dict(key=k,title=v[0],genre=v[1],description=v[2],
                    **{field:pc.get("saves",{}).get(k,{}).get(field,0)
                       for field in ("rounds","wins","best","progress","taste")}) for k,v in LIBRARY.items()])


def notify(engine,cid,record):
    """Only the transaction that completed a round may notify, with no retries."""
    view=engine._local_peer_views.get(cid,engine)
    if getattr(view,"social_cid","") not in ("",cid,None):
        return
    base=getattr(view,"emotion_engine_url","")
    suffix="?"+urlencode({"character_id":cid})
    try:
        hint=video_feedback._local(base,"/mood_prompt_hint"+suffix)
        if hint.get("enabled") is not True or hint.get("character_id",cid)!=cid:
            return
        state=engine.storage.get_setting("digital:v1:"+cid,{})
        pc=state.get("pc",{})
        if not state.get("enabled") or not pc.get("link") or record not in pc.get("history",[]):
            return
        title=LIBRARY[record["key"]][0]
        result="过关了，有点开心" if record["won"] else "未过关，有点遗憾"
        video_feedback._local(base,"/actions/life_event"+suffix,dict(
            character_id=cid,event_type="game",reason=f"模拟游戏《{title}》{result}",
            deltas=[dict(axis="valence",dir="up" if record["won"] else "down",tier="low")]))
    except Exception:
        return


def asking(text):
    return bool(any(v[0] in text for v in LIBRARY.values()) or
                re.search("游戏.{0,10}(战绩|输|赢|玩|过关|成绩|几分)|玩.{0,8}游戏|最近.{0,5}战绩",text))


def recall(pc,text,stamp):
    if not pc.get("enabled",True) or not asking(text):
        return ""
    named = {k for k,v in LIBRARY.items() if v[0] in text}
    for rec in pc.get("history",[]):
        k=rec.get("key")
        if k not in LIBRARY or (named and k not in named) or not 0<=stamp-rec.get("at",0)<86400:
            continue
        outcome_text="过关" if rec["won"] else "未过关"
        return f"【虚拟电脑·模拟游戏】最近一局《{LIBRARY[k][0]}》{outcome_text}，{int(rec['score'])} 分。仅引用此模拟结果，不虚构实机经历。"
    return ""
