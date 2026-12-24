"""Compliant Douyin video queue, watch progress, and notes. Never bypass login or CAPTCHA."""
import json
import re
from urllib.parse import urlsplit
from uuid import uuid4

from . import memo

KEY = "douyin:v1:"
ALLOWED_HOSTS = {"www.douyin.com", "www.iesdouyin.com"}
ALLOWED_MEDIA_SUFFIXES = (".douyincdn.com", ".douyinpic.com", ".douyinvod.com", ".byteimg.com")
GATE_PATTERN = re.compile(
    r"验证码|滑块|安全验证|人机验证|登[录錄]|登陸|captcha|verify|login|sign[\s_-]?in|slider",
    re.I,
)
LIMIT_ITEMS = 40


def canonical(value):
    """Normalize a Douyin video link or ID. Rejects shortlinks, non-HTTPS, and arbitrary hosts."""
    if not isinstance(value, str) or len(value) > 1024 or not value.isprintable():
        raise ValueError("无效抖音视频链接")
    raw = value.strip()
    m = re.fullmatch(
        r"(?:douyin:|https://www\.douyin\.com/video/|https://www\.iesdouyin\.com/share/video/)([0-9]{10,22})/?(?:\?[^#\s]*)?(?:#[^\s]*)?",
        raw,
    )
    if not m:
        raise ValueError("仅支持标准抖音视频链接（www.douyin.com/video/数字）或 douyin:数字")
    vid = m.group(1)
    return f"douyin:{vid}", f"https://www.douyin.com/video/{vid}"


def permitted(url, kind, target):
    """Strict allowlist for Douyin document and media sub-resources."""
    if not isinstance(url, str) or not url.isascii() or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return False
    try:
        if canonical(target)[1] != target:
            return False
        u = urlsplit(url)
    except ValueError:
        return False
    if kind == "document":
        return url == target
    if u.scheme != "https" or not u.hostname or u.netloc.lower() != u.hostname.lower():
        return False
    if kind not in {"script", "stylesheet", "xhr", "fetch", "media", "font", "image"}:
        return False
    host = u.hostname.lower()
    if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")):
        return False
    return host in ALLOWED_HOSTS or any(host.endswith(suf) for suf in ALLOWED_MEDIA_SUFFIXES)


def detect_gate(text):
    """Stop immediately on Douyin login or CAPTCHA gates; never attempt bypass."""
    if isinstance(text, str) and GATE_PATTERN.search(text):
        return "遇到抖音登录或验证码拦截，已停止，不自动绕过"
    return ""


def view(db, cid):
    row = db.execute("SELECT value FROM meta WHERE key=?", (KEY + cid,)).fetchone()
    state = dict(videos=[], notes=[], mode="guest", auto_browse=False, watch_seconds=30)
    if row:
        state.update(json.loads(row["value"] if isinstance(row, dict) else row[0]))
    return state


def _save(db, cid, state):
    state["videos"] = state["videos"][-LIMIT_ITEMS:]
    state["notes"] = state["notes"][-LIMIT_ITEMS:]
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
               (KEY + cid, json.dumps(state, ensure_ascii=False)))


def clear_all(db, cid):
    db.execute("DELETE FROM meta WHERE key=?", (KEY + cid,))


def _find(videos, video_id):
    for row in videos:
        if row["id"] == video_id:
            return row
    raise ValueError("抖音视频记录不存在")


def _seconds(value):
    if type(value) not in (int, float) or not 0 <= value <= 86400:
        raise ValueError("观看时长无效")
    return round(float(value), 2)


def add_video(db, cid, url_or_id, title="", author="", duration_sec=0, now_iso=""):
    vid, url = canonical(url_or_id)
    dur = _seconds(duration_sec)
    if not isinstance(title, str) or len(title) > 200 or not isinstance(author, str) or len(author) > 120:
        raise ValueError("标题或作者字段过长")
    state = view(db, cid)
    existing = next((x for x in state["videos"] if x["id"] == vid), None)
    if existing:
        if title.strip():
            existing["title"] = title.strip()
        if author.strip():
            existing["author"] = author.strip()
        if dur > 0:
            if dur < existing["watched_sec"]:
                raise ValueError("视频总长不能小于已观看时长")
            if existing["status"] == "completed" and dur > existing["watched_sec"]:
                existing["status"] = "watched"
            existing["duration_sec"] = dur
        existing["updated_at"] = now_iso
        _save(db, cid, state)
        return existing
    item = dict(
        id=vid, platform="douyin", url=url,
        title=title.strip() or vid, author=author.strip(),
        duration_sec=dur, watched_sec=0.0, status="queued",
        added_at=now_iso, updated_at=now_iso,
    )
    state["videos"].append(item)
    _save(db, cid, state)
    return item


def record_watch(db, cid, video_id, watched_sec, completed=False, now_iso="", page_text=""):
    """Accept reported progress only. No automated navigation or login retries."""
    gate = detect_gate(page_text)
    if gate:
        raise ValueError(gate)
    if type(completed) is not bool:
        raise ValueError("完成标记须为布尔值")
    sec = _seconds(watched_sec)
    state = view(db, cid)
    item = _find(state["videos"], video_id)
    if item["duration_sec"] > 0 and sec > item["duration_sec"]:
        raise ValueError("观看时长超过视频总长")
    if completed and (sec <= 0 or sec < item["duration_sec"]):
        raise ValueError("未看完不可标记完成")
    if sec == 0:
        return item
    item["watched_sec"] = max(item["watched_sec"], sec)
    if item["status"] != "completed":
        item["status"] = "completed" if completed else "watched"
    item["updated_at"] = now_iso
    _save(db, cid, state)
    return item


def require_watched(state, video_id):
    item = _find(state["videos"], video_id)
    if not _seconds(item.get("watched_sec", 0)):
        raise ValueError("仅可为实际观看过的抖音视频写感想或摘抄")
    return item


def add_note(db, cid, video_id, text, now_iso=""):
    if not isinstance(text, str) or not text.strip() or len(text) > 1000:
        raise ValueError("感想须为非空文本")
    state = view(db, cid)
    item = require_watched(state, video_id)
    entry = dict(id=uuid4().hex, video_id=video_id, title=item["title"], text=text.strip(), at=now_iso)
    state["notes"].append(entry)
    _save(db, cid, state)
    return entry


def save_to_memo(db, cid, video_id, quote, note="", now_iso=""):
    # The shared memo entry point verifies progress and resolves the title.
    return memo.add_excerpt(db, cid, quote, "douyin", "", ref=video_id, note=note, now_iso=now_iso)
