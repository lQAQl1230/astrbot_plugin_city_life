# -*- coding: utf-8 -*-
"""本周回顾：把这一周的计划、消费和记忆汇总成一张可分享的卡片。

纯函数，不联网、不看当前时间，方便测试和复用（Coopanion 版有同构实现）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any
from html import escape

from .models import parse_iso_dt

TRANSIT_CATEGORIES = {"metro", "bus_stop"}


def _money(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"¥{text or '0'}"


def _pick_highlights(
    stats: dict[str, Any],
    top_poi: str,
    memories: list[dict[str, Any]],
    companion_names: list[str],
) -> list[str]:
    """按素材多少给 3-5 条第一人称短句，不编造不存在的地点。"""
    lines: list[str] = []
    if top_poi and stats["places"] > 0:
        lines.append(f"这周往「{top_poi}」跑得最勤，脚比脑子先记住路了。")
    if stats["meetups"] and companion_names:
        who = "、".join(companion_names[:2])
        lines.append(f"和{who}碰上了 {stats['meetups']} 次，碰见就当赚到吧。")
    if stats["new_spots"]:
        lines.append(f"摸清了 {stats['new_spots']} 个没去过的地方，算是这周的收获。")
    for memory in memories:
        if len(lines) >= 5:
            break
        summary = str(memory.get("summary") or "").strip()
        if not summary:
            continue
        if memory.get("category") == "mood":
            lines.append(f"心情上，{summary.rstrip('。')}——也就随口一提。")
            break
    if len(lines) < 3:
        if stats["spend"] > 0:
            lines.append(f"一共花掉 {_money(stats['spend'])}，账我记着呢。")
        if stats["places"] > 0:
            lines.append(f"跑了 {stats['places']} 个地方，不算白过。")
        lines.append("日子照常过，没什么大事，也挺好。")
    return lines[:5]


def _card_html(
    character_name: str,
    week_start: str,
    week_end: str,
    stats: dict[str, Any],
    top_poi: str,
    highlights: list[str],
    places: list[str],
) -> str:
    stat_cell = (
        'style="padding:8px 6px;background:#fffcf9;border:1px solid #f1e2d6;'
        'border-radius:10px;text-align:center"'
    )
    label = 'style="display:block;color:#8a7364;font-size:11px;margin-bottom:2px"'
    value = 'style="display:block;color:#24332a;font-size:16px;font-weight:600"'
    cells = [
        ("去过", f"{stats['places']} 处"),
        ("花销", _money(stats["spend"])),
        ("碰面", f"{stats['meetups']} 次"),
        ("新地方", f"{stats['new_spots']} 个"),
    ]
    stats_html = "".join(
        f'<div {stat_cell}><span {label}>{escape(name)}</span>'
        f"<span {value}>{escape(text)}</span></div>"
        for name, text in cells
    )
    place_html = ""
    if places:
        chips = "".join(
            '<span style="display:inline-block;padding:2px 8px;margin:2px 4px 2px 0;'
            "background:#eef6f0;color:#4e8065;border-radius:999px;font-size:12px\">"
            f"{escape(name)}</span>"
            for name in places[:8]
        )
        place_html = f'<p style="margin:10px 0 0">{chips}</p>'
    lines_html = "".join(
        f'<li style="margin:0 0 4px">{escape(line)}</li>' for line in highlights
    )
    top_html = (
        f'<p style="margin:10px 0 0;color:#8a7364;font-size:12px">最常去：{escape(top_poi)}</p>'
        if top_poi
        else ""
    )
    return (
        '<article style="box-sizing:border-box;width:100%;max-width:520px;padding:16px;'
        "border:1px solid #ecd8c9;border-radius:14px;background:#fff7f1;color:#24332a;"
        'font-family:system-ui,sans-serif;font-size:13px;line-height:1.5">'
        f'<header><h2 style="margin:0;font-size:18px">{escape(character_name)} 的一周</h2>'
        f'<p style="margin:4px 0 0;color:#4e8065;font-size:12px">'
        f"{escape(week_start)} — {escape(week_end)}</p></header>"
        f'<div style="display:grid;grid-template-columns:repeat(4,minmax(0,1fr));'
        f'gap:6px;margin:12px 0">{stats_html}</div>'
        f"{place_html}{top_html}"
        f'<ul style="margin:12px 0 0;padding-left:18px">{lines_html}</ul>'
        "</article>"
    )


def build_week_summary(
    character_id: str,
    character_name: str,
    week_start: str,
    week_end: str,
    days: list[dict[str, Any]],
    memories: list[dict[str, Any]],
    companion_names: list[str] | None = None,
    home_poi_ids: set[str] | None = None,
    transit_poi_ids: set[str] | None = None,
    *,
    now: datetime | None = None,
    tz_name: str = "Asia/Shanghai",
) -> dict[str, Any]:
    """汇总一周：去过的地点、消费、碰面、新地方，以及一段可分享的卡片。"""
    home_ids = home_poi_ids or set()
    transit_ids = transit_poi_ids or set()
    companion_names = [n for n in (companion_names or []) if n]

    place_counts: dict[str, int] = {}
    spend_total = 0.0
    for day in days:
        blocks = day.get("blocks") or []
        occurred = [block for block in blocks if _has_started(block, now, tz_name)]
        if "spend" in day and len(occurred) == len(blocks):
            spend_total += float(day.get("spend") or 0)
        else:
            spend_total += round(sum(
                float(block.get("activity_cost") or 0) + float(block.get("travel_cost") or 0)
                for block in occurred
            ), 2)
        for block in occurred:
            poi_id = str(block.get("poi_id") or "")
            name = str(block.get("poi_name") or "").strip()
            if not name or poi_id in home_ids or poi_id in transit_ids:
                continue
            place_counts[name] = place_counts.get(name, 0) + 1

    places = sorted(place_counts)
    top_poi = ""
    if place_counts:
        top_poi = sorted(place_counts.items(), key=lambda item: (-item[1], item[0]))[0][0]

    meetups = sum(1 for m in memories if m.get("category") == "relation")
    new_spots = sum(
        1
        for m in memories
        if m.get("category") == "location" and "新探索" in str(m.get("summary") or "")
    )

    stats = {
        "places": len(places),
        "spend": round(spend_total, 2),
        "meetups": meetups,
        "new_spots": new_spots,
        "top_poi": top_poi,
    }
    highlights = _pick_highlights(stats, top_poi, memories, companion_names)
    return {
        "character_id": character_id,
        "week_start": week_start,
        "week_end": week_end,
        "stats": stats,
        "places": places,
        "highlights": highlights,
        "card_html": _card_html(
            character_name, week_start, week_end, stats, top_poi, highlights, places
        ),
    }


def _has_started(block: dict[str, Any], now: datetime | None, tz_name: str) -> bool:
    status = block.get("status")
    if status in {"active", "completed"}:
        return True
    if status not in {"planned", "modified"} or now is None or not block.get("start_at"):
        return False
    try:
        return parse_iso_dt(block["start_at"], tz_name) <= now
    except (TypeError, ValueError):
        return False


def weekly_self_check() -> list[str]:
    """内部不变量：统计非负、亮点 3-5 条、卡片含统计数字且不含脚本。"""
    errors: list[str] = []
    sample_days = [
        {
            "date": "2026-12-01",
            "spend": 26.0,
            "blocks": [
                {"poi_id": "a", "poi_name": "慢屿手冲", "status": "completed"},
                {"poi_id": "b", "poi_name": "白蛇塘公园", "status": "completed"},
                {"poi_id": "home", "poi_name": "小窝", "status": "completed"},
            ],
        },
        {
            "date": "2026-12-02",
            "spend": 18.5,
            "blocks": [{"poi_id": "a", "poi_name": "慢屿手冲", "status": "completed"}],
        },
    ]
    sample_memories = [
        {"category": "location", "summary": "【新探索】第一次来到白蛇塘公园"},
        {"category": "relation", "summary": "在湾悦天地碰见了哈基米"},
        {"category": "mood", "summary": "阴天有点闷"},
    ]
    result = build_week_summary(
        "demo",
        "大肥鱼",
        "2026-12-01",
        "2026-12-07",
        sample_days,
        sample_memories,
        ["哈基米"],
        {"home"},
        {"metro"},
    )
    stats = result["stats"]
    if stats["places"] != 2:
        errors.append("places 统计不对")
    if abs(stats["spend"] - 44.5) > 0.001:
        errors.append("spend 统计不对")
    if stats["meetups"] != 1 or stats["new_spots"] != 1:
        errors.append("记忆统计不对")
    if stats["top_poi"] != "慢屿手冲":
        errors.append("最常去的地点不对")
    if not (3 <= len(result["highlights"]) <= 5):
        errors.append("亮点条数不在 3-5")
    if "<script" in result["card_html"].lower():
        errors.append("卡片含脚本")
    if "44.5" not in result["card_html"]:
        errors.append("卡片没写花销")
    return errors


if __name__ == "__main__":
    print(weekly_self_check() or "self-check ok")
