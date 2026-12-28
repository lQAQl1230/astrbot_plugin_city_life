"""Local read-only OneBot view, separate from digital life storage and prompts."""
import asyncio
from collections import deque
import hashlib
import json
import os
import re
import time
import unicodedata
from uuid import uuid4

SIZE=16384
TTL=12
SENSITIVE=re.compile(
    r"(?i)://|www\.|[\w-]+\.[a-z]{2,}|@|验证码|校验码|动态码|一次性密码|otp|verification|"
    r"密钥|秘钥|密码|口令|token|api[_ -]?key|secret|authorization|bearer|sk-|ghp_|npm_|"
    r"(?:\d[\s().+-]*){4}|[\w-]{28,}",re.ASCII)


def preview(text):
    if not isinstance(text,str) or not text.strip():
        return "[非文本消息]"
    if len(text)>2048 or any(unicodedata.category(c).startswith("C") for c in text):
        return "[内容已隐藏]"
    clean=unicodedata.normalize("NFKC",text)
    return "[内容已隐藏]" if SENSITIVE.search(clean) else clean[:60]


def message_preview(parts, plain):
    # Only top-level Plain components belong to the new message.
    labels = {"Reply":"回复", "Image":"图片", "Face":"表情", "Record":"语音",
              "Video":"视频", "At":"提及", "AtAll":"提及", "File":"文件",
              "Forward":"转发", "Nodes":"转发", "Node":"转发", "Poke":"戳一戳",
              "Json":"卡片", "Xml":"卡片", "Share":"分享", "Location":"位置",
              "Music":"音乐", "Dice":"骰子", "RPS":"猜拳"}
    texts, tags = [], []
    for part in parts or ():
        if isinstance(part, plain):
            if isinstance(part.text, str):
                texts.append(part.text)
        else:
            tag = labels.get(type(part).__name__, "附件")
            if tag not in tags:
                tags.append(tag)
    # Scan joined text before adding any labels, even across emoji boundaries.
    raw = "".join(texts)
    body = preview(re.sub(r"[\r\n\t]+", " ", raw))
    if body == "[内容已隐藏]" or len(raw)>2048:
        return "[内容已隐藏]"
    prefix = "".join("["+t+"]" for t in tags[:3])
    if not raw.strip():
        return prefix or "[非文本消息]"
    return ((prefix+" " if prefix else "")+body)[:60]


def connection(context):
    matches=[]
    for p in context.platform_manager.platform_insts:
        if p.meta().name!="aiocqhttp":
            continue
        for account,ws in getattr(p.bot,"_wsr_api_clients",{}).items():
            if str(account).isdigit() and ws is not None:
                matches.append((p.meta().id,str(account),ws))
    return matches[0] if len(matches)==1 else None


def channel(board,cid):
    if not board or not cid or os.name!="nt":
        return None
    key=os.path.normcase(os.path.abspath(board))+"\0"+cid
    return "CityQQ_"+hashlib.sha256(key.encode()).hexdigest()


def empty(cid):
    return dict(cid=cid,online=False,preview=False,rows=[])


class Inbox:
    def __init__(self,cid,board,enabled):
        self.cid=cid
        self.enabled=enabled
        self.link=None
        self.rows=deque(maxlen=10)
        self.seen=deque(maxlen=64)
        self.aliases={}
        self.counter=0
        self.region=None
        self.payload=None
        name=channel(board,cid)
        if name:
            from multiprocessing.shared_memory import SharedMemory
            self.region=SharedMemory(name=name,create=True,size=SIZE)

    def refresh(self,context):
        try:
            new=connection(context)
        except Exception:
            new=None
        if not new or not self.link or self.link[:2]!=new[:2] or self.link[2] is not new[2]:
            self.aliases.clear()
            self.rows.clear()
            self.seen.clear()
        self.link=new
        self.publish()

    def publish(self):
        data=dict(cid=self.cid,online=bool(self.link),preview=self.enabled,
                  rows=list(self.rows),updated=time.monotonic(),nonce=uuid4().hex)
        encoded=json.dumps(data,ensure_ascii=False).encode()
        if len(encoded)>=SIZE:
            return
        self.payload=data
        if self.region:
            self.region.buf[:]=encoded.ljust(SIZE,b"\0")

    def receive(self,event,plain):
        if not self.enabled or not self.link or not event.is_private_chat():
            return
        if event.get_platform_name()!="aiocqhttp" or (event.get_platform_id(),str(event.get_self_id()))!=self.link[:2]:
            return
        sender=str(event.get_sender_id())
        mid=str(event.message_obj.message_id or "")
        if not sender.isdigit() or sender==self.link[1] or not mid or (sender,mid) in self.seen:
            return
        self.seen.append((sender,mid))
        parts=event.get_messages()
        text=message_preview(parts,plain)
        if sender not in self.aliases:
            self.counter+=1
            self.aliases[sender]="联系人 "+str(self.counter)
            if len(self.aliases)>64:
                self.aliases.pop(next(iter(self.aliases)))
        self.rows.appendleft(dict(at=int(time.time()),sender=self.aliases[sender],text=text))
        self.publish()

    async def run(self,context):
        while True:
            self.refresh(context)
            await asyncio.sleep(3)

    def close(self):
        self.rows.clear()
        self.seen.clear()
        self.aliases.clear()
        self.link=self.payload=None
        if self.region:
            self.region.buf[:]=bytes(SIZE)
            self.region.close()
            self.region=None


def snapshot(engine,cid):
    own=getattr(engine,"qq_inbox",None)
    if not own or not isinstance(cid,str) or not cid:
        return empty("")
    if cid==own.cid:
        data=own.payload
    elif cid in getattr(engine,"social_peers",()):
        name=channel(engine.social_board_path,cid)
        if not name:
            return empty(cid)
        from multiprocessing.shared_memory import SharedMemory
        try:
            region=SharedMemory(name=name,create=False)
            try:
                raw=bytes(region.buf[:SIZE])
                if raw!=bytes(region.buf[:SIZE]):
                    return empty(cid)
                data=json.loads(raw.rstrip(b"\0"))
            finally:
                region.close()
        except (OSError,ValueError):
            return empty(cid)
    else:
        return empty(cid)
    if not isinstance(data,dict) or data.get("cid")!=cid or not 0<=time.monotonic()-data.get("updated",0)<=TTL:
        return empty(cid)
    return dict(cid=cid,online=data["online"],preview=data["preview"],
                rows=data["rows"][:10] if data["online"] and data["preview"] else [])


def handle(handler,server):
    from urllib.parse import urlparse
    host=handler.headers.get("Host","")
    origin=handler.headers.get("Origin","")
    if origin=="null":
        # AstrBot WebUI plugin_page renders views inside a sandboxed/srcdoc iframe (Origin: null).
        origin_ok=True
    else:
        parsed_origin=urlparse(origin)
        origin_ok=(
            parsed_origin.scheme in ("http","https")
            and parsed_origin.hostname in ("127.0.0.1","localhost","::1")
        )
    if (host not in ("127.0.0.1:"+str(server.port),"localhost:"+str(server.port),"[::1]:"+str(server.port))
            or not origin_ok or handler.client_address[0] not in ("127.0.0.1","::1")
            or handler.headers.get("X-CityLife-Server-Id")!=server.server_id):
        return handler._send_json(403,{})
    try:
        if not 0<int(handler.headers.get("Content-Length","0"))<=512:
            raise ValueError
        data=snapshot(server.engine,handler._read_json().get("cid"))
    except (TypeError,KeyError,ValueError,OSError):
        return handler._send_json(400,{})
    handler._send_json(200,data)
