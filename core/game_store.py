"""Virtual PC single-player game store, personal library, discounts, reviews & JSON packs."""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
import uuid
from datetime import date, datetime, timedelta

from . import pc_games, takeout_market

MAX_WISHLIST = 40
MAX_SESSIONS = 20
MAX_PACKS = 10
MAX_PACK_GAMES = 50
PACKS_KEY = "game_packs:v1"


def _store_key(cid):
    return f"game_store:v1:{cid}"


def _stamp(now_iso=""):
    return now_iso or datetime.now().astimezone().isoformat(timespec="seconds")


def _norm_title(title):
    return re.sub(r"[\s·•\-_—()（）\[\]【】「」『』,，.。!！?？]+", "", str(title or "").strip().lower())


def _game_hash(prefix, raw):
    return f"{prefix}_{hashlib.sha256(str(raw).encode('utf-8')).hexdigest()[:14]}"


def _g(game_id, title, genre, price, summary, tags, est_hours=12, free_builtin=False):
    return {
        "game_id": game_id,
        "title": title,
        "genre": genre,
        "original_price": round(float(price), 2),
        "price_known": True,
        "free_builtin": bool(free_builtin),
        "summary": summary,
        "tags": list(tags),
        "est_hours": int(est_hours),
        "source_kind": "builtin" if free_builtin else "store",
        "source_label": "内置免费经典" if free_builtin else "星汽单机商城",
    }


STORE_CATALOG = [
    _g("garden", "云朵花房", "经营", 0, "搭配花材，完成小店订单的轻松模拟经营。", ("花", "经营", "种田"), 8, True),
    _g("beacon", "星港信标", "解谜", 0, "推理航线，点亮归港信标的安静逻辑解谜。", ("解谜", "推理", "星空"), 6, True),
    _g("beat", "雨巷节拍", "节奏", 0, "听着雨声接住每一个节拍的治愈音游。", ("节奏", "音乐", "音游"), 8, True),
    _g("lantern_vale", "提灯谷物语", "经营", 58, "搬进山谷旧木屋，耕作酿茶、结识邻里并修缮百年灯塔。", ("种田", "经营", "治愈"), 35),
    _g("clockwork_bay", "发条港侦探录", "解谜", 48, "在蒸汽钟楼与雨夜码头之间收集线索，拼出七桩离奇委托。", ("解谜", "推理", "剧情"), 14),
    _g("starlight_aria", "星轨咏叹调", "RPG", 128, "搭乘环轨列车穿越七座浮空站台，与旅伴合奏改写命运。", ("RPG", "剧情", "音乐"), 45),
    _g("pixel_bakery", "巷口像素烘焙屋", "模拟", 36, "揉面控温、研发限定吐司与曲奇，把街角小铺做成口碑老店。", ("模拟", "烘焙", "轻松"), 18),
    _g("mist_chronicle", "雾都手账：白鸽信使", "视觉小说", 42, "扮演夜班信使穿梭雨雾街区，替陌生人送出未寄出的回信。", ("视觉小说", "剧情", "阅读"), 12),
    _g("sky_atelier", "云端工坊：风筝与星图", "策略", 68, "设计滑翔翼与气象风筝，规划低耗风道完成高空测绘。", ("策略", "探索", "天文"), 24),
    _g("cat_cafe_tycoon", "喵呜夜宵馆", "经营", 28, "深夜营业的猫咪食堂，用热汤与拉面治愈加班归来的街坊。", ("经营", "猫", "治愈"), 16),
    _g("echo_blade", "回响之刃：霜月纪", "动作", 148, "清冷像素动作冒险，以弹反与音律连段探索沉睡的霜月遗迹。", ("动作", "挑战", "冒险"), 28),
    _g("tiny_rail", "微缩铁道模拟器", "模拟", 52, "在书桌沙盘上铺设环海小火车、调配时刻表与四季景观。", ("模拟", "铁路", "沙盒"), 30),
    _g("amber_island", "琥珀岛考古手记", "冒险", 88, "乘小艇登岛测绘古遗址、修复陶片并整理专属博物馆图鉴。", ("冒险", "收集", "海岛"), 26),
]


def _week_key_and_end(day_iso):
    try:
        d = date.fromisoformat(str(day_iso)[:10])
    except (ValueError, TypeError):
        d = date.today()
    iso_y, iso_w, iso_wd = d.isocalendar()
    sunday = d + timedelta(days=(7 - iso_wd))
    return f"{iso_y}-W{iso_w:02d}", sunday.isoformat()


def _sale_info(game, day_iso):
    orig = round(float(game.get("original_price", 0) or 0), 2)
    known = bool(game.get("price_known", orig > 0 or game.get("free_builtin")))
    if game.get("free_builtin") or not known or orig <= 0:
        return dict(final_price=orig if known else 0.0, on_sale=False,
                    discount_pct=0, is_historic_low=False, sale_until="")
    wk, end_day = _week_key_and_end(day_iso)
    h = int(hashlib.sha256(f"pc_sale:v1:{wk}:{game['game_id']}".encode("utf-8")).hexdigest()[:8], 16)
    if (h % 10) >= 3:
        return dict(final_price=orig, on_sale=False, discount_pct=0, is_historic_low=False, sale_until="")
    pct = (20, 30, 40, 50)[(h // 10) % 4]
    sale_price = round(max(0.01, min(orig, orig * (100 - pct) / 100.0)), 2)
    return dict(final_price=sale_price, on_sale=(sale_price < orig), discount_pct=pct if sale_price < orig else 0,
                is_historic_low=(pct >= 40 and sale_price < orig), sale_until=end_day if sale_price < orig else "")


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


def _read_state(conn, cid):
    raw = _read_json(conn, _store_key(cid), {})
    owned = raw.get("owned") if isinstance(raw.get("owned"), dict) else {}
    wishlist = raw.get("wishlist") if isinstance(raw.get("wishlist"), list) else []
    sessions = raw.get("recent_sessions") if isinstance(raw.get("recent_sessions"), list) else []
    return {
        "owned": owned,
        "wishlist": wishlist[-MAX_WISHLIST:],
        "recent_sessions": sessions[-MAX_SESSIONS:],
    }


def _write_state(conn, cid, state):
    state["wishlist"] = state.get("wishlist", [])[-MAX_WISHLIST:]
    state["recent_sessions"] = state.get("recent_sessions", [])[-MAX_SESSIONS:]
    _write_json(conn, _store_key(cid), state)


def _spendable_balance(conn, cid):
    """Unified spendable funds: balance - funds.protected - active market saving wish earmark."""
    balance = takeout_market._balance(conn, cid)
    mdata = takeout_market._read(conn, cid)
    spendable, saving_reserved, free = takeout_market._spendable_after_wish(conn, cid, mdata, balance)
    return balance, spendable, saving_reserved, free


def list_packs(conn):
    return [dict(p) for p in _read_json(conn, PACKS_KEY, []) if isinstance(p, dict)]


def import_pack(conn, payload, *, now_iso=""):
    """Import or update a versioned open JSON single-player game pack."""
    data = json.loads(payload) if isinstance(payload, str) else payload
    if not isinstance(data, dict):
        raise ValueError("游戏包必须为 JSON 对象")
    pack_id = str(data.get("pack_id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", pack_id):
        raise ValueError("pack_id 仅支持字母、数字、下划线和短横线（1-64字符）")
    name = str(data.get("name") or "").strip()[:80]
    version = str(data.get("version") or "1.0.0").strip()[:32]
    source = str(data.get("source") or "本地 JSON 游戏包").strip()[:100]
    raw_games = data.get("games")
    if not name or not isinstance(raw_games, list) or not raw_games:
        raise ValueError("游戏包须包含名称与非空 games 列表")
    if len(raw_games) > MAX_PACK_GAMES:
        raise ValueError(f"单个游戏包最多包含 {MAX_PACK_GAMES} 款游戏")
    stamp = _stamp(now_iso)
    clean_games = []
    seen_norms = set()
    for idx, raw in enumerate(raw_games):
        if not isinstance(raw, dict):
            raise ValueError(f"第 {idx + 1} 款游戏格式无效")
        title = str(raw.get("title") or "").strip()[:80]
        genre = str(raw.get("genre") or "独立").strip()[:20]
        if not title:
            raise ValueError(f"第 {idx + 1} 款游戏缺少标题")
        norm = _norm_title(title)
        if not norm or norm in seen_norms:
            continue
        seen_norms.add(norm)
        raw_price = raw.get("price")
        is_free = raw.get("free") is True and (raw_price is None or raw_price == 0)
        valid_pos = (not isinstance(raw_price, bool) and isinstance(raw_price, (int, float))
                     and math.isfinite(raw_price) and 0.01 <= round(float(raw_price), 2) <= 2000)
        if is_free:
            orig_price, price_known = 0.0, True
        elif valid_pos:
            orig_price, price_known = round(float(raw_price), 2), True
        else:
            orig_price, price_known = 0.0, False
        raw_tags = raw.get("tags") if isinstance(raw.get("tags"), list) else []
        tags = [str(t).strip()[:16] for t in raw_tags if str(t).strip()][:6]
        est_raw = raw.get("est_hours", 10)
        est_hours = int(est_raw) if isinstance(est_raw, int) and not isinstance(est_raw, bool) and 1 <= est_raw <= 500 else 10
        clean_games.append({
            "game_id": _game_hash("gpk", f"{pack_id}|{title}"),
            "pack_id": pack_id,
            "title": title,
            "genre": genre or "独立",
            "original_price": orig_price,
            "price_known": price_known,
            "free_builtin": False,
            "summary": str(raw.get("summary") or f"来自游戏包《{name}》")[:160],
            "tags": tags,
            "est_hours": est_hours,
            "source_kind": "game_pack",
            "source_label": f"游戏包 · {name}",
        })
    if not clean_games:
        raise ValueError("游戏包内没有有效游戏")
    packs = [p for p in _read_json(conn, PACKS_KEY, []) if isinstance(p, dict)]
    existing_idx = next((i for i, p in enumerate(packs) if p.get("pack_id") == pack_id), None)
    if existing_idx is None and len(packs) >= MAX_PACKS:
        raise ValueError(f"最多可导入 {MAX_PACKS} 个游戏包，请先移除旧包")
    pack_obj = {
        "pack_id": pack_id,
        "name": name,
        "version": version,
        "source": source,
        "imported_at": stamp,
        "game_count": len(clean_games),
        "games": clean_games,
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


def _catalog_entries(conn, day_iso):
    entries = []
    for base in STORE_CATALOG:
        item = dict(base)
        item.update(_sale_info(item, day_iso))
        entries.append(item)
    for pack in list_packs(conn):
        for raw in pack.get("games", []):
            item = dict(raw)
            item.update(_sale_info(item, day_iso))
            entries.append(item)
    return entries


def _owned_record(entry, stored):
    rec = dict(stored or {})
    return {
        "game_id": entry["game_id"],
        "title": entry["title"],
        "genre": entry["genre"],
        "summary": entry.get("summary", ""),
        "free_builtin": bool(entry.get("free_builtin")),
        "source_label": entry.get("source_label", "星汽单机商城"),
        "paid_price": round(float(rec.get("paid_price", 0.0) or 0.0), 2),
        "purchased_at": str(rec.get("purchased_at") or ""),
        "playtime_min": int(rec.get("playtime_min", 0) or 0),
        "sessions": int(rec.get("sessions", 0) or 0),
        "wins": int(rec.get("wins", 0) or 0),
        "best_score": int(rec.get("best_score", 0) or 0),
        "progress_pct": min(100, int(rec.get("progress_pct", 0) or 0)),
        "rating": int(rec.get("rating", 0) or 0),
        "review": str(rec.get("review") or ""),
        "last_played_at": str(rec.get("last_played_at") or ""),
    }


def snapshot(engine, cid, now_iso=""):
    stamp = _stamp(now_iso)
    day = stamp[:10]
    with engine.storage._connect() as conn:
        state = _read_state(conn, cid)
        balance, available, saving_reserved, _ = _spendable_balance(conn, cid)
        catalog_raw = _catalog_entries(conn, day)
        packs = list_packs(conn)
    owned_map = state["owned"]
    wish_ids = {row.get("game_id"): row.get("added_at", "") for row in state["wishlist"] if isinstance(row, dict)}
    by_id = {g["game_id"]: g for g in catalog_raw}
    catalog = []
    library = []
    for entry in catalog_raw:
        gid = entry["game_id"]
        is_owned = bool(entry.get("free_builtin")) or gid in owned_map
        item = dict(entry, owned=is_owned, wishlisted=(gid in wish_ids and not is_owned))
        catalog.append(item)
        if is_owned:
            library.append(_owned_record(entry, owned_map.get(gid)))
    # Preserve purchased games even if their optional JSON pack was later removed
    for gid, rec in owned_map.items():
        if gid not in by_id and isinstance(rec, dict):
            fallback = dict(game_id=gid, title=rec.get("title", gid), genre=rec.get("genre", "独立"),
                            summary=rec.get("summary", ""), free_builtin=False,
                            source_label=rec.get("source_label", "已购游戏"))
            library.append(_owned_record(fallback, rec))
    wishlist = []
    sale_alerts = []
    for row in state["wishlist"]:
        gid = row.get("game_id") if isinstance(row, dict) else None
        entry = by_id.get(gid)
        if not entry or entry.get("free_builtin") or gid in owned_map:
            continue
        w = dict(entry, added_at=row.get("added_at", ""), sale_alert=bool(entry.get("on_sale")))
        wishlist.append(w)
        if entry.get("on_sale"):
            sale_alerts.append(dict(game_id=gid, title=entry["title"],
                                    discount_pct=entry["discount_pct"], final_price=entry["final_price"]))
    return {
        "catalog": catalog,
        "library": library,
        "wishlist": wishlist,
        "sale_alerts": sale_alerts,
        "recent_sessions": list(state["recent_sessions"]),
        "game_packs": packs,
        "wallet_balance": balance,
        "available_balance": available,
        "saving_reserved": saving_reserved,
    }


def buy_game(engine, cid, game_id, *, expected_price=None, now_iso=""):
    stamp = _stamp(now_iso)
    day = stamp[:10]
    with engine.storage._connect(immediate=True) as conn:
        engine.storage._ensure_wallet(conn, cid, stamp)
        state = _read_state(conn, cid)
        entry = next((g for g in _catalog_entries(conn, day) if g["game_id"] == game_id), None)
        if not entry:
            raise KeyError(game_id)
        if entry.get("free_builtin") or game_id in state["owned"]:
            return _owned_record(entry, state["owned"].get(game_id))
        if not entry.get("price_known"):
            raise ValueError("该游戏未定价，暂不可购买")
        price = round(float(entry["final_price"]), 2)
        if expected_price is not None:
            if isinstance(expected_price, bool) or not isinstance(expected_price, (int, float)) or not math.isfinite(expected_price):
                raise ValueError("确认价格无效")
            if abs(price - round(float(expected_price), 2)) > 0.005:
                raise ValueError(f"价格已变动为 ¥{price:.2f}，请刷新后再确认购买")
        if price > 0:
            _, available, _, _ = _spendable_balance(conn, cid)
            if available < price:
                raise ValueError("可用闲钱不足（已保护保底金与储蓄心愿）")
            op = f"game_store:{cid}:{game_id}"
            ok = engine.storage.transact(
                cid, -price, "game_purchase", op,
                f"单机游戏 · {entry['title']}" + (f"（-{entry['discount_pct']}%）" if entry.get("on_sale") else ""),
                at=stamp, transaction=conn,
            )
            if not ok:
                raise ValueError("余额不足")
        rec = {
            "game_id": game_id,
            "title": entry["title"],
            "genre": entry["genre"],
            "summary": entry.get("summary", ""),
            "source_label": entry.get("source_label", "星汽单机商城"),
            "paid_price": price,
            "purchased_at": stamp,
            "playtime_min": 0,
            "sessions": 0,
            "wins": 0,
            "best_score": 0,
            "progress_pct": 0,
            "rating": 0,
            "review": "",
            "last_played_at": "",
        }
        state["owned"][game_id] = rec
        state["wishlist"] = [w for w in state["wishlist"] if w.get("game_id") != game_id]
        _write_state(conn, cid, state)
        result = _owned_record(entry, rec)
    if hasattr(engine, "emit_life_emotion"):
        engine.emit_life_emotion(
            cid, "coop_game", f"买断单机《{result['title']}》",
            [{"axis": "valence", "dir": "up", "tier": "low"}],
            memory_note=f"在星汽商城买断了《{result['title']}》入库",
            life_tag="coop_game",
        )
    return result


def toggle_wishlist(engine, cid, game_id, *, now_iso=""):
    stamp = _stamp(now_iso)
    with engine.storage._connect(immediate=True) as conn:
        state = _read_state(conn, cid)
        catalog = _catalog_entries(conn, stamp[:10])
        valid_ids = {g["game_id"] for g in catalog if not g.get("free_builtin")}
        state["wishlist"] = [
            w for w in state["wishlist"]
            if isinstance(w, dict) and w.get("game_id") in valid_ids and w.get("game_id") not in state["owned"]
        ]
        entry = next((g for g in catalog if g["game_id"] == game_id), None)
        if not entry:
            raise KeyError(game_id)
        if entry.get("free_builtin") or game_id in state["owned"]:
            raise ValueError("该游戏已在个人库中")
        existing = [w for w in state["wishlist"] if w.get("game_id") == game_id]
        if existing:
            state["wishlist"] = [w for w in state["wishlist"] if w.get("game_id") != game_id]
            wishlisted = False
        else:
            if len(state["wishlist"]) >= MAX_WISHLIST:
                raise ValueError("游戏愿望单已满")
            state["wishlist"].append({"game_id": game_id, "added_at": stamp})
            wishlisted = True
        _write_state(conn, cid, state)
        return dict(game_id=game_id, title=entry["title"], wishlisted=wishlisted)


def play_game(engine, cid, game_id, *, minutes=30, now_iso=""):
    if type(minutes) is not int or not 10 <= minutes <= 180:
        raise ValueError("游玩时长需在 10 到 180 分钟之间")
    stamp = _stamp(now_iso)
    with engine.storage._connect(immediate=True) as conn:
        state = _read_state(conn, cid)
        entry = next((g for g in _catalog_entries(conn, stamp[:10]) if g["game_id"] == game_id), None)
        rec = state["owned"].get(game_id)
        if not rec:
            if not entry or not entry.get("free_builtin"):
                raise ValueError("尚未拥有该游戏，请先入库")
            rec = {
                "game_id": game_id, "title": entry["title"], "genre": entry["genre"],
                "summary": entry.get("summary", ""), "source_label": entry.get("source_label", "内置免费经典"),
                "paid_price": 0.0, "purchased_at": "", "playtime_min": 0, "sessions": 0,
                "wins": 0, "best_score": 0, "progress_pct": 0, "rating": 0, "review": "", "last_played_at": "",
            }
        skill = min(20.0, float(rec.get("sessions", 0)) * 1.5)
        seed = f"pc_play:{cid}:{game_id}:{rec.get('sessions', 0)}:{stamp}"
        won, score = pc_games.outcome(seed, skill)
        est_min = max(60, int((entry or {}).get("est_hours", 12)) * 60)
        gain_pct = max(3, min(25, round(minutes / est_min * 100) + (4 if won else 2)))
        rec["playtime_min"] = int(rec.get("playtime_min", 0)) + minutes
        rec["sessions"] = int(rec.get("sessions", 0)) + 1
        rec["wins"] = int(rec.get("wins", 0)) + int(won)
        rec["best_score"] = max(int(rec.get("best_score", 0)), int(score))
        rec["progress_pct"] = min(100, int(rec.get("progress_pct", 0)) + gain_pct)
        rec["last_played_at"] = stamp
        state["owned"][game_id] = rec
        title = rec.get("title") or (entry["title"] if entry else game_id)
        highlight = f"推进到 {rec['progress_pct']}%，手感很顺" if won else f"卡了一小段关，但摸清了机制（{rec['progress_pct']}%）"
        sess = {
            "session_id": uuid.uuid4().hex, "game_id": game_id, "title": title,
            "minutes": minutes, "score": int(score), "won": bool(won),
            "highlight": highlight, "played_at": stamp,
        }
        state["recent_sessions"] = (state["recent_sessions"] + [sess])[-MAX_SESSIONS:]
        _write_state(conn, cid, state)
        result = dict(session=sess, game=dict(rec))
    if hasattr(engine, "emit_life_emotion"):
        deltas = [{"axis": "valence", "dir": "up", "tier": "low"}] if sess["won"] else [{"axis": "calmness", "dir": "up", "tier": "low"}]
        engine.emit_life_emotion(
            cid, "coop_game", f"玩单机《{title}》",
            deltas, memory_note=f"玩了 {minutes} 分钟《{title}》：{sess['highlight']}",
            life_tag="coop_game",
        )
    return result


def review_game(engine, cid, game_id, *, rating, review="", now_iso=""):
    if type(rating) is not int or not 1 <= rating <= 5:
        raise ValueError("评分需为 1 到 5 的整数")
    stamp = _stamp(now_iso)
    text = str(review or "").strip()[:240]
    with engine.storage._connect(immediate=True) as conn:
        state = _read_state(conn, cid)
        entry = next((g for g in _catalog_entries(conn, stamp[:10]) if g["game_id"] == game_id), None)
        rec = state["owned"].get(game_id)
        if not rec:
            if not entry or not entry.get("free_builtin"):
                raise ValueError("仅可评价个人库中的游戏")
            rec = {
                "game_id": game_id, "title": entry["title"], "genre": entry["genre"],
                "summary": entry.get("summary", ""), "source_label": entry.get("source_label", "内置免费经典"),
                "paid_price": 0.0, "purchased_at": "", "playtime_min": 0, "sessions": 0,
                "wins": 0, "best_score": 0, "progress_pct": 0, "rating": 0, "review": "", "last_played_at": "",
            }
        rec["rating"] = rating
        rec["review"] = text
        rec["reviewed_at"] = stamp
        state["owned"][game_id] = rec
        _write_state(conn, cid, state)
        return dict(rec)


def import_game_pack(engine, cid, pack_json, *, now_iso=""):
    stamp = _stamp(now_iso)
    with engine.storage._connect(immediate=True) as conn:
        return import_pack(conn, pack_json, now_iso=stamp)


def remove_game_pack(engine, cid, pack_id):
    with engine.storage._connect(immediate=True) as conn:
        return remove_pack(conn, pack_id)


def clear_preferences_db(conn, cid):
    """On forget: clear wishlist & recent session log, preserving paid owned entitlements & ledger."""
    state = _read_state(conn, cid)
    state["wishlist"] = []
    state["recent_sessions"] = []
    _write_state(conn, cid, state)
