"""Offline destination comparison. Never book, allocate funds in storage or change plans."""
from datetime import timedelta
from random import Random
from .pc_clock import checkpoint
from . import materials, daily_life, desktop, funds
from .career_travel import TRAVEL_DESTINATIONS, CareerState
from .models import DailyPlan, parse_iso_dt
from .planner import schedule_work_shift

PLACES={k:v for k,v in TRAVEL_DESTINATIONS.items() if v.country=="中国" and "train" in v.routes}
ACTIONS=("trip_desk_on","trip_desk_off","trip_desk_clear")


def compare(fare,saved,free):
    return dict(savings_gap=round(max(0,fare-saved),2),
                payment_gap=round(max(0,fare-saved-free),2))


def pair(cid,goal,text,prior=()):
    def score(k):
        d=PLACES[k]
        return (d.name==goal,k in prior,sum(x in text for x in (d.name,d.attraction,d.souvenir)),
                int(d.routes["train"].cost<=260),Random(cid+k).random())
    ranked=sorted(PLACES,key=score,reverse=True)
    if not prior and not any(x in text for k in ranked[1:] for x in (PLACES[k].name,PLACES[k].attraction,PLACES[k].souvenir)):
        if PLACES[ranked[0]].routes["train"].cost<=260:
            return [ranked[0],Random(cid+ranked[0]).choice([k for k in ranked if "flight" in PLACES[k].routes])]
    return ranked[:2]


def update(state,action):
    if action=="forget":
        state.pop("trip_desk",None)
    elif action in ACTIONS:
        log=dict(state.get("trip_desk",{}))
        if action=="trip_desk_clear":
            log={k:log[k] for k in ("enabled","day") if k in log}
        else:
            log["enabled"]=action=="trip_desk_on"
        state["trip_desk"]=log
        if action!="trip_desk_on" and (state.get("task") or {}).get("planning"):
            state["task"]=None


def eligible(engine,cid,state,now,task):
    if not desktop.eligible(engine,cid,state,now,task,feature="trip_desk"):
        return False
    text=(engine.storage.load_profile(cid).persona_summary or "")+" "+state.get("interests","")
    return not any(w in text for w in ("不想旅行","讨厌旅行","不喜欢旅行"))


def begin(engine,cid,state,task,now,chosen):
    if not eligible(engine,cid,state,now,task):
        return
    info=engine.storage.get_setting("daily_life:"+cid,{}).get("choices",{})
    goal=info.get("funds",{}).get("travel",{}).get("name")
    text=(engine.storage.load_profile(cid).persona_summary or "")+" "+state.get("interests","")
    likes=any(x in text for x in ("旅行","风景","旅游","远行","探索"))
    if not chosen and Random(cid+task["block_key"]+"trip").random()>=.08+.15*bool(goal)+.2*likes:
        return
    state["trip_desk"]=dict(state["trip_desk"],day=str(now.date()))
    suggested=materials.city(materials.take(engine,cid,state,"trip",now))
    task.update(activity="trip_plan",planning=pair(cid,goal,text,[suggested] if suggested else ()),checkpoint=task["started_at"],elapsed=0)


def advance(state,task,stamp,now):
    log=dict(state["trip_desk"])
    elapsed=checkpoint(state,task,stamp,day=log.get("day"),now=now)
    if not elapsed:
        return
    task["elapsed"]+=elapsed
    if task["elapsed"]>=180:
        state["trip_desk"]=dict(log,places=task["planning"],saved=log["day"])
        state["task"]=None


def calendar(engine,cid,profile,now):
    store=engine.storage
    career=store.load_career_state(cid) or CareerState.for_character(cid)
    parse=lambda x:parse_iso_dt(x,engine.tz_name)
    busy=[(parse(t.departure_at),parse(t.completed_at)) for t in store.list_travel_trips(cid)]
    for offset in range(10):
        day=str(now.date()+timedelta(days=offset))
        plan=store.load_plan(cid,day) or DailyPlan(cid,day,"")
        blocks=list(plan.blocks)
        if career.job_id:
            shift=schedule_work_shift(plan,profile,career.job_id,engine.tz_name,
                                      job=career.resolve_job(career.job_id))
            if shift:
                blocks.append(shift)
        for b in blocks:
            if b.status!="cancelled" and (b.job_id or b.meetup_id or b.block_kind=="work"):
                busy.append((parse(b.start_at),parse(b.end_at)))
        for m in store.list_meetups_for_date(day):
            if cid in m.participants and m.status!="cancelled":
                busy.append((parse(m.start_at),parse(m.end_at)))
    return busy


def window(now,busy,hours,wake):
    # Seven future days. One day on site plus both simulated transit legs.
    for offset in range(1,8):
        day=now+timedelta(days=offset)
        for hour in sorted({max(wake,h) for h in (9,14,19)}):
            start=day.replace(hour=hour,minute=0,second=0,microsecond=0)
            end=start+timedelta(days=1,hours=2*hours)
            if all(a>=end or b<=start for a,b in busy):
                return dict(start=start.isoformat(),end=end.isoformat())
    return None


def shared_window(engine,cid_a,cid_b,now,hours=0,stay_days=0,duration_hours=2,days=7):
    """Find the first common free interval using each character's normal calendar."""
    if not cid_a or not cid_b or cid_a == cid_b or days < 1:
        return None
    profiles=[engine.storage.load_profile(cid) for cid in (cid_a,cid_b)]
    if not all(profiles):
        return None
    busy=[]
    for cid,profile in zip((cid_a,cid_b),profiles):
        busy.extend(calendar(engine,cid,profile,now))
    wake = max(9, *(p.wake_hour for p in profiles))
    sleep = min(p.sleep_hour or 24 for p in profiles)
    duration = timedelta(days=stay_days, hours=2*hours+duration_hours)
    if duration <= timedelta(0) or wake >= sleep or sleep > 24:
        return None
    horizon = now.replace(hour=0, minute=0, second=0, microsecond=0)+timedelta(days=10)
    busy.sort()
    for offset in range(1, min(days, 7)+1):
        day = (now+timedelta(days=offset)).replace(hour=0, minute=0, second=0, microsecond=0)
        start = day+timedelta(hours=wake)
        limit = day+timedelta(hours=sleep)
        for left, right in busy:
            if left >= start+duration:
                break
            start = max(start, right)
        end = start+duration
        if start < limit and (stay_days or end <= limit) and end <= horizon:
            return dict(start=start.isoformat(),end=end.isoformat())
    return None


def browse(engine,cid,now):
    store=engine.storage
    if not isinstance(cid,str) or not cid or not (profile:=store.load_profile(cid)):
        raise ValueError("unknown character")
    with store._connect() as db:
        row=db.execute("SELECT balance FROM wallets WHERE character_id=?",(cid,)).fetchone()
        balance=row[0] if row else 100
        goals=daily_life._read(db,cid).get("choices",{}).get("funds",{})
        ctx=funds.context(db,cid)
    free=funds.distribute(goals,balance)
    goal=goals.get("travel",{})
    saved=goal.get("saved",0)
    state=store.get_setting("digital:v1:"+cid,{})
    log=state.get("trip_desk",{})
    suggested=materials.city(materials.find(engine,cid,state,state.get("materials",{}).get("trip")))
    keys=pair(cid,goal.get("name"),ctx["persona"]+" "+ctx["interests"],[suggested] if suggested else log.get("places",()))
    busy=calendar(engine,cid,profile,now)
    rows=[]
    for k in keys:
        dest=PLACES[k]
        routes=[]
        for mode,route in dest.routes.items():
            fare=round(2*route.cost,2)
            costs=compare(fare,saved,free)
            costs["payment_gap"]=max(costs["payment_gap"],round(fare+funds.RESERVE-balance,2))
            slot=window(now,busy,route.transit_hours,profile.wake_hour)
            routes.append(dict(mode=mode,fare=fare,hours=route.transit_hours,slot=slot,
                               ready=bool(slot and not ctx["debt"] and not costs["payment_gap"]),**costs))
        rows.append(dict(name=dest.name,attraction=dest.attraction,target=dest.name==goal.get("name"),routes=routes))
    return dict(character_id=cid,rows=rows,saved=saved,free=free,debt=bool(ctx["debt"]),
                reserve=funds.RESERVE,planned=log.get("saved") if set(keys)==set(log.get("places",())) else None)

