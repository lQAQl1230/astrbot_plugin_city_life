"""Opt-in book page metadata only. State follows the per-character bookmark."""
import re
import time
import uuid
import json
import threading
from html.parser import HTMLParser
from urllib.parse import urlsplit
from . import bookstores as shop, novel, local_books

_gate = threading.BoundedSemaphore(2)
INTERVAL = 12*3600


class Metadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = None

    def handle_starttag(self,tag,attrs):
        d = dict(attrs)
        if tag == "meta" and d.get("property") == "og:novel:latest_chapter_name":
            self.title = d.get("content")


def latest(url):
    site, page = shop.canonical(url) or (None,None)
    if site not in ("fq","qd") or page != url:
        raise ValueError
    raw = novel._download(page,None,allowed={urlsplit(page).hostname},limit=shop.LIMIT)
    if len(raw)>shop.LIMIT:
        raise ValueError
    text = raw.decode("utf-8-sig")
    if site=="fq":
        match = re.search(r'"lastChapterTitle"\s*:\s*',text)
        if not match:
            raise ValueError
        title,_ = json.JSONDecoder().raw_decode(text,match.end())
    else:
        parser=Metadata()
        parser.feed(text)
        title=parser.title
    return shop.clean(title) or None


def compare(old, latest):
    result = dict(old)
    if latest is None:
        return result
    previous = result.get("last")
    result["last"] = latest
    if previous is None:
        result["unread"] = False
    elif latest != previous:
        result["unread"] = True
    return result


def online(engine,cid):
    s = engine.storage.get_setting("digital:v1:"+cid,{})
    return s.get("enabled") is True and s.get("online") is True


def choose(engine,cid,rows):
    if not rows:
        return None
    from .emotion_growth_bridge import read_live_mood_bucket
    mood = read_live_mood_bucket(engine,cid) if online(engine,cid) else None
    weights = {"low":{"自然":1,"日常":1},"high":{"冒险":1,"推理":1}}.get(mood)
    prefs = engine.storage.get_setting("digital:v1:"+cid,{})
    profile = engine.storage.load_profile(cid)
    pool = [dict(key=b["url"],name=b["title"]+".book",pos=0) for b in rows]
    return local_books.choose(pool,prefs.get("interests",""),
                              getattr(profile,"persona_summary",""),cid,weights)["key"]


def edit(rows,req):
    op=req["op"]
    book=next((b for b in rows if b["url"]==req.get("url") and b["site"] in ("fq","qd")),None)
    if not book:
        raise ValueError
    if op=="track":
        if "watch" not in book:
            if sum("watch" in b for b in rows)>=5:
                return "full"
            book["watch"]={"id":uuid.uuid4().hex}
    elif op=="untrack":
        book.pop("watch",None)
    elif op=="ack":
        watch=book.get("watch",{})
        if watch.get("last") and watch["last"]==req.get("last"):
            watch["unread"]=False
    else:
        raise ValueError


def check(engine,cid,url=None):
    store=engine.storage
    key=shop.KEY+cid
    now=int(time.time())
    with engine._mutation_thread_lock:
        if not online(engine,cid):
            return dict(error="offline")
        rows=store.get_setting(key,[])
        candidates=[b for b in rows if "watch" in b and (url is None or b["url"]==url)]
        if not candidates:
            return dict(saved=rows)
        b=min(candidates,key=lambda item:item["watch"].get("checked",0))
        watch=b["watch"]
        if now-watch.get("checked",0)<(60 if url else INTERVAL):
            return dict(saved=rows,notice="cooldown")
        stamp=watch["id"]
        watch["checked"]=now
        store.set_setting(key,rows)
    # Never hold the city mutation lock over the network.
    try:
        title=latest(b["url"])
    except (ValueError,OSError,RecursionError,AssertionError):
        title=None
    with engine._mutation_thread_lock:
        rows=store.get_setting(key,[])
        if not online(engine,cid):
            return dict(error="offline")
        for item in rows:
            cur=item.get("watch",{})
            if cur.get("id")==stamp and cur.get("checked")==now:
                item["watch"]=dict(compare(cur,title),failed=not title)
                store.set_setting(key,rows)
                break
        return dict(saved=rows)


def tick(engine,cid,state):
    if not state.get("enabled") or not online(engine,cid):
        return
    rows=engine.storage.get_setting(shop.KEY+cid,[])
    if not any("watch" in b and time.time()-b["watch"].get("checked",0)>=INTERVAL for b in rows):
        return
    if not _gate.acquire(False):
        return
    def run():
        try:
            check(engine,cid)
        finally:
            _gate.release()
    try:
        threading.Thread(target=run,daemon=True,name="city-book-watch").start()
    except RuntimeError:
        _gate.release()
