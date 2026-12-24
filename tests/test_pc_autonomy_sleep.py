"""Tests for explicit nighttime/nap sleep state & Virtual PC 2.0 autonomous activities."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from astrbot_plugin_city_life.core import (
    digital,
    game_lobby,
    game_store,
    paper_trade,
    pc_autonomy,
)
from astrbot_plugin_city_life.core.api import phone as phone_api
from astrbot_plugin_city_life.core.engine import CityLifeEngine
from astrbot_plugin_city_life.core.models import CharacterProfile, DailyPlan, PlanBlock

TZ = ZoneInfo("Asia/Shanghai")


def _tencent_line(sym, name, price, prev_close, ts="20261225140000"):
    fields = ["1", name, sym[2:], f"{price:.3f}", f"{prev_close:.3f}"] + ["0"] * 25 + [ts, "0", "0", "0"]
    return f'v_{sym}="' + "~".join(fields) + '";'


def _make_engine(tmp, cids=("hajimi",), balance=600.0, online=False):
    eng = CityLifeEngine(data_dir=Path(tmp), tz_name="Asia/Shanghai")
    for cid in cids:
        eng.storage.save_profile(CharacterProfile(
            character_id=cid, display_name=f"宠_{cid}", persona_summary="喜欢种田和音乐的温柔伙伴",
            wake_hour=7, sleep_hour=23,
        ))
        with eng.storage._connect(immediate=True) as conn:
            eng.storage._ensure_wallet(conn, cid, "2026-12-25T10:00:00+08:00")
            conn.execute("UPDATE wallets SET balance=? WHERE character_id=?", (balance, cid))
            conn.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                (f"digital:v1:{cid}", json.dumps({"enabled": True, "online": online})),
            )
    return eng


class SleepAndPcAutonomyTests(unittest.TestCase):
    def test_sleep_state_night_nap_awake_and_blocks_autonomy(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, ("hajimi",))
            night_0037 = datetime(2026, 12, 25, 0, 37, tzinfo=TZ)
            night_2340 = datetime(2026, 12, 25, 23, 40, tzinfo=TZ)
            day_1400 = datetime(2026, 12, 25, 14, 0, tzinfo=TZ)

            st_late = eng.get_sleep_state("hajimi", now=night_0037)
            self.assertTrue(st_late["is_sleeping"])
            self.assertEqual(st_late["phase"], "night_sleep")
            self.assertEqual(st_late["label"], "正在睡觉")
            self.assertIn("07:00", st_late["detail"])

            self.assertTrue(eng.is_character_sleeping("hajimi", now=night_2340))
            self.assertFalse(eng.is_character_sleeping("hajimi", now=day_1400))

            # LLM context note at 00:37 MUST report sleeping, NOT "在家中自由活动"
            note = eng.build_silent_context_note("hajimi", now=night_0037)
            self.assertIn("正在睡觉", note)
            self.assertNotIn("在家中自由活动", note)

            # PC autonomy strictly paused while sleeping
            res_sleep = pc_autonomy.run_now(eng, "hajimi", "store_play", now_iso=night_0037.isoformat())
            self.assertFalse(res_sleep["acted"])
            self.assertIn("睡觉", res_sleep["reason"])

            # Daytime nap block is recognized as phase="nap" with nap's own end_at as wake_at (Codex P2 #1)
            nap_blk = PlanBlock(
                block_id="nap1", start_at="2026-12-25T13:00:00+08:00", end_at="2026-12-25T14:30:00+08:00",
                poi_id="home", poi_name="合租小屋", activity="在卧室午休补觉", mood="慵懒",
                is_indoor=True, block_kind="leisure",
            )
            eng.storage.save_plan(DailyPlan(date="2026-12-25", character_id="hajimi", weather_summary="晴", blocks=[nap_blk]))
            st_nap = eng.get_sleep_state("hajimi", now=day_1400)
            self.assertTrue(st_nap["is_sleeping"])
            self.assertEqual(st_nap["phase"], "nap")
            self.assertEqual(st_nap["label"], "正在午休")
            self.assertEqual(st_nap["wake_at"], "14:30")

            # Sleeping also blocks digital.window (both phone & PC autonomy)
            eng.daily_enabled = True
            eng.social_autonomy_enabled = True
            blk, reason = digital.window(eng, "hajimi", night_0037)
            self.assertIsNone(blk)
            self.assertIn("睡觉", reason)

    def test_pc_autonomy_store_lobby_stocks_caps_and_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, ("hajimi", "feiyu"), balance=600.0, online=True)
            day_iso = "2026-12-25T14:00:00+08:00"

            # Default flags: store_buy_auto=False & stocks_auto=False
            st0 = phone_api.handle(eng, "pc_autonomy", "GET", "/api/v2/pc/autonomy?character_id=hajimi", b"")
            self.assertTrue(st0["store_play_auto"])
            self.assertTrue(st0["store_browse_auto"])
            self.assertFalse(st0["store_buy_auto"])
            self.assertTrue(st0["lobby_auto"])
            self.assertFalse(st0["stocks_auto"])

            # 1. Autonomous store browse -> adds wishlist, zero spending
            r_browse = pc_autonomy.run_now(eng, "hajimi", "store_browse", now_iso=day_iso)
            self.assertTrue(r_browse["acted"])
            self.assertEqual(game_store.snapshot(eng, "hajimi", day_iso)["wallet_balance"], 600.0)
            self.assertEqual(len(game_store.snapshot(eng, "hajimi", day_iso)["wishlist"]), 1)
            # Second call same day hits daily cap
            self.assertFalse(pc_autonomy.run_now(eng, "hajimi", "store_browse", now_iso=day_iso)["acted"])

            # 2. store_buy blocked until opt-in enabled via API
            self.assertFalse(pc_autonomy.run_now(eng, "hajimi", "store_buy", now_iso=day_iso)["acted"])
            phone_api.handle(
                eng, "pc_autonomy", "POST", "/api/v2/pc/autonomy",
                json.dumps({"character_id": "hajimi", "action": "update", "store_buy_auto": True, "stocks_auto": True}).encode("utf-8"),
            )
            r_buy = pc_autonomy.run_now(eng, "hajimi", "store_buy", now_iso=day_iso)
            self.assertTrue(r_buy["acted"])
            self.assertLess(game_store.snapshot(eng, "hajimi", day_iso)["wallet_balance"], 600.0)

            # 3. store_play plays owned game & advances progress
            r_play = pc_autonomy.run_now(eng, "hajimi", "store_play", now_iso=day_iso)
            self.assertTrue(r_play["acted"])
            self.assertEqual(len(game_store.snapshot(eng, "hajimi", day_iso)["recent_sessions"]), 1)

            # 4. lobby_auto accepts pending roommate invite & launches confirmed squad match!
            game_lobby.send_invite(eng, "feiyu", "star_rift", "hajimi", now_iso="2026-12-25T13:50:00+08:00")
            r_lobby = pc_autonomy.run_now(eng, "hajimi", "lobby", now_iso=day_iso)
            self.assertTrue(r_lobby["acted"])
            self.assertEqual(r_lobby["sub"], "squad_match")
            self.assertEqual(len(game_lobby.snapshot(eng, "feiyu", day_iso)["match_history"]), 1)

            # 5. stocks_auto with fresh public quotes buys small ETF within caps, then takes profit next day
            q_day1 = _tencent_line("sh510300", "沪深300ETF", 4.00, 3.96, ts="20261225140000")
            r_stk1 = pc_autonomy.run_now(eng, "hajimi", "stocks", now_iso=day_iso, fetcher=lambda _s: q_day1)
            self.assertTrue(r_stk1["acted"])
            self.assertEqual(r_stk1["sub"], "buy")
            self.assertEqual(len(paper_trade.snapshot(eng, "hajimi", day_iso)["positions"]), 1)
            self.assertIn("今日电脑动态", pc_autonomy.prompt_summary(eng, "hajimi", "2026-12-25"))

            # Next day +12% jump -> stocks_auto automatically takes profit (50% sell)
            day2_iso = "2026-12-26T14:00:00+08:00"
            q_day2 = _tencent_line("sh510300", "沪深300ETF", 4.48, 4.00, ts="20261226140000")
            r_stk2 = pc_autonomy.run_now(eng, "hajimi", "stocks", now_iso=day2_iso, fetcher=lambda _s: q_day2)
            self.assertTrue(r_stk2["acted"])
            self.assertEqual(r_stk2["sub"], "take_profit")

            # Codex P1 #2: Revoking stocks_auto mid-flight during quote fetch cancels execution!
            day3_iso = "2026-12-27T14:00:00+08:00"
            q_day3 = _tencent_line("sh510300", "沪深300ETF", 4.60, 4.48, ts="20261227140000")

            def _revoke_during_fetch(_syms):
                with eng.storage._connect(immediate=True) as db:
                    pc_autonomy.update_settings(db, "hajimi", stocks_auto=False)
                return q_day3

            r_revoked = pc_autonomy.run_now(eng, "hajimi", "stocks", now_iso=day3_iso, fetcher=_revoke_during_fetch)
            self.assertFalse(r_revoked["acted"])
            self.assertIn("变更", r_revoked["reason"])

            # Disabled digital device strictly blocks manual run_now
            with eng.storage._connect(immediate=True) as db:
                db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                           ("digital:v1:hajimi", json.dumps({"enabled": False, "online": False})))
            r_off = pc_autonomy.run_now(eng, "hajimi", "store_play", now_iso=day3_iso)
            self.assertFalse(r_off["acted"])
            self.assertIn("关闭", r_off["reason"])

    def test_v500_emotion_hooks_and_top_level_is_sleeping(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, ("hajimi",), balance=600.0, online=True)
            emitted = []
            eng.emit_life_emotion = lambda cid, et, reason, deltas, **kw: (emitted.append((cid, et, kw.get("life_tag"), deltas)), True)[1]

            game_store.buy_game(eng, "hajimi", "cat_cafe_tycoon", now_iso="2026-12-25T14:00:00+08:00")
            game_lobby.play_match(eng, "hajimi", "star_rift", now_iso="2026-12-25T14:05:00+08:00")
            q1 = _tencent_line("sh510300", "沪深300ETF", 4.00, 3.96, ts="20261225140000")
            paper_trade.refresh_quotes(eng, "hajimi", now_iso="2026-12-25T14:10:00+08:00", fetcher=lambda _s: q1)
            paper_trade.buy_stock(eng, "hajimi", "sh510300", 50, expected_price=4.00, now_iso="2026-12-25T14:11:00+08:00")
            paper_trade.sell_stock(eng, "hajimi", "sh510300", sell_pct=100, expected_price=4.00, now_iso="2026-12-25T14:12:00+08:00")
            tags = [row[2] for row in emitted]
            self.assertIn("coop_game", tags)
            self.assertIn("paper_market", tags)
            self.assertEqual(tags.count("paper_market"), 1, "Only realized sell emits paper_market emotion")
            pm_deltas = [row[3] for row in emitted if row[2] == "paper_market"][0]
            self.assertTrue(all(d["axis"] not in ("hurt", "anger") and d["tier"] == "low" for d in pm_deltas))

    def test_shared_home_syncs_sleeping_bedrooms_even_without_today_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, ("hajimi", "dafeiyu", "gpt", "mang"))
            from astrbot_plugin_city_life.core.home_service import HomeService

            hs = HomeService(eng)
            hs.set_member_zone("dafeiyu", scope="public", zone_id="living_room", activity="在家窝着摸鱼", door_state="open")
            hs.set_member_zone("mang", scope="public", zone_id="balcony", activity="回来整理桌面", door_state="open")
            with eng.storage._connect(immediate=True) as conn:
                conn.execute("UPDATE home_zone_states SET updated_at='2026-12-24T22:00:00+08:00'")
                conn.execute("DELETE FROM meta WHERE key LIKE 'home_manual:%'")

            night_0145 = datetime(2026, 12, 25, 1, 45, tzinfo=TZ)
            hs.sync_live_household(now_dt=night_0145)
            with eng.storage._connect() as db:
                states, _ = hs._house(db)
            for cid in ("hajimi", "dafeiyu", "gpt", "mang"):
                st = states[cid]
                self.assertTrue(st["is_home"])
                self.assertEqual(st["scope"], "private")
                self.assertEqual(st["zone_id"], f"bedroom:{cid}")
                self.assertEqual(st["door_state"], "sleeping")
                self.assertIn("熟睡", st["activity"])


if __name__ == "__main__":
    unittest.main()
