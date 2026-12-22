# -*- coding: utf-8 -*-
"""城市四季历：季节 / 周末 / 节日快闪小摊。纯函数，不绑定任何城市、任何角色，也不替谁排班。"""
from datetime import date

_FEST = {
    (1, 1): "元旦", (2, 14): "情人节", (5, 1): "劳动节", (6, 1): "儿童节",
    (9, 10): "教师节", (10, 1): "国庆节", (12, 31): "跨年灯会", (12, 24): "平安夜", (12, 25): "圣诞节",
}

_SPAN = ((3, 5, "春"), (6, 8, "夏"), (9, 11, "秋"))

_POOL = {
    "春": [
        ("周末花市", "沾露的郁金香", "草编小提篮", 18),
        ("巷口换季摊", "浅色风衣", "针织围巾", 59),
    ],
    "夏": [
        ("树下冰饮车", "手捣柠檬茶", "透明吸管杯", 14),
        ("晚风夜市", "烤玉米", "手持小风扇", 22),
    ],
    "秋": [
        ("早点摊限定", "糖炒栗子", "牛皮纸袋", 16),
        ("旧物小集", "二手旧书", "帆布书袋", 25),
    ],
    "冬": [
        ("街角烤红薯车", "烤红薯", "毛线手套", 12),
        ("冬至汤圆摊", "甜汤圆", "保温提盒", 20),
    ],
}


def _season(month: int) -> str:
    for start, end, name in _SPAN:
        if start <= month <= end:
            return name
    return "冬"


def calendar_for(day: str) -> dict:
    """输入 ISO 日期字符串（如 2026-12-20），返回当日季节、周末、节日、快闪摊与剧本灵感。"""
    d = date.fromisoformat(day)
    season = _season(d.month)
    festival = _FEST.get((d.month, d.day), "")
    weekend = d.weekday() >= 5
    popups = []
    if weekend or festival:
        pool = _POOL[season]
        count = 2 if (weekend and festival) else 1
        for offset in range(count):
            name, item, accessory, price = pool[(d.toordinal() + offset) % len(pool)]
            if festival and offset == 0:
                name = f"{festival}限定 · {name}"
            popups.append({
                "name": name, "item": item,
                "accessory": accessory, "price": price,
            })
    weekday_cn = "一二三四五六日"[d.weekday()]
    mood = (f"{festival}，街上讲究多" if festival
            else ("周末，人声松快" if weekend else "工作日，街上冷冷清清"))
    hint = f"{season}天周{weekday_cn}，{mood}；路过小摊多看两眼，愿不愿意掏钱都随你。"
    if popups:
        hint += " 今日快闪：" + "、".join(p["name"] + "（" + p["item"] + "，可搭配" + p["accessory"] + "）" for p in popups)
    return {"season": season, "weekend": weekend, "festival": festival,
            "popups": popups, "hint": hint}
