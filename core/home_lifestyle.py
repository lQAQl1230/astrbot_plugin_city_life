"""Functional shared-home furniture with caller-owned SQLite transactions."""
from __future__ import annotations

import copy
import math

try:
    from astrbot.api import logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    logger = _NullLogger()


def _item(item_id, name, zone, price, icon, tags, description, effect, activities):
    return dict(item_id=item_id, name=name, zone=zone, price=price, icon=icon,
                style_tags=tags.split(), function_desc=description, effect=effect,
                daily_activities=activities)


FURNITURE_CATALOG = [
    _item("projector", "便携投影仪", "living_room", 160, "📽️", "电影 宅家", "晚间共享电影", {"mood": 3}, ["拉好窗帘放一部老电影", "把电影暂停，分享刚才最喜欢的一幕"]),
    _item("record_player", "复古黑胶机", "living_room", 140, "🎵", "音乐 复古", "雨天听唱片舒缓情绪", {"mood": 3}, ["伴着雨声翻出一张唱片", "轻轻擦掉唱片上的灰尘，再放一首歌"]),
    _item("floor_lamp", "暖光落地灯", "living_room", 45, "💡", "温馨 阅读", "暖光下休息阅读", {"energy": 2}, ["调暗灯光读几页书", "留一盏暖灯等室友回家"]),
    _item("beanbag", "懒人豆袋沙发", "living_room", 75, "🛋️", "舒适 宅家", "短暂休息恢复精神", {"energy": 3}, ["窝进豆袋沙发伸个懒腰", "抱着靠垫听室友聊今天的小事"]),
    _item("boardgame_table", "共享书架桌游桌", "living_room", 120, "📚", "阅读 桌游 社交", "共享阅读与桌游", {"mood": 2, "experience": 1}, ["从书架挑一本书交换读后感", "摊开桌游，边研究规则边聊天"]),
    _item("casserole", "小砂锅灶台", "kitchen", 65, "🍲", "烹饪 温馨", "着凉时煮热汤", {"health": 2, "satiety": 4}, ["用小火炖一锅热汤，慢慢喝暖身", "掀开锅盖尝尝咸淡，给室友留一碗"]),
    _item("oven", "迷你烘焙烤箱", "kitchen", 95, "🍞", "烘焙 烹饪", "练习烘焙与分享点心", {"satiety": 3, "experience": 1}, ["守着烤箱等饼干边缘变金黄", "把刚烤好的面包分成小块分享"]),
    _item("coffee_corner", "手冲咖啡角", "dining", 70, "☕", "咖啡 安静", "手冲与短暂放松", {"energy": 2}, ["慢慢绕圈注水，闻一闻咖啡香", "坐在餐桌边喝一小杯手冲"]),
    _item("snack_basket", "共享零食篮", "dining", 20, "🧺", "零食 社交", "少量零食补充饱腹", {"satiety": 2}, ["从篮子里挑一小包饼干", "把喜欢的零食留一点给室友"]),
    _item("drying_rack", "折叠晾衣架", "balcony", 35, "👕", "整洁 实用", "雨天及时收衣晾干", {"mood": 1}, ["听见雨声就把衣服收进遮雨处", "抖平衣角，把衣服间隔挂好"]),
    _item("succulent_shelf", "多肉绿植花架", "balcony", 40, "🪴", "自然 园艺", "照料绿植舒缓情绪", {"mood": 2}, ["摸摸盆土，看看今天需不需要浇水", "转一转花盆，让叶片均匀晒到太阳"]),
    _item("hanging_chair", "摇椅吊篮串灯", "balcony", 110, "✨", "自然 温馨", "坐着看景放松", {"energy": 2, "mood": 2}, ["亮起串灯，在吊篮里轻轻摇晃", "听晚风吹过，喝完手里的温水"]),
    _item("study_desk", "护眼学习绘图桌", "bedroom", 90, "✏️", "学习 绘画", "阅读绘图与练习", {"experience": 1}, ["收拾桌面，专心画一张小速写", "在台灯下记下今天学到的小技巧"]),
    _item("humidifier", "香薰加湿器", "bedroom", 45, "🌫️", "舒适 安静", "营造舒适休息环境", {"energy": 2}, ["加好清水，调成轻柔的雾量", "闻着淡淡香气做几次放松呼吸"]),
    _item("mirror_rack", "穿衣镜衣帽架", "bedroom", 55, "🪞", "穿搭 整洁", "整理出门穿搭", {"mood": 1}, ["把明天要穿的衣服搭在衣架上", "对着镜子比较两条围巾的搭配"]),
    _item("pillow_corner", "毛绒抱枕角", "bedroom", 25, "🧸", "可爱 舒适", "独处放松与休息", {"energy": 2, "mood": 1}, ["抱紧柔软抱枕发一会儿呆", "把歪倒的抱枕一只只摆整齐"]),
    _item("display_case", "收藏展示柜", "bedroom", 85, "🗄️", "收藏 复古", "整理珍藏和回忆", {"mood": 2}, ["给珍藏的小物件擦去浮灰", "重新摆放纪念品，想起那天的趣事"]),
    _item("star_light", "星空小夜灯", "bedroom", 28, "🌌", "安静 浪漫", "睡前放松", {"energy": 2}, ["点亮星空灯，慢慢放下今天的疲惫", "躺着看柔和的光点，酝酿睡意"]),
]
_CATALOG = {item["item_id"]: item for item in FURNITURE_CATALOG}


def _ensure_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS home_furniture(
        id INTEGER PRIMARY KEY AUTOINCREMENT, zone_id TEXT, item_id TEXT,
        owner_id TEXT, placed INTEGER DEFAULT 1, acquired_by TEXT DEFAULT 'starter',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(zone_id,item_id))""")


def _member_ids(members):
    result = []
    for member in members:
        if isinstance(member, str):
            cid = member
        elif isinstance(member, dict):
            cid = member.get("character_id") or member.get("id")
        else:
            cid = getattr(member, "character_id", None) or getattr(member, "id", None)
        if cid is None or not str(cid).strip():
            raise ValueError("Every member requires an identifier")
        result.append(str(cid))
    return list(dict.fromkeys(result))


def _zone(item, zone_id, owner_id):
    if item["zone"] == "bedroom":
        if owner_id == "owner" and zone_id == "bedroom:owner":
            return
        if not owner_id or zone_id != "bedroom:" + owner_id:
            raise ValueError("Private furniture requires its owner's bedroom")
    elif zone_id != item["zone"]:
        raise ValueError("Furniture does not fit this zone")


def ensure_starter_furniture(conn, members):
    """Idempotently provision four communal items and one per private room."""
    _ensure_table(conn)
    starters = [("floor_lamp", "living_room", ""), ("casserole", "kitchen", ""),
                ("snack_basket", "dining", ""), ("drying_rack", "balcony", "")]
    starters += [("pillow_corner", "bedroom:" + cid, cid) for cid in _member_ids(members)]
    conn.executemany("INSERT INTO home_furniture(item_id,zone_id,owner_id) VALUES (?,?,?) ON CONFLICT(zone_id,item_id) DO NOTHING", starters)


def list_home_furniture(conn, members):
    """Return owned furniture, including stored pieces, for the supplied household."""
    _ensure_table(conn)
    ids = set(_member_ids(members)) | {"owner"}
    cursor = conn.cursor()
    cursor.row_factory = None
    cursor.execute("SELECT * FROM home_furniture ORDER BY id")
    columns = [column[0] for column in cursor.description]
    result = []
    for row in cursor.fetchall():
        record = dict(zip(columns, row))
        record["placed"] = bool(record.get("placed"))
        if record["zone_id"].startswith("bedroom:") and record["zone_id"][8:] not in ids:
            continue
        result.append({**copy.deepcopy(_CATALOG.get(record["item_id"], {})), **record})
    return result


def place_furniture(conn, item_id, zone_id, owner_id="", acquired_by="owner"):
    item = _CATALOG.get(item_id)
    if item is None:
        raise ValueError("Unknown furniture item")
    _zone(item, zone_id, owner_id)
    _ensure_table(conn)
    conn.execute("""INSERT INTO home_furniture(zone_id,item_id,owner_id,placed,acquired_by)
        VALUES (?,?,?,1,?) ON CONFLICT(zone_id,item_id) DO UPDATE SET placed=1""",
                 (zone_id, item_id, owner_id, acquired_by))
    return {**copy.deepcopy(item), "zone_id": zone_id, "owner_id": owner_id, "placed": True}


def toggle_furniture(conn, zone_id, item_id, placed):
    if placed not in (True, False, 0, 1):
        raise ValueError("placed must be boolean")
    _ensure_table(conn)
    return bool(conn.execute("UPDATE home_furniture SET placed=? WHERE zone_id=? AND item_id=?", (int(placed), zone_id, item_id)).rowcount)


def furniture_home_activities(conn, character_id, zone_id, *, weather_rain=False, is_sick=False, hour=20) -> list[dict]:
    """Describe available actions and effects without applying health or money changes."""
    if zone_id.startswith("bedroom:") and zone_id != "bedroom:" + character_id:
        return []
    records = list_home_furniture(conn, [character_id])
    result = []
    for item in records:
        if item["zone_id"] != zone_id or not item["placed"] or item["item_id"] not in _CATALOG:
            continue
        iid = item["item_id"]
        if iid == "projector" and not (hour >= 18 or hour < 6):
            continue
        index = 0
        if iid == "casserole" and not is_sick:
            index = 1
        elif iid in ("drying_rack", "record_player") and not weather_rain:
            index = 1
        result.append(dict(character_id=character_id, zone_id=zone_id, item_id=iid,
                           activity=item["daily_activities"][index], effect=copy.deepcopy(item["effect"])))
    return result


def suggest_furniture_wish(conn, character_id, persona_text, balance) -> dict | None:
    available = float(balance) - 30.0
    if not math.isfinite(available) or available < 0:
        return None
    owned = {(item["zone_id"], item["item_id"]) for item in list_home_furniture(conn, [character_id])}
    candidates = []
    for item in FURNITURE_CATALOG:
        zone = "bedroom:" + character_id if item["zone"] == "bedroom" else item["zone"]
        if item["price"] <= available and (zone, item["item_id"]) not in owned:
            score = sum(tag in persona_text for tag in item["style_tags"])
            candidates.append((score, -item["price"], item, zone))
    if not candidates:
        return None
    _, _, item, zone = max(candidates, key=lambda entry: entry[:2])
    return {**copy.deepcopy(item), "zone_id": zone, "owner_id": character_id,
            "balance_after": float(balance) - item["price"], "reason": "添置一件合心意的小屋用品，留足生活费"}
