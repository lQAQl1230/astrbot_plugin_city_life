"""One optional long-term priority. Never initiates an action or writes ledger rows."""
from datetime import timedelta

from .storage import CityLifeStorage

KEYS = ("travel", "goods", "outfit")
NEXT = {"save": "继续攒钱", "compare": "比较报价", "schedule": "核对空档",
        "consider": "再考虑一下", "rest": "先休息"}


def adjust(state, prefs, now, pools):
    """Normalize a decision before distributing new money. Existing earmarks stay intact."""
    old = state.get("priority") or {}
    today = now.date().isoformat()
    if old.get("updated", "") >= today:
        return {}
    prefs = dict(prefs)
    cmd = prefs.get("plan")
    key = prefs.get("focus")
    if old.get("status") in ("active","paused") and today < old["review"] and cmd not in ("pause","abandon"):
        cmd = None
    if cmd == "start" and key in KEYS and pools.get(key):
        name = prefs.get(key, state.get("funds", {}).get(key, {}).get("name"))
        if not isinstance(name, str) or name not in pools[key]:
            return {}
        goal = dict(key=key, name=name, since=today, status="active")
        if (key,name) == (old.get("key"),old.get("name")) and old.get("status") == "active":
            goal["since"] = old["since"]
    elif cmd in ("pause","continue","abandon") and old.get("status") in ("active","paused"):
        goal = dict(old)
        goal["status"] = {"pause":"paused","continue":"active","abandon":"abandoned"}[cmd]
    elif old.get("status") in ("active","paused"):
        goal = old
        cmd = None
    else:
        return prefs
    key = goal["key"]
    if cmd:
        delay = prefs.get("review_days", 1)
        if type(delay) is not int or not 1 <= delay <= 7:
            delay = 1
        step = prefs.get("next_step")
        goal.update(updated=today, review=(now.date()+timedelta(days=delay)).isoformat(),
                    step=step if isinstance(step,str) and step in NEXT else "consider")
        state["priority"] = goal
    active = goal["status"] == "active"
    prefs["focus"] = key if active else None
    prefs[key] = goal["name"]
    if not active or today < goal.get("review","") and not cmd:
        prefs.pop("rebalance", None)
        if prefs.get("buy") == key:
            prefs["buy"] = "wait"
    return prefs


def describe(state, info, now):
    goal = state.get("priority")
    if not goal:
        return
    row = next((r for r in info["rows"] if r["key"] == goal["key"] and
                r["name"] == goal["name"]), None)
    closed = goal["status"] in ("abandoned","bought","booked")
    if closed:
        reason = {"abandoned":"已放下", "bought":"已购入", "booked":"已订票，行程另查"}[goal["status"]]
    elif not row:
        reason = "目标已变化，待重新选择"
    elif goal["status"] == "paused":
        reason = "暂缓，保留原有储蓄"
    elif row["status"] == "先还贷":
        reason = "先还贷"
    else:
        gap = round(row["price"] - row["saved"], 2)
        reason = f"距目标还差 {gap:g} 元" if gap > 0 else "已达到目标价，待决定"
    step = NEXT.get(goal.get("step"), "再考虑一下")
    if goal["status"] == "paused" or not row:
        step = "重新考虑"
    info["priority"] = dict(goal, reason=reason, next_label="" if closed else step,
                            due=not closed and goal["review"] <= now.date().isoformat())


def finish(state, key, name, status):
    goal = state.get("priority", {})
    reconsidered = status == "bought" and goal.get("status") == "abandoned"
    if (goal.get("key"),goal.get("name")) == (key,name) and (reconsidered or goal.get("status") in ("active","paused")):
        goal["status"] = status
        if state.get("focus") == key:
            state["focus"] = None


def purchase_intent(state, now, response, normalized, pools):
    """Only the original selection can authorize buying a named item."""
    state.pop("intent", None)
    state.pop("purchase_hold", None)
    request = response.get("savings")
    if not isinstance(request, dict) or response.get("action", "none") != "none":
        return
    kind = request.get("buy")
    if kind not in ("goods", "outfit"):
        return
    day = now.date().isoformat()
    goal = state["funds"].get(kind)
    reason = None
    if not goal or goal["name"] not in pools[kind]:
        reason = "当前没有可买的候选"
    elif kind in request and request[kind] != goal["name"]:
        reason = "本次选择与心愿不一致" if isinstance(request[kind],str) and request[kind] in pools[kind] else "本次选择不在可买清单中"
    elif normalized.get("buy") != kind:
        reason = "心愿暂停或尚未到回顾时间"
    if reason:
        state["purchase_hold"] = dict(day=day, reason=reason)
        return
    state["intent"] = dict(day=day, buy=kind, name=goal["name"], price=goal["price"],
                           expires=(now.date()+timedelta(days=int(now.hour>=18))).isoformat())


def week(conn, cid, now):
    incoming = outgoing = gifts = wages = loans = 0
    for kind, amount, key in conn.execute(
            "SELECT kind,amount,operation_key FROM ledger_entries WHERE character_id=? "
            "AND julianday(created_at)>julianday(?) AND julianday(created_at)<=julianday(?)",
            (cid, (now - timedelta(days=7)).isoformat(), now.isoformat())):
        cents = round(amount * 100)
        if cents <= 0:
            outgoing -= cents
            continue
        incoming += cents
        label = CityLifeStorage.income_source(dict(kind=kind, amount=amount,
                                                  character_id=cid, operation_key=key))
        if label == "主人赠予":
            gifts += cents
        if kind in ("weekly_wage", "gig_wage"):
            wages += cents
        if kind == "bank_borrow":
            loans += cents
    return dict(inflow=incoming/100, outflow=outgoing/100, gifts=gifts/100,
                wages=wages/100, borrowed=loans/100,
                net_without_gifts_or_loans=(incoming-outgoing-gifts-loans)/100)
