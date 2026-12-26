"""AstrBot 城市选择适配；临时数据只留在本轮调用中。"""

from copy import deepcopy
from hashlib import sha256
from math import isfinite


PLAY_MILESTONES = {
    "tavern_first_card": ("酒馆初作", "酒馆里的首张自创人物卡完成了"),
    "tavern_multiplayer": ("酒馆同游", "和伙伴在酒馆合演了故事"),
    "trpg_highlight": ("跑团高光", "跑团冒险中有了亮眼表现"),
    "trpg_fumble": ("跑团翻车", "跑团时意外翻车，笑着推进了冒险"),
    "trpg_campaign_milestone": ("战役纪念", "长线跑团战役迎来了新的里程碑"),
}


def play_event(cid, kind, source):
    """Only opaque IDs and fixed text may cross the in-process bridge."""
    label, summary = PLAY_MILESTONES[kind]
    digest = sha256(f"{cid}\0{kind}\0{source}".encode()).hexdigest()
    return dict(cid=cid, kind=kind, event_id=f"play:{kind}:{digest}",
                label=label, summary=summary)


def emotion_ok(hint):
    """失败或不完整响应不作为中性情绪；明确关闭允许观察。"""
    if not isinstance(hint, dict):
        return False
    if hint.get("enabled") is False:
        return True
    axes = hint.get("axes")
    if not isinstance(axes, dict):
        return False
    values = {}
    for key in ("valence", "energy", "hurt", "anger"):
        value = axes.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        try:
            if not isfinite(value) or not 0 <= value <= 100:
                return False
        except (OverflowError, TypeError, ValueError):
            return False
        values[key] = value
    return (
        35 <= values["valence"] <= 95
        and values["energy"] >= 30
        and values["hurt"] < 60
        and values["anger"] < 60
    )


def prepare(engine, cid, day):
    """调用者必须在城市锁与写事务之外调用。"""
    try:
        if not isinstance(cid, str) or not cid.strip():
            return None
        bridge = getattr(engine, "mind_bridge", None)
        if bridge is None:
            return None
        result = bridge.prepare(cid, day)
        if not isinstance(result, tuple) or len(result) != 3:
            return None
        prefs, active, rank = result
        if not isinstance(prefs, list) or type(active) is not bool:
            return None
        if active and not callable(rank):
            return None
        return {
            "bridge": bridge,
            "prefs": deepcopy(prefs),
            "active": active,
            "rank": rank,
            "drafts": {},
            "events": {},
        }
    except Exception:
        return None


def _eligible(ctx):
    return (
        ctx.get("_mind_emotion_ok") is True
        and ctx.get("mood") in ("neutral", "positive")
        and not any(
            ctx.get(key, False)
            for key in ("sick", "care", "busy", "rain")
        )
        and ctx.get("temp_swing", 0) < 8
    )


def choose(ctx, slot, kind, options, pool_size=None):
    """保留原抽签首选；仅允许两个可行选项交换。"""
    original = options[0]
    try:
        session = ctx.get("_mind")
        if not isinstance(session, dict) or not _eligible(ctx):
            return original
        if (
            kind not in ("food", "use")
            or len(options) != 2
            or options[0] == options[1]
            or not all(isinstance(item, str) and item for item in options)
        ):
            return original
        source = "free"
        selected = original
        if session["active"]:
            ordered = session["rank"](
                deepcopy(session["prefs"]), kind, list(options)
            )
            if not isinstance(ordered, list):
                return original
            if ordered == [options[1], options[0]]:
                selected = options[1]
                source = "guided"
            elif ordered != options:
                return original
        draft = {
            "kind": kind,
            "options": list(options),
            "selected": selected,
            "source": source,
        }
        if isinstance(pool_size, int) and pool_size >= len(options):
            draft["pool_size"] = pool_size
        session["drafts"][slot] = draft
        return selected
    except Exception:
        return original


def attach(ctx, slot, event):
    """以实际生成事件的 key 关联草稿，不修改事件或城市状态。"""
    try:
        session = ctx.get("_mind")
        if not isinstance(session, dict):
            return
        draft = session["drafts"].pop(slot, None)
        if draft is None or not isinstance(event, dict) or not event.get("key"):
            return
        expected_kind = "meal" if draft["kind"] == "food" else "use"
        if event.get("kind") != expected_kind:
            return
        key = str(event["key"])
        if key in session["events"]:
            session["events"][key] = None
            return
        session["events"][key] = draft
    except Exception:
        return


def record_committed(session, cid, day, emitted):
    """仅使用已提交 operation_key；失败隔离，不补放或写入城市库。"""
    try:
        if not isinstance(session, dict):
            return
        intents = session["events"]
        bridge = session["bridge"]
        recorded = set()
        for event in emitted:
            try:
                if not isinstance(event, dict):
                    continue
                if event.get("source") != "choices" or event.get("day") != day:
                    continue
                operation = event.get("operation_key")
                if not isinstance(operation, str) or not operation:
                    continue
                if operation in recorded:
                    continue
                draft = intents.get(str(event.get("key")))
                if not isinstance(draft, dict):
                    continue
                expected_kind = "meal" if draft["kind"] == "food" else "use"
                if event.get("kind") != expected_kind:
                    continue
                recorded.add(operation)
                rec_kwargs = {}
                if isinstance(draft.get("pool_size"), int):
                    try:
                        import inspect
                        if "pool_size" in inspect.signature(bridge.record).parameters:
                            rec_kwargs["pool_size"] = draft["pool_size"]
                    except Exception:
                        pass
                bridge.record(
                    cid,
                    day,
                    operation,
                    draft["kind"],
                    list(draft["options"]),
                    draft["selected"],
                    draft["source"],
                    **rec_kwargs,
                )
            except Exception:
                continue
    except Exception:
        return
