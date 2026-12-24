"""Three earmarks against one wallet. No transfers or synthetic income."""
import json
from datetime import timedelta
from .career_travel import TRAVEL_DESTINATIONS
from .wardrobe import OUTFIT_CATALOG
from . import daily_choices as dc
from . import long_goal

RESERVE = 150
KEYS = ("travel", "goods", "outfit")
LABEL = dict(travel="旅行", goods="物品", outfit="衣服")

def allocate(available, goals):
    keys = ("travel", "goods", "outfit")
    cents = max(0, int(round(available * 100)))
    result = {}
    targets = {}

    for key in keys:
        goal = goals.get(key, {})
        price = max(0, int(round(goal.get("price", 0) * 100)))
        saved = max(0, int(round(goal.get("saved", 0) * 100)))
        saved = min(price, saved)
        result[key] = saved
        targets[key] = max(0, price - saved)

    original = result.copy()
    total_saved = sum(result.values())
    if total_saved > cents:
        for key in keys:
            result[key] = result[key] * cents // total_saved
        remainder = cents - sum(result.values())
        for key in keys:
            if remainder == 0:
                break
            if result[key] >= original[key]:
                continue
            result[key] += 1
            remainder -= 1
        return {key: value / 100 for key, value in result.items()}

    cents -= total_saved

    while cents:
        active = [key for key in keys if targets[key] > 0]
        if not active:
            break

        weights = {
            key: max(0, goals.get(key, {}).get("weight", 0))
            for key in active
        }
        if sum(weights.values()) == 0:
            break

        weight_total = sum(weights.values())
        shares = {key: cents * weights[key] // weight_total for key in active}
        distributed = sum(shares.values())
        remainder = cents - distributed

        for key in active:
            if remainder == 0:
                break
            if weights[key] > 0:
                shares[key] += 1
                remainder -= 1

        spent = 0
        for key in active:
            amount = min(targets[key], shares[key])
            result[key] += amount
            targets[key] -= amount
            spent += amount

        if spent == 0:
            break
        cents -= spent

    return {key: value / 100 for key, value in result.items()}


def context(conn, cid):
    def value(sql):
        row = conn.execute(sql, (cid,)).fetchone()
        return json.loads(row[0]) if row else {}

    profile = value("SELECT payload_json FROM character_profiles WHERE character_id=?")
    owned = set()
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='character_wardrobe'").fetchone():
        owned = {r[0] for r in conn.execute(
            "SELECT item_id FROM character_wardrobe WHERE character_id=? AND item_kind='outfit'", (cid,))}
    loan = value("SELECT data_json FROM bank_loans WHERE character_id=?")
    digital = value("SELECT value FROM meta WHERE key='digital:v1:'||?")
    return dict(persona=(profile.get("persona_summary") or "")[:600],
                interests=str(digital.get("interests") or "")[:60],
                owned=owned, debt=loan.get("debt", 0))


def options(state, ctx, catalog):
    owned = {a["name"] for a in state.get("assets", [])}
    items = {k: dict(name=k, price=v["price"], tags=[k, v["purpose"]])
             for k,v in catalog.items() if k not in owned and v["price"] >= .01}
    clothes = {v["name"]: dict(name=v["name"], price=v["price"],
               item_id=v["item_id"], tags=v["style_tags"]+[v["category"]])
               for v in OUTFIT_CATALOG if v["item_id"] not in ctx["_funds"]["owned"]}
    trips = {}
    for dest in TRAVEL_DESTINATIONS.values():
        if dest.country != "中国" or "train" not in dest.routes:
            continue
        trips[dest.name] = dict(name=dest.name, price=2*dest.routes["train"].cost,
                                mode="train", tags=[dest.name, dest.attraction, dest.souvenir])
    return dict(travel=trips, goods=items, outfit=clothes)


def plan(state, ctx, catalog, balance, preference=None):
    facts = ctx["_funds"]
    choices = options(state, ctx, catalog)
    prior = state.get("funds", {})
    prefs = preference if isinstance(preference, dict) else {}
    focus = prefs.get("focus", state.get("focus"))
    if focus not in KEYS:
        focus = None
    state["focus"] = focus
    text = facts["persona"] + facts["interests"]
    hints = {"travel": ("探索","旅行","远行","户外","冒险","风景"),
             "goods": ("游戏","阅读","摄影","科技","宅","收藏"),
             "outfit": ("时尚","服装","穿搭","打扮","漂亮","可爱")}
    goals = {}
    for key, pool in choices.items():
        if not pool:
            continue
        old = prior.get(key, {})
        name = old.get("name")
        if key == "goods" and not name:
            name = (state.get("wish") or {}).get("name")
        requested = prefs.get(key)
        if isinstance(requested, str) and requested in pool:
            name = requested
        if name not in pool:
            rng = dc._rng(ctx, "fund:"+key)
            def rank(item):
                score = sum(t in text for t in item["tags"])
                if key == "travel":
                    score += item["name"] != state.get("last_city")
                    score += item["price"] <= max(520, balance)
                if key == "goods":
                    score += item["name"] in dc.PERSONA_GOODS.get(ctx["character_id"], ())
                    score += item["name"] not in dc.ITEM_CATALOG
                if key == "outfit" and ctx.get("rain"):
                    score += "rain" in item["tags"]
                return score, rng.random()
            name = max(pool.values(), key=rank)["name"]
        goal = {k:v for k,v in pool[name].items() if k!="tags"}
        weight = {"travel":5,"goods":3,"outfit":2}[key]
        weight += min(5, sum(2 for t in hints[key] if t in text))
        reset = prefs.get("rebalance") is True and prefs.get("focus") in KEYS
        goal.update(saved=0 if reset else old.get("saved", 0), weight=weight + (9 if key==focus else 0))
        goals[key] = goal
    state["funds"] = goals
    state["wish"] = {k:goals["goods"][k] for k in ("name","price")} if "goods" in goals else {}
    distribute(goals, balance)
    return choices


def distribute(goals, balance):
    amounts = allocate(round(balance-RESERVE,2), goals)
    for key, goal in goals.items():
        goal["saved"] = amounts[key]
    return round(max(0, balance-RESERVE-sum(amounts.values())), 2)


def summary(state, balance, debt=0):
    goals = state.get("funds", {})
    free = distribute(goals, balance)
    rows = []
    for key in KEYS:
        g = goals.get(key, {})
        ready = bool(g and g["saved"] >= g["price"])
        status = "待选心愿" if not g else "已攒够，等决定" if ready else "储蓄中"
        if g and debt:
            status = "先还贷"
        rows.append(dict(key=key, label=LABEL[key], name=g.get("name", ""),
                         price=g.get("price",0), saved=g.get("saved",0),
                         weight=g.get("weight",0), status=status))
    return dict(rows=rows, free=free, reserve=min(RESERVE,max(balance,0)), reserve_target=RESERVE,
                focus=state.get("focus"), last=state.get("last_goal",""))


def advance(state, ctx, daily, budget, catalog):
    plan(state, ctx, catalog, budget)
    day = ctx["day"]
    if (ctx["hour"] < 6 or ctx.get("busy") or ctx.get("sick") or ctx["_funds"]["debt"]
            or "purchase" in daily["seen"] or state.get("spent_day","") >= day):
        return []
    intent = state.get("intent", {})
    if not intent or not intent.get("day","") <= day <= intent.get("expires",""):
        return []
    key = intent.get("buy")
    goal = state["funds"].get(key)
    if (key not in ("goods","outfit") or not goal or goal["name"] != intent.get("name")
            or intent.get("price", goal["price"]) != goal["price"]):
        state.pop("intent", None)
        state["purchase_hold"] = dict(day=day, reason="商品或价格已变化，等待重新选择")
        return []
    if goal["saved"] < goal["price"]:
        return []
    name = goal["name"]
    if key == "goods":
        state["assets"].append(dict(name=name, last_use=None))
        state["wish"] = {}
    else:
        ctx["_funds"]["acquire"] = goal["item_id"]
    state["spent_day"] = day
    daily["seen"].append("purchase")
    state["last_goal"] = f"{day} · 买下了{name}"
    long_goal.finish(state,key,name,"bought")
    state["funds"].pop(key)
    state.pop("intent", None)
    return [dc._event(day,"purchase",f"用{LABEL[key]}预算买下了{name}。",
                      "purchase" if key=="goods" else "wardrobe",goal["price"],1)]


def prepare(conn, cid, now, state, balance, prefs=None):
    ctx = dict(character_id=cid,seed=cid,day=now.date().isoformat(),_funds=context(conn,cid))
    options = plan(state,ctx,dc._catalog(state,{}),balance,prefs)
    info = summary(state,balance,ctx["_funds"]["debt"])
    info["week"] = long_goal.week(conn,cid,now)
    hold = state.get("purchase_hold") or {}
    if hold.get("day") == now.date().isoformat():
        info["purchase_hold"] = hold["reason"]
    long_goal.describe(state,info,now)
    return info, options


def decision(engine, cid, now, response=None):
    """Quotations are local. Only commit valid model selections, never user-supplied prices."""
    from .daily_life import _read, _key
    writing = response is not None
    with engine.storage._connect(immediate=writing) as conn:
        data = _read(conn,cid)
        state = data.setdefault("choices",{})
        row = conn.execute("SELECT balance FROM wallets WHERE character_id=?", (cid,)).fetchone()
        balance = row[0] if row else 0
        prefs = (response or {}).get("savings")
        if writing and isinstance(prefs,dict):
            prior = state.get("priority",{})
            if prior.get("updated","") >= now.date().isoformat():
                return prepare(conn,cid,now,state,balance)[0]
            preview = dict(state)
            ctx = dict(character_id=cid,seed=cid,day=now.date().isoformat(),_funds=context(conn,cid))
            pools = plan(preview,ctx,dc._catalog(preview,{}),balance)
            if prefs.get("plan") == "start" and prefs.get("focus") in KEYS:
                key = prefs["focus"]
                prefs = dict(prefs)
                prefs.setdefault(key,preview["funds"].get(key,{}).get("name"))
            prefs = long_goal.adjust(state,prefs,now,pools)
        info, pools = prepare(conn,cid,now,state,balance,prefs)
        if writing:
            if state.get("spent_day","") > now.date().isoformat():
                return info
            long_goal.purchase_intent(state,now,response,prefs,pools)
            info.pop("purchase_hold",None)
            if state.get("purchase_hold"):
                info["purchase_hold"] = state["purchase_hold"]["reason"]
            conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                         (_key(cid),json.dumps(data,ensure_ascii=False)))
        else:
            from .shelf import view
            digital = engine.storage.get_setting("digital:v1:"+cid,{})
            if digital.get("enabled"):
                from .life_ideas import advice
                from .day_ideas import allowed
                category = advice(digital,now)
                if category and allowed(engine,cid,digital):
                    info["optional_inspiration"] = category
                interests = view(digital,now.timestamp())
                info["interests"] = [interests["topics"][key] for key,value in interests["scores"].items()
                                     if key in interests["topics"] and key not in interests["rest"] and value>0]
            info["candidates"] = {k:{name:item["price"] for name,item in list(pool.items())[:30]}
                                  for k,pool in pools.items()}
        return info


def protected(conn, cid, balance):
    from .daily_life import _read
    state = _read(conn,cid).get("choices",{})
    if "funds" not in state:
        return 30
    return round(balance-distribute(state["funds"], balance),2)


def settle_trip(conn, cid, trip, balance, fare, autonomous):
    from .daily_life import _read, _key
    data = _read(conn,cid)
    state = data.get("choices",{})
    goals = state.get("funds",{})
    city = trip.destination_name or getattr(TRAVEL_DESTINATIONS.get(trip.destination_id),"name",trip.destination_id)
    priority = state.get("priority",{})
    if (autonomous and priority.get("key") == "travel" and priority.get("name") == city
            and priority.get("status") in ("paused","abandoned")):
        raise ValueError("旅行心愿已暂缓或放下")
    if autonomous:
        free = distribute(goals,balance)
        if (round(free+goals.get("travel",{}).get("saved",0),2) < fare
                or balance < fare+RESERVE or context(conn,cid)["debt"]):
            raise ValueError("旅行预算不足或仍有贷款，保留原储蓄")
    if not goals:
        return
    goals.pop("travel", None)
    state.pop("intent", None)
    state["last_city"] = city
    long_goal.finish(state,"travel",city,"booked")
    state["spent_day"] = trip.departure_at[:10]
    state["last_goal"] = f"{trip.departure_at[:10]} · 出发去{city}"
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                 (_key(cid),json.dumps(data,ensure_ascii=False)))


def check_window(engine,cid,start,days,route):
    """Respect existing shifts and appointments and the regular weekly job."""
    from .planner import schedule_work_shift
    from .models import DailyPlan, parse_iso_dt
    finish = start + timedelta(days=days,hours=2*round(route["real_hours"]/3,2))
    career = engine._career(cid)
    profile = engine.storage.load_profile(cid)
    day = start.date()
    while day <= finish.date():
        plan = engine.storage.load_plan(cid,day.isoformat())
        blocks = list(plan.blocks) if plan else []
        if career and profile and career.job_id:
            shift = schedule_work_shift(plan or DailyPlan(cid,day.isoformat(),""),profile,career.job_id,
                                        engine.tz_name,job=career.resolve_job(career.job_id))
            if shift:
                blocks.append(shift)
        for b in blocks:
            if (getattr(b,"status","") != "cancelled" and (b.job_id or b.meetup_id or b.block_kind=="work")
                    and parse_iso_dt(b.start_at,engine.tz_name) < finish and parse_iso_dt(b.end_at,engine.tz_name) > start):
                raise ValueError("与工作或约定冲突，保留旅行金")
        day += timedelta(days=1)
