"""Local owner observation. Only structured fields are stored."""
import json
import re
from datetime import datetime, timedelta


_INDIRECT = re.compile(
    r"[？?吗]|(?:^|[，,。！!\n；;])\s*(?:你|他|她|如果|假如|要是|昨天|昨日|明天|后天|"
    r"听说|刚才|有人|据说|以前|等会|待会|今晚打算|澜|芒|我(?:昨天|明天|听说|朋友|同事|刚才|如果))"
    r"|桌宠|角色|哈基米|龙娘|阿芒|小澜|[“”「」\"‘’']"
)
_PREFIX = re.compile(r"^(?:我)?(?:现在|今天|这会儿|已经)?我?(?:刚刚|刚|正|又)?(?:准备|打算)?")
_ACTIVITIES = (
    (r"(?:洗漱|洗澡)?睡觉|要睡|睡了|困了|晚安", "准备睡觉", "困倦"),
    (r"(?:好累|太累|累死)[了啊呀]*(?:想休息)?", "休息", "疲惫"),
    (r"起床|睡醒", "起床", "平静"),
    (r"吃(?:完|个|点)?(?:早|午|晚|中)?饭|吃(?:早|午|晚)餐", "吃饭", "放松"),
    (r"打(?:完|了)?(?:一把|一局|会儿?)?游戏|开黑", "打游戏", "放松"),
    (r"刷(?:短?视频|B站)", "刷视频", "放松"),
    (r"点外卖|看电影|听歌|喝奶茶|看番|摸鱼|休息", "", "放松"),
    (r"学习|写作业|复习|工作|开会|上班", "", "专注"),
    (r"忙", "忙碌", "专注"),
    (r"洗漱|洗澡", "", "平静"),
    (r"写代码|敲代码|修\s*bug", "写代码", "专注"),
    (r"[剪做]视频", "剪视频", "专注"),
    (r"上课", "上课", "平静"),
)
_LOCATIONS = (
    (r"(?:回到?|在|到)宿舍", True, "宿舍"),
    (r"(?:回到?|到|在)家里?", True, "家"),
    (r"[去在到]食堂", False, "食堂"),
    *((r"(?:到了?|在|去|回到?)" + name, False, name)
      for name in ("学校", "教室", "图书馆", "公司")),
    (r"出门|在外面|在外边", False, "外面"),
)


def extract_owner_state_from_text(text: str) -> dict | None:
    if not isinstance(text, str) or len(text) > 1000 or _INDIRECT.search(text):
        return None
    state = {}
    for clause in re.split(r"[，,。！!\n；;]", text):
        clause = clause.strip().rstrip("啦啊呀哦~～")
        if not clause or len(clause) > 32:
            continue
        rest = _PREFIX.sub("", clause)
        current = {}
        for pattern, home, name in _LOCATIONS:
            location = re.match(pattern, rest)
            if location:
                current.update(is_home=home, location=name, activity="回家" if home else "外出", mood="平静")
                rest = rest[location.end():].removeprefix("了")
                break
        if rest:
            for pattern, activity, mood in _ACTIVITIES:
                hit = re.match(r"(?:正在|在|去|准备去)?(" + pattern + r")", rest, re.I)
                if hit and rest[hit.end():].strip("了中呢啦啊呀哦~～") == "":
                    current.update(activity=activity or hit[1], mood=mood)
                    break
            else:
                continue
        state.update(current)
    if not state:
        return None
    return {"is_home": None, "location": None, "confidence": 0.9, **state}


def owner_chat_fields(text: str) -> dict:
    state = extract_owner_state_from_text(text) or {}
    return {key: state[key] for key in ("is_home", "location", "activity", "mood")
            if state.get(key) is not None}


OWNER_FIELD_LIMITS = {"location": 20, "activity": 24, "mood": 12}


def observation_fields(data: dict) -> dict:
    if not isinstance(data, dict) or not data:
        raise ValueError("Invalid observation")
    if data.keys() == {"text"}:
        if not isinstance(data["text"], str) or len(data["text"]) > 300:
            raise ValueError("Invalid observation text")
        return owner_chat_fields(data["text"])
    for key, value in data.items():
        if key == "is_home" and type(value) is bool:
            continue
        if (key in OWNER_FIELD_LIMITS and isinstance(value, str)
                and value.strip() and len(value.strip()) <= OWNER_FIELD_LIMITS[key]):
            continue
        raise ValueError("Invalid observation field")
    return {key: value.strip() if isinstance(value, str) else value for key, value in data.items()}


class OwnerObserverService:
    def __init__(self, storage):
        self.storage = storage

    @staticmethod
    def _read(db):
        row = db.execute("SELECT value FROM meta WHERE key='owner_live_state'").fetchone()
        state = dict(is_home=True, location="家", activity="", mood="", note="", source="default", updated_at="")
        if row:
            state.update(json.loads(row[0]))
        return state

    @staticmethod
    def _is_stale(state, now, stale_hours=6.0):
        try:
            updated = datetime.fromisoformat(state["updated_at"])
        except (TypeError, ValueError):
            return False
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=now.tzinfo)
        elif now.tzinfo is None:
            now = now.replace(tzinfo=updated.tzinfo)
        updated = updated.astimezone(now.tzinfo) if now.tzinfo else updated
        age = now - updated
        return age > timedelta(hours=stale_hours) or (
            now.date() != updated.date() and age > timedelta(hours=3)
        )

    def get_owner_state(self, stale_hours=6.0, *, now=None) -> dict:
        with self.storage._connect() as db:
            state = self._read(db)
        now = now or datetime.fromisoformat(self.storage._now())
        if self._is_stale(state, now, stale_hours):
            state.update(stale=True, last_updated_at=state["updated_at"], is_home=True,
                         location="家", activity="休息" if now.hour < 7 else "空闲", mood="平静")
        from .app_presence import presence_owner_live
        live = presence_owner_live(self, now)
        if live:
            state["presence_live"] = live
            if state.get("is_home", True):
                try:
                    updated = datetime.fromisoformat(state["updated_at"])
                    started = datetime.fromisoformat(live["started_at"])
                    if updated.tzinfo is None:
                        updated = updated.replace(tzinfo=started.tzinfo)
                    if started.tzinfo is None:
                        started = started.replace(tzinfo=updated.tzinfo)
                    newer = updated < started
                except (TypeError, ValueError):
                    newer = False
                if state.get("stale") or not state.get("activity") or newer:
                    if newer or not state.get("mood") or state["mood"] == "平静":
                        state["mood"] = live["mood"]
                    state.update(activity=live["activity"], source="presence", updated_at=now.isoformat())
        return state

    def update_owner_state(self, *, is_home=None, location=None, activity=None, mood=None,
                           note=None, source="manual") -> dict:
        if source not in ("manual", "chat") or (is_home is not None and type(is_home) is not bool):
            raise ValueError("Invalid owner state")
        fields = dict(location=location, activity=activity, mood=mood, note=note)
        with self.storage._connect(immediate=True) as db:
            state = self._read(db)
            stamp = self.storage._now()
            if self._is_stale(state, datetime.fromisoformat(stamp)):
                state = dict(is_home=True, location="家", activity="", mood="", note="")
            if is_home is not None:
                if state["is_home"] != is_home:
                    state["location"] = "家" if is_home else "外面"
                state["is_home"] = is_home
            for key, value in fields.items():
                if value is not None:
                    if not isinstance(value, str) or len(value) > 500:
                        raise ValueError("Invalid owner field")
                    state[key] = value.strip()
            state.update(source=source, updated_at=stamp)
            db.execute("INSERT OR REPLACE INTO meta VALUES ('owner_live_state',?)", (json.dumps(state),))
            return state

    def observe_chat_message(self, text: str) -> dict | None:
        fields = owner_chat_fields(text)
        if fields:
            return self.update_owner_state(**fields, source="chat")
        return None
