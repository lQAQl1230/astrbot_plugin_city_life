"""Character sticker albums. Helpers taking db join the caller's transaction."""
import base64
import hashlib
import io
import json
import random
import re
import stat
import time
import zipfile
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from . import pocket

try:
    from astrbot.api import logger
except ImportError:
    class _NullLogger:
        def debug(self,*args,**kwargs):
            pass
    logger = _NullLogger()

DEFAULT_SETTINGS = dict(like_threshold=65, bili_auto_collect=True, bili_daily_limit=3,
                        virtual_qq_enabled=True, real_qq_auto_steal=False,
                        real_qq_auto_send=True, real_qq_send_mode="prob",
                        real_qq_free_cooldown=45, real_qq_send_prob=.25, real_qq_as_sticker=True)
DEFAULT_CATEGORIES = [dict(key=k, name=n, desc=d, custom=False) for k,n,d in
                      (line.split() for line in """happy 开心 快乐、愉悦、满足、好心情
sad 难过 悲伤、沮丧、失落、emo
angry 生气 愤怒、恼火、不满、暴躁
shy 害羞 羞涩、不好意思、腼腆
surprised 惊讶 意外、震惊、惊奇、啊？
troll 整活 调皮、搞怪、发癫、抽象
cry 哭哭 哭泣、流泪、委屈、破防
confused 困惑 迷茫、不解、疑惑、问号脸
embarrassed 尴尬 社死、窘迫、为难、脚趾抠地
love 喜欢 喜爱、爱慕、宠溺、心动
disgust 嫌弃 厌恶、反感、讨厌、yue
fear 害怕 恐惧、担心、紧张、怂
excitement 兴奋 激动、亢奋、嗨、上头
tired 困倦 疲惫、困、无力、想躺
sigh 无奈 叹气、摆烂、算了、心累
thank 感谢 道谢、感恩、收到、爱了
dumb 无语 呆住、傻眼、离谱、沉默""".splitlines())]
EXTRA = dict(happy="哈哈、笑、开心、😂、😊", sad="伤心、遗憾", cry="呜呜、哭、😭",
             angry="气死、😡", love="爱你、可爱、❤️", thank="谢谢、谢啦",
             confused="？、?", surprised="哇、天哪", tired="累、睡", excitement="太棒、耶")
PREFIX = "city_life.stickers.v1:"
MB = 1024**2
SOURCES = {"owner_import","zip_import","bili_comment","bili_emote","virtual_qq","real_qq"}


def _cid(cid):
    if not isinstance(cid,str) or not re.fullmatch(r"[\w-]{1,80}",cid) or re.fullmatch(
            r"(?i)con|prn|aux|nul|(?:com|lpt)[0-9¹²³]",cid):
        raise ValueError("无效角色")
    return cid


def send_mode(settings):
    mode = settings.get("real_qq_send_mode")
    if mode is None:
        return "prob" if settings.get("real_qq_auto_send") else "off"
    return mode if mode in ("off", "free", "prob", "both") else "off"


def _load(db,cid):
    row = db.execute("SELECT value FROM meta WHERE key=?", (PREFIX+_cid(cid),)).fetchone()
    if row:
        state = json.loads(row[0])
        settings = state["settings"]
        settings["real_qq_send_mode"] = send_mode(settings)
        settings["real_qq_auto_send"] = send_mode(settings) in ("prob", "both")
        settings.setdefault("real_qq_free_cooldown", 45)
        return state
    return dict(settings=DEFAULT_SETTINGS.copy(), categories=[c.copy() for c in DEFAULT_CATEGORIES],
                items=[], bili_daily=dict(day=date.today().isoformat(),count=0), collect_log=[])


def _save(db,cid,s):
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
               (PREFIX+_cid(cid),json.dumps(s,ensure_ascii=False)))


def _profiles(db):
    return [r[0] for r in db.execute("SELECT character_id FROM character_profiles")]


def get_state(engine,cid,day=None):
    with engine.storage._connect() as db:
        s = _load(db,cid)
    today = day or date.today().isoformat()
    if s["bili_daily"]["day"] != today:
        s["bili_daily"] = dict(day=today,count=0)
    return s


def _item(s,sid):
    if isinstance(sid,str) and re.fullmatch("[0-9a-f]{32}",sid):
        for i in s["items"]:
            if i["id"] == sid:
                return i
    raise ValueError("无效表情 ID")


def _path(engine,cid,i):
    root = Path(getattr(engine,"_digital_host",engine).data_dir).resolve()
    folder = root/"stickers"/_cid(cid)
    if not re.fullmatch(r"[0-9a-f]{32}\.(png|jpg|webp|gif)", i["file"]) or i["file"] != i["id"]+"."+i["ext"]:
        raise ValueError("无效文件")
    path = folder/i["file"]
    for part in (folder.parent,folder,path):
        if part.is_symlink() or part.resolve()!=part or getattr(part,"is_junction",lambda:False)():
            raise ValueError("禁止重定向路径")
    return path


def get_sticker_file(engine,cid,sticker_id):
    i = _item(get_state(engine,cid),sticker_id)
    path = _path(engine,cid,i)
    if not path.is_file():
        raise ValueError("图片不存在")
    return path,i["mime"]


def _format(data):
    if not isinstance(data,bytes) or len(data)>4*MB:
        raise ValueError("图片上限 4MB")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png","image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg","image/jpeg"
    if data.startswith((b"GIF87a",b"GIF89a")):
        return "gif","image/gif"
    if data.startswith(b"RIFF") and data[8:12]==b"WEBP":
        return "webp","image/webp"
    raise ValueError("图片格式错误")


def _tags(tags):
    if isinstance(tags,str):
        tags = re.split(r"[,，\s]+",tags)
    if not isinstance(tags,list) or not all(isinstance(t,str) for t in tags):
        raise ValueError("标签格式错误")
    return [t.strip()[:40] for t in tags[:20] if t.strip()]


def _category(s,key):
    return next((c["key"] for c in s["categories"] if key.lower() in (c["key"],c["name"].lower())), "")


def _infer(categories,text):
    best,weight = "",0
    for c in categories:
        k = c["key"]
        for word in [k,c["name"],*c["desc"].split("、"),*EXTRA.get(k,"").split("、")]:
            if len(word)>weight and word.lower() in text.lower():
                best,weight = k,len(word)
    return best


def evaluate_liking(profile,caption="",tags=None,category="",categories=None):
    cats = categories or DEFAULT_CATEGORIES
    text = " ".join([caption,*_tags(tags or []),category]).lower()
    mood = _infer(cats,text)
    key = category if any(c["key"]==category for c in cats) else mood or cats[0]["key"]
    name = next(c["name"] for c in cats if c["key"]==key)
    def field(k):
        return (profile.get(k) if isinstance(profile,dict) else getattr(profile,k,None)) or ""
    words = re.findall(r"[\w-]+",str(field("interests"))+" "+str(field("personality")))
    matches = [w for w in words if w.lower() in text+name or
               any(w[j:j+2] in text+name for j in range(len(w)-1))]
    score = 48 + 20*bool(mood) + 28*bool(matches) + 12*bool(field("name") and field("name") in text)
    reason = "很合我的口味："+matches[0][:24] if matches else ("很适合表达"+name if mood else "暂时没找到心动的点")
    return min(100,score),key,reason


def _evaluate(db,cid,s,caption,tags,category):
    row = db.execute("SELECT payload_json FROM character_profiles WHERE character_id=?",(cid,)).fetchone()
    profile = json.loads(row[0]) if row else {}
    profile.setdefault("name",profile.get("display_name"))
    profile.setdefault("personality",profile.get("persona_summary"))
    digital = db.execute("SELECT value FROM meta WHERE key=?",("digital:v1:"+cid,)).fetchone()
    interests = json.loads(digital[0]).get("interests","") if digital else ""
    profile["interests"] = [profile.get("interests",""),interests,*profile.get("daily_habits",[])]
    return evaluate_liking(profile,caption,tags,_category(s,category),s["categories"])


def _insert(engine,cid,s,data,source,ref,caption,tags,rating):
    ext,mime = _format(data)
    digest = hashlib.sha256(data).hexdigest()
    if any(i["sha256"]==digest for i in s["items"]):
        return None
    if len(s["items"])>=500:
        raise ValueError("表情库已满")
    sid = uuid4().hex
    score,key,reason = rating
    item = dict(id=sid,file=sid+"."+ext,ext=ext,mime=mime,sha256=digest,category=key,
                caption=caption[:240],tags=tags,source=source,source_ref=ref[:400],
                like_score=score,like_reason=reason,favorite=False,use_count=0,
                created_at=time.time(),last_used_at=0.0)
    path = _path(engine,cid,item)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("xb") as f:
        try:
            f.write(data)
            f.flush()
        except OSError:
            f.close()
            path.unlink(missing_ok=True)
            raise
    s["items"].append(item)
    return item


def _batch(engine,cid,entries,broadcast_all,source):
    created = []
    try:
        with engine.storage._connect(immediate=True) as db:
            for target in dict.fromkeys([cid,*(_profiles(db) if broadcast_all else [])]):
                s = _load(db,target)
                for data,category,caption,tags,ref in entries:
                    rating = _evaluate(db,target,s,caption,tags,category)
                    item = _insert(engine,target,s,data,source,ref,caption,tags,rating)
                    if item:
                        created.append((target,item))
                _save(db,target,s)
    except Exception:
        for target,item in created:
            _path(engine,target,item).unlink(missing_ok=True)
        raise
    return [i for t,i in created if t==cid]


def upload_sticker(engine,cid,data,category="",caption="",tags=None,source="owner_import",
                   source_ref="",broadcast_all=False):
    if source not in SOURCES:
        raise ValueError("未知来源")
    if not all(isinstance(x,str) for x in (category,caption,source_ref)):
        raise ValueError("无效的图片信息")
    entries = [(data,category,caption,_tags(tags or []),source_ref)]
    items = _batch(engine,cid,entries,broadcast_all,source)
    return items[0] if items else None


def import_zip(engine,cid,data,broadcast_all=False):
    entries,metadata = [],{}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            total = 0
            for info in z.infolist():
                name = info.orig_filename.replace("\\","/")
                parts = name.split("/")
                if (name.startswith("/") or ":" in name or ".." in parts or "\0" in name
                        or stat.S_ISLNK(info.external_attr>>16) or info.flag_bits&1):
                    raise ValueError("不安全的 ZIP 路径或加密文件")
                total += info.file_size
                if total>64*MB:
                    raise ValueError("ZIP 解压上限 64MB")
                if info.is_dir() or {"__macosx","previews","thumb_cache"}.intersection(name.lower().split("/")):
                    continue
                if parts[-1]=="semantic_metadata.json":
                    if info.file_size>4*MB:
                        raise ValueError("元数据过大")
                    obj = json.loads(z.read(info).decode("utf-8-sig"))
                    if isinstance(obj,dict):
                        metadata.update(obj)
                elif re.search(r"(?i)\.(png|jpe?g|webp|gif)$",name):
                    if len(entries)>=200 or info.file_size>4*MB:
                        raise ValueError("ZIP 最多 200 张，每张上限 4MB")
                    raw = z.read(info)
                    _format(raw)
                    entries.append((raw,name))
    except (zipfile.BadZipFile,NotImplementedError,EOFError) as exc:
        raise ValueError("无效 ZIP") from exc
    batch = []
    for raw,name in entries:
        path = Path(name)
        meta = metadata.get(name) or metadata.get("/".join(path.parts[-2:])) or metadata.get(path.name) or {}
        if not isinstance(meta,dict):
            meta = {}
        batch.append((raw,path.parent.name,str(meta.get("description") or path.stem)[:240],
                      _tags(meta.get("tags") or []),name))
    return _batch(engine,cid,batch,broadcast_all,"zip_import")


def _search(s,category="",query="",source=""):
    def matches(i):
        return ((not category or i["category"]==category or category=="favorite" and i["favorite"])
                and (not source or i["source"]==source or source=="bili" and i["source"].startswith("bili_")
                     or source=="qq" and i["source"].endswith("_qq"))
                and query.lower() in " ".join([i["caption"],i["category"],*i["tags"],
                    names.get(i["category"],"")]).lower())
    names = {c["key"]:c["name"] for c in s["categories"]}
    category = _category(s,category) or category
    return [i for i in s["items"] if matches(i)]


def search_stickers(engine,cid,category="",query="",source=""):
    return _search(get_state(engine,cid),category,query,source)


def _pick(s,text="",category="",query=""):
    category = _category(s,category) or category or _infer(s["categories"],text)
    candidates = _search(s,category,query)
    if text and not category:
        candidates = [i for i in candidates if any(t and t in text for t in [i["caption"],*i["tags"]])]
    now = time.time()
    if len(candidates)>1:
        recent = max(candidates,key=lambda i:i["last_used_at"])
        if now-recent["last_used_at"]<120:
            candidates.remove(recent)
    def rank(i):
        return (i["like_score"] + 24*i["favorite"] + random.random()*6
                - 150*(now-i["last_used_at"]<120) - min(i["use_count"],20))
    return max(candidates,key=rank,default=None)


def pick_for_text(engine,cid,text="",category="",query=""):
    return _pick(get_state(engine,cid),text,category,query)


def _used(db,cid,s,i):
    i["use_count"] += 1
    i["last_used_at"] = time.time()
    _save(db,cid,s)


def mark_used(engine,cid,sticker_id):
    with engine.storage._connect(immediate=True) as db:
        s = _load(db,cid)
        _used(db,cid,s,_item(s,sticker_id))


def _log(s,source,ref,caption,rating,accepted,reason):
    score,key,why = rating
    s["collect_log"].insert(0,dict(at=time.time(),source=source,accepted=accepted,
        like_score=score,reason=reason or why,caption=caption[:240],category=key,source_ref=ref[:400]))
    del s["collect_log"][30:]


def _allowed(s,day):
    settings = s["settings"]
    daily = s["bili_daily"]
    return (settings["bili_auto_collect"] and (not daily["count"] or daily["day"]<=day) and
            (daily["count"] if daily["day"]==day else 0)<settings["bili_daily_limit"])


def _collect(engine,db,cid,source,ref,caption,data,category="",tags=None,day=None):
    s = _load(db,cid)
    if day:
        if not _allowed(s,day):
            return False
    elif not s["settings"]["virtual_qq_enabled" if source=="virtual_qq" else "real_qq_auto_steal"]:
        return False
    rating = _evaluate(db,cid,s,caption,tags or [],category)
    item = None
    reason = ""
    if rating[0]<s["settings"]["like_threshold"]:
        reason = "未达门槛 · "+rating[2]
    elif data is None:
        reason = "下载失败或图片过大"
    else:
        try:
            item = _insert(engine,cid,s,data,source,ref,caption,tags or [],rating)
            if not item:
                reason = "已有这张表情"
        except (ValueError,OSError) as exc:
            reason = str(exc) if isinstance(exc,ValueError) else "保存失败"
    if day and item:
        daily = s["bili_daily"]
        s["bili_daily"] = dict(day=day,count=1+(daily["count"] if daily["day"]==day else 0))
    _log(s,source,ref,caption,rating,bool(item),reason)
    _save(db,cid,s)
    return bool(item)


def download(url,limit,domain):
    import http.client
    if not valid_url(url,domain):
        raise ValueError("无效地址")
    u = urlsplit(url)
    deadline = time.monotonic()+4
    conn = http.client.HTTPSConnection(u.hostname,timeout=4)
    try:
        conn.request("GET",u.path+("?"+u.query if u.query else ""))
        sock = conn.sock
        sock.settimeout(max(.001,deadline-time.monotonic()))
        with conn.getresponse() as response:
            if response.status!=200 or (response.length or 0)>limit:
                return None
            raw = bytearray()
            while len(raw)<=limit and time.monotonic()<deadline:
                if not response.isclosed():
                    sock.settimeout(max(.001,deadline-time.monotonic()))
                chunk = response.read1(min(65536,limit+1-len(raw)))
                if not chunk:
                    return bytes(raw) if time.monotonic()<=deadline else None
                raw.extend(chunk)
    finally:
        conn.close()


def valid_url(url,domain="hdslb.com"):
    if not isinstance(url,str) or len(url)>2048 or re.search(r"[\s\\#\x00-\x1f]",url):
        return False
    try:
        u = urlsplit(url)
        return bool(u.scheme=="https" and u.path.startswith("/") and
                    re.fullmatch(r"(?:[a-z0-9-]+\.)+"+re.escape(domain),u.netloc))
    except ValueError:
        return False


def collect_from_bili(engine,cid,bv_key,candidates,day,*,fetcher=None):
    day = date.fromisoformat(str(day)).isoformat()
    count = 0
    limit = 1536*1024
    seen = set()
    for c in candidates[:6]:
        if not isinstance(c,dict) or c.get("kind") not in ("bili_comment","bili_emote"):
            continue
        url = c.get("url")
        if not valid_url(url) or url in seen:
            continue
        seen.add(url)
        caption = (str(c.get("alt") or "")+" "+str(c.get("comment_text") or "")).strip()[:240]
        with engine.storage._connect() as db:
            s = _load(db,cid)
            if not _allowed(s,day):
                break
            score = _evaluate(db,cid,s,caption,[],"")[0]
        data = None
        if score>=s["settings"]["like_threshold"]:
            try:
                data = fetcher(url) if fetcher else download(url,limit,"hdslb.com")
                if len(data)>limit:
                    data = None
            except Exception:
                data = None
        with engine.storage._connect(immediate=True) as db:
            ref = str(bv_key)+" "+url.split("?",1)[0]
            count += _collect(engine,db,cid,c["kind"],ref,caption,data,day=day)
    return count


def collect_real(engine,cid,caption,data):
    with engine.storage._connect(immediate=True) as db:
        return _collect(engine,db,cid,"real_qq","QQ",caption[:240],data)


def _attachment(engine,db,cid,s,item,targets):
    path = _path(engine,cid,item)
    data = path.read_bytes()
    for target in set(targets)-{cid}:
        _collect(engine,db,target,"virtual_qq",cid,item["caption"],data,item["category"],item["tags"])
    _used(db,cid,s,item)
    return dict(id=item["id"],cid=cid,category=item["category"],caption=item["caption"],
                url=f"/api/v2/stickers/image?character_id={cid}&id={item['id']}")


def automatic(engine,db,cid,text,targets):
    if engine is None or random.random()>=.45:
        return None
    try:
        s = _load(db,cid)
        if s["settings"]["virtual_qq_enabled"] and s["items"]:
            item = _pick(s,text)
            if item:
                return _attachment(engine,db,cid,s,item,targets)
    except Exception:
        logger.debug("已跳过虚拟 QQ 表情")
        return None


def send_to_virtual_qq(engine,cid,sticker_id,to_cid,text=""):
    with engine.storage._connect(immediate=True) as db:
        s = _load(db,cid)
        item = _item(s,sticker_id)
        profiles = _profiles(db)
        group = to_cid=="group"
        data = pocket._load(db)
        roster = (data.get("circle") or {}).get("roster") or profiles
        targets = roster if group else [to_cid]
        if (group and cid not in roster or not group and to_cid==cid
                or any(t not in profiles for t in targets) or not set(targets)-{cid}):
            raise ValueError("没有可发送的伙伴")
        sticker = _attachment(engine,db,cid,s,item,targets)
        message = text.strip()[:240] or "[表情]"
        event,stamp = uuid4().hex,time.time()
        if group:
            for target in targets:
                rows = data.setdefault("groups",{}).setdefault(target,[])
                rows.append(dict(id=event,sender=cid,text=message,at=stamp,topic="同城小群",
                                 sticker=sticker,read=target==cid,next="",closing=False))
                del rows[:-50]
            pocket._save(db,data)
        else:
            pocket.send(db,cid,to_cid,event,message,stamp,sticker=sticker)
        return sticker


def state(engine,cid,category="",q="",source=""):
    s = get_state(engine,cid)
    with engine.storage._connect() as db:
        s["peers"] = [k for k in _profiles(db) if k!=cid]
    s["total"] = len(s["items"])
    s["items"] = _search(s,category,q,source)
    return s


def action(engine,cid,payload):
    op = payload["action"]
    sid = payload.get("id",payload.get("sticker_id"))
    for field in ("category","caption","filename","name","desc","text","to_cid","key"):
        if field in payload and not isinstance(payload[field],str):
            raise ValueError("字段格式错误")
    if op in ("upload","import_zip"):
        encoded = payload.get("data") or payload.get("data_base64") or payload.get("base64","")
        if not isinstance(encoded,str):
            raise ValueError("无效上传")
        raw = base64.b64decode(encoded.split(",")[-1],validate=True)
        all_chars = payload.get("broadcast_all") is True
        if op=="import_zip":
            return dict(imported=len(import_zip(engine,cid,raw,all_chars)))
        item = upload_sticker(engine,cid,raw,payload.get("category",""),payload.get("caption",""),
                              payload.get("tags"),source_ref=payload.get("filename",""),broadcast_all=all_chars)
        return dict(imported=int(bool(item)),item=item)
    if op=="send_virtual_qq":
        return send_to_virtual_qq(engine,cid,sid,payload["to_cid"],payload.get("text",""))
    if op=="mark_used":
        mark_used(engine,cid,sid)
        return dict(success=True)
    if op=="collect_real":
        encoded = payload.get("data") or payload.get("base64","")
        if not isinstance(encoded,str):
            raise ValueError("无效图片")
        raw = base64.b64decode(encoded.split(",")[-1],validate=True)
        return dict(accepted=bool(collect_real(engine,cid,payload.get("caption",""),raw)))
    removed = None
    with engine.storage._connect(immediate=True) as db:
        s = _load(db,cid)
        cats = s["categories"]
        if op=="update_settings":
            limits = dict(like_threshold=100,bili_daily_limit=10,real_qq_send_prob=1,real_qq_free_cooldown=300)
            settings = payload.get("settings",payload)
            if not isinstance(settings,dict):
                raise ValueError("无效设置")
            for k,v in settings.items():
                if k not in DEFAULT_SETTINGS:
                    continue
                if k == "real_qq_send_mode":
                    if v not in ("off", "free", "prob", "both"):
                        raise ValueError("无效表情发送模式")
                elif k in limits:
                    types = (int,float) if k=="real_qq_send_prob" else (int,)
                    if type(v) not in types or not 0<=v<=limits[k]:
                        raise ValueError("设置超出范围")
                elif type(v)!=bool:
                    raise ValueError("开关格式错误")
                s["settings"][k] = float(v) if k=="real_qq_send_prob" else v
            current = s["settings"]
            if "real_qq_send_mode" in settings:
                current["real_qq_auto_send"] = send_mode(current) in ("prob", "both")
            elif "real_qq_auto_send" in settings:
                current["real_qq_send_mode"] = "prob" if current["real_qq_auto_send"] else "off"
        elif op=="add_category":
            name = payload["name"].strip()[:24]
            key = payload.get("key") or "custom_"+uuid4().hex[:12]
            if (not name or not re.fullmatch("[a-z][a-z0-9_]{0,39}",key) or key=="favorite"
                    or _category(s,key) or _category(s,name)):
                raise ValueError("分类无效或重复")
            cats.append(dict(key=key,name=name,desc=payload.get("desc","")[:120],custom=True))
        elif op=="delete_category":
            key = payload["key"]
            if len(cats)<=1 or key not in [c["key"] for c in cats]:
                raise ValueError("必须保留分类")
            cats[:] = [c for c in cats if c["key"]!=key]
            for item in s["items"]:
                if item["category"]==key:
                    item["category"] = cats[0]["key"]
        elif op in ("delete_item","update_item"):
            item = _item(s,sid)
            if op=="delete_item":
                s["items"].remove(item)
                removed = _path(engine,cid,item)
            else:
                if "category" in payload:
                    key = _category(s,payload["category"])
                    if not key:
                        raise ValueError("未知分类")
                    item["category"] = key
                if "caption" in payload:
                    item["caption"] = payload["caption"].strip()[:240]
                if "tags" in payload:
                    item["tags"] = _tags(payload["tags"])
                if type(payload.get("favorite")) is bool:
                    item["favorite"] = payload["favorite"]
        else:
            raise ValueError("未知操作")
        _save(db,cid,s)
    if removed:
        removed.unlink(missing_ok=True)
    return dict(success=True)
