"""Per-character writing history. Only compact observations travel with the device."""
from collections import Counter
import json
from . import growth

LIMIT = 120
THEMES = {
    "window": ("日常", "安静", "摄影", "休息"),
    "street": ("街景", "美食", "旅行", "旅游", "逛街"),
    "book": ("阅读", "读书", "文学", "小说"),
    "sound": ("音乐", "钢琴", "唱歌"),
    "art": ("绘画", "画画", "美术", "水彩"),
    "cat": ("动物", "猫", "宠物"),
    "night": ("星空", "天文", "月亮", "宇宙"),
    "sea": ("海边", "大海", "海洋", "风景"),
    "garden": ("花草", "植物", "园艺", "花房"),
    "rain": ("雨景", "雨声", "下雨"),
    "mix": ("混音", "音乐", "作曲"),
}


def rank(scenes, counts, recent, likes, rng):
    # Avoid consecutive repeats, but leave room for unfamiliar subjects.
    pool = [s for s in scenes if s not in recent[-1:]] or list(scenes)
    if rng.random() < .18:
        return rng.choice([s for s in pool if not counts[s]] or pool)
    def score(scene):
        return (4*(scene in likes) + min(counts[scene], 3)*.65
                - 3*(scene in recent[-3:]) + rng.random()*2)
    return max(pool, key=score)


def select(options, text, log, rng):
    likes, blocked = set(), set()
    for key, words in THEMES.items():
        if any(prefix+word in text for word in words for prefix in ("讨厌","不爱","不喜欢","不想")):
            blocked.add(key)
        elif any(word in text for word in words):
            likes.add(key)
    recent = [row["scene"] for row in log.get("entries", [])]
    counts = Counter(log.get("preferences", []))
    pool = (set(options) | likes | set(counts)) - blocked
    # Favorite subjects may inspire fiction, never manufacture actual activities.
    candidates = sorted(pool.intersection(THEMES)) or ["window"]
    key = rank(candidates, counts, recent, likes | (set(options)-{"street","window"}), rng)
    return key, options.get(key, "虚构练笔 · "+THEMES[key][0])


def learn(log, row):
    if not (row.get("ai") and row.get("ai_edit")):
        return
    if row.get("autonomous") and row["scene"] in THEMES:
        log["preferences"] = (log.get("preferences", [])+[row["scene"]])[-12:]
    if row.get("applied") and row.get("evidence") and row["evidence"] in row["original"]:
        skill = row.get("applied_skill") or log.get("method_skill")
        if skill and (row.get("applied_skill") or row["applied"] == log.get("method")):
            log["techniques"] = (log.get("techniques", [])+[skill])[-12:]
            methods = dict(log.get("methods", {}))
            methods[skill] = row["applied"]
            log["methods"] = {k:methods[k] for k in log["techniques"] if k in methods}
    log["method_skill"] = row["skill"]


def lesson(log):
    # Every third exercise can revisit a familiar technique instead of the latest one.
    if log.get("practice",0)%3==0:
        for skill,count in Counter(log.get("techniques",[])).most_common():
            if count>=2 and skill in log.get("methods",{}):
                return skill,log["methods"][skill]
    return log.get("method_skill",""),log.get("method","")


def summary(log):
    topics = Counter(log.get("preferences", []))
    techniques = Counter(log.get("techniques", []))
    return dict(topics=[[THEMES[k][0],n] for k,n in topics.most_common(3) if k in THEMES],
                techniques=techniques.most_common(3),
                total=log.get("archived",len(log.get("entries",[]))))


def read(db, cid, log):
    row = db.execute("SELECT value FROM meta WHERE key=?", ("portfolio:v1:"+cid,)).fetchone()
    return json.loads(row[0]) if row else log.get("entries", [])


def save(db, cid, previous, log, now_iso=""):
    growth.sync_column(db, cid, previous, log, now_iso)
    # A legacy installation can recover its three recent works on first append.
    entries = read(db, cid, previous)
    by_day = {e["edited"]:e for e in entries+log["entries"]}
    archive = [by_day[d] for d in sorted(by_day)[-LIMIT:]]
    log["archived"] = len(archive)
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
               ("portfolio:v1:"+cid,json.dumps(archive,ensure_ascii=False)))


def sync(db, cid, state, result, action):
    if action == "forget":
        growth.clear_all(db, cid)
    elif action == "column_reset":
        growth.reset_column(db, cid)
    if action in ("column_reset","forget"):
        db.execute("DELETE FROM meta WHERE key=?", ("portfolio:v1:"+cid,))
    elif action=="tick":
        old, log = state.get("column",{}), result.get("column",{})
        if log.get("practice",0)>old.get("practice",0):
            save(db,cid,old,log)
        else:
            growth.sync_column(db, cid, old, log)

