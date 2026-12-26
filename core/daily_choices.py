"""饮食与愿望纯逻辑；余额由调用方扣款，本模块只更新专属 JSON 状态。"""

import hashlib
import random
from math import isfinite
from datetime import datetime, timedelta

from . import mind_link

# 食物：名称、店铺价格、饱腹增量、标签。相同食物外卖固定加价 5 元。
FOODS = (
    ("鸡蛋面", 10, 40, {"warm", "quick", "comfort"}),
    ("小米粥", 8, 30, {"warm", "quick", "comfort"}),
    ("番茄汤饭", 14, 45, {"warm", "comfort"}),
    ("麻辣拌", 16, 45, {"exciting"}),
    ("烤鸡饭", 18, 50, {"quick", "exciting"}),
    ("红豆包", 8, 25, {"quick", "sweet", "comfort"}),
    ("水果酸奶", 12, 25, {"quick", "sweet"}),
    ("蔬菜饺子", 14, 40, {"warm"}),
)
GOODS = (("自行车", 280), ("游戏机", 480), ("舒适椅", 220), ("书架", 180))


def _item(price, purpose, use_text, zone="bedroom", category="hobby"):
    return dict(price=price, category=category, zone=zone, purpose=purpose, use_text=use_text)


ITEM_CATALOG = {
    "自行车": _item(280, "短途通勤", "骑着自行车绕过早高峰，风把困意吹散了。", "outside", "transport"),
    "折叠滑板车": _item(420, "短途接驳", "踩着折叠滑板车滑到站口，收好车刚好赶上车。", "outside", "transport"),
    "小电驴": _item(980, "跨区通勤", "骑小电驴走了条树荫路，到站还剩大半格电。", "outside", "transport"),
    "游戏机": _item(480, "休闲", "打开游戏机，终于打过了卡住的那一关。", "living_room"),
    "舒适椅": _item(220, "休息", "窝进舒适椅，给酸疼的肩膀放个假。", category="home"),
    "书架": _item(180, "整理藏书", "给书架上的旧书换了顺序，翻出一张旧书签。", category="home"),
    "机械键盘": _item(320, "写代码", "敲着机械键盘补完测试，最后一盏红灯也变绿了。"),
    "降噪耳机": _item(460, "专心调试", "戴好降噪耳机，顺着日志找到了那行漏掉的判断。"),
    "手冲咖啡壶": _item(158, "冲咖啡", "用手冲咖啡壶慢慢绕圈注水，给室友也留了一杯。", "kitchen"),
    "人体工学脚踏": _item(98, "缓解久坐", "把人体工学脚踏调高一档，伸展了小腿。"),
    "便携电子琴": _item(390, "创作配乐", "用便携电子琴试出一段俏皮的片尾曲。"),
    "竹编工具盒": _item(86, "编织手作", "打开竹编工具盒，在窗边编好一只小杯垫。", "balcony"),
    "复古拍立得": _item(560, "拍生活花絮", "用复古拍立得留下窗边的光斑，等相纸慢慢显色。"),
    "猫耳监听耳机": _item(269, "剪辑混音", "戴着猫耳监听耳机，剪掉了片头多余的半拍。"),
    "胶片相机": _item(520, "记录光影", "给胶片相机装上新卷，把第一格留给落日。"),
    "香薰加湿器": _item(139, "放松嗓子", "打开香薰加湿器，在薄雾旁轻声练习明天的讲解。"),
    "精装建筑画册": _item(210, "准备导览", "翻开精装建筑画册，给穹顶那页贴了讲解便签。"),
    "智能手环": _item(190, "记录步数", "看了眼智能手环，今天带队竟走了一万步。"),
    "暖橙护眼台灯": _item(169, "夜读", "拧亮暖橙护眼台灯，接着读昨晚折角的那页。"),
    "电子书阅读器": _item(630, "试读新书", "用电子书阅读器标下两段适合写推荐卡的句子。"),
    "粗陶茶具套装": _item(188, "泡茶待客", "用粗陶茶具套装泡了一壶乌龙，把小杯分给室友。", "living_room"),
    "钢笔与手账本": _item(89, "记录书摘", "拿出钢笔与手账本，抄下一句舍不得忘的诗。"),
}

PERSONA_GOODS = {
    "dafeiyu": ("机械键盘", "降噪耳机", "手冲咖啡壶", "人体工学脚踏"),
    "hajimi": ("便携电子琴", "竹编工具盒", "复古拍立得", "猫耳监听耳机"),
    "gpt": ("胶片相机", "香薰加湿器", "精装建筑画册", "智能手环"),
    "mang": ("暖橙护眼台灯", "电子书阅读器", "粗陶茶具套装", "钢笔与手账本"),
}


def _catalog(state, ctx):
    custom = {}
    for rows in (state.get("custom_goods"), ctx.get("script_items")):
        if isinstance(rows, dict):
            rows = [rows] if "name" in rows else list(rows.values())
        for row in rows if isinstance(rows, (list, tuple)) else ():
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                continue
            name = row["name"].strip()
            if not name or len(name) > 48 or name in ITEM_CATALOG or isinstance(row.get("price"), bool):
                continue
            try:
                price = round(float(row["price"]), 2)
            except (KeyError, ValueError, TypeError, OverflowError):
                continue
            if not isfinite(price) or price <= 0:
                continue
            purpose = str(row.get("purpose") or "布置自己的小角落")[:100]
            custom[name] = dict(name=name, price=price, purpose=purpose,
                                zone=str(row.get("zone") or "bedroom")[:64],
                                category=str(row.get("category") or "hobby")[:32],
                                use_text=str(row.get("use_text") or f"拿出{name}，趁着空闲{purpose}。")[:160])
    if custom or "custom_goods" in state:
        state["custom_goods"] = list(custom.values())
    return {**ITEM_CATALOG, **custom}


def _rng(ctx, topic):
    """按角色、日期和用途生成稳定随机源，不依赖进程哈希。"""
    raw = f"{ctx.get('seed', '')}|{ctx['day']}|{topic}"
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest, "big"))


def _event(day, key, text, kind, cost=0, joy=0):
    return {
        "key": f"{day}:{key}",
        "text": text,
        "cost": cost,
        "joy": joy,
        "kind": kind,
    }


def _prepare(state, ctx):
    """按真实小时差衰减；拒绝倒退时间，日期账本只保留最近七日。"""
    now = datetime.strptime(ctx["day"], "%Y-%m-%d").replace(hour=ctx["hour"])
    previous = state.get("last_tick")
    elapsed = 0.0
    if previous:
        try:
            previous_time = datetime.fromisoformat(previous)
            if now < previous_time:
                return None
            elapsed = (now - previous_time).total_seconds() / 3600
        except (TypeError, ValueError):
            previous = None
    fullness = float(state.get("fullness", 45))
    state["fullness"] = max(0.0, min(100.0, fullness - elapsed * 4))
    if not previous or now > datetime.fromisoformat(previous):
        state["last_tick"] = now.isoformat()
    state.setdefault("wish", {})
    state.setdefault("assets", [])
    state.setdefault("favorites", [])
    state.setdefault("recent_foods", [])
    state.setdefault("_days", {})
    # 过期 tick 已在修改状态前拒绝，无需永久保存历史账本。
    cutoff = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    state["_days"] = {
        day: ledger
        for day, ledger in state["_days"].items()
        if cutoff <= day <= ctx["day"]
    }
    daily = state["_days"].setdefault(
        ctx["day"], {"seen": [], "meals": 0, "snacks": 0}
    )
    state["meals_today"] = daily["meals"]
    state["snacks_today"] = daily["snacks"]
    return daily


def _food(state, ctx, slot, budget):
    """心情决定食物倾向；天气、照护和忙闲继续影响选择。"""
    mood = ctx.get("mood", "neutral")
    sick = ctx.get("sick", False) and ctx.get("health_enabled", True)
    warm = sick or ctx.get("care", False) or ctx.get("temp_swing", 0) >= 8
    candidates = list(FOODS)
    if warm:
        candidates = [food for food in candidates if "warm" in food[3]]
    if ctx.get("busy", False):
        candidates = [food for food in candidates if "quick" in food[3]]
    if slot.startswith("snack"):
        candidates = [food for food in candidates if food[2] <= 30] or candidates

    def score(food):
        name, _, _, tags = food
        value = int(name in state["favorites"])
        value -= 3 * state["recent_foods"].count(name)
        if mood == "positive":
            value += 3 * bool(tags & {"exciting", "sweet"})
        elif mood == "negative":
            value += 3 * ("comfort" in tags)
        elif mood == "tired":
            value += 2 * ("warm" in tags) + 2 * ("quick" in tags)
        return value

    if ctx.get("home", False):
        mode = _rng(ctx, f"{slot}:mode").choice(("home", "delivery"))
    elif ctx.get("busy", False) or ctx.get("rain", False):
        mode = "delivery"
    else:
        mode = "shop"
    extra = {"home": -2, "delivery": 5, "shop": 0}[mode]
    # 不花光余额；连最便宜的候选也负担不起时使用零元存粮。
    candidates = [food for food in candidates if food[1] + extra < budget]
    if not candidates:
        return "家中存粮", 0, 30, "用零元存粮简单垫肚子"
    best = max(map(score, candidates))
    tied = [food for food in candidates if score(food) == best]
    food = _rng(ctx, f"{slot}:food").choice(tied)
    if not slot.startswith("snack"):
        same = [
            item for item in tied
            if item[1] == food[1]
            and (item[0] in state["favorites"]) == (food[0] in state["favorites"])
            and item[0] != food[0]
        ]
        if same:
            alt = _rng(ctx, f"{slot}:food_alt").choice(same)
            if mind_link.choose(ctx, slot, "food", [food[0], alt[0]], pool_size=len(candidates)) == alt[0]:
                food = alt
    name, price, fullness, _ = food
    location = {
        "home": "在家做简餐",
        "delivery": "点外卖（含配送加价）",
        "shop": "到店或小吃街",
    }[mode]
    return name, price + extra, fullness, f"{location}吃了{name}"


def _meal_joy(state, ctx, daily, name):
    """喜欢的食物安慰低落疲惫，饥饿时的偏好食物每天最多回馈一次。"""
    if name == "家中存粮" or "meal_joy" in daily["seen"]:
        return 0
    mood = ctx.get("mood", "neutral")
    favorite = name in state["favorites"]
    tags = next((food[3] for food in FOODS if food[0] == name), set())
    preferences = {
        "positive": {"exciting", "sweet"},
        "negative": {"comfort"},
        "tired": {"warm", "quick"},
    }
    preferred = favorite or bool(tags & preferences.get(mood, set()))
    comforted = mood in {"negative", "tired"} and favorite
    if comforted or (state["fullness"] <= 25 and preferred):
        daily["seen"].append("meal_joy")
        return 1
    return 0


def _eat(state, ctx, daily, budget):
    hour = ctx["hour"]
    slot = None
    for start, end, name in (
        (6, 11, "breakfast"), (11, 15, "lunch"), (17, 21, "dinner")
    ):
        if start <= hour < end:
            slot = name
            break
    if slot is None and (15 <= hour < 17 or 21 <= hour < 24):
        if state["fullness"] <= 25:
            slot = "snack_afternoon" if hour < 17 else "snack_night"
    if slot is None or slot in daily["seen"]:
        return []
    daily["seen"].append(slot)
    if state["fullness"] >= 70:
        return [_event(ctx["day"], slot, "还很饱，这餐先不吃。", "skip")]
    name, cost, gain, text = _food(state, ctx, slot, budget)
    joy = _meal_joy(state, ctx, daily, name)
    state["fullness"] = min(100, state["fullness"] + gain)
    counter = "snacks" if slot.startswith("snack") else "meals"
    daily[counter] += 1
    state["meals_today"] = daily["meals"]
    state["snacks_today"] = daily["snacks"]
    if name != "家中存粮":
        state["recent_foods"] = (state["recent_foods"] + [name])[-3:]
        if name not in state["favorites"] and len(state["favorites"]) < 3:
            state["favorites"].append(name)
    ev = _event(ctx["day"], slot, text, "meal", cost, joy)
    mind_link.attach(ctx, slot, ev)
    return [ev]


def _wish(state, ctx, daily, budget, catalog):
    owned = {asset["name"] for asset in state["assets"]}
    wish = state["wish"]
    if not isinstance(wish, dict) or wish.get("name") in owned:
        wish = {}
    if wish and wish.get("name") not in catalog:
        wish = {}
    if wish:
        wish = {"name": wish["name"], "price": catalog[wish["name"]]["price"]}
    events = []
    if not wish:
        cid = ctx.get("character_id") or ctx.get("seed")
        shared = [name for name, _ in GOODS]
        if "character_id" in ctx or cid in PERSONA_GOODS:
            shared.extend(("折叠滑板车", "小电驴"))
        pool = [name for name in catalog if name not in ITEM_CATALOG and name not in owned]
        if not pool:
            pool = [name for name in (*PERSONA_GOODS.get(cid, ()), *shared) if name not in owned]
        if pool:
            name = _rng(ctx, "wish").choice(pool)
            price = catalog[name]["price"]
            wish = {"name": name, "price": price}
            if "wish" not in daily["seen"]:
                daily["seen"].append("wish")
                events.append(_event(
                    ctx["day"], "wish", f"想攒钱买{name}，先留够饭钱。", "wish"
                ))
    state["wish"] = wish
    # 当前实际余额减本次餐费后，再预留 30 元；从不累计虚拟存款。
    if (
        ctx["hour"] >= 6
        and wish
        and "purchase" not in daily["seen"]
        and budget - 30 >= wish["price"]
    ):
        daily["seen"].append("purchase")
        state["assets"].append({"name": wish["name"], "last_use": None})
        events.append(_event(
            ctx["day"], "purchase", f"留好饭钱，买下了{wish['name']}。",
            "purchase", wish["price"], 1
        ))
        state["wish"] = {}
    return events


def _use(state, ctx, daily, catalog=None):
    if catalog is None:
        catalog = _catalog(state, ctx)
    if ctx["hour"] < 6 or ctx.get("busy", False) or "use" in daily["seen"]:
        return []
    eligible = []
    for asset in state["assets"]:
        name = asset["name"]
        if asset.get("last_use") == ctx["day"]:
            continue
        if name not in catalog:
            continue
        if catalog[name]["category"] == "transport":
            allowed = not any(ctx.get(key, False) for key in ("home", "rain", "sick"))
        else:
            allowed = ctx.get("home", False)
        if allowed:
            eligible.append(asset)
    if not eligible:
        return []
    # 一天只做一次使用意愿抽签，避免重复 tick 把“不想用”变成必用。
    daily["seen"].append("use")
    rng = _rng(ctx, "use")
    if rng.random() >= 0.55:
        return []
    asset = rng.choice(eligible)
    others = [item for item in eligible if item["name"] != asset["name"]]
    if others:
        alt = rng.choice(others)
        if mind_link.choose(ctx, "use", "use", [asset["name"], alt["name"]], pool_size=max(len(eligible), len(state["assets"]))) == alt["name"]:
            asset = alt
    asset["last_use"] = ctx["day"]
    ev = _event(ctx["day"], "use", catalog[asset["name"]]["use_text"], "use", joy=1)
    mind_link.attach(ctx, "use", ev)
    return [ev]


def advance(state, ctx):
    """原地更新 JSON 状态；每次返回的新事件费用由调用方实际扣除。"""
    daily = _prepare(state, ctx)
    if daily is None:
        return []
    budget = max(0.0, float(ctx["balance"]))
    events = _eat(state, ctx, daily, budget)
    remaining = budget - sum(event["cost"] for event in events)
    catalog = _catalog(state, ctx)
    if "_funds" in ctx:
        from . import funds
        events.extend(funds.advance(state, ctx, daily, remaining, catalog))
    else:
        events.extend(_wish(state, ctx, daily, remaining, catalog))
    events.extend(_use(state, ctx, daily))
    return events
