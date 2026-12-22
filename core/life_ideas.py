"""Only local categories derived from saved playback. Never use fetched prose."""
from datetime import datetime, timedelta
from numbers import Real

from . import shelf

# Ordered alternatives for each supported discovery topic.
ACTIONS = {
    "ocean": {"travel":"估算去海边观鲸还要攒多少旅费", "outfit":"用已有衣服搭一套海洋色穿搭", "practice":"练习画鲸鱼的轮廓"},
    "cat": {"practice":"练习画猫的神态", "food":"设计一份猫爪形的小点心", "outfit":"用旧衣试搭猫系配色"},
    "music": {"practice":"练习一小段钢琴节奏", "travel":"算算去外地听音乐会的路费", "outfit":"从衣柜里挑一套听音乐会的搭配"},
    "art": {"outfit":"把水彩配色用在已有衣服上", "practice":"练习水彩渐变", "food":"给家常菜画一张摆盘草图"},
    "book": {"food":"记下一道想复刻的书中小吃", "travel":"估算一次文学故地旅行的预算", "practice":"练习朗读一个章节"},
    "moon": {"travel":"估算去郊外观月的交通预算", "food":"设计一款月相造型的点心", "practice":"练习画月球阴影"},
    "mars": {"travel":"为参观天文馆列一份旅行储蓄计划", "outfit":"试搭火星红和沙色的旧衣", "practice":"练习画火星地貌"},
    "python": {"practice":"用纸笔练习一个小算法", "travel":"设计一个旅行储蓄计算器"},
    "html": {"practice":"练习排版一个个人主页", "food":"给喜欢的菜设计一页食谱"},
}
WORDS = {"travel":("旅行","旅游","探索","远行","冒险","户外"),
         "food":("点心","甜品","料理","美食","烹饪","做饭"),
         "outfit":("搭配","穿搭","时尚","衣服","打扮"),
         "practice":("练习","练功","画画","绘画","学习","编程","钢琴")}
LABEL = dict(travel="旅行储蓄", food="美食", outfit="衣物搭配", practice="练习")


def choose(options, preferences, previous, score):
    if isinstance(score, bool) or not isinstance(score, Real) or not 0 < score < float("inf"):
        return None
    return min(options, key=lambda k: (score >= 3 and k not in preferences, k == previous), default=None)


def pick(engine, cid, state, topic, now, at):
    if topic not in ACTIONS:
        return None
    prev = at.date() - timedelta(days=1)
    def eligible(ts):
        return (ts <= now.timestamp() and 0 <= at.timestamp()-ts < shelf.DAY
                and datetime.fromtimestamp(ts, now.tzinfo).date() == prev)
    if not any(b.get("kind") == "video" and b.get("topic") == topic
               and any(eligible(t) for t in [b["at"], *b.get("returns", [])])
               for b in state.get("shelf", [])) and not any(
                   w>0 and v["topic"]==topic and eligible(v["at"])
                   for v,w in shelf.trained(state,now.timestamp())):
        return None
    profile = engine.storage.load_profile(cid)
    text = state.get("interests","").strip() or getattr(profile,"persona_summary","") or ""
    liked = {key for key,words in WORDS.items() if any(w in text for w in words)}
    options = [key for key in ACTIONS[topic] if not any(
        neg+w in text for w in WORDS[key] for neg in ("讨厌","不喜欢","不想","拒绝"))]
    if not options:
        return None
    cutoff = at.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()-.001
    score = shelf.weights(state, min(now.timestamp(),cutoff)).get(topic,0)
    last = state.get("life_hint") or {}
    previous = last.get("kind")
    if (last.get("topic")==topic and last.get("repeat",1)>=2 and len(options)>1
            and 0 <= at.timestamp()-last.get("at",0) < 7*shelf.DAY):
        options = [k for k in options if k!=previous]
    return choose(options, liked, previous, score)


def advice(state, now):
    hint = state.get("life_hint") or {}
    if not (state.get("enabled") and state.get("day_ideas") and state.get("share_ideas")
            and hint.get("day") == now.date().isoformat()
            and 0 <= now.timestamp()-hint.get("at",0) < shelf.DAY
            and hint.get("topic") in shelf.active(state,now.timestamp())):
        return None
    return LABEL.get(hint.get("kind"))
