"""Per-seat watch diary. Never copy a caption, transcript or generated quote."""
import re
from urllib.parse import urlencode
from . import invites, video_feedback
from .discover import TERMS

MOODS = {
    "开心":("valence","up"), "难过":("valence","down"),
    "害怕":("calmness","down"), "无聊":("energy","down"),
    "放松":("calmness","up"), "好奇":("energy","up"),
}
WORDS = {
    "开心":"开心|高兴|快乐|兴奋|欣喜", "难过":"难过|伤心|悲伤|失落|沮丧",
    "害怕":"害怕|恐惧|担心|紧张|发怵", "无聊":"无聊|乏味",
    "放松":"放松|安心|平静|舒适", "好奇":"好奇|想了解|想弄明白",
}
SELF = r"(?:^|[，。！,;；!])(?:我|本人)(?:觉得|感到|感觉|看得|有点|很|特别|真的|挺|蛮|十分|非常|好|太|也|有些|现在|真是|有点儿)*"
BLOCK = re.compile(r"[？?「」『』“”‘’\"']|可是|但是|然而|不过|假如|如果|要是|据说|听说|他说|她说|有人说|让我说|说我|其实不|并不|没有|没觉得|谈不上|不算|难道|才怪|假装|反话|不起来|说过|假设|并非|要我|台词|原话|又不|假的|并没|一点也不|一点都不")


def personal(text):
    if not video_feedback.usable(text) or BLOCK.search(text):
        return ""
    matches=[word for word,pattern in WORDS.items() if re.search(pattern,text)]
    if len(matches)!=1:
        return ""
    word=matches[0]
    return word if re.search(SELF+"(?:"+WORDS[word]+r")(?!的(?:人|样子|时候))",text) else ""


def trim(state,stamp,clear=False):
    if clear:
        for v in state.get("film_entries",[]):
            v.pop("mood",None)
            v.pop("companions",None)
        rec=state.get("video_record",{})
        if rec.pop("diary_feedback",False):
            rec.pop("feedback",None)
        state.pop("diary_mode",None)
        state.pop("watch_diary",None)
    elif "watch_diary" in state:
        state["watch_diary"]=[x for x in state["watch_diary"] if 0<=stamp-x["at"]<86400][-6:]


def configure(state,arg):
    if arg not in ("off","local","link") or not state.get("enabled"):
        raise ValueError("invalid diary option")
    if arg=="off":
        trim(state,0,True)
        return
    if (state.get("task") or {}).get("screen") and arg!=state.get("diary_mode"):
        raise ValueError("change consent before screening")
    state["diary_mode"]=arg


def record(states,card,stamp,topics):
    pending=[]
    if card["status"]!="together" or card.get("seconds",0)<6:
        return pending
    for cid,state in states.items():
        trim(state,stamp)
        mode=state.get("diary_mode")
        if mode not in ("link","local") or not state.get("enabled"):
            continue
        peers=sorted(k for k in states if k!=cid)
        items=state.setdefault("watch_diary",[])
        same=[r for r in items if r["key"]==card["key"]]
        prior=next((r for r in same if r["peers"]==peers),None)
        own=[r for r in card.get("talk",[]) if r["cid"]==cid and r.get("source")=="model"
             and 0<=r.get("at",-1)<=card["seconds"]]
        labels={personal(r["text"]) for r in own}-{""}
        mood=next(iter(labels)) if len(labels)==1 else ""
        if state.get("film_enabled"):
            for v in state.get("film_entries",[]):
                if v["key"]==card["key"] and v["at"]==stamp and v.get("group"):
                    v.update(mood=mood,companions=len(peers))
                    if not v.get("topic"):
                        v["topic"]=next((t for t in TERMS if t in topics),None)
        state["video_record"]["diary_feedback"]=True
        if prior:
            if card["id"]!=prior["last"]:
                prior.update(last=card["id"],count=prior["count"]+1,seconds=card["seconds"],room=card.get("room","phone"))
                items.remove(prior)
                items.append(prior)
            state["video_record"]["feedback"]="相同伙伴与分集已合并，未重复联动"
            continue
        item=dict(at=stamp,key=card["key"],peers=peers,room=card.get("room","phone"),
                  seconds=card["seconds"],count=1,last=card["id"],mood=mood,
                  topic=next((TERMS[k][-1] for k in TERMS if k in topics),""))
        items.append(item)
        state["watch_diary"]=items[-6:]
        status="仅记下共同经历" if not mood else "本地记录 · "+mood
        if mood and mode=="link":
            if (any(r.get("attempted") for r in same) or any(
                r["key"]==card["key"] and 0<=stamp-r["at"]<86400
                for r in state.get("video_memories",[]))):
                status="同一分集已记过，未重复联动"
            else:
                item["attempted"]=True
                status="等待情绪中枢确认"
                pending.append((cid,card["id"],stamp))
        item["status"]=status
        state["video_record"]["feedback"]=status
    return pending


def deliver(engine,jobs):
    host=getattr(engine,"_digital_host",engine)
    for cid,receipt,stamp in jobs:
        try:
            _send(host,cid,receipt,stamp)
        except Exception:
            # Never retry an ambiguous result or interrupt the other seats.
            continue


def _send(host,cid,receipt,stamp):
    def row(state):
        if state.get("enabled") and state.get("diary_mode")=="link":
            return next((x for x in state.get("watch_diary",[])
                         if x["at"]==stamp and x["last"]==receipt and x.get("attempted")),None)
    def update(status,claim=False):
        with host._mutation_thread_lock,host.storage._connect(immediate=True) as db:
            state=invites.load(db,cid)
            item=row(state)
            if not item or (claim and item.get("sent")):
                return
            if claim:
                item["sent"]=True
            item["status"]=status
            rec=state.get("video_record",{})
            if rec.get("key")==item["key"] and rec.get("at")==stamp:
                rec["feedback"]=status
            invites.save(db,cid,state)
            return item
    current=update("情绪联动未确认，不重试",True)
    if not current:
        return
    view=host._local_peer_views.get(cid,host)
    if getattr(view,"social_cid","")!=cid or not getattr(view,"emotion_engine_url",""):
        update("未绑定本角色情绪中枢")
        return
    base=view.emotion_engine_url
    suffix="?"+urlencode({"character_id":cid})
    hint=video_feedback._local(base,"/mood_prompt_hint"+suffix)
    if hint.get("character_id",cid)!=cid or hint.get("enabled") is not True:
        update("中枢未开启或角色不符")
        return
    if not row(host.storage.get_setting("digital:v1:"+cid,{})):
        return
    mood=current["mood"]
    axis,direction=MOODS[mood]
    reason="和伙伴一起看了一小段视频，感到"+mood
    out=video_feedback._local(base,"/actions/life_event"+suffix,dict(
        character_id=cid,event_type="video",reason=reason,memory_note=reason,excerpt=video_feedback.review_id(cid,current["key"],mood),
        deltas=[dict(axis=axis,dir=direction,tier="low")]))
    if out.get("character_id")==cid and out.get("enabled") is True:
        update("情绪中枢已接收 · "+mood)


def recall(state,text,stamp):
    if state.get("diary_mode")!="link":
        return ""
    bv=re.search(r"BV[0-9a-zA-Z]{10}(?:\?p=\d+)?",text)
    card=state.get("invite") or (state.get("social") or {}).get("card") or {}
    for item in reversed(state.get("watch_diary",[])):
        if (not bv and card.get("status")=="together" and card.get("id")!=item["last"]
                and card.get("finished",0)>item["at"] and 0<=stamp-card["at"]<86400):
            continue
        if not 0<=stamp-item["at"]<86400:
            continue
        if bv and bv[0] not in (item["key"],item["key"].split("?")[0]):
            continue
        if not (bv or re.search("一起看|共同观影|和谁看|跟谁看|共同看|同屏|观影感受",text)):
            continue
        when="第一次记录时" if item["count"]>1 else "当时"
        mood=when+"我感到"+item["mood"] if item["mood"] else "没有明确的个人感受记录"
        topic="，字幕提到"+item["topic"] if item["topic"] else ""
        return ("共同观影记录：和"+"、".join(item["peers"])+"试播 "+item["key"]+
                f" 最近一次核实 {item['seconds']} 秒"+topic+"。"+mood+"。不推断他人的情绪或未看过的剧情。")
    return ""
