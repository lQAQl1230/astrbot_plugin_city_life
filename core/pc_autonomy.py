"""Character-local autonomous activities for Virtual PC 2.0 (Steam store, lobby/share, paper stocks)."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime

from . import game_lobby, game_store, paper_trade

KEY = "pc_auto:v1:"
FLAGS = {
    "store_play_auto": True,
    "store_browse_auto": True,
    "store_buy_auto": False,
    "lobby_auto": True,
    "stocks_auto": False,
}
COUNTERS = {
    "store_play_today": 1,
    "store_browse_today": 1,
    "store_buy_today": 1,
    "lobby_today": 1,
    "stocks_today": 1,
}
BUY_BUFFER_YUAN = 40.0
_ETF_SYMBOLS = ("sh510300", "sh518880", "sz159915", "sh513100")


def view(db, cid, today=""):
    state = dict(
        FLAGS,
        **dict.fromkeys(COUNTERS, 0),
        daily_day="",
        last_block_key="",
        last_action="",
        last_summary="",
        last_at="",
        epoch=0,
    )
    row = db.execute("SELECT value FROM meta WHERE key=?", (KEY + cid,)).fetchone()
    if row:
        try:
            loaded = json.loads(row[0])
            if isinstance(loaded, dict):
                state.update(loaded)
        except (ValueError, TypeError):
            pass
    if today and today > str(state.get("daily_day") or ""):
        state.update(dict.fromkeys(COUNTERS, 0), daily_day=today)
    return state


def _save(db, cid, state):
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
               (KEY + cid, json.dumps(state, ensure_ascii=False)))


def update_settings(db, cid, **flags):
    if not flags or flags.keys() - FLAGS.keys() or any(type(v) is not bool for v in flags.values()):
        raise ValueError("电脑自主行为设置须为布尔值")
    state = view(db, cid)
    state.update(flags)
    state["epoch"] = int(state.get("epoch", 0) or 0) + 1
    _save(db, cid, state)
    return state


def clear_all(db, cid):
    prev = view(db, cid)
    next_epoch = int(prev.get("epoch", 0) or 0) + 1
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
               (KEY + cid, json.dumps({"epoch": next_epoch}, ensure_ascii=False)))


def _pick_idx(seed_str, n):
    if n <= 0:
        return 0
    return int(hashlib.sha256(seed_str.encode("utf-8")).hexdigest()[:8], 16) % n


def _persona_text(engine, cid):
    prof = engine.storage.load_profile(cid)
    return str(getattr(prof, "persona_summary", "") or "") + " " + str(getattr(prof, "display_name", "") or "")


def _act_store_play(engine, cid, now_iso):
    snap = game_store.snapshot(engine, cid, now_iso)
    lib = snap.get("library") or []
    if not lib:
        return dict(acted=False, reason="个人游戏库为空")
    # Prefer purchased/unfinished games first, then built-in classics
    unfinished = [g for g in lib if not g.get("free_builtin") and int(g.get("progress_pct", 0)) < 100]
    pool = unfinished or [g for g in lib if not g.get("free_builtin")] or lib
    chosen = pool[_pick_idx(f"pc_play_auto:{cid}:{now_iso[:13]}", len(pool))]
    res = game_store.play_game(engine, cid, chosen["game_id"], minutes=30, now_iso=now_iso)
    game = res["game"]
    reviewed = False
    if int(game.get("progress_pct", 0)) >= 25 and not int(game.get("rating", 0)):
        rating = 5 if res["session"]["won"] else 4
        note = "节奏和手感都很对胃口，下次空闲还想接着推！" if res["session"]["won"] else "有点小难度，但氛围很耐玩。"
        game_store.review_game(engine, cid, chosen["game_id"], rating=rating, review=note, now_iso=now_iso)
        reviewed = True
    summary = f"自主游玩单机《{chosen['title']}》30 分钟（进度 {game['progress_pct']}%）" + ("并留了短评" if reviewed else "")
    return dict(acted=True, kind="store_play", game_id=chosen["game_id"], title=chosen["title"], summary=summary)


def _act_store_browse(engine, cid, now_iso):
    snap = game_store.snapshot(engine, cid, now_iso)
    unowned = [g for g in (snap.get("catalog") or []) if not g.get("owned") and not g.get("wishlisted") and g.get("price_known")]
    if not unowned:
        return dict(acted=False, reason="商城商品已全部入库或收藏")
    persona = _persona_text(engine, cid)
    scored = sorted(
        unowned,
        key=lambda g: (
            sum(1 for t in (g.get("tags") or []) if t in persona) + (1 if g.get("on_sale") else 0),
            _pick_idx(f"pc_browse:{cid}:{now_iso[:10]}:{g['game_id']}", 100),
        ),
        reverse=True,
    )
    chosen = scored[0]
    game_store.toggle_wishlist(engine, cid, chosen["game_id"], now_iso=now_iso)
    summary = f"逛星汽商城时看中了《{chosen['title']}》，先加入愿望单（未扣款）"
    return dict(acted=True, kind="store_browse", game_id=chosen["game_id"], title=chosen["title"], summary=summary)


def _act_store_buy(engine, cid, now_iso):
    snap = game_store.snapshot(engine, cid, now_iso)
    avail = float(snap.get("available_balance") or 0.0)
    wish = [g for g in (snap.get("wishlist") or []) if g.get("price_known") and float(g.get("final_price", 0)) > 0]
    affordable_sale = [g for g in wish if g.get("on_sale") and avail >= float(g["final_price"]) + BUY_BUFFER_YUAN]
    affordable_any = [g for g in wish if avail >= float(g["final_price"]) + BUY_BUFFER_YUAN * 2]
    pool = affordable_sale or affordable_any
    if not pool:
        return dict(acted=False, reason="愿望单暂无可安全入手的折扣游戏（严守保底与心愿预留）")
    chosen = pool[0]
    owned = game_store.buy_game(
        engine, cid, chosen["game_id"], expected_price=float(chosen["final_price"]), now_iso=now_iso,
    )
    tag = f"趁 -{chosen['discount_pct']}% 折扣" if chosen.get("on_sale") else "用闲钱"
    summary = f"{tag}买断了心愿单里的《{owned['title']}》（¥{owned['paid_price']:.2f}）"
    return dict(acted=True, kind="store_buy", game_id=chosen["game_id"], title=owned["title"], summary=summary)


def _act_lobby(engine, cid, now_iso):
    snap = game_lobby.snapshot(engine, cid, now_iso)
    # 1. Accept pending roommate squad invite & play together
    if snap.get("has_roommates"):
        pending_in = [i for i in (snap.get("squad_invites") or []) if i.get("to_cid") == cid and i.get("status") == "pending"]
        if pending_in:
            inv = pending_in[0]
            game_lobby.respond_invite(engine, cid, inv["invite_id"], accept=True, now_iso=now_iso)
            res = game_lobby.play_match(engine, cid, inv["game_id"], squad_cids=[inv["from_cid"]], now_iso=now_iso)
            return dict(acted=True, kind="lobby", sub="squad_match", summary=res["match"]["summary"])
        # 2. Play an incoming borrowed game (isolated save)
        incoming = snap.get("incoming_shares") or []
        if incoming:
            sh = incoming[0]
            res = game_lobby.play_borrowed(
                engine, cid, sh["share_id"], minutes=30,
                banter=f"谢谢{sh['owner_name']}借我玩《{sh['title']}》，手感好上头～", now_iso=now_iso,
            )
            return dict(acted=True, kind="lobby", sub="play_borrowed",
                        summary=f"试玩了{sh['owner_name']}借来的《{sh['title']}》30 分钟（进度 {res['save']['progress_pct']}%）")
        # 3. Lend an unlent paid game or send a squad invite
        lendable = [g for g in (snap.get("lendable_games") or []) if not g.get("currently_lent")]
        mates = snap.get("roommates") or []
        if lendable and mates and _pick_idx(f"pc_lend:{cid}:{now_iso[:10]}", 2) == 0:
            g = lendable[0]
            mate = mates[_pick_idx(f"pc_mate:{cid}:{now_iso[:10]}", len(mates))]
            try:
                sh = game_lobby.lend_game(engine, cid, g["game_id"], mate["character_id"], days=7, now_iso=now_iso)
                return dict(acted=True, kind="lobby", sub="lend_game",
                            summary=f"把《{sh['title']}》的 7 天借玩许可分享给了{sh['borrower_name']}")
            except ValueError:
                pass
        if mates and _pick_idx(f"pc_inv:{cid}:{now_iso[:10]}", 2) == 0:
            mate = mates[_pick_idx(f"pc_invm:{cid}:{now_iso[:10]}", len(mates))]
            g = (snap.get("online_catalog") or game_lobby.ONLINE_CATALOG)[_pick_idx(f"pc_og:{cid}:{now_iso[:10]}", len(game_lobby.ONLINE_CATALOG))]
            inv = game_lobby.send_invite(engine, cid, g["game_id"], mate["character_id"], now_iso=now_iso)
            return dict(acted=True, kind="lobby", sub="send_invite",
                        summary=f"向{inv['to_name']}发起了《{inv['title']}》开黑邀约")
    # Solo / fallback: play 1 free online match with explicitly labeled local NPCs
    pool = snap.get("online_catalog") or game_lobby.ONLINE_CATALOG
    g = pool[_pick_idx(f"pc_solo:{cid}:{now_iso[:13]}", len(pool))]
    res = game_lobby.play_match(engine, cid, g["game_id"], now_iso=now_iso)
    return dict(acted=True, kind="lobby", sub="solo_match", summary=res["match"]["summary"])


def _act_stocks(engine, cid, now_iso, *, fetcher=None, skip_refresh=False):
    if not skip_refresh:
        ref = paper_trade.refresh_quotes(engine, cid, now_iso=now_iso, fetcher=fetcher)
        if not ref.get("updated"):
            return dict(acted=False, reason=ref.get("reason") or "今日行情未更新，暂不操作模拟证券")
    snap = paper_trade.snapshot(engine, cid, now_iso)
    if not snap.get("quotes_fresh"):
        return dict(acted=False, reason="行情未更新，暂不操作模拟证券")
    risk = snap.get("risk") or {}
    positions = [p for p in (snap.get("positions") or []) if p.get("price_fresh")]
    oid = f"auto_{cid[:12]}_{now_iso[:13].replace('-', '').replace(':', '')}"
    # 1. Protective stop-loss when circuit breaker tripped
    if risk.get("loss_locked"):
        losers = [p for p in positions if float(p.get("unrealized_pnl", 0)) < 0]
        if losers:
            p = losers[0]
            o = paper_trade.sell_stock(
                engine, cid, p["symbol"], sell_pct=50,
                expected_price=float(p["current_price"]), client_order_id=oid, now_iso=now_iso,
            )
            return dict(acted=True, kind="stocks", sub="stop_loss",
                        summary=f"触发日亏红线，主动减仓《{o['name']}》50%（回款 ¥{o['amount']:.2f}）")
        return dict(acted=False, reason="今日已触及止损红线，自动停手观望")
    # 2. Take profit on >= +8% gain
    winners = [p for p in positions if float(p.get("unrealized_pnl_pct", 0)) >= 8.0]
    if winners:
        p = winners[0]
        o = paper_trade.sell_stock(
            engine, cid, p["symbol"], sell_pct=50,
            expected_price=float(p["current_price"]), client_order_id=oid, now_iso=now_iso,
        )
        return dict(acted=True, kind="stocks", sub="take_profit",
                    summary=f"模拟盘见好就收，卖出《{o['name']}》半仓止盈（盈亏 {o['realized_pnl']:+.2f}）")
    # 3. Conservative small ETF entry within risk caps
    max_buy = float(risk.get("max_single_buy") or 0.0)
    if not risk.get("all_positions_priced") or max_buy < paper_trade.MIN_ORDER_YUAN:
        return dict(acted=False, reason="当前模拟盘闲钱或风控额度偏紧，继续观望")
    etf_quotes = [q for q in (snap.get("quotes") or []) if q.get("symbol") in _ETF_SYMBOLS and q.get("fresh")]
    if not etf_quotes:
        return dict(acted=False, reason="暂无可买入的宽基 ETF 实时行情")
    chosen = etf_quotes[_pick_idx(f"pc_stk:{cid}:{now_iso[:10]}", len(etf_quotes))]
    amt = min(30.0, math.floor(max_buy * 0.5 * 100.0) / 100.0)
    if amt < paper_trade.MIN_ORDER_YUAN:
        amt = min(max_buy, paper_trade.MIN_ORDER_YUAN)
    o = paper_trade.buy_stock(
        engine, cid, chosen["symbol"], amt,
        expected_price=float(chosen["price"]), client_order_id=oid, now_iso=now_iso,
    )
    return dict(acted=True, kind="stocks", sub="buy",
                summary=f"用闲钱小额模拟买入《{o['name']}》¥{o['amount']:.2f}（现价 ¥{o['price']:.2f}）")


_HANDLERS = {
    "store_play": _act_store_play,
    "store_browse": _act_store_browse,
    "store_buy": _act_store_buy,
    "lobby": _act_lobby,
    "stocks": _act_stocks,
}


def _device_pc_ready(db, cid):
    row = db.execute("SELECT value FROM meta WHERE key=?", (f"digital:v1:{cid}",)).fetchone()
    if not row:
        return False
    try:
        dig = json.loads(row[0])
    except (ValueError, TypeError):
        return False
    if not isinstance(dig, dict) or not dig.get("enabled"):
        return False
    return bool((dig.get("pc") or {}).get("enabled", True))


def run_now(engine, cid, kind="auto", *, now_iso="", block=None, fetcher=None):
    if kind not in ("auto", *_HANDLERS):
        raise ValueError("未知的电脑自主行为类型")
    stamp = now_iso or datetime.now().astimezone().isoformat(timespec="seconds")
    day = stamp[:10]
    try:
        curr_dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        curr_dt = None
    if hasattr(engine, "is_character_sleeping") and engine.is_character_sleeping(cid, curr_dt):
        return dict(acted=False, reason="伙伴正在睡觉休息，暂停电脑自主行动")
    # Pre-check if stocks network refresh is needed (do network I/O outside global mutation lock!)
    need_stock_refresh = False
    with engine._mutation_thread_lock:
        with engine.storage._connect() as db:
            if not _device_pc_ready(db, cid):
                return dict(acted=False, reason="数字生活或虚拟电脑已关闭，暂停电脑自主行动")
            st0 = view(db, cid, day)
            start_epoch = int(st0.get("epoch", 0) or 0)
            order0 = [kind] if kind != "auto" else ["store_buy", "lobby", "store_play", "store_browse", "stocks"]
            cands0 = [k for k in order0 if st0.get(f"{k}_auto") and int(st0.get(f"{k}_today", 0)) < COUNTERS[f"{k}_today"]]
            need_stock_refresh = "stocks" in cands0
    stock_ref_res = None
    if need_stock_refresh:
        stock_ref_res = paper_trade.refresh_quotes(engine, cid, now_iso=stamp, fetcher=fetcher)
    # Serialize permission re-verification, execution & daily counter update atomically under lock
    with engine._mutation_thread_lock:
        with engine.storage._connect(immediate=True) as db:
            if not _device_pc_ready(db, cid):
                return dict(acted=False, reason="数字生活或虚拟电脑已关闭，暂停电脑自主行动")
            state = view(db, cid, day)
            if int(state.get("epoch", 0) or 0) != start_epoch:
                return dict(acted=False, reason="电脑自主权限已变更，本次取消执行")
            if block and state["last_block_key"] == block.get("key"):
                return dict(acted=False, reason="本空闲时段已安排过电脑活动")
            order = [kind] if kind != "auto" else ["store_buy", "lobby", "store_play", "store_browse", "stocks"]
            candidates = [
                k for k in order
                if state.get(f"{k}_auto") and int(state.get(f"{k}_today", 0)) < COUNTERS[f"{k}_today"]
            ]
            if not candidates:
                return dict(acted=False, reason="今日电脑自主次数已用完或开关未开启")
            if block:
                state["last_block_key"] = block.get("key", "")
                _save(db, cid, state)
        last_reason = "暂无可执行的电脑自主活动"
        for chosen_kind in candidates:
            if chosen_kind == "stocks":
                if stock_ref_res is not None and not stock_ref_res.get("updated"):
                    last_reason = stock_ref_res.get("reason") or "今日行情未更新，暂不操作模拟证券"
                    continue
                res = _act_stocks(engine, cid, stamp, skip_refresh=True)
            else:
                res = _HANDLERS[chosen_kind](engine, cid, stamp)
            if res.get("acted"):
                with engine.storage._connect(immediate=True) as db:
                    st = view(db, cid, day)
                    if int(st.get("epoch", 0) or 0) == start_epoch:
                        st[f"{chosen_kind}_today"] = int(st.get(f"{chosen_kind}_today", 0)) + 1
                        st["last_action"] = chosen_kind
                        st["last_summary"] = str(res.get("summary") or "")[:160]
                        st["last_at"] = stamp
                        _save(db, cid, st)
                return res
            last_reason = res.get("reason") or last_reason
        return dict(acted=False, reason=last_reason)


def auto_tick(engine, cid, now, block, digital_state):
    """Best-effort idle PC 2.0 tick (strictly skipped while sleeping or device disabled)."""
    if not digital_state or not digital_state.get("enabled"):
        return dict(acted=False)
    if not (digital_state.get("pc") or {}).get("enabled", True):
        return dict(acted=False)
    try:
        return run_now(engine, cid, "auto", now_iso=now.isoformat(), block=block)
    except Exception:
        return dict(acted=False)


def prompt_summary(engine, cid, today=""):
    day = today or engine.storage._now()[:10]
    with engine.storage._connect() as db:
        st = view(db, cid, day)
    if st.get("last_at", "")[:10] == day and st.get("last_summary"):
        return f"今日电脑动态：{st['last_summary']}"
    return ""
