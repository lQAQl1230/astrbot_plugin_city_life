"""Persistent, evidence-backed arcs for unexpected city events."""
import hashlib
import json
from datetime import date as date_type, datetime, timedelta


PREFIX = "events:v1:"
LIVE = {"open", "practicing"}


def _key(cid):
    return PREFIX + str(cid)


def _load(db, cid):
    row = db.execute("SELECT value FROM meta WHERE key=?", (_key(cid),)).fetchone()
    if not row:
        return []
    try:
        value = json.loads(row[0])
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [r for r in value if isinstance(r, dict) and isinstance(r.get("id"), str)
            and isinstance(r.get("status"), str) and isinstance(r.get("expires_date"), str)]


def _save(db, cid, entries):
    unique = {row["id"]: row for row in entries if isinstance(row, dict) and row.get("id")}
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
               (_key(cid), json.dumps(list(unique.values())[-20:], ensure_ascii=False)))


def _event_id(day, poi_id, activity):
    value = json.dumps([day, poi_id, activity], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _text(value, fallback):
    return value.strip() if isinstance(value, str) and value.strip() else fallback


def _derive(poi, activity, reason, delta):
    name = _text(getattr(poi, "name", ""), "临时地点")
    category = _text(getattr(poi, "category", ""), "other")
    why = _text(reason, "临时插曲打乱了原来的安排")
    act = _text(activity, "处理途中遇到的事情")
    bookstore = category == "bookstore" or any(word in name + why + act for word in ("书屋", "书店", "读书", "书单"))
    if bookstore:
        return ("书屋难题", "在书屋遇到选书或表达上的难题", "难以把读者需求和书目特点对应起来",
                "下次练习先记录读者在意的线索，再写一段有依据的选书说明")
    if delta < 0:
        source = f"{name}突发支出"
        return source, f"{name}的临时状况影响原安排", f"临时支出压缩了原计划的余量：{why}", \
            "下次先核对必要花费和可用时间，再决定是否继续原安排"
    source = f"{name}突发事件" if category else "突发事件"
    return source, f"{name}出现临时插曲", f"需要重新处理现场变化：{why}", \
        f"下次先复盘{act}中最受阻的一步，再选择可行的小尝试"


def find_event(db, cid, day, poi, activity):
    key = _event_id(day, _text(getattr(poi, "poi_id", ""), "unknown"), activity)
    return next((row for row in _load(db, cid) if row["id"] == key), None)


def on_unexpected_event(db, cid, date, at_iso, poi, activity, reason, delta):
    day = str(date)[:10]
    poi_id = _text(getattr(poi, "poi_id", ""), "unknown")
    event_id = _event_id(day, poi_id, activity)
    entries = _load(db, cid)
    existing = next((row for row in entries if row.get("id") == event_id), None)
    if existing:
        return {"id": existing["id"], "status": existing["status"], "title": existing["title"]}
    source, title, blocker, next_try = _derive(poi, activity, reason, float(delta or 0))
    from . import growth
    expires = (date_type.fromisoformat(day) + timedelta(days=7)).isoformat()
    obstacle_id = growth.set_obstacle(db, cid, source, blocker, next_try, at=at_iso,
                                      event_window=(day, expires))
    for row in entries:
        if row.get("status") in {"open", "practicing"}:
            row["status"] = "superseded"
    event = dict(id=event_id, date=day, at=at_iso, expires_date=expires, source=source,
                 poi_id=poi_id, poi_name=_text(getattr(poi, "name", ""), "临时地点"),
                 category=_text(getattr(poi, "category", ""), "other"), title=title,
                 reason=_text(reason, "临时插曲"), activity=_text(activity, "处理途中遇到的事情"),
                 wallet_delta=float(delta or 0), blocker=blocker, next_try=next_try,
                 obstacle_id=obstacle_id, status="open", applied_day="",
                 applied_kind="", resolution=None)
    entries.append(event)
    _save(db, cid, entries)
    return {"id": event_id, "status": "open", "title": title}


def supersede(db, cid, obstacle_id):
    if not obstacle_id:
        return
    entries = _load(db, cid)
    for event in entries:
        if event.get("obstacle_id") == obstacle_id and event["status"] in LIVE:
            event["status"] = "superseded"
            _save(db, cid, entries)
            return


def apply_growth(db, cid, row, *, consumed=False):
    """Apply only the fresh growth row in its writer's transaction."""
    obstacle_id = row.get("obstacle_id")
    if not obstacle_id:
        return
    entries = _load(db, cid)
    event = next((e for e in reversed(entries) if e["status"] in LIVE
                  and e.get("obstacle_id") == obstacle_id), None)
    day, kind = row["day"], row["kind"]
    if not event or not event["date"] <= day <= event["expires_date"]:
        return
    if day < event.get("applied_day", ""):
        return
    if kind in ("column_draft", "dream_practice"):
        event.update(status="practicing", applied_day=day, applied_kind=kind)
    elif (consumed and event["status"] == "practicing" and row["verified"] and row["proof"]
          and (kind, row["status"]) in {("column_revision", "verified_change"),
                                       ("dream_breakthrough", "breakthrough_ok")}):
        event.update(status="resolved", resolution=dict(
            resolved_at=row.get("at") or day, kind=kind, proof=row["proof"],
            growth_id=row["id"], obstacle_id=obstacle_id))
    else:
        return
    _save(db, cid, entries)


def view(db, cid, now=None):
    entries = _load(db, cid)
    today = (now.date() if isinstance(now, datetime) else now or datetime.now().date())
    if isinstance(today, str):
        today = date_type.fromisoformat(today[:10])
    counts = {name: 0 for name in ("open", "practicing", "resolved", "expired", "superseded")}
    visible = []
    for original in entries:
        row = dict(original)
        status = row.get("status")
        if status in LIVE | {"superseded"} and today.isoformat() > row["expires_date"]:
            status = "expired"
            row["status"] = status
        if status not in counts:
            continue
        counts[status] += 1
        row["label"] = {"open": "待后续练习", "practicing": "已承接，待核验",
                        "superseded": "已停止跟进，未解决",
                        "resolved": "真实证据已闭环", "expired": "已自然过期，未在后续练习中闭环"}[status]
        visible.append(row)
    active = next((row for row in reversed(visible) if row["status"] in {"open", "practicing"}), None)
    return {"active": active, "counts": counts, "entries": list(reversed(visible[-10:]))}


def clear_all(db, cid):
    db.execute("DELETE FROM meta WHERE key=?", (_key(cid),))
