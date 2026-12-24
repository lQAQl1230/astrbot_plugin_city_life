"""Virtual PC paper-trading simulator using public no-login market quotes with strict risk caps."""

from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.request
import uuid
from datetime import date, datetime, timedelta

from . import takeout_market

QUOTES_KEY = "paper_quotes:v1"
QUOTE_TTL_HOURS = 12
FETCH_TIMEOUT_SEC = 3.0
MAX_ORDERS = 30
MIN_SPENDABLE_TO_OPEN = 50.0
MIN_ORDER_YUAN = 10.0
MAX_SINGLE_BUY_RATIO = 0.20
MAX_TOTAL_EXPOSURE_RATIO = 0.35
DAILY_LOSS_LIMIT_RATIO = 0.08
MIN_DAILY_LOSS_LIMIT = 20.0

WATCHLIST = (
    {"symbol": "sh000300", "name": "沪深300指数", "sector": "宽基指数", "tradable": False},
    {"symbol": "sh510300", "name": "沪深300ETF", "sector": "宽基ETF", "tradable": True},
    {"symbol": "sz159915", "name": "创业板ETF", "sector": "成长ETF", "tradable": True},
    {"symbol": "sh518880", "name": "黄金ETF", "sector": "避险ETF", "tradable": True},
    {"symbol": "sh513100", "name": "纳指ETF", "sector": "海外ETF", "tradable": True},
    {"symbol": "sh600519", "name": "贵州茅台", "sector": "消费蓝筹", "tradable": True},
    {"symbol": "sz002594", "name": "比亚迪", "sector": "新能源", "tradable": True},
    {"symbol": "sz300750", "name": "宁德时代", "sector": "科技制造", "tradable": True},
)
_WATCH_BY_SYM = {item["symbol"]: item for item in WATCHLIST}


def _acct_key(cid):
    return f"paper_trade:v1:{cid}"


def _stamp(now_iso=""):
    return now_iso or datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_dt(iso_str):
    if not iso_str:
        return None
    try:
        return datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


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


def _floor_cent(val):
    return math.floor(max(0.0, float(val)) * 100.0 + 1e-9) / 100.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "Redirects disabled", headers, fp)


def parse_tencent_quotes(raw_text, *, fetched_at=""):
    """Parse public no-login qt.gtimg.cn response; strictly reject invalid/stale source timestamps."""
    stamp = _stamp(fetched_at)
    now_dt = _parse_dt(stamp) or datetime.now().astimezone()
    now_day = now_dt.date()
    exp_iso = (now_dt + timedelta(hours=QUOTE_TTL_HOURS)).isoformat(timespec="seconds")
    out = {}
    for line in str(raw_text or "").splitlines():
        m = re.match(r'\s*v_([a-z]{2}\d{6})="([^"]+)"', line.strip())
        if not m:
            continue
        sym, body = m.group(1), m.group(2)
        if sym not in _WATCH_BY_SYM:
            continue
        parts = body.split("~")
        if len(parts) < 33:
            continue
        try:
            price = round(float(parts[3]), 4)
            prev_close = round(float(parts[4]), 4)
        except (ValueError, TypeError):
            continue
        if not (math.isfinite(price) and price > 0 and math.isfinite(prev_close) and prev_close > 0):
            continue
        chg_pct = round((price - prev_close) / prev_close * 100.0, 2)
        raw_ts = str(parts[30] or "")
        if len(raw_ts) < 8 or not raw_ts[:8].isdigit():
            continue
        trade_date = f"{raw_ts[:4]}-{raw_ts[4:6]}-{raw_ts[6:8]}"
        try:
            td = date.fromisoformat(trade_date)
        except ValueError:
            continue
        # Reject ancient source dates (>10 days old) or future dates (>1 day ahead)
        if (now_day - td).days > 10 or (td - now_day).days > 1:
            continue
        out[sym] = {
            "symbol": sym,
            "name": _WATCH_BY_SYM[sym]["name"],
            "sector": _WATCH_BY_SYM[sym]["sector"],
            "tradable": _WATCH_BY_SYM[sym]["tradable"],
            "price": price,
            "prev_close": prev_close,
            "change_pct": chg_pct,
            "trade_date": trade_date,
            "fetched_at": stamp,
            "expires_at": exp_iso,
            "source_label": "腾讯财经公开行情（免登录）",
        }
    return out


def _default_fetch(symbols):
    joined = ",".join(s for s in symbols if s in _WATCH_BY_SYM)
    if not joined:
        return ""
    url = f"https://qt.gtimg.cn/q={joined}"
    req = urllib.request.Request(url, headers={"User-Agent": "CityLifePaperSim/1.0"})
    opener = urllib.request.build_opener(_NoRedirect())
    with opener.open(req, timeout=FETCH_TIMEOUT_SEC) as resp:
        raw = resp.read(200000)
    return raw.decode("gbk", errors="replace")


def _online_enabled(conn, cid):
    dig = _read_json(conn, f"digital:v1:{cid}", {})
    return bool(dig.get("online", False))


def _quote_fresh(q, now_iso):
    if not isinstance(q, dict):
        return False
    price = q.get("price")
    if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0:
        return False
    now_dt = _parse_dt(now_iso) or datetime.now().astimezone()
    exp_dt = _parse_dt(q.get("expires_at"))
    return exp_dt is not None and exp_dt > now_dt


def refresh_quotes(engine, cid, *, now_iso="", fetcher=None):
    """Fetch public no-login market quotes ONLY when online switch is enabled. Never fabricates prices."""
    stamp = _stamp(now_iso)
    with engine.storage._connect() as conn:
        online = _online_enabled(conn, cid)
    if not online:
        return dict(updated=False, count=0, reason="数字生活联网开关未开启，暂不拉取外部行情（暂停成交）")
    fn = fetcher or _default_fetch
    symbols = [item["symbol"] for item in WATCHLIST]
    try:
        raw = fn(symbols)
        parsed = parse_tencent_quotes(raw, fetched_at=stamp)
    except Exception:
        parsed = {}
    if not parsed:
        # Mark current quote batch stale on failed refresh so stale cache cannot trade silently
        with engine.storage._connect(immediate=True) as conn:
            _write_json(conn, QUOTES_KEY, {"_meta": {"batch_ok": False, "attempted_at": stamp}})
        return dict(updated=False, count=0, reason="今日行情未更新（公开接口超时或暂不可用，暂停成交）")
    with engine.storage._connect(immediate=True) as conn:
        batch = dict(parsed)
        batch["_meta"] = {"batch_ok": True, "fetched_at": stamp, "count": len(parsed)}
        _write_json(conn, QUOTES_KEY, batch)
    return dict(updated=True, count=len(parsed), fetched_at=stamp, source_label="腾讯财经公开行情（免登录）")


def _read_acct(conn, cid, today):
    raw = _read_json(conn, _acct_key(cid), {})
    positions = raw.get("positions") if isinstance(raw.get("positions"), dict) else {}
    orders = raw.get("orders") if isinstance(raw.get("orders"), list) else []
    pnl_day = str(raw.get("daily_pnl_day") or "")
    same_day = (pnl_day == today)
    daily_realized = round(float(raw.get("daily_realized_pnl", 0.0) or 0.0), 2) if same_day else 0.0
    loss_locked_day = str(raw.get("loss_locked_day") or "")
    day_base_unr = raw.get("day_base_unrealized") if same_day and isinstance(raw.get("day_base_unrealized"), (int, float)) else None
    return {
        "positions": positions,
        "orders": orders[-MAX_ORDERS:],
        "daily_pnl_day": today,
        "daily_realized_pnl": daily_realized,
        "loss_locked_day": loss_locked_day,
        "day_base_unrealized": day_base_unr,
    }


def _write_acct(conn, cid, acct):
    acct["orders"] = acct.get("orders", [])[-MAX_ORDERS:]
    _write_json(conn, _acct_key(cid), acct)


def _spendable_balance(conn, cid):
    balance = takeout_market._balance(conn, cid)
    mdata = takeout_market._read(conn, cid)
    spendable, saving_reserved, free = takeout_market._spendable_after_wish(conn, cid, mdata, balance)
    return balance, spendable, saving_reserved, free


def _risk_metrics(spendable, acct, quotes, now_iso):
    today = str(now_iso)[:10]
    total_cost = 0.0
    total_mkt = 0.0
    fresh_unrealized = 0.0
    all_positions_priced = True
    for sym, pos in acct["positions"].items():
        shares = float(pos.get("shares", 0) or 0)
        cost_basis = round(float(pos.get("cost_basis", 0) or 0), 2)
        if shares <= 0 or cost_basis <= 0:
            continue
        total_cost = round(total_cost + cost_basis, 2)
        q = quotes.get(sym)
        if _quote_fresh(q, now_iso):
            mv = round(shares * float(q["price"]), 2)
            total_mkt = round(total_mkt + mv, 2)
            fresh_unrealized = round(fresh_unrealized + (mv - cost_basis), 2)
        else:
            all_positions_priced = False
            total_mkt = round(total_mkt + cost_basis, 2)
    pool = round(max(0.0, spendable + total_cost), 2)
    max_total_exposure = _floor_cent(pool * MAX_TOTAL_EXPOSURE_RATIO)
    remaining_exposure = _floor_cent(max(0.0, max_total_exposure - total_cost))
    max_single_buy = _floor_cent(min(_floor_cent(spendable * MAX_SINGLE_BUY_RATIO), remaining_exposure)) if spendable >= MIN_SPENDABLE_TO_OPEN else 0.0
    daily_loss_limit = max(MIN_DAILY_LOSS_LIMIT, _floor_cent(pool * DAILY_LOSS_LIMIT_RATIO))
    base_unr = float(acct["day_base_unrealized"]) if acct.get("day_base_unrealized") is not None else 0.0
    # Count fresh intraday PnL even when another holding is missing price; lock buys if any holding unpriced.
    intraday_unr = round(fresh_unrealized - base_unr, 2)
    daily_pnl = round(acct["daily_realized_pnl"] + intraday_unr, 2)
    latched = (acct.get("loss_locked_day") == today)
    loss_locked = latched or (daily_pnl <= -daily_loss_limit)
    buy_blocked = loss_locked or (not all_positions_priced)
    return {
        "total_cost_basis": total_cost,
        "total_market_value": total_mkt,
        "unrealized_pnl": fresh_unrealized,
        "daily_realized_pnl": acct["daily_realized_pnl"],
        "daily_pnl": daily_pnl,
        "daily_loss_limit": daily_loss_limit,
        "loss_locked": loss_locked,
        "max_total_exposure": max_total_exposure,
        "remaining_exposure": remaining_exposure,
        "max_single_buy": 0.0 if buy_blocked else max_single_buy,
        "all_positions_priced": all_positions_priced,
    }


def _mood_note(risk, quotes_fresh, has_positions):
    if not quotes_fresh:
        return "今日行情未更新，先不盯盘，泡杯热茶安心过日子。"
    if not has_positions:
        return "目前空仓观望中，只用闲钱小额体验，绝不动饭钱和心愿金。"
    if risk["loss_locked"]:
        return "触及今日止损红线啦，自动停手禁买，先去散散步冷静一下。"
    pnl = risk["daily_pnl"]
    if pnl >= 15:
        return f"模拟盘浮盈 +¥{pnl:.2f}，晚上可以加个红豆包庆祝～"
    if pnl > 0:
        return f"小赚 +¥{pnl:.2f}，见好就收不贪心。"
    if pnl <= -10:
        return f"回撤 ¥{pnl:.2f}，装死关盘晒电子太阳，绝不补仓上头。"
    return "小幅波动中，平常心看待模拟盘起伏。"


def snapshot(engine, cid, now_iso=""):
    stamp = _stamp(now_iso)
    today = stamp[:10]
    with engine.storage._connect() as conn:
        online = _online_enabled(conn, cid)
        balance, spendable, saving_reserved, _ = _spendable_balance(conn, cid)
        acct = _read_acct(conn, cid, today)
        cached = _read_json(conn, QUOTES_KEY, {})
    batch_meta = cached.get("_meta") if isinstance(cached.get("_meta"), dict) else {}
    batch_ok = online and batch_meta.get("batch_ok", True) is True
    quotes_list = []
    fresh_count = 0
    for meta in WATCHLIST:
        sym = meta["symbol"]
        q = cached.get(sym)
        is_fresh = batch_ok and _quote_fresh(q, stamp)
        if is_fresh:
            fresh_count += 1
            quotes_list.append(dict(q, fresh=True))
        else:
            quotes_list.append({
                "symbol": sym, "name": meta["name"], "sector": meta["sector"],
                "tradable": meta["tradable"], "price": 0.0, "prev_close": 0.0,
                "change_pct": 0.0, "trade_date": "", "fetched_at": "",
                "source_label": "今日行情未更新", "fresh": False,
            })
    effective_quotes = cached if batch_ok else {}
    risk = _risk_metrics(spendable, acct, effective_quotes, stamp)
    positions_list = []
    for sym, pos in acct["positions"].items():
        shares = round(float(pos.get("shares", 0) or 0), 6)
        cost_basis = round(float(pos.get("cost_basis", 0) or 0), 2)
        if shares <= 0 or cost_basis <= 0:
            continue
        q = effective_quotes.get(sym)
        is_fresh = batch_ok and _quote_fresh(q, stamp)
        cur_price = float(q["price"]) if is_fresh else 0.0
        mkt_val = round(shares * cur_price, 2) if is_fresh else cost_basis
        pnl = round(mkt_val - cost_basis, 2) if is_fresh else 0.0
        pnl_pct = round(pnl / cost_basis * 100.0, 2) if is_fresh and cost_basis > 0 else 0.0
        positions_list.append({
            "symbol": sym,
            "name": _WATCH_BY_SYM.get(sym, {}).get("name", pos.get("name", sym)),
            "shares": shares,
            "avg_cost": round(cost_basis / shares, 4),
            "cost_basis": cost_basis,
            "current_price": cur_price,
            "market_value": mkt_val,
            "unrealized_pnl": pnl,
            "unrealized_pnl_pct": pnl_pct,
            "price_fresh": is_fresh,
        })
    quotes_fresh = fresh_count > 0
    quote_status = (
        f"已同步 {fresh_count} 项公开免登录行情（纯虚拟币模拟盘，非实盘交易）"
        if quotes_fresh else
        ("今日行情未更新 · 请先开启数字生活联网开关后刷新行情（暂停成交）" if not online
         else "今日行情未更新 · 点击「刷新公开行情」后可模拟成交")
    )
    return {
        "online_enabled": online,
        "quotes_fresh": quotes_fresh,
        "quote_status": quote_status,
        "quotes": quotes_list,
        "positions": positions_list,
        "orders": list(acct["orders"]),
        "risk": risk,
        "mood_note": _mood_note(risk, quotes_fresh, bool(positions_list)),
        "wallet_balance": balance,
        "available_balance": spendable,
        "saving_reserved": saving_reserved,
    }


def _validate_client_oid(client_order_id):
    cid_str = str(client_order_id or "").strip()
    if not cid_str:
        return uuid.uuid4().hex
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", cid_str):
        raise ValueError("委托号格式无效")
    return cid_str


def _find_order_by_id(acct, order_id):
    return next((dict(o) for o in acct.get("orders", []) if isinstance(o, dict) and o.get("order_id") == order_id), None)


def buy_stock(engine, cid, symbol, amount, *, expected_price=None, client_order_id="", now_iso=""):
    if symbol not in _WATCH_BY_SYM or not _WATCH_BY_SYM[symbol]["tradable"]:
        raise ValueError("该标的仅作大盘参考或不在白名单内，不可成交")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(amount):
        raise ValueError("买入金额无效")
    if expected_price is None or isinstance(expected_price, bool) or not isinstance(expected_price, (int, float)) or not math.isfinite(expected_price) or expected_price <= 0:
        raise ValueError("请提交有效的行情确认价")
    cost = round(float(amount), 2)
    if cost < MIN_ORDER_YUAN or cost > 100000:
        raise ValueError(f"单笔模拟买入需不少于 ¥{MIN_ORDER_YUAN:.0f}")
    stamp = _stamp(now_iso)
    today = stamp[:10]
    order_id = _validate_client_oid(client_order_id)
    with engine.storage._connect(immediate=True) as conn:
        engine.storage._ensure_wallet(conn, cid, stamp)
        acct = _read_acct(conn, cid, today)
        existing = _find_order_by_id(acct, order_id)
        if existing:
            return existing
        if not _online_enabled(conn, cid):
            raise ValueError("数字生活联网开关已关闭，暂停成交")
        cached = _read_json(conn, QUOTES_KEY, {})
        batch_meta = cached.get("_meta") if isinstance(cached.get("_meta"), dict) else {}
        if batch_meta.get("batch_ok", True) is not True:
            raise ValueError("今日行情未更新或已失效，暂停成交")
        q = cached.get(symbol)
        if not _quote_fresh(q, stamp):
            raise ValueError("今日行情未更新或已过期，暂停成交")
        price = round(float(q["price"]), 4)
        if round(float(expected_price), 4) != price:
            raise ValueError(f"行情已变动为 ¥{price:.4f}，请刷新后再确认")
        _, spendable, _, _ = _spendable_balance(conn, cid)
        risk = _risk_metrics(spendable, acct, cached, stamp)
        if acct.get("day_base_unrealized") is None and risk["all_positions_priced"]:
            acct["day_base_unrealized"] = risk["unrealized_pnl"]
        if risk["loss_locked"]:
            if acct.get("loss_locked_day") != today:
                acct["loss_locked_day"] = today
                _write_acct(conn, cid, acct)
            raise ValueError("今日已触及亏损红线，自动停手禁买（次日解锁，仅允许减仓止损）")
        if not risk["all_positions_priced"]:
            raise ValueError("存在未更新行情的持仓，暂停新开仓（可对有效行情持仓减仓）")
        if spendable < MIN_SPENDABLE_TO_OPEN:
            raise ValueError(f"可支配闲钱不足 ¥{MIN_SPENDABLE_TO_OPEN:.0f}（需保留保底与心愿金），暂不开仓")
        if cost > risk["max_single_buy"]:
            raise ValueError(f"超出风控上限（本次最多可买 ¥{risk['max_single_buy']:.2f}，单笔 ≤20% 且总仓位 ≤35%）")
        shares = round(cost / price, 6)
        if shares <= 0:
            raise ValueError("买入股数过小，请调高金额")
        ok = engine.storage.transact(
            cid, -cost, "stock_buy", f"stock_buy:{cid}:{order_id}",
            f"模拟证券买入 · {_WATCH_BY_SYM[symbol]['name']}（¥{price:.2f}）",
            at=stamp, transaction=conn,
        )
        if not ok:
            raise ValueError("余额不足")
        pos = dict(acct["positions"].get(symbol) or {"name": _WATCH_BY_SYM[symbol]["name"], "shares": 0.0, "cost_basis": 0.0})
        pos["shares"] = round(float(pos["shares"]) + shares, 6)
        pos["cost_basis"] = round(float(pos["cost_basis"]) + cost, 2)
        acct["positions"][symbol] = pos
        order = {
            "order_id": order_id, "side": "buy", "symbol": symbol,
            "name": _WATCH_BY_SYM[symbol]["name"], "price": price,
            "shares": shares, "amount": cost, "realized_pnl": 0.0,
            "trade_date": q.get("trade_date", today), "created_at": stamp,
        }
        acct["orders"] = (acct["orders"] + [order])[-MAX_ORDERS:]
        _write_acct(conn, cid, acct)
        return dict(order)


def sell_stock(engine, cid, symbol, sell_pct=100, *, expected_price=None, client_order_id="", now_iso=""):
    if symbol not in _WATCH_BY_SYM:
        raise ValueError("未知标的代码")
    if type(sell_pct) is not int or not 1 <= sell_pct <= 100:
        raise ValueError("卖出比例需为 1 到 100 的整数")
    if expected_price is None or isinstance(expected_price, bool) or not isinstance(expected_price, (int, float)) or not math.isfinite(expected_price) or expected_price <= 0:
        raise ValueError("请提交有效的行情确认价")
    stamp = _stamp(now_iso)
    today = stamp[:10]
    order_id = _validate_client_oid(client_order_id)
    with engine.storage._connect(immediate=True) as conn:
        engine.storage._ensure_wallet(conn, cid, stamp)
        acct = _read_acct(conn, cid, today)
        existing = _find_order_by_id(acct, order_id)
        if existing:
            return existing
        if not _online_enabled(conn, cid):
            raise ValueError("数字生活联网开关已关闭，暂停成交")
        cached = _read_json(conn, QUOTES_KEY, {})
        batch_meta = cached.get("_meta") if isinstance(cached.get("_meta"), dict) else {}
        if batch_meta.get("batch_ok", True) is not True:
            raise ValueError("今日行情未更新或已失效，暂停成交")
        q = cached.get(symbol)
        if not _quote_fresh(q, stamp):
            raise ValueError("今日行情未更新或已过期，暂停成交")
        price = round(float(q["price"]), 4)
        if round(float(expected_price), 4) != price:
            raise ValueError(f"行情已变动为 ¥{price:.4f}，请刷新后再确认")
        _, spendable, _, _ = _spendable_balance(conn, cid)
        risk_before = _risk_metrics(spendable, acct, cached, stamp)
        if acct.get("day_base_unrealized") is None and risk_before["all_positions_priced"]:
            acct["day_base_unrealized"] = risk_before["unrealized_pnl"]
        if risk_before["loss_locked"]:
            acct["loss_locked_day"] = today
        pos = acct["positions"].get(symbol)
        cur_shares = round(float((pos or {}).get("shares", 0) or 0), 6)
        cur_cost = round(float((pos or {}).get("cost_basis", 0) or 0), 2)
        if cur_shares <= 0 or cur_cost <= 0:
            raise ValueError("当前未持有该标的")
        if sell_pct == 100:
            sold_shares, sold_cost = cur_shares, cur_cost
            rem_shares, rem_cost = 0.0, 0.0
        else:
            sold_shares = round(cur_shares * sell_pct / 100.0, 6)
            if sold_shares <= 0:
                sold_shares = cur_shares
            ratio = min(1.0, sold_shares / cur_shares)
            sold_cost = round(cur_cost * ratio, 2)
            rem_shares = round(max(0.0, cur_shares - sold_shares), 6)
            rem_cost = round(max(0.0, cur_cost - sold_cost), 2)
            # Never silently discard tiny tail holdings: settle full position instead.
            if rem_shares <= 0.0001 or rem_cost <= 0.01:
                sold_shares, sold_cost = cur_shares, cur_cost
                rem_shares, rem_cost = 0.0, 0.0
        proceeds = round(sold_shares * price, 2)
        if proceeds <= 0:
            raise ValueError("卖出金额过小，请提高卖出比例或清仓")
        realized = round(proceeds - sold_cost, 2)
        ok = engine.storage.transact(
            cid, proceeds, "stock_sell", f"stock_sell:{cid}:{order_id}",
            f"模拟证券卖出 · {_WATCH_BY_SYM[symbol]['name']}（盈亏 {realized:+.2f}）",
            at=stamp, transaction=conn,
        )
        if not ok:
            raise ValueError("回款记账失败")
        if rem_shares <= 0:
            acct["positions"].pop(symbol, None)
        else:
            acct["positions"][symbol] = {"name": _WATCH_BY_SYM[symbol]["name"],
                                         "shares": rem_shares, "cost_basis": rem_cost}
        acct["daily_pnl_day"] = today
        acct["daily_realized_pnl"] = round(acct["daily_realized_pnl"] + realized, 2)
        risk_after = _risk_metrics(round(spendable + proceeds, 2), acct, cached, stamp)
        if risk_after["loss_locked"]:
            acct["loss_locked_day"] = today
        order = {
            "order_id": order_id, "side": "sell", "symbol": symbol,
            "name": _WATCH_BY_SYM[symbol]["name"], "price": price,
            "shares": sold_shares, "amount": proceeds, "realized_pnl": realized,
            "trade_date": q.get("trade_date", today), "created_at": stamp,
        }
        acct["orders"] = (acct["orders"] + [order])[-MAX_ORDERS:]
        _write_acct(conn, cid, acct)
        result = dict(order)
    if hasattr(engine, "emit_life_emotion"):
        # Strictly restrained low-tier paper-market feedback (NEVER hurt/anger trauma!)
        if result["realized_pnl"] >= 0:
            deltas = [{"axis": "valence", "dir": "up", "tier": "low"}]
            note = f"模拟盘卖出《{result['name']}》小赚 +¥{result['realized_pnl']:.2f}，晚上加餐～"
        else:
            deltas = [{"axis": "calmness", "dir": "down", "tier": "low"}]
            note = f"模拟盘卖出《{result['name']}》止损 ¥{result['realized_pnl']:.2f}，冷静歇会儿"
        engine.emit_life_emotion(
            cid, "paper_market", f"模拟盘卖出《{result['name']}》",
            deltas, memory_note=note, life_tag="paper_market",
        )
    return result


def clear_preferences_db(conn, cid):
    """On forget: clear transient order logs while preserving active holdings & wallet ledger."""
    raw = _read_json(conn, _acct_key(cid), {})
    if isinstance(raw, dict) and raw:
        raw["orders"] = []
        _write_json(conn, _acct_key(cid), raw)
