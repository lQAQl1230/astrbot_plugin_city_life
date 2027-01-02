"""Local, non-punitive household choices. No plan or vital mutations."""
import json
from zlib import crc32

from .home_session import read_meta

KEY = "home_autonomy_v1"


def choose_home_activity(db, cid, *, now, fallback, vitals, mood=None, favorite="",
                         occupancy=None, busy=False, together=False, is_home=True):
    """Return (zone, door, activity). Session and party placement remain view-only."""
    zone, door, activity = fallback
    if not is_home or busy or door == "sleeping" or together:
        return fallback
    if vitals.get("health_sick") or mood == "low":
        text = "在卧室盖着薄毯休养" if vitals.get("health_sick") else "在卧室虚掩着门，听一会儿轻音乐，独自缓缓"
        return "bedroom:" + cid, "ajar", text
    if door == "dnd" or zone == "bathroom":
        return fallback

    stamp = now.timestamp()
    data = read_meta(db, KEY)
    state = data.get(cid) or {}
    last = state.get("decision_at", 0)
    if state.get("choice") and 0 <= stamp - last < 300:
        return tuple(state["choice"])

    # After a long absence restart the soft clocks without accumulating debt.
    if not state or stamp - last > 3600 or stamp < last:
        state = dict(wash_at=stamp, fun_at=stamp)
    state["decision_at"] = stamp
    if stamp >= state.get("until", 0):
        hunger = vitals.get("fullness")
        wash = min(1, (stamp - state["wash_at"]) / 10800)
        fun = min(1, (stamp - state["fun_at"]) / 5400)
        options = [
            (5, fallback),
            (12 if isinstance(hunger, (int, float)) and hunger < 35 else 1,
             ("kitchen", "open", "在中岛找点心垫垫肚子")),
            (wash * 9, ("bathroom", "open", "在洗漱间洗脸梳头")),
            (10 if mood == "high" else fun * 8, ("living_room", "open", "在客厅等室友来聊聊今天的趣事")),
            (fun * 6, ("study", "open", "在二层书房翻书")),
            (fun * 6, ("balcony", "open", "在露台吊篮里看风景")),
        ]

        def score(option):
            base, action = option
            crowd = (occupancy or {}).get(action[0], 0)
            repeat = list(action) == state.get("choice")
            return base + 2 * (favorite == action[0]) - 2 * repeat - min(4, crowd * 2)

        value, choice = max(options, key=score)
        if score((value, choice)) <= 0:
            choice = fallback
        if choice[0] == "bathroom":
            state["wash_at"] = stamp
        elif choice[0] in ("living_room", "study", "balcony"):
            state["fun_at"] = stamp
        minutes = 10 + crc32(f"{cid}:{int(stamp // 300)}".encode()) % 16
        state.update(choice=list(choice), until=stamp + minutes * 60)
    data[cid] = state
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
               (KEY, json.dumps(data, ensure_ascii=False)))
    return tuple(state["choice"])
