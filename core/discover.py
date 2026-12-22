"""Local topic selection and one read-only public Bilibili search."""
import re
import time
from urllib.parse import quote
from .video import _session
from .video_rank import rank
from .topic_score import topic_score
from .web_reader import QUERIES
from .interests import choose
from . import shelf

AUTO = "auto-bili"
SEARCH = dict(QUERIES, cat="猫科动物 科普", art="水彩画 教程",book="中国古典小说 解读",html="HTML 教程",ocean="鲸鱼 科普")
TERMS = {
    "art":("水彩画","水彩"), "music":("钢琴",), "cat":("猫科动物","猫科"),
    "book":("中国古典小说","古典小说"), "moon":("月球探测","月球"),
    "mars":("火星探测","火星"), "ocean":("鲸类","鲸","海豚"),
    "python":("Python编程","Python"), "html":("超文本","HTML"),
}


def prepare(engine,cid,state,stamp):
    recent = [r for r in state.get("video_seen",[]) if 0 <= stamp-r[2] < 86400]
    profile = engine.storage.load_profile(cid)
    count = state.get("video_turn",0)
    key,why = choose(shelf.active(state,stamp),getattr(profile,"persona_summary",""),
                     state.get("interests",""),[row[0] for row in recent if row[0]],count,shelf.weights(state,stamp))
    state["video_turn"] = count+1
    options={}
    if state.get('film_source','search')!='search':
        options=dict(source=state['film_source'],last=(state.get('video_record') or {}).get('key',''))
    return dict(category=key,**options,why=why.replace("阅读","观看"),seen=[row[1] for row in recent])


CARDS = """() => Array.from(document.querySelectorAll('.bili-video-card')).slice(0,30).map(card=>{
 const link=card.querySelector('.bili-video-card__info--right a[href*="/video/BV"]');
 if(!link || link.hostname!=='www.bilibili.com' || link.protocol!=='https:')return null;
 const match=link.pathname.match(/^\\/video\\/(BV[a-zA-Z0-9]{10})\\/?$/);
 const duration=card.querySelector('.bili-video-card__stats__duration')?.innerText.trim();
 const title=link.innerText.trim();
 if(!match || !duration || !title || title.length>120 || /推广|广告|赞助/.test(card.innerText))return null;
 return {bvid:match[1],title,duration};
}).filter(Boolean)"""


def shortlist(rows,key,seen):
    parsed=[]
    for row in rows[:30]:
        if not isinstance(row,dict):
            continue
        dur = row.get("duration")
        if not isinstance(dur,str) or not re.fullmatch(r"[0-9]{1,2}:[0-5][0-9]",dur):
            continue
        m,s=map(int,dur.split(":"))
        parsed.append(dict(row,seconds=m*60+s))
    ranked = rank(parsed,TERMS[key],seen)
    scored = [(topic_score(key, item["title"]), item) for item in ranked]
    scored.sort(key=lambda pair: -pair[0])  # Keep the existing tie breakers.
    return [item for score, item in scored if score > 0]


# Preview only public metadata through the same guarded browser session.
# Never include it in the caption evidence, model input, or diary.
PEEK = """async ({bv,ms}) => {
 const ctrl = new AbortController(), timer = setTimeout(()=>ctrl.abort(),ms);
 try {
   const r = await fetch("https://api.bilibili.com/x/web-interface/view?bvid="+encodeURIComponent(bv),
       {signal:ctrl.signal, credentials:"omit",redirect:"error",referrerPolicy:"no-referrer"});
   if(!r.ok || !r.headers.get("content-type")?.includes("application/json"))return null;
   const body=await r.json(), d=body.data;
   if(body.code!==0 || !d || d.bvid!==bv)return null;
   return {bvid:d.bvid,title:d.title,zone:d.tname||d.tname_v2||"",seconds:d.duration,
           desc:typeof d.desc==="string"?d.desc.slice(0,260):""};
 } catch {return null;} finally {clearTimeout(timer);}
}"""


def preview(page, candidates, category, blocked, deadline, stop, check_slot):
    for row in candidates[:3]:
        ms = min(2300, int((deadline-time.monotonic())*1000))
        if ms < 300 or blocked or stop() or check_slot():
            break
        meta = page.evaluate(PEEK, {"bv":row["bvid"], "ms":ms})
        if blocked or stop() or check_slot() or time.monotonic() >= deadline:
            break
        if not isinstance(meta,dict) or meta.get("bvid") != row["bvid"]:
            return {"error":"无法核对视频详情，未播放"}
        zone, desc = meta.get("zone"), meta.get("desc")
        if not isinstance(zone,str) or not isinstance(desc,str):
            continue
        if re.search(r"影视|电影|电视剧|短剧|游戏|番剧|鬼畜|动画短片", zone):
            continue
        if re.search(r"电影解说|影片解说|剧情介绍|影视剪辑|本片讲述|本剧讲述|手游|商务合作|加群|带货",desc):
            continue
        current = rank([meta], TERMS[category], [])
        if not current or not topic_score(category, current[0]["title"]):
            continue
        if current[0]["title"] != row["title"]:
            continue
        if not zone.strip():
            # Some public responses omit both category names. Require a
            # second topic signal outside the repeated card title.
            import unicodedata
            detail = unicodedata.normalize("NFKC", desc).casefold()
            extra = detail.replace(row["title"].casefold(), "").strip()
            if (abs(row["seconds"]-current[0]["seconds"]) > 2
                    or len(extra) < 8
                    or not any(term.casefold() in extra for term in TERMS[category])
                    or re.search(r"影视|电影|游戏|剧集|影评|混剪|广告|推广|私信|加群",detail)):
                continue
        return dict(current[0], matches=len(candidates))
    return {"error":blocked[0] if blocked else "没有通过详情核对的视频，未播放"}


def find(category,seen,stop,check_slot,source="search",last=""):
    candidates=None
    if source!="search":
        from .film_channels import feed
        try:
            if stop() or check_slot():
                return {"error":"选片已取消"}
            candidates=shortlist(feed(source,last),category,seen)
        except Exception:
            return {"error":"候选源不可用或缺少最近视频，未播放"}
        if not candidates or stop() or check_slot():
            return {"error":"该来源暂无匹配兴趣的新视频，未播放"}
    target = "https://search.bilibili.com/video?keyword="+quote(SEARCH[category])
    def visit(page,blocked,deadline):
        while time.monotonic()<deadline:
            if blocked or stop() or check_slot():
                return {"error":blocked[0] if blocked else "搜索已中止"}
            if page.url!=target or page.locator('iframe[src*="captcha"],.geetest_panel').count():
                return {"error":"页面跳转或要求验证，已停止"}
            if candidates:
                return preview(page,candidates,category,blocked,deadline,stop,check_slot)
            rows = page.evaluate(CARDS)
            if rows and time.monotonic()<deadline and not blocked:
                results=shortlist(rows,category,seen)
                if results:
                    return preview(page,results,category,blocked,deadline,stop,check_slot)
                if len(rows)>=8:
                    break
            page.wait_for_timeout(450)
        return {"error":"没有找到合适的新视频，未播放"}
    return _session(target,stop,17,visit)
