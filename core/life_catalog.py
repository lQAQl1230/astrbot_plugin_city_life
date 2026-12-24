"""Curated food and lifestyle references used by the virtual city."""

from __future__ import annotations

import base64
import hashlib
import math
import os
import re
import stat
import tempfile
from datetime import datetime
from pathlib import Path
from threading import RLock
from urllib.parse import urlsplit

from . import shop_registry, wardrobe
from .phone_wallpaper import detect_image_type

_lock = RLock()


def _meal(item_id, name, category, temp, fullness, taste, price, fee=3):
    return dict(item_id=item_id, name=name, category=category, temp=temp,
                fullness=fullness, taste=taste, price_range=price,
                ref_price=round(sum(price) / 2, 2), delivery_fee=fee)


MENU_CATALOG = [
    _meal("americano", "美式咖啡", "cafe", "hot", 10, "苦香", [12, 20]),
    _meal("latte", "拿铁", "cafe", "hot", 12, "奶香", [18, 28]),
    _meal("iced_latte", "冰拿铁", "cafe", "cold", 12, "奶香", [18, 28]),
    _meal("sandwich", "火腿芝士三明治", "cafe", "warm", 24, "咸香", [20, 32]),
    _meal("lemon_tea", "鲜柠檬茶", "tea", "cold", 10, "清爽", [12, 22]),
    _meal("milk_tea", "珍珠奶茶", "tea", "cold", 18, "甜香", [14, 26]),
    _meal("hot_milk_tea", "热奶茶", "tea", "hot", 18, "奶甜", [14, 26]),
    _meal("jasmine_tea", "茉莉茶", "tea", "warm", 8, "清香", [10, 18]),
    _meal("beef_noodle", "红烧牛肉面", "noodle", "hot", 38, "醇厚", [26, 42], 4),
    _meal("tomato_noodle", "番茄鸡蛋面", "noodle", "hot", 32, "酸甜", [18, 30]),
    _meal("dan_dan_noodle", "担担面", "noodle", "hot", 35, "麻辣", [20, 34]),
    _meal("wonton", "鲜肉馄饨", "noodle", "hot", 28, "鲜香", [18, 30]),
    _meal("chicken_bento", "照烧鸡腿饭", "bento", "hot", 42, "咸甜", [28, 42], 4),
    _meal("pork_bento", "红烧肉饭", "bento", "hot", 45, "浓香", [30, 48], 4),
    _meal("vegetable_bento", "时蔬豆腐饭", "bento", "warm", 34, "清淡", [22, 36]),
    _meal("curry_bento", "咖喱鸡肉饭", "bento", "hot", 42, "香辣", [26, 40], 4),
    _meal("croissant", "黄油可颂", "bakery", "warm", 18, "酥香", [10, 18]),
    _meal("red_bean_bread", "红豆面包", "bakery", "warm", 20, "甜香", [8, 16]),
    _meal("bagel", "全麦贝果", "bakery", "warm", 22, "麦香", [10, 18]),
    _meal("egg_tart", "葡式蛋挞", "bakery", "warm", 12, "奶香", [8, 16]),
    _meal("hotpot_beef", "肥牛小火锅", "hotpot", "hot", 45, "麻辣", [48, 78], 5),
    _meal("tomato_hotpot", "番茄小火锅", "hotpot", "hot", 42, "酸香", [42, 68], 5),
    _meal("mushroom_hotpot", "菌菇小火锅", "hotpot", "hot", 40, "鲜香", [40, 66], 5),
    _meal("sesame_tangyuan", "芝麻汤圆", "dessert", "hot", 20, "甜香", [12, 22]),
    _meal("mango_pudding", "芒果布丁", "dessert", "cold", 12, "果甜", [12, 24]),
    _meal("cheesecake", "原味芝士蛋糕", "dessert", "cold", 18, "奶香", [20, 36]),
    _meal("yogurt_cup", "鲜果酸奶杯", "dessert", "cold", 16, "酸甜", [16, 28]),
    _meal("mineral_water", "矿泉水", "convenience", "cold", 2, "清淡", [2, 5]),
    _meal("tea_egg", "茶叶蛋", "convenience", "warm", 12, "咸香", [3, 7]),
    _meal("rice_ball", "金枪鱼饭团", "convenience", "warm", 22, "鲜香", [8, 16]),
    _meal("oat_milk", "燕麦奶", "convenience", "cold", 12, "谷物香", [8, 16]),
    _meal("soy_milk", "热豆浆", "convenience", "hot", 14, "豆香", [4, 10]),
]


def _product(item_id, name, kind, season, color_material, price, tags, desc):
    clean = wardrobe.sanitize_outfit_prompt(tags) if kind == "outfit" else ""
    return dict(item_id=item_id, name=name, kind=kind, season=season,
                color_material=color_material, price_range=price,
                ref_price=round(sum(price) / 2, 2), prompt_tags=clean, desc=desc)


MARKET_CATALOG = [
    _product("spring_trench", "浅卡其风衣", "outfit", "spring", "浅卡其棉质混纺", [160, 320], "light khaki cotton trench coat, straight trousers", "春季轻薄外套"),
    _product("spring_cardigan", "薄款针织开衫", "outfit", "spring", "奶油白针织", [80, 180], "cream knitted cardigan, cotton shirt", "春日叠穿"),
    _product("spring_skirt", "棉麻半身裙", "outfit", "spring", "鼠尾草绿棉麻", [90, 200], "sage linen midi skirt, simple blouse", "轻便日常裙装"),
    _product("spring_sneakers", "帆布鞋", "outfit", "spring", "米白帆布", [60, 150], "cream canvas sneakers, casual outfit", "日常步行鞋"),
    _product("summer_linen", "亚麻短袖套装", "outfit", "summer", "浅蓝亚麻", [100, 240], "light blue linen shirt, linen shorts", "夏季透气套装"),
    _product("summer_dress", "棉质连衣裙", "outfit", "summer", "淡黄棉布", [100, 260], "pale yellow cotton midi dress, flat sandals", "夏日轻便裙装"),
    _product("summer_hat", "棉质遮阳帽", "outfit", "summer", "米色棉布", [25, 80], "beige cotton sun hat, summer casual clothing", "遮阳配饰"),
    _product("summer_sandals", "软底凉鞋", "outfit", "summer", "棕色合成革", [70, 180], "brown flat sandals, breathable summer outfit", "轻便夏鞋"),
    _product("autumn_hoodie", "宽松连帽卫衣", "outfit", "autumn", "雾灰棉布", [90, 220], "loose gray cotton hoodie, dark trousers", "秋季休闲上衣"),
    _product("autumn_denim", "牛仔外套", "outfit", "autumn", "靛蓝牛仔布", [130, 300], "indigo denim jacket, white cotton shirt", "经典叠穿单品"),
    _product("autumn_boots", "短筒休闲靴", "outfit", "autumn", "深棕合成革", [120, 280], "dark brown ankle boots, casual autumn clothing", "秋季步行鞋"),
    _product("autumn_scarf", "格纹围巾", "outfit", "autumn", "棕红色羊毛混纺", [40, 120], "brown plaid wool scarf, autumn coat", "保暖围巾"),
    _product("winter_coat", "羊毛混纺大衣", "outfit", "winter", "驼色羊毛混纺", [300, 800], "camel wool blend coat, knit sweater", "冬季外套"),
    _product("winter_puffer", "轻暖羽绒服", "outfit", "winter", "深蓝尼龙", [350, 900], "navy quilted puffer jacket, warm trousers", "冬季保暖外套"),
    _product("winter_sweater", "圆领针织毛衣", "outfit", "winter", "酒红色羊毛混纺", [100, 280], "burgundy wool knit sweater, warm casual outfit", "冬季内搭"),
    _product("winter_boots", "保暖短靴", "outfit", "winter", "黑色合成革", [140, 360], "black insulated ankle boots, winter outfit", "冬季日常鞋"),
    _product("canvas_bag", "帆布托特包", "item", "all", "原色棉帆布", [25, 90], "", "轻便日常收纳"),
    _product("thermos_cup", "随行保温杯", "item", "all", "雾蓝不锈钢", [40, 150], "", "通勤饮水用品"),
    _product("notebook", "便携记事本", "item", "all", "牛皮纸封面", [10, 45], "", "随身记录用品"),
    _product("desk_lamp", "暖光台灯", "item", "all", "白色塑料与金属", [60, 220], "", "阅读照明"),
    _product("umbrella", "折叠雨伞", "item", "all", "深蓝涤纶", [20, 80], "", "随身雨具"),
    _product("mug", "陶瓷马克杯", "item", "all", "奶油白陶瓷", [20, 70], "", "日常饮水"),
    _product("storage_box", "桌面收纳盒", "item", "all", "浅木色竹材", [30, 120], "", "小物收纳"),
    _product("book_light", "夹式阅读灯", "item", "all", "暖白塑料", [25, 90], "", "夜间阅读照明"),
]

_MENU_BY_ID = {item["item_id"]: item for item in MENU_CATALOG}
_MARKET_BY_ID = {item["item_id"]: item for item in MARKET_CATALOG}
_CATEGORIES = {
    "cafe": "cafe", "coffee": "cafe", "tea": "tea", "drink": "tea",
    "bakery": "bakery", "dessert": "dessert", "hotpot": "hotpot",
    "noodle": "noodle", "restaurant": "bento", "food_street": "bento",
    "convenience": "convenience", "mall": "convenience",
}


def _menu_for(category):
    selected = _CATEGORIES.get(str(category).lower(), "bento")
    return [item for item in MENU_CATALOG if item["category"] == selected]


def _dist(a, b, width_km=6.0):
    ax, ay = float(a.get("norm_x", 500.0)), float(a.get("norm_y", 500.0))
    bx, by = float(b.get("norm_x", 500.0)), float(b.get("norm_y", 500.0))
    scale = max(abs(ax), abs(ay), abs(bx), abs(by))
    div = 1000.0 if scale > 100 else 100.0 if scale > 1.5 else 1.0
    w = float(width_km) if width_km and float(width_km) > 0 else 6.0
    return round(math.hypot((ax - bx) / div, (ay - by) / div) * w, 2)


def _city_map_updated_at(engine):
    try:
        with engine.storage._connect() as conn:
            row = conn.execute("SELECT updated_at FROM city_maps WHERE map_id='default'").fetchone()
            return str(row[0] or "") if row else ""
    except Exception:
        return ""


def nearby_shops(engine, cid, now_iso=""):
    result = []
    origin = {"norm_x": 500.0, "norm_y": 500.0}
    width_km = 6.0
    city_map = engine.storage.load_city_map()
    if city_map:
        width_km = float(getattr(city_map, "map_width_km", 6.0) or 6.0)
        map_updated = _city_map_updated_at(engine)
        home_poi = next((poi for poi in city_map.pois if poi.category == "home"), None)
        if home_poi is not None:
            origin = home_poi.to_dict()
        for poi in city_map.pois:
            if poi.category not in _CATEGORIES:
                continue
            result.append(dict(shop_id=poi.poi_id, name=poi.name,
                               category=_CATEGORIES[poi.category], distance_km=_dist(origin, poi.to_dict(), width_km),
                               source_at=map_updated, source_kind="city_map", items=_menu_for(poi.category)))
    try:
        with engine.storage._connect() as conn:
            visited = shop_registry.list_character_shops(conn, cid)
    except Exception:
        visited = []
    seen = {shop["shop_id"] for shop in result}
    for shop in visited:
        category = _CATEGORIES.get(str(shop.get("category", "")).lower())
        if category and shop.get("shop_id") not in seen:
            result.append(dict(shop_id=shop["shop_id"], name=shop["name"], category=category,
                               distance_km=_dist(origin, shop, width_km),
                               source_at=str(shop.get("updated_at") or ""), source_kind="shop_registry",
                               items=_menu_for(category)))
    if result:
        return result
    defaults = (("catalog_cafe", "街角咖啡馆", "cafe"), ("catalog_tea", "巷口茶饮店", "tea"),
                ("catalog_bakery", "街边烘焙屋", "bakery"), ("catalog_store", "社区便利店", "convenience"))
    return [dict(shop_id=shop_id, name=name, category=category, distance_km=None,
                 source_at="", source_kind="catalog_default", items=_menu_for(category))
            for shop_id, name, category in defaults]


def find_shop_item(shops, shop_id, item_id):
    shop = next((row for row in shops if row.get("shop_id") == shop_id), None)
    if not shop:
        raise ValueError("未知店铺")
    item = next((row for row in shop.get("items", []) if row.get("item_id") == item_id), None)
    if not item:
        raise ValueError("该店没有此白名单菜品")
    return shop, item


def parse_product_text(raw_text, *, hint_kind=""):
    text = str(raw_text or "")[:12000]
    text = re.sub(r"https?://\S+|www\.\S+", " ", text, flags=re.I)
    text = re.sub(r"[?&](?:spm|utm_[\w]+|from|track|source)=[^\s&]+", "", text, flags=re.I)
    lines = [re.sub(r"\s+", " ", line).strip(" \t-—|•") for line in text.splitlines()]
    lines = [line for line in lines if line]
    title = next((line for line in lines if not re.search(r"[¥￥]\s*\d", line)), "")
    if not title:
        title = (lines[0] if lines else "未命名商品")[:100]
    price_match = re.search(r"(?:[¥￥]\s*(\d+(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s*元)", text)
    price = float(next(group for group in price_match.groups() if group)) if price_match else 0.0
    price_known = price > 0
    low, high = (round(price * .8, 2), round(price * 1.2, 2)) if price_known else (0.0, 0.0)
    lowered = (title + " " + text).lower()
    kind = hint_kind if hint_kind in {"outfit", "item", "food"} else (
        "food" if any(word in lowered for word in ("外卖", "餐", "咖啡", "奶茶", "面条", "饭")) else
        "outfit" if any(word in lowered for word in ("衣", "裙", "鞋", "裤", "外套", "毛衣", "帽", "衬衫", "t恤", "卫衣", "风衣", "大衣", "开衫", "围巾", "靴", "夹克", "西装", "马甲", "羽绒", "棉服")) else "item")
    color_map = (
        ("米色", "beige"), ("浅蓝", "light blue"), ("深蓝", "navy"), ("卡其", "khaki"),
        ("黑", "black"), ("白", "white"), ("灰", "gray"), ("蓝", "blue"),
        ("红", "red"), ("绿", "green"), ("黄", "yellow"), ("棕", "brown"), ("粉", "pink"),
    )
    material_map = (
        ("羊毛", "wool"), ("帆布", "canvas"), ("牛仔", "denim"), ("皮革", "leather"),
        ("棉麻", "cotton linen"), ("针织", "knitted"), ("羽绒", "quilted"),
        ("棉", "cotton"), ("麻", "linen"), ("陶瓷", "ceramic"), ("不锈钢", "steel"),
    )
    color_hit = next(((zh, en) for zh, en in color_map if zh in lowered), ("", ""))
    material_hit = next(((zh, en) for zh, en in material_map if zh in lowered), ("", ""))
    color, color_en = color_hit
    material, material_en = material_hit
    tags = ""
    if kind == "outfit":
        parts = [p for p in (color_en, material_en, "casual clothing") if p]
        tags = wardrobe.sanitize_outfit_prompt(" ".join(parts) + ", simple daily outfit")
    return dict(name=title[:100], kind=kind, price_range=[low, high],
                ref_price=round((low + high) / 2, 2) if price_known else 0.0,
                price_known=price_known,
                price_kind="reference", color_material=" ".join(value for value in (color, material) if value),
                prompt_tags=tags, desc="由粘贴文案生成的可编辑参考草稿", source_text=text[:1000])


def _safe_root(data_dir, cid):
    if not isinstance(cid, str) or not cid or cid != cid.strip() or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in cid) or ".." in cid:
        raise ValueError("Invalid character ID")
    base = Path(data_dir).absolute()
    root = base / "market_images"
    folder = root / hashlib.sha256(cid.encode("utf-8")).hexdigest()
    for path in (base, root, folder):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or not stat.S_ISDIR(info.st_mode):
            raise ValueError("Unsafe image directory")
    return folder


def _safe_file(folder, filename):
    if not re.fullmatch(r"[a-f0-9]{64}\.(?:png|jpg|webp)", str(filename)):
        raise ValueError("Invalid image filename")
    path = folder / filename
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path, None
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ValueError("Unsafe image file")
    return path, info


def save_product_image(data_dir, cid, item_id, raw_bytes):
    raw = bytes(raw_bytes)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("Image exceeds 4 MB")
    ext, mime = detect_image_type(raw)
    folder = _safe_root(data_dir, cid)
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(str(item_id).encode("utf-8") + b"\0" + raw).hexdigest()
    filename = f"{digest}.{ext}"
    path, _ = _safe_file(folder, filename)
    with _lock:
        _safe_root(data_dir, cid)
        path, info = _safe_file(folder, filename)
        if info:
            return filename
        part = None
        try:
            with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as stream:
                part = Path(stream.name)
                stream.write(raw)
            if part.is_symlink() or part.stat().st_nlink != 1:
                raise ValueError("Unsafe temporary image")
            _safe_root(data_dir, cid)
            path, _ = _safe_file(folder, filename)
            part.replace(path)
        finally:
            if part is not None:
                part.unlink(missing_ok=True)
    return filename


def get_product_image(data_dir, cid, filename):
    folder = _safe_root(data_dir, cid)
    path, info = _safe_file(folder, filename)
    if info is None:
        return None
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(info, opened) or opened.st_nlink != 1 or opened.st_size > 4 * 1024 * 1024:
            raise ValueError("Unsafe image file")
        raw = stream.read(4 * 1024 * 1024 + 1)
    ext, mime = detect_image_type(raw)
    if not filename.endswith("." + ext):
        raise ValueError("Image format mismatch")
    return raw, mime


def delete_product_images(data_dir, cid, filenames=None):
    folder = _safe_root(data_dir, cid)
    if not folder.exists():
        return
    names = list(filenames) if filenames is not None else [path.name for path in folder.iterdir()]
    for filename in names:
        try:
            path, info = _safe_file(folder, filename)
        except ValueError:
            continue
        if info:
            path.unlink(missing_ok=True)
