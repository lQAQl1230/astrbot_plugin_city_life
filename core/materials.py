"""On-demand local device views. References never grant permission to share."""
from datetime import date, timedelta
import hashlib
import json
from .career_travel import TRAVEL_DESTINATIONS
from .models import now_in_tz

ACTIONS=("material_pick","material_drop","material_auto")
CITIES={k:d.name for k,d in TRAVEL_DESTINATIONS.items() if d.country=="中国" and "train" in d.routes}


def identity(cid,kind,*parts):
    return hashlib.sha256(json.dumps([cid,kind,*parts],ensure_ascii=False).encode()).hexdigest()[:32]


def resolve(rows,refs):
    by_id={row["id"]:row for row in rows}
    return [by_id[k] for k in dict.fromkeys(refs) if k in by_id][:12]


def bookmarks(cid,state):
    for x in state.get("shelf",[]):
        yield dict(id=identity(cid,"shelf",x["id"],x["at"]),kind=x["kind"],
                   title=x["title"],topic=x.get("topic",""),day=x.get("day",""))


def photos(engine,cid,day=""):
    from .album import browse
    for x in browse(engine,dict(character_id=cid,day=day),photos_only=True):
        yield dict(id=identity(cid,"photo",x["url"],x["start_at"]),kind="photo",
                   title=x["poi_name"],day=x["day"],url=x["url"],travel=x["travel"])


def find(engine,cid,state,ref):
    if not isinstance(ref,dict) or not isinstance(ref.get("id"),str):
        return None
    if ref.get("kind")=="photo":
        day=ref.get("day")
        try:
            when=date.fromisoformat(day)
        except (ValueError,TypeError):
            return None
        if not 0<=(now_in_tz(engine.tz_name).date()-when).days<30:
            return None
        rows=photos(engine,cid,day)
    elif ref.get("kind") in ("web","video"):
        rows=bookmarks(cid,state)
    else:
        return None
    hits=resolve(rows,[ref["id"]])
    return hits[0] if hits and hits[0]["kind"]==ref["kind"] else None


def city(row):
    return next((k for k,name in CITIES.items() if name in row["title"]),None) if row else None


def update(engine,cid,state,action,value):
    if action in ("forget","disable","material_auto"):
        if action=="material_auto" and (type(value) is not bool or value and not state.get("enabled")):
            raise ValueError("invalid local selection setting")
        if action=="material_auto" and value:
            state["material_auto"]=True
        else:
            state.pop("material_auto",None)
            state.pop("material_recent",None)
        if action=="forget":
            state.pop("materials",None)
        return
    if action in ("column_reset","trip_desk_clear"):
        recent=dict(state.get("material_recent",{}))
        recent.pop("write" if action=="column_reset" else "trip",None)
        if "material_recent" in state:
            state["material_recent"]=recent
    if action not in (*ACTIONS,"column_reset","trip_desk_clear","unsave","save_web","save_video"):
        return
    refs=dict(state.get("materials",{}))
    if action in ACTIONS:
        if not isinstance(value,dict) or value.get("use") not in ("write","trip"):
            raise ValueError("invalid use")
        use=value["use"]
        if action=="material_drop":
            refs.pop(use,None)
        else:
            row=find(engine,cid,state,value)
            if not state.get("enabled") or not row or (use=="trip" and not city(row)):
                raise ValueError("unavailable material")
            refs[use]={k:row[k] for k in ("kind","id","day")}
    elif action in ("column_reset","trip_desk_clear"):
        refs.pop("write" if action=="column_reset" else "trip",None)
    else:
        refs={k:v for k,v in refs.items() if v["kind"]=="photo" or find(engine,cid,state,v)}
    if refs:
        state["materials"]=refs
    else:
        state.pop("materials",None)


TAGS={"cat":("猫","宠物","动物"),"book":("书","小说","文学","阅读"),
      "art":("美术","绘画","水彩","画画"),"music":("乐器","音乐","钢琴","混音"),
      "ocean":("海洋","鲸","大海"),"moon":("星空","月球","天文","太空"),
      "mars":("宇宙","星空","火星","太空")}
TRAVEL=("旅行","旅游","风景","远行","探索")


def choose(rows,interests,recent):
    best,score=None,0
    for row in rows:
        if row["id"] in recent:
            continue
        if any(neg+word in interests for neg in ("讨厌","不爱","不喜欢","不想") for word in row["tags"]):
            continue
        match=sum(word in interests for word in row["tags"])
        if match>score:
            best,score=row,match
    return best


def suggest(engine,cid,state,use,now):
    if not state.get("enabled") or not state.get("material_auto"):
        return None
    profile=engine.storage.load_profile(cid)
    if not profile:
        return None
    interests=(profile.persona_summary or "")+" "+state.get("interests","")
    if not interests.strip():
        return None
    today=now.date()
    recent=dict(state.get("material_recent",{}))
    history=[r for r in recent.get(use,[]) if str(today-timedelta(days=6))<=r["day"]<=str(today)]
    def candidates():
        for row in bookmarks(cid,state):
            topic=row["topic"]
            if state.get("rest_until",{}).get(topic,0)>now.timestamp():
                continue
            if use=="trip":
                k=city(row)
                if k:
                    yield dict(row,tags=(*TRAVEL,CITIES[k]))
            elif topic in TAGS:
                yield dict(row,tags=TAGS[topic])
        photo_tags=("摄影","拍照","相册",*TRAVEL,*CITIES.values())
        if not any(t in interests for t in photo_tags):
            return
        try:
            pool=list(photos(engine,cid))
        except (OSError,ValueError):
            return
        for row in pool:
            if use=="trip":
                k=city(row)
                if k:
                    yield dict(row,tags=(*TRAVEL,CITIES[k]))
            else:
                yield dict(row,tags=("摄影","拍照","相册",*(TRAVEL if row["travel"] else ())))
    row=choose(candidates(),interests,{x["id"] for x in history})
    if row:
        recent[use]=[dict(id=row["id"],day=str(today)),*history][:6]
        state["material_recent"]=recent
    return row


def take(engine,cid,state,use,now=None):
    refs=dict(state.get("materials",{}))
    ref=refs.pop(use,None)
    if not ref:
        return suggest(engine,cid,state,use,now or now_in_tz(engine.tz_name))
    if refs:
        state["materials"]=refs
    else:
        state.pop("materials",None)
    return find(engine,cid,state,ref)


def writing(row,day):
    # Only fixed local categories are stored in manuscripts. No title or image data.
    if row["kind"]=="photo":
        scene="street" if row["travel"] else "window"
        source="手机相册 · "+("旅行照" if row["travel"] else "城市照")
    else:
        scene={"music":"sound","book":"book","art":"art","cat":"cat",
               "moon":"night","mars":"night","ocean":"sea"}.get(row["topic"],"window")
        source="手机收藏 · "+("视频" if row["kind"]=="video" else "网页")
    return dict(scene=scene,source=source,inspired=day)


def computer(state):
    col=state.get("column",{})
    rows=[]
    if col.get("pending"):
        p=col["pending"]
        rows.append(dict(kind="draft",title=p["title"],text=p["original"],day=p["day"]))
    for e in reversed(col.get("entries",[])):
        rows.append(dict(kind="work",title=e["title"],text=e["revision"],day=e["edited"]))
    trip=state.get("trip_desk",{})
    if trip.get("saved") and trip.get("places"):
        rows.append(dict(kind="trip",title="旅行对比",day=trip["saved"],
                         text=" · ".join(CITIES[k] for k in trip["places"] if k in CITIES)))
    d=state.get("studio",{}).get("draft")
    if d:
        rows.append(dict(kind="mix",title=d["name"],day=d["day"],
                         text=f"雨声 {d['rain_volume']}% · 合成器 {d['synth_volume']}%"))
    return sorted(rows,key=lambda r:r["day"],reverse=True)


def browse(engine,data):
    from . import invites,pocket
    if not isinstance(data,dict) or set(data)-{"character_id","source","page"}:
        raise ValueError("unexpected fields")
    cid,kind,page=data.get("character_id"),data.get("source"),data.get("page",0)
    if (not isinstance(cid,str) or not cid or not engine.storage.load_profile(cid)
            or type(page) is not int or not 0<=page<=100000):
        raise ValueError("unknown role or page")
    with engine.storage._connect() as db:
        state=invites.load(db,cid)
        if kind=="notes":
            rows=[dict(kind="note",title="私人笔记",text=x["text"],at=x["at"])
                  for x in pocket.view(db,cid)["notes"]]
        elif kind=="memo":
            from . import memo
            rows=[dict(kind="note", title=x.get("source_title") or x.get("tag","随手记"),
                       text=x.get("text",x.get("note","")), at=x["at"],
                       quote=x.get("quote",""), ref=x.get("ref",""))
                  for x in reversed(memo.inspiration_items(db,cid))]
        elif kind=="computer":
            from . import portfolio
            log=state.get("column",{})
            rows=computer(dict(state,column=dict(log,entries=portfolio.read(db,cid,log))))
        elif kind=="portfolio":
            from . import portfolio
            rows=list(reversed(portfolio.read(db,cid,state.get("column",{}))))
        elif kind=="shelf":
            rows=list(bookmarks(cid,state))
        elif kind!="photos":
            raise ValueError("unknown source")
    if kind=="photos":
        rows=list(photos(engine,cid))
    items=rows[page*12:page*12+12]
    for row in items:
        if "id" in row:
            row["city"]=CITIES.get(city(row))
    return dict(character_id=cid,items=items,total=len(rows),page=page,source=kind)

