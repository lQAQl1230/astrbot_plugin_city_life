"""One explicit, read-only WeRead request. Never reuse an Edge session."""
import http.client
import json
import os
import re
from . import reading_login
from .bookstores import canonical, clean

LIMIT = 4 * 1024 * 1024


def safe_text(value, limit):
    import unicodedata
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKC", value[:limit*4])
    return "".join(ch for ch in text if unicodedata.category(ch)
                   not in {"Cc", "Cf", "Cs", "Zl", "Zp"})[:limit].strip()


def profile_status(engine, cid):
    try:
        path = reading_login.folder(reading_login.root_for(engine), cid, 'wx')
        return dict(profile=path.is_dir())
    except (KeyError, OSError, ValueError):
        return dict(profile=None)


def fetch(key):
    conn = http.client.HTTPSConnection("i.weread.qq.com", timeout=9)
    try:
        conn.request("POST", "/api/agent/gateway",
                     json.dumps(dict(api_name="/shelf/sync", skill_version="1.0.7")),
                     {"Content-Type": "application/json", "Authorization": "Bearer "+key})
        response = conn.getresponse()
        if response.status in (401,403):
            return dict(errcode=1)
        if response.status != 200:
            raise ValueError
        raw = response.read(LIMIT+1)
        if len(raw)>LIMIT:
            raise ValueError
        return json.loads(raw)
    finally:
        conn.close()


def project(payload, key):
    if payload.get("errcode",0) not in (0,"0"):
        return dict(error="rejected")
    data = payload.get("data",payload)
    books = data.get("books")
    if not isinstance(books,list):
        return dict(error="format")
    rows = []
    for b in books:
        if not isinstance(b,dict) or b.get("secret") not in (0,"0"):
            continue
        title = clean(safe_text(b.get("title"),80))
        if not title:
            continue
        row = dict(title=title,author=safe_text(b.get("author"),60),site="wx")
        for field in ("readerLink","deepLink"):
            link = canonical(b.get(field))
            if link and link[0]=="wx":
                row["url"]=link[1]
                break
        if not any(key in value for value in row.values()):
            rows.append(row)
        if len(rows)==50:
            break
    return dict(rows=rows)


def lookup(engine, req):
    cid=req["cid"]
    if req["op"]=="wxStatus":
        return profile_status(engine,cid)
    key=req.pop("key",None)
    if not isinstance(key,str) or not re.fullmatch(r"[!-~]{8,1024}",key):
        return dict(error="invalid")

    def online():
        s=engine.storage.get_setting("digital:v1:"+cid,{})
        return s.get("enabled") is True and s.get("online") is True

    if not online():
        return dict(error="offline")
    try:
        result=project(fetch(key),key)
    except (OSError,http.client.HTTPException,ValueError,AttributeError,RecursionError):
        return dict(error="unavailable")
    return result if online() else dict(error="offline")
