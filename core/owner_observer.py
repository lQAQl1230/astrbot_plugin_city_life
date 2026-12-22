"""Local owner observation. Only structured fields are stored."""
import json
import re


_ACTIVITIES = (
    (r"准备睡觉|要睡了|困了|晚安|睡觉", "准备睡觉", "困倦"),
    (r"好累|太累了?|累死了", "休息", "疲惫"),
    (r"写代码|敲代码|修\s*bug", "写代码", "专注"),
    (r"[剪做]视频", "剪视频", "专注"),
    (r"上课", "上课", "平静"),
    (r"喝奶茶|吃饭|打游戏|看番|摸鱼", "", "放松"),
)
_LOCATIONS = (
    (r"(?:回到?|在|到)宿舍", True, "宿舍"),
    (r"(?:回到?|到|在)家里?", True, "家"),
    (r"[去在到]食堂", False, "食堂"),
    (r"出门|在外面|在外边", False, "外面"),
)


def extract_owner_state_from_text(text: str) -> dict | None:
    if not isinstance(text, str):
        return None
    state = {}
    for clause in re.split(r"[，,。！!\n；;]", text[:1000]):
        clause = clause.strip().rstrip("啦啊呀哦~～")
        if not clause or re.search(r"[？?吗]|^(你|他|她|如果|昨天|明天)", clause):
            continue
        rest = re.sub(r"^我?(?:现在|今天|这会儿|已经)?(?:刚刚|刚|正|又)?", "", clause)
        current = {}
        for pattern, home, name in _LOCATIONS:
            location = re.match(pattern, rest)
            if location:
                current.update(is_home=home, location=name, activity="回家" if home else "外出", mood="平静")
                rest = rest[location.end():].removeprefix("了")
                break
        if rest:
            for pattern, activity, mood in _ACTIVITIES:
                hit = re.fullmatch(r"(?:正在|在|去|准备去)?(" + pattern + r")(?:了|中|呢)?", rest, re.I)
                if hit:
                    current.update(activity=activity or hit[1], mood=mood)
                    break
            else:
                continue
        state.update(current)
    if not state:
        return None
    return {"is_home": None, "location": None, "confidence": 0.9, **state}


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

    def get_owner_state(self) -> dict:
        with self.storage._connect() as db:
            return self._read(db)

    def update_owner_state(self, *, is_home=None, location=None, activity=None, mood=None,
                           note=None, source="manual") -> dict:
        if source not in ("manual", "chat") or (is_home is not None and type(is_home) is not bool):
            raise ValueError("Invalid owner state")
        fields = dict(location=location, activity=activity, mood=mood, note=note)
        with self.storage._connect(immediate=True) as db:
            state = self._read(db)
            if is_home is not None:
                if state["is_home"] != is_home:
                    state["location"] = "家" if is_home else "外面"
                state["is_home"] = is_home
            for key, value in fields.items():
                if value is not None:
                    if not isinstance(value, str) or len(value) > 500:
                        raise ValueError("Invalid owner field")
                    state[key] = value.strip()
            state.update(source=source, updated_at=self.storage._now())
            db.execute("INSERT OR REPLACE INTO meta VALUES ('owner_live_state',?)", (json.dumps(state),))
            return state

    def observe_chat_message(self, text: str) -> dict | None:
        fields = extract_owner_state_from_text(text)
        if fields:
            fields.pop("confidence")
            return self.update_owner_state(**fields, source="chat")
        return None
