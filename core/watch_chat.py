"""Local-only exchanges. No raw subtitles, private notes or network calls."""
import difflib
import unicodedata
from random import Random


def unique_line(text, previous):
    def normalize(value):
        value = unicodedata.normalize("NFKC", value).casefold()
        return "".join(char for char in value if char.isalnum())
    candidate = normalize(text)
    return bool(candidate) and all(
        difflib.SequenceMatcher(None, candidate, normalize(line)).ratio() < 0.8
        for line in previous)


TOPICS = {
    "火星": ("要是真能去火星，你会带什么？", "先带氧气！零食只能排第二。"),
    "猫咪": ("提到猫咪我就想摸摸小爪子。", "小心，人家可能只想摸你的零食。"),
    "宇宙": ("说到宇宙，你们会想去太空吗？", "想，但先让我练练不晕车。"),
    "旅行": ("说到旅行，咱们下次去哪儿？", "我投海边一票，最好还能看日落。"),
    "游戏": ("说到游戏，要来一局吗？", "等看完再说，我可没长四只手。"),
    "音乐": ("说到音乐，你们看视频会跟着哼吗？", "会啊，所以一般不让我坐中间。"),
    "美食": ("怎么一提美食我就饿了。", "刚才说不吃夜宵的是谁呀？"),
}
ASIDES = (
    ("你们猜，我能忍住多久不剧透？", "你一开口就已经很危险了。"),
    ("我先声明，零食是大家的。", "那你倒是把袋子往这边挪挪呀。"),
    ("看视频的时候能不能小声吐槽？", "可以，先把你的悄悄话音量调低一格。"),
    ("我刚才差点想按暂停。", "忍住，等看完咱们再一起倒回去。"),
    ("怎么突然都这么安静？", "嘘，我正看得入神呢。"),
)
WRAP = (
    ("这段要是再看一次，你会留意什么？", "我想盯着背景看，刚才一直在看正中间。"),
    ("这段你想接着看，还是换个口味？", "我想接着看，刚刚才看进去呢。"),
    ("下次还一起看吗？", "好啊，这次让我来挑片怎么样？"),
    ("你更喜欢自己看，还是这样一起看？", "一起看吧，有人接我的吐槽可太难得了。"),
)


class Conversation:
    def __init__(self, engine, task):
        self.token = task["token"]
        self.rows = []
        self.topic = None
        self.topics = set()
        self.order = list(task["seats"])
        rng = Random(task["screen"])
        rng.shuffle(self.order)
        self.asides = rng.sample(ASIDES, 2)
        self.wrap = rng.choice(WRAP)
        self.style = {}
        for cid in self.order:
            bio = getattr(engine.storage.load_profile(cid), "persona_summary", "") or ""
            if any(w in bio for w in ("内向","安静","寡言","慢热")):
                self.style[cid] = "quiet"
            elif any(w in bio for w in ("活泼","外向","调皮","话痨")):
                self.style[cid] = "lively"
        self.order.sort(key=lambda k: {"quiet":2,"lively":0}.get(self.style.get(k),1))

    def say(self, pair, phase, at):
        prior = [r["text"] for r in self.rows]
        if any(not unique_line(t, prior) for t in pair):
            return
        for i, text in enumerate(pair):
            cid = self.order[len(self.rows) % len(self.order)]
            self.rows.append(dict(cid=cid, text=text, phase=phase, at=at+i*12 if phase=='watch' else at,
                                  reply=self.rows[-1]["cid"] if i else "",
                                  tone={"quiet":"小声","lively":"兴奋"}.get(self.style.get(cid),"")))

    def progress(self, seconds, cues=()):
        if cues and seconds>0:
            from .discover import TERMS
            for k,terms in TERMS.items():
                if any(w.casefold() in c.get("content","").casefold() for w in terms for c in cues):
                    self.topics.add(k)
        if not self.topic:
            self.topic = next((word for word in TOPICS
                               if any(word in c.get("content","") for c in cues)), None)
        for i, at in enumerate((6, 45)):
            if seconds >= at and len(self.rows) == 2*i:
                pair = TOPICS[self.topic] if self.topic and not any(
                    self.topic in r["text"] for r in self.rows) else self.asides[i]
                self.say(pair, "watch", at)
        return [r for r in self.rows if r["at"] <= seconds]

    def finish(self, seconds):
        self.rows = self.progress(seconds)
        if seconds >= 6:
            if len(self.rows)%2:
                # A short clip ends before the reply. Complete that exchange at wrap-up.
                question = self.rows[-1]["text"]
                answer = next(b for a,b in (*ASIDES,*TOPICS.values()) if a==question)
                self.rows.append(dict(cid=self.order[len(self.rows)%len(self.order)],text=answer,
                                      phase="after",at=int(seconds),reply=self.rows[-1]["cid"],tone=""))
            self.say(self.wrap, "after", int(seconds))
        return self.rows
