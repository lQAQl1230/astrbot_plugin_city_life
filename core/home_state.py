"""Resolve the household view without changing persisted locations."""
from datetime import timedelta

PRIORITY = ("forced_rest", "away", "co_presence", "party", "autonomy_or_routine")
_SESSION_POSES = {"study": "study", "watch": "sit", "supper": "sit", "game": "happy"}


def derive_pose_hint(state, vitals=None, session=None) -> str:
    door = state.get("door_state")
    if door == "sleeping":
        return "sleep"
    if not state.get("is_home", True) or door == "dnd":
        return "idle"
    cid = state.get("character_id") or state.get("cid")
    if session and not state.get("busy") and cid in session.get("participants", ()):
        if session.get("session_type") in _SESSION_POSES:
            return _SESSION_POSES[session["session_type"]]
    zone = state.get("zone_id") or ""
    text = state.get("activity") or ""
    vitals = vitals or {}

    def low(key, limit):
        value = vitals.get(key)
        return isinstance(value, (float, int)) and value <= limit

    if zone == "bathroom":
        return "bath" if any(w in text for w in ("泡澡", "泡泡澡", "泡个澡", "洗澡", "沐浴", "浴缸")) else "wash"
    if zone in ("kitchen", "dining"):
        if low("fullness", 25):
            return "sit"
        if any(w in text for w in ("做饭", "烹饪", "做菜", "煮", "热汤", "温牛奶", "烘焙", "下厨", "炒")):
            return "cook"
        return "sit"
    if zone.startswith("bedroom") and low("energy", 20):
        return "sit"
    if zone == "study" or any(w in text for w in ("阅读", "看书", "读书", "夜读", "翻书", "学习", "自习", "工作", "写稿", "代码", "笔记")):
        return "study"
    if any(w in text for w in ("游戏", "开黑", "欢呼", "开心", "迎接")):
        return "happy"
    if any(w in text for w in ("坐", "沙发", "休息", "看剧", "追剧", "电视", "电影", "观影", "听歌", "聊天")):
        return "sit"
    return "idle"


def format_eta_clock(now, eta_min) -> str:
    if type(eta_min) not in (int, float) or eta_min < 0:
        return ""
    try:
        return (now + timedelta(minutes=eta_min)).strftime("%H:%M")
    except (TypeError, ValueError, OverflowError, AttributeError):
        return ""


def resolve_member_states(raw_states, *, now, vitals_map=None, contexts=None,
                          party_overlay_fn=None, active_session=None) -> tuple[dict, dict, dict]:
    states = {cid: {**raw, **(contexts or {}).get(cid, {})} for cid, raw in raw_states.items()}
    party = {}
    if party_overlay_fn:
        party = {cid: st.copy() for cid, st in states.items()}
        party = party_overlay_fn(party) or party
    places, details = {}, {}
    session = active_session or {}
    for cid, st in states.items():
        in_party = cid in party and party[cid] != st
        st.setdefault("character_id", cid)
        st["busy"] = bool(st.get("busy"))
        st.pop("away_detail", None)
        source = "routine"
        if st.get("door_state") in ("sleeping", "dnd"):
            source = "forced_rest"
            st.update(is_home=True, zone_id="bedroom:" + cid, scope="private")
        elif not st.get("is_home"):
            source = "away"
            st.update(zone_id="", scope="outside")
            place = st.get("away_place") or ""
            activity = st.get("away_activity") or st.get("activity") or ""
            returning = any(w in activity for w in ("返程", "回家", "路上"))
            eta = st.get("eta_min")
            places[cid] = place
            details[cid] = st["away_detail"] = dict(
                place=place, activity=activity, status_label="返程途中" if returning else "在外",
                eta_min=eta, eta_clock=format_eta_clock(now, eta))
        elif not st["busy"] and cid in session.get("participants", ()):
            source = "co_presence"
            zone = session.get("zone_id", st.get("zone_id", ""))
            st.update(zone_id=zone, activity=session.get("pet_activity", st.get("activity", "")),
                      scope="private" if zone.startswith("bedroom:") else "public")
        elif not st["busy"] and in_party:
            source = "party"
            for field in ("zone_id", "activity", "scope"):
                if field in party[cid]:
                    st[field] = party[cid][field]
        st.update(state_source=source, state_updated_at=now.isoformat(),
                  pose_hint=derive_pose_hint(st, (vitals_map or {}).get(cid), session))
    return states, places, details


def resolve_owner_presence_source(owner_dict, active_session) -> str:
    if active_session:
        return "session"
    if owner_dict.get("source") in ("manual", "chat") and not owner_dict.get("stale"):
        return "manual"
    live = owner_dict.get("presence_live") or {}
    if (owner_dict.get("is_home", True) and live.get("active") and not live.get("idle")
            and live.get("category") != "media"):
        return "presence"
    return "default"
