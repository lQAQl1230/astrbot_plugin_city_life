"""Tests for family game sharing (license-only) & WeGame-style online co-op lobby."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from astrbot_plugin_city_life.core import game_lobby, game_store
from astrbot_plugin_city_life.core.api import phone as phone_api
from astrbot_plugin_city_life.core.engine import CityLifeEngine
from astrbot_plugin_city_life.core.models import CharacterProfile


def _make_engine(tmp, cids=("hajimi",)):
    eng = CityLifeEngine(data_dir=Path(tmp), tz_name="Asia/Shanghai")
    for cid in cids:
        eng.storage.save_profile(CharacterProfile(character_id=cid, display_name=f"宠_{cid}", persona_summary="喜欢开黑"))
        with eng.storage._connect(immediate=True) as conn:
            eng.storage._ensure_wallet(conn, cid, "2026-12-25T10:00:00+08:00")
            conn.execute("UPDATE wallets SET balance=500 WHERE character_id=?", (cid,))
    return eng


class GameLobbyTests(unittest.TestCase):
    def test_family_sharing_isolation_exclusivity_expiry_and_no_relend(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = _make_engine(tmp, ("hajimi", "feiyu", "gpt"))
            game_store.buy_game(eng, "hajimi", "lantern_vale", now_iso="2026-12-25T10:05:00+08:00")
            owner_bal_before = game_store.snapshot(eng, "hajimi")["wallet_balance"]
            feiyu_bal_before = game_store.snapshot(eng, "feiyu")["wallet_balance"]

            # Builtin free game cannot be lent
            with self.assertRaises(ValueError):
                game_lobby.lend_game(eng, "hajimi", "garden", "feiyu", now_iso="2026-12-25T10:06:00+08:00")

            # Lend paid game to feiyu for 7 days
            sh = game_lobby.lend_game(eng, "hajimi", "lantern_vale", "feiyu", days=7, now_iso="2026-12-25T10:10:00+08:00")
            # Cannot double-lend to gpt while active with feiyu
            with self.assertRaises(ValueError):
                game_lobby.lend_game(eng, "hajimi", "lantern_vale", "gpt", days=7, now_iso="2026-12-25T10:11:00+08:00")
            # Borrower feiyu cannot re-lend to gpt
            with self.assertRaises(ValueError):
                game_lobby.lend_game(eng, "feiyu", "lantern_vale", "gpt", days=7, now_iso="2026-12-25T10:12:00+08:00")

            # Borrower plays with isolated save + banter; owner's save, ownership & wallets untouched!
            play = game_lobby.play_borrowed(
                eng, "feiyu", sh["share_id"], minutes=40, banter="帮哈基米把第三关打通啦！",
                now_iso="2026-12-25T10:30:00+08:00",
            )
            self.assertEqual(play["save"]["playtime_min"], 40)
            self.assertEqual(game_store.snapshot(eng, "hajimi")["wallet_balance"], owner_bal_before)
            self.assertEqual(game_store.snapshot(eng, "feiyu")["wallet_balance"], feiyu_bal_before)
            owner_lib = {g["game_id"]: g for g in game_store.snapshot(eng, "hajimi")["library"]}
            feiyu_lib = {g["game_id"]: g for g in game_store.snapshot(eng, "feiyu")["library"]}
            self.assertEqual(owner_lib["lantern_vale"]["playtime_min"], 0, "Borrower must NEVER mutate owner save")
            self.assertNotIn("lantern_vale", feiyu_lib, "Borrowing must NEVER grant store ownership")

            # Third party gpt cannot revoke share
            with self.assertRaises(ValueError):
                game_lobby.return_share(eng, "gpt", sh["share_id"], now_iso="2026-12-25T11:00:00+08:00")

            # After 8 days share expires automatically
            with self.assertRaises(ValueError):
                game_lobby.play_borrowed(eng, "feiyu", sh["share_id"], minutes=20, now_iso="2027-01-02T12:00:00+08:00")
            # Return before expiry works cleanly
            self.assertTrue(game_lobby.return_share(eng, "feiyu", sh["share_id"], now_iso="2026-12-25T11:10:00+08:00"))
            self.assertEqual(game_lobby.snapshot(eng, "hajimi", "2026-12-25T11:11:00+08:00")["outgoing_shares"], [])

    def test_online_lobby_single_pet_npc_multi_pet_squad_api_and_forget(self):
        # Single-pet mode: sharing hidden, online lobby playable with clearly labeled local NPCs
        with tempfile.TemporaryDirectory() as tmp1:
            solo = _make_engine(tmp1, ("hajimi",))
            st = game_lobby.snapshot(solo, "hajimi", "2026-12-25T10:00:00+08:00")
            self.assertFalse(st["has_roommates"])
            self.assertEqual(st["outgoing_shares"], [])
            self.assertEqual(st["incoming_shares"], [])
            res = game_lobby.play_match(solo, "hajimi", "star_rift", now_iso="2026-12-25T10:05:00+08:00")
            self.assertTrue(res["match"]["npc_fill"])
            self.assertTrue(all(t["is_npc"] and "本地NPC" in t["name"] for t in res["match"]["teammates"]))
            self.assertEqual(game_store.snapshot(solo, "hajimi")["wallet_balance"], 500.0)

        # Multi-pet mode via HTTP API + invite consent + no-reinstall + real digital.forget cleanup
        with tempfile.TemporaryDirectory() as tmp2:
            from astrbot_plugin_city_life.core import digital
            from astrbot_plugin_city_life.core.models import now_in_tz
            eng = _make_engine(tmp2, ("hajimi", "feiyu"))
            game_store.buy_game(eng, "hajimi", "clockwork_bay", now_iso="2026-12-25T10:00:00+08:00")
            # Uninstall mist_survival on feiyu to verify squad match NEVER silently reinstalls it
            game_lobby.toggle_install(eng, "feiyu", "mist_survival")
            self.assertNotIn("mist_survival", game_lobby.snapshot(eng, "feiyu")["installed"])

            # Direct squad play without invite acceptance must be rejected (Codex P1 #2)
            with self.assertRaises(ValueError):
                game_lobby.play_match(eng, "hajimi", "mist_survival", squad_cids=["feiyu"], now_iso="2026-12-25T10:02:00+08:00")

            # Send invite -> feiyu accepts -> confirmed squad match succeeds with distinct per-member role/score
            inv = phone_api.handle(
                eng, "lobby", "POST", "/api/v2/pc/lobby",
                json.dumps({"character_id": "hajimi", "action": "send_invite",
                            "game_id": "mist_survival", "to_cid": "feiyu"}).encode("utf-8"),
            )["result"]
            phone_api.handle(
                eng, "lobby", "POST", "/api/v2/pc/lobby",
                json.dumps({"character_id": "feiyu", "action": "respond_invite",
                            "invite_id": inv["invite_id"], "accept": True}).encode("utf-8"),
            )
            res1 = phone_api.handle(
                eng, "lobby", "POST", "/api/v2/pc/lobby",
                json.dumps({"character_id": "hajimi", "action": "play_match",
                            "game_id": "mist_survival", "squad_cids": ["feiyu"]}).encode("utf-8"),
            )
            host_match = res1["result"]["match"]
            self.assertFalse(host_match["npc_fill"])
            self.assertEqual(host_match["teammates"][0]["id"], "feiyu")
            feiyu_snap = game_lobby.snapshot(eng, "feiyu", "2026-12-25T10:10:00+08:00")
            self.assertEqual(len(feiyu_snap["match_history"]), 1, "Roommate receives co-op battle report")
            self.assertNotIn("mist_survival", feiyu_snap["installed"], "Squad match must NEVER reinstall roommate games")
            self.assertNotEqual(feiyu_snap["match_history"][0]["role"], host_match["role"], "Roommate gets own role")

            # Lend via HTTP API, then real digital.device(forget) on borrower feiyu revokes incoming share cleanly!
            res2 = phone_api.handle(
                eng, "lobby", "POST", "/api/v2/pc/lobby",
                json.dumps({"character_id": "hajimi", "action": "lend_game",
                            "game_id": "clockwork_bay", "to_cid": "feiyu", "days": 5}).encode("utf-8"),
            )
            self.assertEqual(len(res2["outgoing_shares"]), 1)
            now = now_in_tz(eng.tz_name)
            digital.device(eng, "feiyu", now, "forget")
            self.assertEqual(game_lobby.snapshot(eng, "hajimi")["outgoing_shares"], [])
            self.assertEqual(game_lobby.snapshot(eng, "feiyu")["match_history"], [])
            # Re-lend & run real digital.device(forget) on owner hajimi -> revokes share, preserves paid ownership!
            game_lobby.lend_game(eng, "hajimi", "clockwork_bay", "feiyu", days=5, now_iso=now.isoformat())
            digital.device(eng, "hajimi", now, "forget")
            self.assertEqual(game_lobby.snapshot(eng, "feiyu")["incoming_shares"], [])
            self.assertTrue(any(g["game_id"] == "clockwork_bay" for g in game_store.snapshot(eng, "hajimi")["library"]))

            # MAX_SHARES full cap rejects new loan instead of silently evicting active loan (Codex P2 #1)
            with eng.storage._connect(immediate=True) as conn:
                full = [{"share_id": f"s{i}", "owner_cid": "hajimi", "borrower_cid": "feiyu",
                         "game_id": f"g{i}", "title": f"G{i}", "genre": "单机",
                         "created_at": now.isoformat(), "expires_at": "2099-01-01T00:00:00+08:00"}
                        for i in range(game_lobby.MAX_SHARES)]
                game_lobby._write_json(conn, game_lobby.SHARES_KEY, full)
            with self.assertRaises(ValueError):
                game_lobby.lend_game(eng, "hajimi", "clockwork_bay", "feiyu", days=5, now_iso=now.isoformat())


if __name__ == "__main__":
    unittest.main()
