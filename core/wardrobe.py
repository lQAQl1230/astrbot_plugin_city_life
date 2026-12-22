"""Persistent clothing inventory and deterministic daily outfits."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re

try:
    from astrbot.api import logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    logger = _NullLogger()


def _outfit(item_id, name, category, price, prompt_en, tags="", rain_shield=False):
    return dict(item_id=item_id, outfit_id=item_id, name=name, category=category,
                price=price, prompt_en=prompt_en, style_tags=tags.split(), rain_shield=rain_shield)


OUTFIT_CATALOG = [
    _outfit("home_cotton", "棉质家居套装", "home", 35, "loose cotton lounge shirt, matching lounge trousers", "舒适 简约"),
    _outfit("home_knit", "柔软针织家居服", "home", 55, "cream knitted cardigan, soft lounge trousers", "温柔 舒适"),
    _outfit("home_pajamas", "格纹睡衣", "home", 40, "checked cotton pajama shirt, matching pajama trousers", "宅家 可爱"),
    _outfit("casual_denim", "牛仔休闲装", "casual", 65, "blue denim jacket, white cotton shirt, straight trousers, canvas sneakers", "休闲 实用"),
    _outfit("casual_hoodie", "宽松连帽卫衣", "casual", 50, "loose gray hoodie, dark jogger trousers, canvas sneakers", "舒适 运动"),
    _outfit("casual_dress", "棉麻日常裙装", "casual", 70, "sage linen midi dress, cotton cardigan, flat shoes", "自然 温柔"),
    _outfit("work_suit", "简约通勤套装", "work", 120, "navy tailored blazer, white shirt, matching suit trousers, leather loafers", "工作 简约"),
    _outfit("work_cardigan", "针织通勤装", "work", 80, "beige cardigan, collared cotton shirt, charcoal trousers, loafers", "工作 温柔"),
    _outfit("work_apron", "工坊围裙装", "work", 55, "canvas apron, rolled sleeve cotton shirt, sturdy trousers, work shoes", "手作 实用"),
    _outfit("rain_coat", "雨衣雨靴套装", "rain", 65, "yellow waterproof raincoat, dark trousers, rubber rain boots", "雨天 实用", True),
    _outfit("rain_shell", "防水冲锋衣", "rain", 110, "teal waterproof shell jacket, water resistant trousers, waterproof boots", "户外 运动", True),
    _outfit("cold_puffer", "轻暖羽绒套装", "cold", 150, "quilted puffer jacket, wool sweater, thermal trousers, insulated boots", "保暖 实用"),
    _outfit("cold_coat", "羊毛大衣套装", "cold", 180, "camel wool coat, cable knit sweater, lined trousers, leather boots", "复古 保暖"),
    _outfit("cold_fleece", "抓绒休闲套装", "cold", 85, "zippered fleece jacket, thermal shirt, corduroy trousers, warm boots", "舒适 户外"),
    _outfit("hot_linen", "清凉亚麻套装", "hot", 60, "loose linen shirt, lightweight linen shorts, woven sandals", "自然 简约"),
    _outfit("hot_cotton", "夏日棉质休闲装", "hot", 40, "white cotton tee, lightweight shorts, canvas slip-on shoes", "休闲 舒适"),
    _outfit("hot_skirt", "夏日百褶裙装", "hot", 65, "pastel cotton blouse, light pleated skirt, flat sandals", "可爱 清新"),
    _outfit("sport_tracksuit", "轻便运动套装", "sport", 75, "zippered athletic jacket, track trousers, running sneakers", "运动 实用"),
    _outfit("sport_training", "训练短袖套装", "sport", 55, "breathable athletic tee, training shorts, running sneakers", "运动 简约"),
    _outfit("special_formal", "正式场合礼装", "special", 180, "black formal blazer, ivory dress shirt, tailored trousers, polished shoes", "正式 简约"),
    _outfit("special_festival", "节日刺绣套装", "special", 130, "embroidered festive jacket, matching wide trousers, fabric shoes", "节日 复古"),
]


def _accessory(item_id, name, slot, price, prompt_en):
    return dict(item_id=item_id, name=name, slot=slot, price=price, prompt_en=prompt_en)


ACCESSORY_CATALOG = [
    _accessory("cap", "帆布棒球帽", "headwear", 20, "navy canvas baseball cap"),
    _accessory("beret", "毛呢贝雷帽", "headwear", 28, "brown wool beret"),
    _accessory("bucket_hat", "渔夫帽", "headwear", 22, "cream cotton bucket hat"),
    _accessory("knit_hat", "针织保暖帽", "headwear", 25, "burgundy knitted beanie"),
    _accessory("wool_scarf", "羊毛围巾", "neckwear", 32, "checked wool scarf"),
    _accessory("silk_scarf", "印花丝巾", "neckwear", 28, "floral silk scarf"),
    _accessory("pendant", "小吊坠项链", "neckwear", 24, "small silver pendant necklace"),
    _accessory("bow_tie", "织物领结", "neckwear", 18, "navy fabric bow tie"),
    _accessory("round_glasses", "圆框眼镜", "eyewear", 35, "round silver spectacles"),
    _accessory("square_glasses", "方框眼镜", "eyewear", 35, "square black spectacles"),
    _accessory("sun_glasses", "遮阳墨镜", "eyewear", 30, "tinted aviator spectacles"),
    _accessory("sport_glasses", "运动护目镜", "eyewear", 40, "wraparound sports goggles"),
    _accessory("umbrella", "折叠雨伞", "handheld", 25, "folding navy umbrella"),
    _accessory("tote", "帆布手提袋", "handheld", 18, "cream canvas tote bag"),
    _accessory("thermos", "随行保温杯", "handheld", 30, "small stainless steel thermos flask"),
    _accessory("notebook", "随身速写本", "handheld", 15, "small kraft paper sketchbook"),
]
_OUTFITS = {item["item_id"]: item for item in OUTFIT_CATALOG}
_ACCESSORIES = {item["item_id"]: item for item in ACCESSORY_CATALOG}
_SLOTS = ("headwear", "neckwear", "eyewear", "handheld")
_FEATURE = re.compile(
    r"\b(?:hair\w*|face\w*|eye\w*|bangs?\w*|pony[\s_-]*tail\w*|twin[\s_-]*tails?\w*|braids?\w*|freckles?\w*|skin\b|pale\s+skin|body\b|slender\s+figure)\b",
    re.IGNORECASE,
)


def _tuple_cursor(conn):
    cur = conn.cursor()
    cur.row_factory = None
    return cur


def sanitize_outfit_prompt(text: str) -> str:
    """Discard entire delimited prompt segments containing identity features (preserving crossbody/skinny clothing terms)."""
    segments = re.split(r"[,;\n\r|]+", str(text or ""))
    return ", ".join(segment.strip() for segment in segments if segment.strip() and not _FEATURE.search(segment))


def _ensure_tables(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS character_wardrobe(
        character_id TEXT NOT NULL, item_id TEXT NOT NULL, item_kind TEXT NOT NULL,
        data_json TEXT NOT NULL, acquired_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(character_id,item_id,item_kind))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS character_ootd(
        character_id TEXT NOT NULL, target_date TEXT NOT NULL, data_json TEXT NOT NULL,
        PRIMARY KEY(character_id,target_date))""")


def acquire_wardrobe_item(conn, character_id, item_id, item_kind="outfit", custom_data=None) -> dict:
    """Add clothing already paid for by the caller, or a caller-defined item."""
    if item_kind not in ("outfit", "accessory"):
        raise ValueError("Unknown wardrobe item kind")
    if not str(character_id).strip() or not str(item_id).strip():
        raise ValueError("Character and item identifiers are required")
    catalog = _OUTFITS if item_kind == "outfit" else _ACCESSORIES
    item = copy.deepcopy(catalog.get(item_id, {}))
    if custom_data is not None:
        item.update(copy.deepcopy(custom_data))
    if not item or not item.get("name") or not item.get("prompt_en"):
        raise ValueError("Unknown item requires a name and clothing prompt")
    item["item_id"] = item_id
    item["item_kind"] = item_kind
    item["prompt_en"] = sanitize_outfit_prompt(item["prompt_en"])
    if not item["prompt_en"]:
        raise ValueError("A clothing-only prompt is required")
    if item_kind == "accessory":
        if item.get("slot") not in _SLOTS:
            raise ValueError("Invalid accessory slot")
    else:
        if item.get("category") not in {entry["category"] for entry in OUTFIT_CATALOG}:
            raise ValueError("Invalid outfit category")
        item["outfit_id"] = item_id
        if "rain_shield" in item and not isinstance(item["rain_shield"], bool):
            raise ValueError("rain_shield must be boolean")
        item.setdefault("rain_shield", False)
    _ensure_tables(conn)
    cur = _tuple_cursor(conn)
    cur.execute("""INSERT INTO character_wardrobe(character_id,item_id,item_kind,data_json)
        VALUES (?,?,?,?) ON CONFLICT(character_id,item_id,item_kind) DO NOTHING""",
                 (character_id, item_id, item_kind, json.dumps(item, ensure_ascii=False)))
    row = cur.execute("SELECT data_json FROM character_wardrobe WHERE character_id=? AND item_id=? AND item_kind=?", (character_id, item_id, item_kind)).fetchone()
    return json.loads(row[0])


def ensure_starter_wardrobe(conn, character_id, persona_text):
    """Provide climate coverage, home clothes and a persona-matched casual outfit."""
    casual = max((item for item in OUTFIT_CATALOG if item["category"] == "casual"),
                 key=lambda item: sum(tag in persona_text for tag in item["style_tags"]))
    for item_id in ("home_cotton", casual["item_id"], "rain_coat", "cold_fleece", "hot_cotton", "work_cardigan", "sport_tracksuit", "special_formal"):
        acquire_wardrobe_item(conn, character_id, item_id)
    acquire_wardrobe_item(conn, character_id, "tote", "accessory")


def list_wardrobe(conn, character_id, target_date):
    _ensure_tables(conn)
    cur = _tuple_cursor(conn)
    rows = cur.execute("SELECT item_kind,data_json FROM character_wardrobe WHERE character_id=? ORDER BY item_kind,item_id", (character_id,)).fetchall()
    result = dict(outfits=[], accessories=[], ootd=None)
    for kind, payload in rows:
        result["outfits" if kind == "outfit" else "accessories"].append(json.loads(payload))
    row = cur.execute("SELECT data_json FROM character_ootd WHERE character_id=? AND target_date=?", (character_id, str(target_date))).fetchone()
    if row:
        result["ootd"] = json.loads(row[0])
    return result


def _build_ootd(character_id, target_date, outfit, accessories, manual):
    return dict(character_id=character_id, date=str(target_date), target_date=str(target_date),
                outfit_id=outfit["item_id"], outfit_name=outfit.get("name", ""), outfit=outfit,
                accessories=accessories, rain_shield=bool(outfit.get("rain_shield", False)), manual=manual)


def _store_ootd(conn, ootd, replace):
    conflict = "DO UPDATE SET data_json=excluded.data_json" if replace else "DO NOTHING"
    cur = _tuple_cursor(conn)
    cur.execute("INSERT INTO character_ootd(character_id,target_date,data_json) VALUES (?,?,?) ON CONFLICT(character_id,target_date) " + conflict,
                 (ootd["character_id"], ootd["target_date"], json.dumps(ootd, ensure_ascii=False)))
    row = cur.execute("SELECT data_json FROM character_ootd WHERE character_id=? AND target_date=?", (ootd["character_id"], ootd["target_date"])).fetchone()
    return json.loads(row[0])


def select_daily_ootd(conn, character_id, *, target_date, temp_c=20.0, weather_rain=False, occasion="casual", persona_text="", force_refresh=False) -> dict:
    temp_c = float(temp_c)
    if not math.isfinite(temp_c):
        raise ValueError("Temperature must be finite")
    if occasion not in {item["category"] for item in OUTFIT_CATALOG}:
        raise ValueError("Unknown outfit occasion")
    ensure_starter_wardrobe(conn, character_id, persona_text)
    wardrobe = list_wardrobe(conn, character_id, target_date)
    if wardrobe["ootd"] and not force_refresh:
        return wardrobe["ootd"]
    category = occasion
    if occasion != "home":
        if weather_rain:
            category = "rain"
        elif temp_c < 12:
            category = "cold"
        elif temp_c >= 28:
            category = "hot"
    def score(item):
        matches = sum(tag in persona_text for tag in item.get("style_tags", []))
        tie = hashlib.sha256(f"{character_id}|{target_date}|{item['item_id']}".encode()).hexdigest()
        month = int(str(target_date)[5:7])
        seasonal = "cold" if month in (12, 1, 2) else "hot" if month in (6, 7, 8) else "casual"
        return (item.get("category") == category, matches, item.get("category") == seasonal, tie)
    outfit = max(wardrobe["outfits"], key=score)
    accessories = {}
    for item in wardrobe["accessories"]:
        if item["slot"] == "handheld" and item["item_id"] == "tote":
            accessories["handheld"] = item
    for item in wardrobe["accessories"]:
        if item["item_id"] == "limited_" + str(target_date)[5:]:
            accessories["handheld"] = item
    return _store_ootd(conn, _build_ootd(character_id, target_date, outfit, accessories, False), force_refresh)


def set_manual_ootd(conn, character_id, target_date, outfit_id, accessories=None) -> dict:
    """Select owned items. Accept accessory IDs as a list or a slot-to-ID mapping."""
    wardrobe = list_wardrobe(conn, character_id, target_date)
    outfits = {item["item_id"]: item for item in wardrobe["outfits"]}
    owned = {item["item_id"]: item for item in wardrobe["accessories"]}
    if outfit_id not in outfits:
        raise ValueError("Outfit is not owned")
    selected = {}
    if accessories is not None:
        if isinstance(accessories, dict):
            entries = accessories.items()
        elif isinstance(accessories, (list, tuple)):
            entries = [(None, item_id) for item_id in accessories]
        else:
            raise ValueError("Accessories must be a list or slot mapping")
        for requested_slot, item_id in entries:
            if item_id not in owned:
                raise ValueError("Accessory is not owned")
            item = owned[item_id]
            slot = item["slot"]
            if requested_slot is not None and requested_slot != slot:
                raise ValueError("Accessory does not fit requested slot")
            if slot in selected:
                raise ValueError("Only one accessory is allowed per slot")
            selected[slot] = item
    return _store_ootd(conn, _build_ootd(character_id, target_date, outfits[outfit_id], selected, True), True)


def compose_comfy_outfit_prompt(ootd: dict) -> tuple[str, str]:
    outfit = ootd.get("outfit") or _OUTFITS.get(ootd.get("outfit_id"), {})
    parts = [sanitize_outfit_prompt(outfit.get("prompt_en", ""))]
    accessories = ootd.get("accessories") or {}
    if isinstance(accessories, list):
        accessories = {item.get("slot"): item for item in accessories if isinstance(item, dict)}
    for slot in _SLOTS:
        item = accessories.get(slot, {})
        if isinstance(item, str):
            item = _ACCESSORIES.get(item, {})
        parts.append(sanitize_outfit_prompt(item.get("prompt_en", "")))
    prompt = ", ".join(part for part in parts if part)
    return prompt, hashlib.sha256(prompt.encode("utf-8")).hexdigest()
