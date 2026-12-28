"""Daily travel decisions and non-binding, local two-person plans."""
import json
import uuid
from datetime import datetime, timedelta
from . import trip_desk, pocket, invites, pocket_threads, daily_life

KEY = "city:pair_plans:1"
LABELS = {"partial":"部分履约", "pending":"待回应", "accepted":"双方同意，尚无同行记录", "declined":"这次婉拒",
          "cancelled":"已取消", "expired":"已过期", "underway":"共同旅行中", "done":"共同旅行已完成"}
ASK = {"约饭":"一起吃饭", "约逛街":"一起逛街", "约旅行":"一起旅行"}
RESP = {"接受约定":"accepted", "婉拒约定":"declined", "取消约定":"cancelled"}


def opportunity(engine, cid, now, savings, debt):
    row = next((r for r in savings["rows"] if r["key"]=="travel" and r["name"]), None)
    if not row:
        return {}
    result = dict(city=row["name"], target=row["price"], saved=row["saved"],
                  gap=round(max(0,row["price"]-row["saved"]-savings["free"]),2))
    place = next((p for p in trip_desk.PLACES.values() if p.name==row["name"]), None)
    profile = engine.storage.load_profile(cid)
    if place and profile:
        busy = trip_desk.calendar(engine,cid,profile,now)
        slot = trip_desk.window(now,busy,place.routes["train"].transit_hours,profile.wake_hour)
        result["possible_start"] = slot["start"] if slot else None
    result["debt"] = bool(debt)
    return result


def outcome(result, decision, snapshot, quote):
    city = snapshot.get("city")
    if result.get("action")=="start_travel":
        name = decision.get("destination_name")
        city = name if name in {p.name for p in trip_desk.PLACES.values()} else "其他目的地"
    if not city:
        return None
    record = dict(date=result["date"],city=city)
    if city==snapshot.get("city"):
        record.update(snapshot)
    if quote:
        record.update(quote)
    trip = (result.get("detail") or {}).get("trip")
    if trip:
        record.update(reason="已订票",trip_id=trip["trip_id"],fare=trip["fare_per_participant"])
    elif result.get("reason")=="wish_deferred":
        record["reason"]="心愿暂缓"
    elif not result["ok"]:
        error = result.get("error","")
        record["reason"]=next((label for token,label in (
            ("工作或约定","工作或约定冲突"),("预算不足","预算不足或有贷款"),
            ("购票后","生活预留不足或有贷款"),("还清贷款","须先还贷"),
            ("路线","路线不可用"),("暂缓","心愿暂缓")) if token in error),"执行未完成")
    elif not decision:
        record["reason"]="未取得有效选择"
    else:
        record["reason"]="本轮未选出行"
    return record


def log(db,cid,record):
    key="journey:1:"+cid
    row=db.execute("SELECT value FROM meta WHERE key=?",(key,)).fetchone()
    old=json.loads(row[0]) if row else []
    entries=[record]+[r for r in old if r["date"]!=record["date"]]
    db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)",(key,json.dumps(entries[:14],ensure_ascii=False)))


def records(db):
    row=db.execute("SELECT value FROM meta WHERE key=?",(KEY,)).fetchone()
    return json.loads(row[0]) if row else []


def save_records(db, items):
    db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)",(KEY,json.dumps(items[:128],ensure_ascii=False)))


def phase(card,stamp):
    outcome = (card.get("fulfillment") or {}).get("outcome")
    if outcome in ("done", "partial", "underway"):
        return outcome
    if card["status"] in ("pending","accepted") and stamp>=card["expires"]:
        return "expired"
    return card["status"]


def options(db,cid,peer,state,stamp):
    other=invites.load(db,peer)
    if not all(pocket_threads.enabled(s) and s.get("auto_mail") and s.get("online") for s in (state,other)):
        return {}
    for card in records(db):
        if {card["sender"],card["to"]}!={cid,peer}:
            continue
        status=phase(card,stamp)
        if status in ("pending","accepted"):
            actions=["接受约定","婉拒约定"] if status=="pending" and cid==card["to"] else ["取消约定"]
            return dict(主题="一起旅行" if card.get("city") else card["topic"],状态=LABELS[status],可选=actions)
        if status=="underway":
            return {}
        if stamp-card.get("updated",card["at"])<86400:
            return {}
        break
    goal=daily_life._read(db,cid).get("choices",{})
    city=goal.get("funds",{}).get("travel",{}).get("name")
    priority=goal.get("priority") or {}
    paused=priority.get("key")=="travel" and priority.get("status") in ("paused","abandoned")
    can_travel=not paused and city in {p.name for p in trip_desk.PLACES.values()}
    return dict(可选=list(ASK) if can_travel else ["约饭","约逛街"])


def deliver(db,cid,state,peer,day,stamp,reply,command,*,engine=None):
    opts=options(db,cid,peer,state,stamp)
    if command not in opts.get("可选",[]):
        return False
    items=records(db)
    if command in ASK:
        topic=ASK[command]
        if command=="约旅行":
            goal=daily_life._read(db,cid).get("choices",{}).get("funds",{}).get("travel",{})
            city=goal.get("name")
            if city not in {p.name for p in trip_desk.PLACES.values()}:
                return False
            topic="一起去"+city+"旅行"
        seq=uuid.uuid4().int
        card=dict(id="",plan_id=f"plan:{day}:{seq}",sender=cid,to=peer,at=stamp,expires=stamp+86400,topic=topic,status="pending",
                  fulfillment=None,
                  city=city if command=="约旅行" else None)
        items.insert(0,card)
        text="想和你"+topic+"，愿意一起安排吗？"
    else:
        card=next(c for c in items if {c["sender"],c["to"]}=={cid,peer})
        card.update(status=RESP[command],updated=stamp)
        text={"接受约定":"好呀，具体时间再商量。","婉拒约定":"这次先不了。","取消约定":"这次约定先取消吧。"}[command]
    if not pocket_threads.deliver(db,cid,state,peer,day,stamp,text,reply,automatic=True,plan=True,engine=engine):
        return False
    if command in ASK:
        card["id"]=pocket.view(db,cid)["messages"][0]["id"]
    save_records(db, items)
    return True


def _plan_id(card):
    return (card.get("plan_id") or card.get("id")
            or f"legacy:{card['sender']}:{card['to']}:{card['at']}")


def _shared_for(db, card, stamp, *, engine=None):
    if engine is None:
        return None
    profiles=[engine.storage.load_profile(cid) for cid in (card["sender"],card["to"])]
    if not all(profiles):
        return {"conflict":"无法读取双方日程"}
    if card.get("city"):
        place=next((p for p in trip_desk.PLACES.values() if p.name==card["city"]),None)
        hours=place.routes["train"].transit_hours if place else 3
        stay=1
    else:
        hours=0
        stay=0
    slot=trip_desk.shared_window(engine,card["sender"],card["to"],stamp,
                                 hours=hours,stay_days=stay,duration_hours=2,days=7)
    return {"shared_window":slot} if slot else {"conflict":"双方未来7天暂无共同空档，可能由工作、行程或既有约定占用"}


def _timestamp(value):
    try:
        return datetime.fromisoformat(value).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def meetup_events(db, card, now):
    """Attendance comes from the two linked blocks, never from the guest list."""
    day = lambda ts: datetime.fromtimestamp(ts, now.tzinfo).date().isoformat()
    rows = db.execute("SELECT payload_json FROM shared_meetups WHERE date BETWEEN ? AND ?",
                      (day(card.get("updated", card["at"])), day(card["expires"])))
    pair = {card["sender"], card["to"]}
    for row in rows:
        event = json.loads(row[0])
        if not pair.issubset(event.get("participants") or ()):
            continue
        actual = []
        waiting = False
        for member in pair:
            plan = db.execute("SELECT payload_json FROM daily_plans WHERE character_id=? AND date=?",
                              (member, event["date"])).fetchone()
            blocks = json.loads(plan[0])["blocks"] if plan else []
            linked = [b for b in blocks if b.get("meetup_id") == event["meetup_id"]]
            if any(b.get("status") == "completed" for b in linked):
                actual.append(member)
            elif any(b.get("status") in ("planned", "active", "modified") for b in linked):
                waiting = True
        event["actual_participants"] = actual
        if event.get("status") in ("scheduled", "confirmed", "adjusted"):
            if len(actual) == 2 or (actual and not waiting and
                                    (_timestamp(event.get("end_at")) or float("inf")) <= now.timestamp()):
                event["status"] = "completed"
        yield event


def _evidence(card, trips, meetups, stamp, *, preview=False):
    prior = card.get("fulfillment") or {}
    if card.get("status") != "accepted" or prior.get("outcome") in ("done", "partial"):
        return None
    pair = {card["sender"], card["to"]}
    if len(pair) != 2:
        return None
    travel = bool(card.get("city"))
    kind = "travel" if travel else "meetup"
    bound = prior.get("ref_id")
    candidates = []
    for event in (trips if travel else meetups) or ():
        if not isinstance(event, dict):
            event = vars(event)
        ref = event.get("trip_id" if travel else "meetup_id")
        explicit = event.get("plan_id")
        if (explicit and explicit != _plan_id(card)) or (bound and bound != ref):
            continue
        members = set(event.get("participants") or ())
        if not ref and not (preview and travel and pair <= members):
            continue
        if travel:
            if event.get("destination_name") != card["city"]:
                continue
        elif not pair <= members and not (bound or explicit):
            continue
        start = event.get("departure_at" if travel else "start_at")
        when = _timestamp(start)
        if when is None or when > stamp or not card.get("updated", card["at"]) <= when < card["expires"]:
            continue
        status = event.get("status")
        cancelled = status in ("cancelled", "canceled", "abandoned", "withdrawn", "interrupted", "exited")
        if not members & pair and not (bound and cancelled):
            continue
        actual = members & pair
        if "actual_participants" in event or not travel:
            actual &= set(event.get("actual_participants") or ())
        actual -= set(event.get("exited_participants") or ())
        completed = event.get("completed_at")
        if cancelled:
            outcome, reason = "partial", "途中退出或取消"
        elif travel:
            if status not in ("traveling", "visiting", "returning", "completed"):
                continue
            if actual != pair:
                outcome, reason = "partial", "途中退出" if bound else "仅单方成行"
            elif status == "completed" and (not completed or
                    (_timestamp(completed) is not None and when <= _timestamp(completed) <= stamp)):
                outcome, reason = "done", "共同旅行已完成"
            else:
                outcome, reason = "underway", "共同旅行中"
        elif status in ("completed", "done", "attended", "arrived"):
            if actual == pair:
                outcome, reason = "done", "已共同赴约"
            elif actual or bound:
                outcome, reason = "partial", "仅单方赴约"
            else:
                continue
        else:
            continue
        proof = dict(kind=kind, ref_id=ref, participants=sorted(pair),
                     actual_participants=sorted(actual), started_at=start,
                     completed_at=completed if outcome=="done" else None,
                     outcome=outcome, reason=reason)
        candidates.append((not explicit, when, actual != pair, str(ref), proof))
    if candidates:
        return min(candidates, key=lambda item: item[:-1])[-1]


def sync(db, card, trips=(), meetups=(), stamp=None):
    """Caller saves cards in the same write transaction as the shared memory."""
    if stamp is None:
        stamp = datetime.now().timestamp()
    proof = _evidence(card, trips, meetups, stamp)
    if proof:
        if proof["outcome"] == "done":
            pocket_threads.remember(db, card["sender"], card["to"], _plan_id(card),
                                    proof["reason"], stamp, card["topic"])
        card["fulfillment"] = proof
    return phase(card, stamp)


def view(db,cid,now,trips,*,engine=None,meetups=()):
    """Read-only projection, including legacy trip previews without IDs."""
    result=[]
    for card in records(db):
        if cid not in (card["sender"],card["to"]):
            continue
        proof = _evidence(card, trips, meetups, now.timestamp(), preview=True)
        if proof:
            card["fulfillment"] = proof
        status=phase(card,now.timestamp())
        label=LABELS[status] if status!="accepted" or card.get("city") else "双方同意，尚未核实参与"
        row=dict(id=card.get("id"),plan_id=_plan_id(card),sender=card["sender"],to=card["to"],topic=card["topic"],
                 status=status,label=(card.get("fulfillment") or {}).get("reason") or label,expires=card["expires"],
                 fulfillment=card.get("fulfillment"))
        if engine is not None and status in {"pending","accepted"}:
            row.update(_shared_for(db,card,now,engine=engine) or {})
        result.append(row)
        if len(result) == 5:
            break
    return result
