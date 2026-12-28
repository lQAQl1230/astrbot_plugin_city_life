"""One foreground activity per city slot. All adapters run in the device transaction."""
from copy import deepcopy
from dataclasses import dataclass
from typing import Callable

from . import column, day_ideas, desktop, pc_games, trip_desk


@dataclass(frozen=True)
class Activity:
    marker: str
    choices: tuple
    probe: Callable
    begin: Callable
    advance: Callable
    actions: tuple
    update: Callable


def validate(registry):
    markers, choices, actions = set(), {"invite","rest","read","video"}, set()
    for item in registry:
        if not item.marker or item.marker in markers:
            raise ValueError("duplicate or missing activity marker")
        markers.add(item.marker)
        if not item.choices:
            raise ValueError("activity needs a choice")
        for values, seen in ((item.choices,choices),(item.actions,actions)):
            for value in values:
                if not value or value in seen:
                    raise ValueError("duplicate or missing activity key")
                seen.add(value)


def game_option(engine,cid,state,now,task):
    trial=dict(task)
    pc_games.begin(engine,cid,deepcopy(state),trial,now,chosen=True)
    return "game" if trial.get("game") else ""


def advance_game(state,cid,task,stamp,now):
    key=task["game"]
    save=state["pc"]["saves"][key]
    before=save["rounds"]
    notice=pc_games.advance(state,task,stamp)
    completed=save["rounds"]>before
    if completed and key=="garden":
        day=now.date().isoformat()
        state["pc"]["garden"]=desktop.garden(state["pc"].get("garden"),day,cid+day)
    return bool(completed and task.get("joint")),notice


# Order is the offline fallback priority. A model-selected action never falls
# through to another app. The legacy marker remains the on-disk discriminator.
REGISTRY=(
    Activity("planning",("trip",),
             lambda e,c,s,n,t: "trip" if trip_desk.eligible(e,c,s,n,t) else "",
             lambda e,c,s,t,n,k: trip_desk.begin(e,c,s,t,n,k=="trip"),
             lambda s,c,t,stamp,n: trip_desk.advance(s,t,stamp,n),
             trip_desk.ACTIONS,lambda s,a,v,stamp: trip_desk.update(s,a)),
    Activity("column",("write","study"),column.option,column.begin,
             lambda s,c,t,stamp,n: column.advance(s,t,stamp,n),
             column.ACTIONS,lambda s,a,v,stamp: column.update(s,a)),
    Activity("mix",("mix",),
             lambda e,c,s,n,t: "mix" if desktop.eligible(e,c,s,n,t) else "",
             lambda e,c,s,t,n,k: desktop.begin(e,c,s,t,n,chosen=k=="mix"),
             desktop.advance,desktop.ACTIONS,lambda s,a,v,stamp: desktop.update(s,a,v)),
    Activity("game",("game",),game_option,
             lambda e,c,s,t,n,k: pc_games.begin(e,c,s,t,n,chosen=k=="game"),
             advance_game,pc_games.ACTIONS,pc_games.update),
)
validate(REGISTRY)
CHOICES=tuple(key for item in REGISTRY for key in item.choices)
ACTIONS=tuple(key for item in REGISTRY for key in item.actions)


def update(state,action,arg,stamp):
    if action in ACTIONS and not state.get("enabled") and action not in pc_games.ACTIONS:
        raise ValueError("device disabled")
    for item in REGISTRY:
        if action=="forget" or action in item.actions or (item.marker=="game" and action in ("stop","disable","tick")):
            item.update(state,action,arg,stamp)


def owner(task):
    if not task:
        return None
    return next((item for item in REGISTRY if task.get(item.marker)),None)


def conflict(task):
    if not task:
        return False
    count=sum(bool(task.get(item.marker)) for item in REGISTRY)
    return count>1 or bool(count and any(task.get(k) for k in ("video","screen","token","life_kind")))


def options(engine,cid,state,now,trial):
    choices=[]
    for item in REGISTRY:
        choice=item.probe(engine,cid,state,now,trial)
        if choice in item.choices:
            choices.append(choice)
    return choices


def begin(engine,cid,state,task,now,choice,block,previous):
    if owner(task) or any(task.get(k) for k in ("joint","screen","video","token","life_kind")):
        return
    for item in REGISTRY:
        if choice and choice not in item.choices:
            continue
        if item.marker=="game" and not choice:
            day_ideas.begin(engine,cid,state,now,block,task,previous)
            if task.get("idea"):
                return
        item.begin(engine,cid,state,task,now,choice)
        if owner(task) or choice:
            return


def advance(state,cid,stamp,now):
    task=state.get("task")
    if conflict(task):
        state["task"]=None
        return False,None
    item=owner(task)
    if item:
        result=item.advance(state,cid,task,stamp,now)
        if result is not None:
            return result
    return False,None



def hints(allowed,state):
    prompt=""
    if "trip" in allowed:
        prompt+="\ntrip 是在卧室电脑比较两地旅行计划，不购票。"
    if "write" in allowed:
        prompt+="\nwrite 是在电脑上练习写一篇城市微专栏。"
    if "study" in allowed:
        prompt+="\nstudy 是继续一篇已有的原稿，练习改写一个句子。"
    if "mix" in allowed:
        prompt+="\nmix 是在卧室电脑调雨声与合成器，可随时放下。"
        if state["studio"].get("draft") or state["studio"].get("progress"):
            prompt+="已有草稿，可接着调整。"
    return prompt
