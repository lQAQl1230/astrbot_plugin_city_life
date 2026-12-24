"""Self-replenishing market catalog: discoveries, roommate picks, 7-day drops, JSON packs."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timedelta

from . import daily_life, douyin_video, life_catalog, memo, novel, shop_registry, wardrobe

MAX_DISCOVERIES = 30
MAX_FRESH_DROPS = 30
MAX_ROOMMATE_PICKS = 30
MAX_PACKS = 10
MAX_PACK_ITEMS = 100
DROP_TTL_DAYS = 7

ROOMMATES_KEY = "market_roommates:v1"
PACKS_KEY = "market_packs:v1"

# Category reference price ranges (low, high) and medians.
PRICE_BANDS = {
    "outfit_outer": (240.0, 860.0),
    "outfit_shoe": (60.0, 360.0),
    "outfit_acc": (25.0, 140.0),
    "outfit": (60.0, 360.0),
    "item": (12.0, 360.0),
    "food": (10.0, 110.0),
}


def _feed_key(cid):
    return f"market_feed:v1:{cid}"


def _now_iso(now_iso=""):
    return now_iso or datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_dt(iso_str):
    if not iso_str:
        return None
    try:
        return datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _norm_name(name):
    return re.sub(r"[\s·•\-_—()（）\[\]【】「」『』,，.。!！?？]+", "", str(name or "").strip().lower())


def _item_hash(prefix, name, kind, source_kind):
    raw = f"{_norm_name(name)}|{kind}|{source_kind}".encode("utf-8")
    return f"{prefix}_{hashlib.sha256(raw).hexdigest()[:14]}"


def _band_for(kind, name=""):
    text = str(name or "")
    if kind == "outfit":
        if any(w in text for w in ("大衣", "羽绒", "风衣", "棉服", "夹克", "西装")):
            return PRICE_BANDS["outfit_outer"]
        if any(w in text for w in ("鞋", "靴", "凉鞋", "乐福")):
            return PRICE_BANDS["outfit_shoe"]
        if any(w in text for w in ("帽", "围巾", "发夹", "耳环", "手套", "领带", "袜")):
            return PRICE_BANDS["outfit_acc"]
        return PRICE_BANDS["outfit"]
    return PRICE_BANDS.get(kind, PRICE_BANDS["item"])


def anchor_price(kind, raw_price, name="", *, allow_unknown=True):
    """Anchor reference price strictly within category band; never fabricate prices for missing input."""
    low, high = _band_for(kind, name)
    median = round((low + high) / 2.0, 2)
    valid = (not isinstance(raw_price, bool) and isinstance(raw_price, (int, float))
             and math.isfinite(raw_price) and float(raw_price) > 0)
    if not valid:
        return 0.0, [0.0, 0.0], False
    val = round(float(raw_price), 2)
    if val < low or val > high:
        return median, [low, high], True
    return val, [round(max(low, val * 0.8), 2), round(min(high, val * 1.2), 2)], True


_BANNED_TAG_TOKENS = frozenset({
    "nsfw", "nude", "naked", "explicit", "hentai", "sexy", "lingerie",
    "1girl", "1boy", "2girls", "solo", "lora", "embedding", "masterpiece", "best quality",
})


def _clean_outfit_tags(raw):
    """Sanitize ComfyUI outfit prompt tags to clean, safe English-only tokens."""
    text = wardrobe.sanitize_outfit_prompt(str(raw or ""))
    ascii_only = re.sub(r"[^A-Za-z0-9,\-\s]", " ", text)
    parts = []
    for chunk in ascii_only.split(","):
        tok = re.sub(r"\s+", " ", chunk).strip(" -")
        if not tok:
            continue
        low = tok.lower()
        if low in _BANNED_TAG_TOKENS or any(b in low.split() for b in _BANNED_TAG_TOKENS):
            continue
        parts.append(tok)
    return wardrobe.sanitize_outfit_prompt(", ".join(parts)) if parts else ""


def _read_json(conn, key, default):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    try:
        parsed = json.loads(row[0]) if row else None
    except (ValueError, TypeError):
        parsed = None
    return parsed if isinstance(parsed, type(default)) else default


def _write_json(conn, key, payload):
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                 (key, json.dumps(payload, ensure_ascii=False)))


_SEASONAL_DROPS = {
    "spring": [
        ("水洗浅蓝衬衫", "outfit", "浅蓝纯棉", 150, "light blue washed cotton shirt, casual spring outfit", "换季衣柜上新 · 清爽透气"),
        ("燕麦色针织马甲", "outfit", "燕麦棉线", 128, "oatmeal knitted vest, white cotton shirt", "春日叠穿 · 温柔百搭"),
        ("樱花季手账贴纸组", "item", "和纸烫金", 32, "", "春季文具上新 · 贴手账很好看"),
        ("冷萃果香挂耳包", "food", "浅烘挂耳", 48, "", "春日早起提神 · 柑橘清香"),
    ],
    "summer": [
        ("薄荷绿雪纺衬衫", "outfit", "薄荷绿雪纺", 145, "mint green chiffon blouse, light summer skirt", "夏日清凉上新 · 轻盈不闷热"),
        ("冰丝防晒开衫", "outfit", "奶白冰丝", 118, "cream lightweight summer sun cardigan, casual outfit", "晴天出门防晒刚好"),
        ("手持静音小风扇", "item", "浅蓝磨砂塑料", 58, "", "夏天通勤降温必备"),
        ("白桃乌龙冷泡茶", "food", "冷泡茶包", 36, "", "冰镇一口很清爽"),
    ],
    "autumn": [
        ("焦糖色灯芯绒衬衫", "outfit", "焦糖灯芯绒", 176, "caramel corduroy shirt, dark autumn trousers", "秋风微凉 · 复古质感"),
        ("栗子棕贝雷帽", "outfit", "羊毛呢", 68, "chestnut wool beret, autumn knit sweater", "秋日氛围感配饰"),
        ("桂花香薰蜡烛", "item", "大豆蜡玻璃杯", 78, "", "房间里点上很有秋天味道"),
        ("现烤板栗酥礼盒", "food", "酥皮糕点", 42, "", "秋季限定点心"),
    ],
    "winter": [
        ("燕麦羊羔毛外套", "outfit", "燕麦羊羔绒", 368, "oatmeal sherpa fleece jacket, warm winter trousers", "降温上新 · 软乎乎很保暖"),
        ("雾蓝针织围巾", "outfit", "雾蓝羊毛混纺", 79, "mist blue wool knit scarf, winter coat", "冬日通勤挡风刚刚好"),
        ("恒温陶瓷暖杯垫", "item", "奶白磨砂", 65, "", "冬天喝热饮不再很快变凉"),
        ("肉桂热红酒香料包", "food", "无醇香料包", 38, "", "冬夜煮一锅暖暖的热饮"),
    ],
}

_WEATHER_DROPS = {
    "rain": ("透明长柄晴雨伞", "item", "透明POE与木柄", 46, "", "最近有雨 · 出门顺手带一把"),
    "cold": ("发热抓绒家居袜", "outfit", "奶灰珊瑚绒", 39, "warm heather gray plush socks, cozy loungewear", "天冷了 · 窝在家里脚不冰"),
    "sunny": ("复古玳瑁墨镜", "outfit", "茶色板材", 88, "tortoiseshell sunglasses, sunny casual outfit", "阳光正好 · 逛街护眼又百搭"),
}


def _season_of(iso_str):
    try:
        m = int(str(iso_str)[5:7])
    except (ValueError, TypeError):
        m = 1
    return "spring" if m in (3, 4, 5) else "summer" if m in (6, 7, 8) else "autumn" if m in (9, 10, 11) else "winter"


def _read_feed(conn, cid):
    raw = _read_json(conn, _feed_key(cid), {})
    discoveries = raw.get("discoveries") if isinstance(raw.get("discoveries"), list) else []
    drops = raw.get("fresh_drops") if isinstance(raw.get("fresh_drops"), list) else []
    return {
        "discoveries": discoveries[-MAX_DISCOVERIES:],
        "fresh_drops": drops[-MAX_FRESH_DROPS:],
        "last_refresh_at": str(raw.get("last_refresh_at") or ""),
    }


def _write_feed(conn, cid, state):
    state["discoveries"] = state.get("discoveries", [])[-MAX_DISCOVERIES:]
    state["fresh_drops"] = state.get("fresh_drops", [])[-MAX_FRESH_DROPS:]
    _write_json(conn, _feed_key(cid), state)


def _prune_drops(drops, now_iso):
    now_dt = _parse_dt(now_iso) or datetime.now().astimezone()
    alive = []
    for row in drops:
        exp_dt = _parse_dt(row.get("expires_at"))
        if exp_dt is not None and exp_dt <= now_dt:
            continue
        item = dict(row)
        if exp_dt is not None:
            secs = max(0.0, (exp_dt - now_dt).total_seconds())
            item["ttl_days_left"] = max(1, math.ceil(secs / 86400.0))
        else:
            item["ttl_days_left"] = DROP_TTL_DAYS
        alive.append(item)
    return alive[-MAX_FRESH_DROPS:]


def _base_catalog_norms():
    return {_norm_name(entry["name"]) for entry in life_catalog.MARKET_CATALOG}


def ingest_drop_candidates(conn, cid, candidates, *, source_label="本期上新", now_iso=""):
    """Validate & insert seasonal/event drop candidates with 7-day TTL and price anchoring."""
    stamp = _now_iso(now_iso)
    now_dt = _parse_dt(stamp) or datetime.now().astimezone()
    exp_iso = (now_dt + timedelta(days=DROP_TTL_DAYS)).isoformat(timespec="seconds")
    state = _read_feed(conn, cid)
    alive = _prune_drops(state["fresh_drops"], stamp)
    seen_norms = {_norm_name(row.get("name")) for row in alive} | _base_catalog_norms()
    added = []
    for raw in (candidates or []):
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()[:100]
        kind = str(raw.get("kind") or "item").strip()
        reason = str(raw.get("reason") or "").strip()[:120]
        src = str(raw.get("source_label") or source_label or "").strip()[:80]
        if not name or kind not in {"outfit", "item", "food"} or not reason or not src:
            continue
        norm = _norm_name(name)
        if not norm or norm in seen_norms:
            continue
        ref_price, price_range, price_known = anchor_price(kind, raw.get("ref_price"), name)
        tags = _clean_outfit_tags(raw.get("prompt_tags") or "") if kind == "outfit" else ""
        if kind == "outfit" and not tags:
            tags = "casual clothing, simple daily outfit"
        entry = {
            "item_id": _item_hash("drop", name, kind, "fresh_drop"),
            "name": name,
            "kind": kind,
            "ref_price": ref_price,
            "price_range": price_range,
            "price_known": price_known,
            "price_kind": "reference",
            "color_material": str(raw.get("color_material") or "")[:100],
            "prompt_tags": tags,
            "source_kind": "fresh_drop",
            "source_label": src,
            "source_at": str(raw.get("source_at") or stamp)[:32],
            "reason": reason,
            "created_at": stamp,
            "expires_at": exp_iso,
            "ttl_days_left": DROP_TTL_DAYS,
        }
        alive.append(entry)
        seen_norms.add(norm)
        added.append(entry)
    state["fresh_drops"] = alive[-MAX_FRESH_DROPS:]
    state["last_refresh_at"] = stamp
    _write_feed(conn, cid, state)
    return added


def _latest_weather_tag(conn, day):
    row = conn.execute("SELECT payload_json FROM weather_cache WHERE date<=? ORDER BY date DESC LIMIT 1", (day,)).fetchone()
    if not row:
        return ""
    try:
        w = json.loads(row[0])
    except (ValueError, TypeError):
        return ""
    cond = str(w.get("condition") or w.get("weather") or "").lower()
    temp = w.get("temp_c") if isinstance(w.get("temp_c"), (int, float)) else w.get("temperature")
    if any(k in cond for k in ("雨", "rain", "雪", "snow")):
        return "rain"
    if isinstance(temp, (int, float)) and temp <= 8:
        return "cold"
    if any(k in cond for k in ("晴", "sun", "clear")):
        return "sunny"
    return ""


def refresh_fresh_drops(conn, cid, now_iso=""):
    """Refresh seasonal & weather 7-day drops without polluting base MARKET_CATALOG."""
    stamp = _now_iso(now_iso)
    season = _season_of(stamp)
    season_zh = {"spring": "春季上新", "summer": "夏季上新", "autumn": "秋季上新", "winter": "冬季上新"}[season]
    candidates = []
    for name, kind, cm, price, tags, reason in _SEASONAL_DROPS.get(season, ()):
        candidates.append(dict(name=name, kind=kind, color_material=cm, ref_price=price,
                               prompt_tags=tags, reason=reason, source_label=season_zh,
                               source_at=stamp, allow_unknown_price=False))
    wtag = _latest_weather_tag(conn, stamp[:10])
    if wtag in _WEATHER_DROPS:
        name, kind, cm, price, tags, reason = _WEATHER_DROPS[wtag]
        candidates.append(dict(name=name, kind=kind, color_material=cm, ref_price=price,
                               prompt_tags=tags, reason=reason, source_label="天气灵感上新",
                               source_at=stamp, allow_unknown_price=False))
    return ingest_drop_candidates(conn, cid, candidates, source_label=season_zh, now_iso=stamp)


_SHOP_TEMPLATES = {
    "cafe": ("手冲咖啡陶瓷滤杯", "item", "雾白陶瓷", 72, "", "逛过「{shop}」后种草了同款慢冲手感"),
    "bakery": ("黄油曲奇铁盒礼装", "food", "手工烘焙", 45, "", "路过「{shop}」闻到黄油香，想买一盒当下午茶"),
    "tea": ("双层隔热玻璃茶杯", "item", "高硼硅玻璃", 56, "", "在「{shop}」喝完茶，顺手看中了这种透亮杯子"),
    "bookshop": ("复古黄铜书签夹", "item", "磨砂黄铜", 34, "", "在「{shop}」翻书时看到的精致小物"),
    "bookstore": ("复古黄铜书签夹", "item", "磨砂黄铜", 34, "", "在「{shop}」翻书时看到的精致小物"),
    "mall": ("法式小翻领针织衫", "outfit", "奶白细针织", 168, "cream peter pan collar knit top, casual outfit", "逛「{shop}」橱窗时一眼看中的温柔上衣"),
    "park": ("便携野餐格子布", "item", "浅绿棉麻格纹", 58, "", "去「{shop}」散步后觉得铺在草地上一定很舒服"),
}

_TRACE_KEYWORDS = (
    (("风衣", "大衣", "外套", "夹克"), ("同款垂感风衣", "outfit", "卡其斜纹棉", 268, "khaki draped trench coat, casual daily outfit")),
    (("卫衣", "毛衣", "针织", "开衫"), ("宽松软糯针织衫", "outfit", "燕麦棉混纺", 158, "soft oatmeal relaxed knit sweater, casual outfit")),
    (("连衣裙", "半身裙", "裙子", "裙装"), ("百褶半身长裙", "outfit", "浅灰垂坠布", 142, "light gray pleated midi skirt, simple blouse")),
    (("耳机", "听歌", "旋律", "歌单", "音乐"), ("复古头戴式蓝牙耳机", "item", "米白蛋白皮", 198, "")),
    (("咖啡", "拿铁", "手冲", "烘焙"), ("便携冷萃咖啡壶", "item", "透明Tritan", 68, "")),
    (("书", "阅读", "手账", "笔记", "钢笔"), ("日系布面方格本", "item", "浅青布面纸本", 42, "")),
    (("雨", "伞", "下雨", "阴雨"), ("晴雨两用黑胶折伞", "item", "雾灰黑胶布", 54, "")),
    (("猫", "小猫", "萌宠", "毛绒"), ("软乎乎毛绒抱枕", "item", "奶白短毛绒", 64, "")),
)


def _match_trace_item(text):
    low = str(text or "").lower()
    for keys, spec in _TRACE_KEYWORDS:
        if any(k in low for k in keys):
            return spec
    return None


def scan_discoveries(conn, cid, now_iso=""):
    """P0: Incubate per-character shelf discoveries from real city/media/memo traces.
    Strictly lands on shelf only — NEVER auto-adds to wishlist or spends money."""
    stamp = _now_iso(now_iso)
    state = _read_feed(conn, cid)
    items = list(state["discoveries"])
    seen_ids = {row.get("item_id") for row in items}
    seen_norms = {_norm_name(row.get("name")) for row in items}
    added = []

    def _add(name, kind, cm, price, tags, source_kind, source_label, source_at, reason):
        norm = _norm_name(name)
        item_id = _item_hash("disc", name, kind, source_kind)
        if not norm or item_id in seen_ids or norm in seen_norms or not source_label or not reason:
            return
        ref_price, price_range, price_known = anchor_price(kind, price, name, allow_unknown=True)
        clean_tags = _clean_outfit_tags(tags) if kind == "outfit" else ""
        if kind == "outfit" and not clean_tags:
            clean_tags = "casual clothing, simple daily outfit"
        entry = {
            "item_id": item_id,
            "name": name[:100],
            "kind": kind,
            "ref_price": ref_price,
            "price_range": price_range,
            "price_known": price_known,
            "price_kind": "reference",
            "color_material": str(cm)[:100],
            "prompt_tags": clean_tags,
            "source_kind": source_kind,
            "source_label": source_label[:80],
            "source_at": str(source_at or stamp)[:32],
            "reason": reason[:120],
            "created_at": stamp,
        }
        items.append(entry)
        seen_ids.add(item_id)
        seen_norms.add(norm)
        added.append(entry)

    # 1. Visited shops
    try:
        shops = shop_registry.list_character_shops(conn, cid)
    except Exception:
        shops = []
    for shop in shops[-6:]:
        cat = str(shop.get("category") or "").lower()
        spec = _SHOP_TEMPLATES.get(cat)
        if spec:
            name, kind, cm, price, tags, tpl = spec
            sname = str(shop.get("name") or "街边小店")[:24]
            _add(name, kind, cm, price, tags, "shop_visit", f"逛过「{sname}」",
                 shop.get("updated_at") or stamp, tpl.format(shop=sname))

    # 2. Recent city daily_life events
    try:
        dl = daily_life._read(conn, cid)
    except Exception:
        dl = {}
    for ev in (dl.get("events") or [])[-8:]:
        spec = _match_trace_item(ev.get("text") or "")
        if spec:
            name, kind, cm, price, tags = spec
            at = f"{ev.get('day') or stamp[:10]}T{ev.get('time') or '12:00'}:00"
            _add(name, kind, cm, price, tags, "city_event", "城里逛街灵感", at,
                 f"想起「{str(ev.get('text') or '')[:30]}」，顺手搜了下同款")

    # 3. Douyin / video watch history (require real watch evidence, never unwatched links)
    try:
        dv = douyin_video.view(conn, cid)
    except Exception:
        dv = {}
    for vid in (dv.get("videos") or [])[-6:]:
        watched_sec = float(vid.get("watched_sec") or 0)
        watched_at = str(vid.get("last_watched_at") or vid.get("watched_at") or vid.get("updated_at") or "").strip()
        if watched_sec <= 0 or not watched_at:
            continue
        title = str(vid.get("title") or "")
        spec = _match_trace_item(title)
        if spec:
            name, kind, cm, price, tags = spec
            _add(name, kind, cm, price, tags, "douyin", "刷视频发现同款",
                 watched_at, f"看《{title[:24]}》时一眼被种草")

    # 4. Bilibili watch_diary / video_record from digital:v1:<cid>
    dig = _read_json(conn, f"digital:v1:{cid}", {})
    for rec in ([dig.get("video_record")] if isinstance(dig.get("video_record"), dict) else []) + (dig.get("watch_diary") or [])[-4:]:
        if not isinstance(rec, dict):
            continue
        title = str(rec.get("title") or rec.get("note") or "")
        spec = _match_trace_item(title)
        if spec:
            name, kind, cm, price, tags = spec
            _add(name, kind, cm, price, tags, "bilibili", "B站视频灵感",
                 str(rec.get("at") or stamp), f"看视频「{title[:24]}」顺手扒下的同款")

    # 5. Novel & memo notes
    try:
        mv = memo.view(conn, cid)
        for note in (mv.get("notes") or [])[-6:]:
            txt = str(note.get("text") or "")
            spec = _match_trace_item(txt)
            if spec:
                name, kind, cm, price, tags = spec
                _add(name, kind, cm, price, tags, "memo", "随手记灵感",
                     note.get("updated_at") or note.get("created_at") or stamp,
                     f"翻备忘录「{txt[:24]}」时冒出来的小念头")
    except Exception:
        pass
    try:
        nv = novel.view(conn, cid)
        for note in (nv.get("notes") or [])[-4:]:
            txt = str(note.get("text") or "")
            spec = _match_trace_item(txt)
            if spec:
                name, kind, cm, price, tags = spec
                _add(name, kind, cm, price, tags, "novel", "看书灵感",
                     note.get("at") or stamp, f"读小说记下「{txt[:24]}」时想收的小物")
    except Exception:
        pass

    state["discoveries"] = items[-MAX_DISCOVERIES:]
    state["last_refresh_at"] = stamp
    _write_feed(conn, cid, state)
    return added


def _display_name(conn, cid):
    row = conn.execute("SELECT payload_json FROM character_profiles WHERE character_id=?", (cid,)).fetchone()
    if row:
        try:
            data = json.loads(row[0])
            name = str(data.get("display_name") or "").strip()
            if name:
                return name
        except (ValueError, TypeError):
            pass
    return str(cid)


def _profile_count(conn):
    row = conn.execute("SELECT COUNT(*) FROM character_profiles").fetchone()
    return int(row[0]) if row else 0


def share_acquisition(conn, from_cid, item, *, banter="", event_id="", from_name="", now_iso=""):
    """P1: Share a read-only roommate recommendation card (NEVER couples wallet/wishlist/purchase state)."""
    if not isinstance(item, dict):
        raise ValueError("无效的推荐商品")
    name = str(item.get("name") or "").strip()[:100]
    kind = str(item.get("kind") or "item").strip()
    if not name or kind not in {"outfit", "item", "food"}:
        raise ValueError("推荐商品名称或分类无效")
    stamp = _now_iso(now_iso)
    eid = str(event_id or "").strip()[:80] or _item_hash("rmev", f"{from_cid}:{name}", kind, "roommate")
    picks = _read_json(conn, ROOMMATES_KEY, [])
    norm = _norm_name(name)
    for existing in picks:
        if existing.get("event_id") == eid or (existing.get("from_cid") == from_cid and _norm_name(existing.get("name")) == norm):
            return dict(existing)
    ref_price, price_range, price_known = anchor_price(kind, item.get("ref_price"), name, allow_unknown=True)
    tags = _clean_outfit_tags(item.get("prompt_tags") or "") if kind == "outfit" else ""
    sender = str(from_name or "").strip()[:40] or _display_name(conn, from_cid)
    comment = str(banter or "").strip()[:120] or f"刚入手了「{name}」，实物比想象中还顺眼，分享给屋里看看～"
    entry = {
        "item_id": _item_hash("rm", f"{from_cid}:{name}", kind, "roommate"),
        "event_id": eid,
        "from_cid": str(from_cid),
        "from_name": sender,
        "item_ref": str(item.get("item_id") or "")[:64],
        "name": name,
        "kind": kind,
        "ref_price": ref_price,
        "price_range": price_range,
        "price_known": price_known,
        "price_kind": "reference",
        "color_material": str(item.get("color_material") or "")[:100],
        "prompt_tags": tags,
        "banter": comment,
        "source_kind": "roommate",
        "source_label": f"室友「{sender}」推荐",
        "source_at": stamp,
        "reason": comment,
        "created_at": stamp,
    }
    picks.append(entry)
    _write_json(conn, ROOMMATES_KEY, picks[-MAX_ROOMMATE_PICKS:])
    return dict(entry)


def _active_character_ids(conn):
    rows = conn.execute("SELECT character_id FROM character_profiles").fetchall()
    return {str(row[0]) for row in rows if row and row[0]}


def list_roommate_picks(conn, cid):
    active = _active_character_ids(conn)
    if len(active) <= 1:
        return [], False
    picks = _read_json(conn, ROOMMATES_KEY, [])
    others = [
        dict(row) for row in picks
        if isinstance(row, dict) and row.get("from_cid") != cid and row.get("from_cid") in active
    ]
    return others[-MAX_ROOMMATE_PICKS:], True


def import_pack(conn, payload, *, now_iso=""):
    """Import or update a versioned open JSON catalog pack without modifying code."""
    data = json.loads(payload) if isinstance(payload, str) else payload
    if not isinstance(data, dict):
        raise ValueError("图鉴包必须为 JSON 对象")
    pack_id = str(data.get("pack_id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", pack_id):
        raise ValueError("pack_id 仅支持字母、数字、下划线和短横线（1-64字符）")
    name = str(data.get("name") or "").strip()[:80]
    version = str(data.get("version") or "1.0.0").strip()[:32]
    source = str(data.get("source") or "本地 JSON 图鉴包").strip()[:100]
    raw_items = data.get("items")
    if not name or not isinstance(raw_items, list) or not raw_items:
        raise ValueError("图鉴包须包含名称与非空 items 列表")
    if len(raw_items) > MAX_PACK_ITEMS:
        raise ValueError(f"单个图鉴包最多包含 {MAX_PACK_ITEMS} 件商品")
    stamp = _now_iso(now_iso)
    clean_items = []
    seen_norms = set()
    for idx, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raise ValueError(f"第 {idx + 1} 项格式无效")
        iname = str(raw.get("name") or "").strip()[:100]
        kind = str(raw.get("kind") or "item").strip()
        if not iname or kind not in {"outfit", "item", "food"}:
            raise ValueError(f"第 {idx + 1} 项名称或分类无效")
        norm = _norm_name(iname)
        if not norm or norm in seen_norms:
            continue
        seen_norms.add(norm)
        ref_price, price_range, price_known = anchor_price(kind, raw.get("ref_price"), iname, allow_unknown=True)
        tags = _clean_outfit_tags(raw.get("prompt_tags") or "") if kind == "outfit" else ""
        clean_items.append({
            "item_id": _item_hash("pk", f"{pack_id}|{iname}", kind, "pack"),
            "pack_id": pack_id,
            "name": iname,
            "kind": kind,
            "ref_price": ref_price,
            "price_range": price_range,
            "price_known": price_known,
            "price_kind": "reference",
            "color_material": str(raw.get("color_material") or "")[:100],
            "prompt_tags": tags,
            "source_kind": "catalog_pack",
            "source_label": f"图鉴包 · {name}",
            "source_at": stamp,
            "reason": str(raw.get("reason") or raw.get("desc") or f"来自图鉴包《{name}》")[:120],
        })
    if not clean_items:
        raise ValueError("图鉴包内没有有效商品")
    packs = [p for p in _read_json(conn, PACKS_KEY, []) if isinstance(p, dict)]
    existing_idx = next((i for i, p in enumerate(packs) if p.get("pack_id") == pack_id), None)
    if existing_idx is None and len(packs) >= MAX_PACKS:
        raise ValueError(f"最多可导入 {MAX_PACKS} 个图鉴包，请先移除旧包")
    pack_obj = {
        "pack_id": pack_id,
        "name": name,
        "version": version,
        "source": source,
        "description": str(data.get("description") or "")[:160],
        "imported_at": stamp,
        "item_count": len(clean_items),
        "items": clean_items,
    }
    if existing_idx is not None:
        packs[existing_idx] = pack_obj
    else:
        packs.append(pack_obj)
    _write_json(conn, PACKS_KEY, packs)
    return dict(pack_obj)


def remove_pack(conn, pack_id):
    packs = [p for p in _read_json(conn, PACKS_KEY, []) if isinstance(p, dict)]
    kept = [p for p in packs if p.get("pack_id") != pack_id]
    if len(kept) == len(packs):
        raise KeyError(pack_id)
    _write_json(conn, PACKS_KEY, kept)
    return True


def list_packs(conn):
    return [dict(p) for p in _read_json(conn, PACKS_KEY, []) if isinstance(p, dict)]


def snapshot(conn, cid, now_iso=""):
    """Read-only snapshot of all 4 self-replenishing shelves (pruning expired drops in view)."""
    stamp = _now_iso(now_iso)
    state = _read_feed(conn, cid)
    fresh_drops = _prune_drops(state["fresh_drops"], stamp)
    roommate_picks, has_roommates = list_roommate_picks(conn, cid)
    return {
        "fresh_drops": fresh_drops,
        "discoveries": list(state["discoveries"]),
        "roommate_picks": roommate_picks,
        "has_roommates": has_roommates,
        "catalog_packs": list_packs(conn),
        "feed_last_refresh_at": state["last_refresh_at"],
    }


def refresh_all(conn, cid, now_iso=""):
    """Refresh P0 discoveries + P2 7-day seasonal/weather drops inside caller's write transaction."""
    stamp = _now_iso(now_iso)
    new_disc = scan_discoveries(conn, cid, now_iso=stamp)
    new_drops = refresh_fresh_drops(conn, cid, now_iso=stamp)
    return dict(added_discoveries=len(new_disc), added_drops=len(new_drops),
                snapshot=snapshot(conn, cid, now_iso=stamp))


def find_feed_item(conn, cid, feed_item_id, now_iso=""):
    snap = snapshot(conn, cid, now_iso=now_iso)
    for bucket in ("fresh_drops", "discoveries", "roommate_picks"):
        for row in snap[bucket]:
            if row.get("item_id") == feed_item_id:
                return dict(row)
    for pack in snap["catalog_packs"]:
        for row in pack.get("items", []):
            if row.get("item_id") == feed_item_id:
                return dict(row)
    return None


def clear_character_db(conn, cid):
    """Clear character-local feed & outgoing roommate picks inside caller's transaction."""
    conn.execute("DELETE FROM meta WHERE key=?", (_feed_key(cid),))
    picks = _read_json(conn, ROOMMATES_KEY, [])
    kept = [p for p in picks if isinstance(p, dict) and p.get("from_cid") != cid]
    if len(kept) != len(picks):
        _write_json(conn, ROOMMATES_KEY, kept)
