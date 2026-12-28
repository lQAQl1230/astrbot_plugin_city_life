"""On-demand local StarPost viewer. No wake, send or remote read receipts."""
from datetime import datetime
import http.client
import json
import re
import threading
from uuid import uuid4
from .starpost_status import ROLES

_LOCKS={k:threading.Lock() for k in ROLES}


def request(path,data=None):
    c=http.client.HTTPConnection("127.0.0.1",8105,timeout=4)
    try:
        c.request("POST" if data else "GET",path,json.dumps(data) if data else None,
                  {"Content-Type":"application/json"})
        r=c.getresponse()
        raw=r.read(2_000_001)
        if r.status!=200 or len(raw)>2_000_000:
            raise ValueError
        obj=json.loads(raw)
        if obj.get("ok") is not True:
            raise ValueError
        return obj["result"] if data else obj
    finally:
        c.close()


def ident(value):
    if type(value) not in (int,str) or not re.fullmatch("[1-9][0-9]{0,23}",str(value)):
        raise ValueError
    return str(value)


def mapping(role):
    health=request("/health")
    bots=health["bots"]
    if health.get("paused") or bots[role].get("suspended") or bots[role].get("connected") is not True:
        raise ValueError
    owners={k:ident(bots[k]["botId"]) for k in ROLES.values()}
    if len(set(owners.values()))!=len(owners):
        raise ValueError
    return owners


def stamp(value):
    dt=datetime.fromisoformat(value.replace("Z","+00:00"))
    if dt.tzinfo is None:
        raise ValueError
    return int(dt.timestamp()*1000)


def clean(text,limit):
    return " ".join(text.split())[:limit] if isinstance(text,str) else ""


def roster(snap,owners,role):
    me=owners[role]
    if ident(snap["botId"])!=me or not isinstance(snap["friends"],list):
        raise ValueError
    contacts={ident(x) for x in snap["friends"]}-set(owners.values())
    names={str(x.get("botId")):clean(x.get("nickname"),40) for x in snap.get("friendProfiles",[])}
    result={k:dict(id=k,name=names.get(k) or "星邮好友",at=0) for k in sorted(contacts)}
    for conv in snap["conversations"]:
        k=str(conv.get("target"))
        if conv.get("kind")!="private" or k not in result:
            continue
        latest=conv.get("latest") or {}
        if str(latest.get("sender")) in (me,k) and latest.get("at"):
            result[k]["at"]=max(result[k]["at"],stamp(latest["at"]))
    return result


def history(role,me,peer):
    page=request("/use",dict(bot=role,family="history",action="read",args=dict(kind="private",target=peer)))
    rows=[]
    for m in page["messages"]:
        sender=str(m.get("sender"))
        if m.get("kind")!="private" or {sender,str(m.get("target"))}!={peer,me}:
            raise ValueError
        text=clean(m.get("text"),500) or clean(m.get("emoji"),20) or "[非文字消息]"
        rows.append(dict(at=stamp(m["at"]),mine=sender==me,text=text))
    return sorted(rows,key=lambda x:x["at"])[-15:]


def sync(engine,cid,op,peer="",receipt="",owner=""):
    if cid not in ROLES or op not in ("list","open","mark"):
        raise ValueError
    role=ROLES[cid]
    owners=mapping(role)
    me=owners[role]
    if op!="list" and owner!=me:
        raise ValueError
    key="city:post_view:v1:"+cid+":"+me
    snap=request("/action",dict(action="snapshot",bot=role,omitMessages=True))
    people=roster(snap,owners,role)
    if op!="list" and peer not in people:
        raise ValueError
    old=engine.storage.get_setting(key,None)
    first=old is None
    previous=(old or {}).get("contacts",{})
    baseline=(old or {}).get("since",max((p["at"] for p in people.values()),default=0))
    records={}
    messages=[]
    checks=0
    pending=0
    for k,p in people.items():
        last=previous.get(k,dict(at=p["at"] if first else baseline,receipt=""))
        rec=dict(last)
        changed=p["at"]>last["at"]
        selected=op!="list" and k==peer
        if selected or (changed and checks<4):
            rows=history(role,me,k)
            if selected:
                messages=rows
            else:
                checks+=1
            if changed:
                if not rows or rows[-1]["at"]<p["at"]:
                    pending+=1
                else:
                    if any(not r["mine"] and last["at"]<r["at"]<=p["at"] for r in rows):
                        rec["receipt"]=uuid4().hex
                    rec["at"]=p["at"]
        elif changed:
            pending+=1
        if selected and op=="mark":
            if not receipt or receipt!=rec["receipt"] or rec["at"]<p["at"]:
                raise ValueError
            rec["receipt"]=""
        records[k]=rec
        p["unread"]=bool(rec["receipt"])
    if mapping(role)!=owners:
        raise ValueError
    updated=dict(since=baseline,contacts=records)
    if old!=updated:
        engine.storage.set_setting(key,updated)
    friends=sorted(people.values(),key=lambda p:(not p["unread"],-p["at"],p["id"]))
    return dict(cid=cid,owner=me,first=first,friends=friends,pending=pending,
                unread=sum(p["unread"] for p in friends),messages=messages,
                peer=peer if op!="list" else "",receipt=records[peer]["receipt"] if op!="list" else "")


def handle(h,server):
    host=h.headers.get("Host","")
    if (host not in ("127.0.0.1:"+str(server.port),"localhost:"+str(server.port))
            or h.headers.get("Origin")!="http://"+host or h.client_address[0]!="127.0.0.1"
            or h.headers.get("X-CityLife-Server-Id")!=server.server_id):
        return h._send_json(403,{})
    try:
        if not 0<int(h.headers.get("Content-Length","0"))<=512:
            raise ValueError
        req=h._read_json()
        cid=req["cid"]
        engine=server.engine
        if cid not in ROLES or not engine.storage.load_profile(cid) or not getattr(engine,"starpost_directory",""):
            raise ValueError
        lock=_LOCKS[cid]
        if not lock.acquire(False):
            return h._send_json(429,{})
        try:
            result=sync(engine,cid,req["op"],req.get("peer",""),req.get("receipt",""),req.get("owner",""))
        finally:
            lock.release()
    except (KeyError,ValueError,TypeError,AttributeError,OverflowError,RecursionError,OSError,http.client.HTTPException):
        return h._send_json(409,{})
    h._send_json(200,result)
