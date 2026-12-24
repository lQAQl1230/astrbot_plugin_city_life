"""Tests for virtual PC paper-trading simulator, public quote parsing & ironclad risk controls."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from astrbot_plugin_city_life.core import digital, paper_trade, takeout_market
from astrbot_plugin_city_life.core.api import phone as phone_api
from astrbot_plugin_city_life.core.engine import CityLifeEngine
from astrbot_plugin_city_life.core.models import CharacterProfile, now_in_tz


def _tencent_line(sym, name, price, prev_close, ts="20261225103000"):
    fields = ["1", name, sym[2:], f"{price:.3f}", f"{prev_close:.3f}"] + ["0"] * 25 + [ts, "0", "0", "0"]
    return f'v_{sym}="' + "~".join(fields) + '";'


def _make_engine(tmp, balance=530.0, online=False):
    eng = CityLifeEngine(data_dir=Path(tmp), tz_name="Asia/Shanghai")
    eng.storage.save_profile(CharacterProfile(character_id="hajimi", display_name="哈基米", persona_summary="稳健理财"))
    with eng.storage._connect(immediate=True) as conn:
        eng.storage._ensure_wallet(conn, "hajimi", "2026-12-25T10:00:00+08:00")
        conn.execute("UPDATE wallets SET balance=? WHERE character_id='hajimi'", (balance,))
        conn.execute(
            "INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
            ("digital:v1:hajimi", json.dumps({"enabled": True, "online": online})),
        )
    return eng


class PaperTradeTests(unittest.TestCase):
    def test_offline_timeout_expiry_never_fabricate_prices(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, balance=530.0, online=False)
            called = []
            res_off = paper_trade.refresh_quotes(
                eng, "hajimi", now_iso="2026-12-25T10:05:00+08:00",
                fetcher=lambda syms: (called.append(syms), "")[1],
            )
            self.assertFalse(res_off["updated"])
            self.assertEqual(called, [], "Offline mode must NEVER call network fetcher")
            snap = paper_trade.snapshot(eng, "hajimi", "2026-12-25T10:05:00+08:00")
            self.assertFalse(snap["quotes_fresh"])
            with self.assertRaises(ValueError):
                paper_trade.buy_stock(eng, "hajimi", "sh510300", 50, expected_price=4.0, now_iso="2026-12-25T10:06:00+08:00")

            # Enable online, simulate timeout exception -> never fabricates prices
            with eng.storage._connect(immediate=True) as conn:
                conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                             ("digital:v1:hajimi", json.dumps({"enabled": True, "online": True})))

            def _boom(_syms):
                raise TimeoutError("simulated timeout")

            res_err = paper_trade.refresh_quotes(eng, "hajimi", now_iso="2026-12-25T10:07:00+08:00", fetcher=_boom)
            self.assertFalse(res_err["updated"])
            self.assertFalse(paper_trade.snapshot(eng, "hajimi", "2026-12-25T10:07:00+08:00")["quotes_fresh"])

            # Valid fetch -> fresh for 12h, then expires and pauses trading
            payload = _tencent_line("sh510300", "沪深300ETF", 4.00, 3.92)
            res_ok = paper_trade.refresh_quotes(eng, "hajimi", now_iso="2026-12-25T10:10:00+08:00",
                                                fetcher=lambda _s: payload)
            self.assertTrue(res_ok["updated"])
            self.assertTrue(paper_trade.snapshot(eng, "hajimi", "2026-12-25T10:11:00+08:00")["quotes_fresh"])
            # 13 hours later -> stale -> buy blocked
            self.assertFalse(paper_trade.snapshot(eng, "hajimi", "2026-12-25T23:30:00+08:00")["quotes_fresh"])
            with self.assertRaises(ValueError):
                paper_trade.buy_stock(eng, "hajimi", "sh510300", 50, expected_price=4.0, now_iso="2026-12-25T23:30:00+08:00")

            # Failed refresh invalidates previous cached batch; ancient source timestamp rejected (Codex P1 #1)
            res_fail = paper_trade.refresh_quotes(eng, "hajimi", now_iso="2026-12-25T10:12:00+08:00", fetcher=_boom)
            self.assertFalse(res_fail["updated"])
            self.assertFalse(paper_trade.snapshot(eng, "hajimi", "2026-12-25T10:12:00+08:00")["quotes_fresh"])
            old_payload = _tencent_line("sh510300", "沪深300ETF", 4.00, 3.92, ts="20200101100000")
            self.assertEqual(paper_trade.parse_tencent_quotes(old_payload, fetched_at="2026-12-25T10:13:00+08:00"), {})

    def test_risk_caps_circuit_breaker_atomic_pnl_api_and_forget(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Balance 530 -> reserve 30 -> spendable 500 -> single buy cap 20% = 100, total exposure 35% = 175
            eng = _make_engine(tmp, balance=530.0, online=True)
            quotes1 = "\n".join([
                _tencent_line("sh000300", "沪深300指数", 4000.0, 3980.0),
                _tencent_line("sh510300", "沪深300ETF", 4.00, 4.00),
                _tencent_line("sh518880", "黄金ETF", 6.00, 6.00),
            ])
            paper_trade.refresh_quotes(eng, "hajimi", now_iso="2026-12-25T10:00:00+08:00", fetcher=lambda _s: quotes1)

            # Reference index cannot be traded; missing or 4-decimal mismatched expected_price rejected (Codex P1 #4)
            with self.assertRaises(ValueError):
                paper_trade.buy_stock(eng, "hajimi", "sh000300", 50, expected_price=4000.0, now_iso="2026-12-25T10:01:00+08:00")
            with self.assertRaises(ValueError):
                paper_trade.buy_stock(eng, "hajimi", "sh510300", 50, expected_price=4.004, now_iso="2026-12-25T10:01:00+08:00")
            with self.assertRaises(ValueError):
                paper_trade.buy_stock(eng, "hajimi", "sh510300", 50, now_iso="2026-12-25T10:01:00+08:00")

            # Single-buy > 20% (100) rejected
            with self.assertRaises(ValueError):
                paper_trade.buy_stock(eng, "hajimi", "sh510300", 120, expected_price=4.00, now_iso="2026-12-25T10:02:00+08:00")

            # Buy 100 of sh510300 with client_order_id -> repeat is idempotent (Codex P1 #3)
            o1 = paper_trade.buy_stock(eng, "hajimi", "sh510300", 100, expected_price=4.00, client_order_id="oid_1", now_iso="2026-12-25T10:03:00+08:00")
            o1_dup = paper_trade.buy_stock(eng, "hajimi", "sh510300", 100, expected_price=4.00, client_order_id="oid_1", now_iso="2026-12-25T10:03:05+08:00")
            self.assertEqual(o1["order_id"], o1_dup["order_id"])
            self.assertEqual(o1["shares"], 25.0)
            self.assertEqual(paper_trade.snapshot(eng, "hajimi", "2026-12-25T10:04:00+08:00")["wallet_balance"], 430.0)

            # Trying to buy 80 more would exceed 35% total exposure (100 + 80 > 175) -> rejected!
            with self.assertRaises(ValueError):
                paper_trade.buy_stock(eng, "hajimi", "sh518880", 80, expected_price=6.00, now_iso="2026-12-25T10:05:00+08:00")

            # Simulate sharp drop in sh510300 from 4.00 -> 2.00 (intraday PnL = -50, exceeds 8% limit = 40!)
            quotes_crash = "\n".join([
                _tencent_line("sh510300", "沪深300ETF", 2.00, 4.00),
                _tencent_line("sh518880", "黄金ETF", 6.00, 6.00),
            ])
            paper_trade.refresh_quotes(eng, "hajimi", now_iso="2026-12-25T10:10:00+08:00", fetcher=lambda _s: quotes_crash)
            snap_crash = paper_trade.snapshot(eng, "hajimi", "2026-12-25T10:11:00+08:00")
            self.assertTrue(snap_crash["risk"]["loss_locked"], "Daily loss circuit breaker must engage")
            # New buys are strictly BLOCKED when loss_locked (and latch lock for rest of the day!)
            with self.assertRaises(ValueError):
                paper_trade.buy_stock(eng, "hajimi", "sh518880", 20, expected_price=6.00, now_iso="2026-12-25T10:12:00+08:00")
            # Stop-loss sell (50%) MUST still be allowed!
            s1 = paper_trade.sell_stock(eng, "hajimi", "sh510300", sell_pct=50, expected_price=2.00, client_order_id="soid_1", now_iso="2026-12-25T10:13:00+08:00")
            self.assertEqual(s1["amount"], 25.0)
            self.assertEqual(s1["realized_pnl"], -25.0)
            self.assertEqual(paper_trade.snapshot(eng, "hajimi", "2026-12-25T10:14:00+08:00")["wallet_balance"], 455.0)

            # Intraday rebound does NOT unlock the day-latched circuit breaker (Codex P1 #2)!
            quotes_bounce = "\n".join([
                _tencent_line("sh510300", "沪深300ETF", 5.00, 4.00),
                _tencent_line("sh518880", "黄金ETF", 6.00, 6.00),
            ])
            paper_trade.refresh_quotes(eng, "hajimi", now_iso="2026-12-25T11:00:00+08:00", fetcher=lambda _s: quotes_bounce)
            self.assertTrue(paper_trade.snapshot(eng, "hajimi", "2026-12-25T11:01:00+08:00")["risk"]["loss_locked"])
            with self.assertRaises(ValueError):
                paper_trade.buy_stock(eng, "hajimi", "sh518880", 20, expected_price=6.00, now_iso="2026-12-25T11:02:00+08:00")

            # Verify saving wish earmark lowers spendable + HTTP API sell + ledger integrity + forget preserves holdings
            wish = takeout_market.add_wishlist_item(eng, "hajimi", name="羊毛大衣", kind="outfit", ref_price=200, now_iso="2026-12-25T11:05:00+08:00")
            takeout_market.set_saving_wish(eng, "hajimi", wish["item_id"], now_iso="2026-12-25T11:06:00+08:00")
            self.assertEqual(paper_trade.snapshot(eng, "hajimi", "2026-12-25T11:07:00+08:00")["saving_reserved"], 200.0)

            now = now_in_tz(eng.tz_name)
            quotes_up = "\n".join([
                _tencent_line("sh510300", "沪深300ETF", 4.40, 4.00, ts=now.strftime("%Y%m%d%H%M%S")),
                _tencent_line("sh518880", "黄金ETF", 6.00, 6.00, ts=now.strftime("%Y%m%d%H%M%S")),
            ])
            paper_trade.refresh_quotes(eng, "hajimi", now_iso=now.isoformat(), fetcher=lambda _s: quotes_up)
            res_sell = phone_api.handle(
                eng, "stocks", "POST", "/api/v2/pc/stocks",
                json.dumps({"character_id": "hajimi", "action": "sell",
                            "symbol": "sh510300", "sell_pct": 50, "expected_price": 4.40, "client_order_id": "soid_2"}).encode("utf-8"),
            )
            self.assertEqual(len(res_sell["positions"]), 1)
            self.assertGreater(res_sell["wallet_balance"], 455.0)
            with eng.storage._connect() as conn:
                ledger_rows = conn.execute(
                    "SELECT kind, amount FROM ledger_entries WHERE character_id='hajimi' AND kind IN ('stock_buy','stock_sell')"
                ).fetchall()
            self.assertEqual(len(ledger_rows), 3, "Exact 1 buy + 2 sell ledger entries")
            digital.device(eng, "hajimi", now, "forget")
            after = paper_trade.snapshot(eng, "hajimi", now.isoformat())
            self.assertEqual(after["orders"], [], "forget clears transient order history")
            self.assertEqual(len(after["positions"]), 1, "forget preserves active holdings")


if __name__ == "__main__":
    unittest.main()
