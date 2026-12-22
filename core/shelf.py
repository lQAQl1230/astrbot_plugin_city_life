"""Per-character shelf. No network, excerpts or model calls."""
import hashlib
from urllib.parse import urlsplit,unquote
from .web_reader import PAGES, QUERIES
from .video import canonical

ACTIONS=("share_on","share_off","ideas_on","ideas_off","save_web","save_video","unsave","rest_topic","resume_topic")
DAY=86400


def scores(events, now):
    result = {}
    for topic, kind, timestamp in events:
        age = now - timestamp
        if kind in ("save", "revisit") and 0 <= age < 30 * 86400:
            weight = 2 if kind == "save" else 1
            result[topic] = min(
                6, result.get(topic, 0) + weight * 2 ** (-age / (7 * 86400))
            )
    return result


def item(state, kind, now):
    video = kind=="video"
    rec=state.get("video_record" if video else "article") or {}
    if rec.get("error") or not 0<=now-rec.get("at",0)<DAY:
        return None
    if video:
        if not rec.get("last") or not rec.get("key"):
            return None
        try:
            key=canonical(rec["key"])
        except ValueError:
            return None
        url="https://www.bilibili.com/video/"+key.replace("?","/?")
        topic=rec.get("category","")
        title=rec.get("title") or key
    else:
        if not rec.get("excerpt"):
            return None
        page=rec.get("page","")
        topic=page if page in PAGES else page.split("-")[1] if page.startswith("find-") else ""
        url=PAGES[page][1] if page in PAGES else rec.get("url","")
        if page not in PAGES and not url.startswith("https://zh.wikipedia.org/wiki/"):
            return None
        if len(url)>1024 or not url.isprintable():
            return None
        key=unquote(urlsplit(url).path).replace(" ","_")+"@"+urlsplit(url).netloc
        title=rec.get("title") or QUERIES.get(topic,"网页")
    return dict(id=hashlib.sha256((kind+key).encode()).hexdigest()[:24],kind=kind,
                title=str(title)[:120],url=url,topic=topic if topic in QUERIES else "")


def learned(entry,days):
    if not 0<=days<60:
        return 0
    n=entry.get("score")
    base=(n-5.5)*.5 if type(n) is int and 1<=n<=10 else 0
    if entry.get("favorite"):
        base+=1
    base+=min(3,max(0,entry.get("count",1)-1))*.2
    return min(2,max(-2,base))*2**(-days/7)

def trained(state,now):
    if state.get("film_enabled") and state.get("film_learning"):
        for v in state.get("film_entries",[]):
            if v.get("topic") in QUERIES:
                yield v,learned(v,(now-v["at"])/DAY)

def weights(state,now):
    events=[]
    for b in state.get("shelf",[]):
        if b["topic"]:
            events.append((b["topic"],"save",b["at"]))
            events.extend((b["topic"],"revisit",ts) for ts in b.get("returns",[]))
    result=scores(events,now)
    extra={}
    for v,w in trained(state,now):
        if w:
            k=v["topic"]
            extra[k]=extra.get(k,0)+w
    for k,w in extra.items():
        result[k]=min(6,result.get(k,0)+max(-2,min(2,w)))
    return result


def active(state,now):
    return [key for key in QUERIES if state.get("rest_until",{}).get(key,0)<=now]


def update(state,action,arg,now,day):
    if action in ("share_on","share_off"):
        if action=="share_on" and not (state.get("enabled") and state.get("day_ideas")):
            raise ValueError("enable day ideas first")
        state["share_ideas"] = action=="share_on"
        return
    if action in ("disable","forget","ideas_off"):
        state.pop("share_ideas",None)
    if action in ("disable","forget","ideas_off","offline"):
        state.pop("life_hint",None)
    if action in ("rest_topic","unsave"):
        key=(state.get("life_hint") or {}).get("topic")
        if key and (arg==key or any(b["id"]==arg and b["topic"]==key for b in state.get("shelf",[]))):
            state.pop("life_hint",None)
    if action in ("ideas_on","ideas_off"):
        if action=="ideas_on" and not state.get("enabled"):
            raise ValueError("device disabled")
        state["day_ideas"]=action=="ideas_on"
        if action=="ideas_off" and state.get("task"):
            state["task"].pop("idea",None)
            state["task"].pop("life_kind",None)
        return
    if action=="forget":
        for key in ("shelf","rest_until","manual_page"):
            state.pop(key,None)
        return
    if action in ("disable","offline","stop"):
        state.pop("manual_page",None)
    if action=="topic":
        state["manual_page"]=arg if arg in PAGES else ""
    if action not in ACTIONS:
        return
    if state.get("task") and state["task"].get("idea"):
        key = state["task"]["idea"]
        if ((action=="rest_topic" and arg==key) or
                (action=="unsave" and any(b["id"]==arg and b["topic"]==key for b in state.get("shelf",[])))):
            state["task"].pop("idea",None)
            state["task"].pop("life_kind",None)
    if action in ("rest_topic","resume_topic"):
        if arg not in QUERIES:
            raise ValueError("unknown topic")
        rest=dict(state.get("rest_until",{}))
        if action=="rest_topic":
            rest[arg]=now+3*DAY
            if all(rest.get(k,0)>now for k in QUERIES):
                raise ValueError("keep one topic")
        else:
            rest.pop(arg,None)
        state["rest_until"]=rest
        return
    shelf=list(state.get("shelf",[]))
    if action=="unsave":
        shelf=[b for b in shelf if b["id"]!=arg]
    else:
        entry=item(state,action[5:],now)
        if not entry or not state.get("enabled"):
            raise ValueError("no verified activity")
        if any(b["id"]==entry["id"] for b in shelf):
            return
        if len(shelf)>=50:
            raise ValueError("shelf full")
        shelf.insert(0,dict(entry,at=now,day=day))
    state["shelf"]=shelf


def revisit(state,task,now,day):
    if task.get("video"):
        if task.get("video")=="auto-bili":
            return
        entry=item(state,"video",now)
    elif task.get("manual_page"):
        entry=item(state,"web",now)
    else:
        return
    if not entry:
        return
    shelf=list(state.get("shelf",[]))
    for i,b in enumerate(shelf):
        if b["id"]==entry["id"] and b["day"]<day:
            visits=[t for t in b.get("returns",[]) if 0<=now-t<30*DAY]
            shelf[i]=dict(b,day=day,returns=(visits+[now])[-30:])
            state["shelf"]=shelf
            break


def view(state,now):
    return dict(share_ideas=bool(state.get("share_ideas")),day_ideas=bool(state.get("day_ideas")),items=[{k:b[k] for k in ("id","title","kind","topic","url","at")}
                       for b in state.get("shelf",[])],
                scores={k:round(v,2) for k,v in weights(state,now).items()},
                topics=QUERIES,rest=[k for k in QUERIES if k not in active(state,now)],
                current={k:(item(state,k,now) or {}).get("id") for k in ("video","web")})

