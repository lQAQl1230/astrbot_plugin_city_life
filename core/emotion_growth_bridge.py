"""City life events are delivered only after the business transaction commits."""
try:
    from astrbot.api import logger as _plugin_logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
    _plugin_logger = _NullLogger()
from threading import Lock, Thread
from time import monotonic

_lock = Lock()
_log = _plugin_logger


def _emit(engine, cid, key, label, note, axes, memory="habit_preference"):
    try:
        day = engine._career_now(None).date().isoformat()
        with _lock:
            if getattr(engine, "_growth_day", None) != day:
                engine._growth_seen = set()
                engine._growth_day = day
            if (cid, key) in engine._growth_seen:
                return
            engine._growth_seen.add((cid, key))
        category = "mood" if memory == "habit_preference" else "relation"
        try:
            inserted, _ = engine.memory.record_long_term_memory(
                cid, category, memory, note, dedup_key=f"growth:{day}:{key}")
            if not inserted:
                return  # Another instance already recorded this event.
        except Exception:
            _log.warning("成长记忆写入失败 (%s)", cid, exc_info=True)
        deltas = [dict(axis=a.lstrip("-"), dir="down" if a.startswith("-") else "up",
                       tier="low") for a in axes]
        engine._push_emotion_life_event(cid, label, note[:40], deltas, memory_note=note,
                                        soothing="calmness" in axes)
    except Exception:
        _log.warning("情绪联动失败 (%s)", cid, exc_info=True)


def emit_homecoming_emotion(engine, character_id, *, first_home=False, all_home=False, brought_item=""):
    parts = ["回到小窝"]
    if first_home:
        parts.append("为大家打开了暖灯")
    if all_home:
        parts.append("室友们终于到齐了")
    if brought_item:
        parts.append(f"带回了{brought_item}")
    _emit(engine, character_id, ("home", first_home, all_home, brought_item), "归家",
          "，".join(parts), ("calmness", "social_drive"), "meetup")


def emit_owner_interaction_emotion(engine, character_id, *, owner_activity="", summary=""):
    note = summary or f"主人在{owner_activity}时，我陪在身边"
    _emit(engine, character_id, ("owner", summary or owner_activity), "陪伴主人", note,
          ("calmness", "valence", "social_drive"), "owner_interaction")


def emit_task_milestone_emotion(engine, character_id, *, task_name=""):
    _emit(engine, character_id, ("task", task_name), "小事里程碑",
          f"一点点坚持，终于完成了「{task_name}」", ("valence", "energy"))


def emit_item_or_wish_emotion(engine, character_id, *, kind="item", title="", unlocked_vehicle=""):
    label = "心愿达成" if kind == "wish" else "购入物品"
    note = f"{label}「{title}」"
    if unlocked_vehicle:
        note += f"，以后可以骑{unlocked_vehicle}出门了"
    _emit(engine, character_id, (kind, title), label, note, ("valence", "energy"))


def emit_career_emotion(engine, character_id, *, job_title="", event_kind="shift"):
    label = {"shift": "工作班次", "promotion": "晋升", "switch": "跳槽",
             "gig": "兼职", "interview": "面试通过"}.get(event_kind, "新岗位")
    work = event_kind in ("shift", "gig")
    note = f"完成了「{job_title}」的工作，有点累也很充实" if work else f"{label}「{job_title}」"
    _emit(engine, character_id, ("career", event_kind, job_title), label, note,
          ("valence", "-energy" if work else "social_drive"))


def _bucket(data):
    if not data or not data.get("enabled", True) or not data.get("ok", True):
        return None
    tendency = data.get("tendency")
    tags = " ".join(data.get("mood_tags") or []) or data.get("hint", "")
    if tendency == "indoor_rest" or any(t in tags for t in ("低落", "焦虑", "疲惫", "委屈", "生气", "烦躁")):
        return "low"
    if tendency == "explore" or any(t in tags for t in ("开心", "兴奋", "明快", "充沛", "愉悦")):
        return "high"
    return "calm" if tendency or tags else None


def read_live_mood_bucket(engine, character_id) -> str | None:
    """Never wait for HTTP on a panel read. First read starts a background refresh."""
    try:
        url = engine.emotion_engine_url
        if not url or not url.startswith(("http://", "https://")):
            return None
        key = (url, character_id)
        with _lock:
            cache = vars(engine).setdefault("_growth_moods", {})
            expiry, value = cache.get(key, (0, None))
            if expiry > monotonic():
                return value
            cache[key] = (monotonic() + 5, None)

        def refresh():
            try:
                mood = _bucket(engine._fetch_emotion_mood_hint(character_id))
            except Exception:
                mood = None
            with _lock:
                cache[key] = (monotonic() + 30, mood)

        Thread(target=refresh, daemon=True).start()
        return None
    except Exception:
        return None
