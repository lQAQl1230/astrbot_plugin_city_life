"""Offline Kingdom integration tests. All input, capture and speech are simulated."""
import asyncio
import base64
import threading
import gzip
import json
import os
import tempfile
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from core import model_routes, real_game as game, real_game_kingdom as kg, voice_stt as stt
from core.desktop_couse import win_actions as win
from core.storage import CityLifeStorage
from tests.test_real_game import GatewayTests


def frame(r, g, b):
    return bytearray([b, g, r, 255]) * (kg.W * kg.H)


def paint(image, x, y, width, height):
    for row in range(y, y + height):
        i = 4 * (row * kg.W + x)
        image[i:i + width * 4] = bytes([30, 180, 231, 255]) * width


class KingdomTests(GatewayTests):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CITYLIFE_DISABLE_LOCAL_AUDIO="1",
                                     CITYLIFE_DISABLE_REAL_INPUT="1"))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "global-v35"
        self.engine = SimpleNamespace(data_dir=self.root)
        self.window = dict(hwnd=123, foreground=True, iconic=False, width=1280, height=720)
        self.enterContext(patch.object(kg, "_window", return_value=self.window))
        self.enterContext(patch.object(kg, "find_exe", return_value=self.root / "test.exe"))
        self.enterContext(patch.object(game, "_game_running", return_value=False))
        self.enterContext(patch.object(game, "_coopanion_online", return_value={}))
        self.enterContext(patch.object(game, "mod_status", return_value={"installed": False}))
        self.enterContext(patch.object(win, "_send_inputs", side_effect=AssertionError("real input"), create=True))
        self.save = dict(land=2, day=8, castle_x=0, p1=dict(x=-3), p2=dict(x=3),
                         portals=dict(left=[-60, -40], right=[40, 60]), mtime=12)
        self.config = dict(match_mode="human_vs_pet", speech_mode="normal", voice_enabled=False,
                           dealer_cid="gpt", player_cid="dafeiyu")

    def session(self):
        s = kg.Session(self.engine, self.config.copy(), self.save)
        s.reason = ""
        s.keyboard = kg.Keyboard(Mock())
        return s

    def test_snapshot_read_only(self):
        data = dict(currentIsland=2, currentDay=8, lands={"2": dict(
            castle={"position": [0, 1]}, bounds=dict(left=-72, right=70),
            players=[dict(x=-3, coins=2), dict(pos=dict(x=3), wallet=dict(amount=4), hasCrown=True)],
            gates=[60, -40, dict(x=-60), 40], walls=[-20, -12, 14, 19], vagrantCamps=[29, -27])})
        raw = gzip.compress(json.dumps(dict(gameData=data)).encode())
        self.path.write_bytes(raw)
        stamp = self.path.stat().st_mtime_ns
        snap = kg.read_save_snapshot(self.path)
        self.assertEqual((snap["land"], snap["day"], snap["castle_x"]), (2, 8, 0))
        self.assertEqual(snap["edges"], dict(min=-72, max=70))
        self.assertEqual(snap["p1"], dict(x=-3, coins=2, crown=None))
        self.assertEqual(snap["p2"], dict(x=3, coins=4, crown=True))
        self.assertEqual(snap["portals"], self.save["portals"])
        self.assertEqual(snap["walls"], dict(left=-20, right=19))
        self.assertEqual(snap["camps"], [-27, 29])
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), (raw, stamp))

    def test_bad_and_partial_save(self):
        self.assertIsNone(kg.read_save_snapshot(self.path)["mtime"])
        for raw in (b"broken", gzip.compress(b"{"), gzip.compress(b'{"day":4}')):
            self.path.write_bytes(raw)
            snap = kg.read_save_snapshot(self.path)
            self.assertIsNone(snap["p2"]["x"])
            self.assertEqual(snap["portals"], dict(left=[], right=[]))
            self.assertEqual(self.path.read_bytes(), raw)
        self.assertEqual(snap["day"], 4)

    def test_vision(self):
        black = frame(0, 0, 0)
        self.assertTrue(kg.analyze_frame(black)["black"])
        for sky, rgb in (("day", (115, 118, 116)), ("day", (72, 72, 72)), ("day", (104, 150, 180)), ("dusk", (151, 105, 82)),
                         ("night", (32, 40, 62)), ("blood_moon", (175, 43, 38))):
            image = frame(*rgb)
            v = kg.analyze_frame(image, black)
            self.assertEqual(v["sky"], sky)
            self.assertFalse(v["black"] or v["paused"] or v["has_coins"])
            self.assertEqual(v["delta"], rgb[1])
        self.assertEqual((kg.W, kg.H), (640, 180))
        with self.assertRaises(ValueError):
            kg.analyze_frame(image[:-4])
        paint(image, int(.8*kg.W), int(.8*kg.H), 16, 12)
        self.assertTrue(kg.analyze_frame(image)["has_coins"])
        self.assertFalse(kg.analyze_frame(image)["coin_prompt"])
        x, y = kg.W//2, int(.35*kg.H)
        for dx, dy, w, h in [(1,0,4,1), (1,5,4,1), (0,1,1,4), (5,1,1,4)]:
            paint(image, x+dx, y+dy, w, h)
        self.assertTrue(kg.analyze_frame(image)["coin_prompt"])
        paint(image, x, y, 6, 6)
        self.assertFalse(kg.analyze_frame(image)["coin_prompt"])
        paint(image, 8, 40, 112, 5)
        self.assertTrue(kg.analyze_frame(image)["paused"])
        self.assertEqual(kg.analyze_frame(image, image)["delta"], 0)

    def test_render_pair_and_resize(self):
        user, gdi = Mock(spec=["PrintWindow"]), Mock()
        gdi.CreateCompatibleDC.side_effect = [101, 102, 103]
        gdi.SelectObject.return_value = 42
        def dib(dc, header, usage, ptr, *args):
            ptr._obj.value = 123
            return 1000 + dc.value
        gdi.CreateDIBSection.side_effect = dib
        with patch.object(kg.c, "WinDLL", create=True, side_effect=[user, gdi]), \
                patch.object(kg.c, "string_at", side_effect=[b"top", b"bottom", b"a", b"b"]):
            cap = kg.Capture()
            try:
                self.assertEqual(cap.capture_pair(self.window), (b"top", b"bottom"))
                user.PrintWindow.assert_called_once()
                hwnd, dc, flags = user.PrintWindow.call_args.args
                self.assertEqual((hwnd.value, dc.value, flags), (123, 102, 3))
                gdi.SetStretchBltMode.assert_called_once_with(cap.dc, 4)
                gdi.SetBrushOrgEx.assert_called_once_with(cap.dc, 0, 0, None)
                self.assertEqual([x.args[7] for x in gdi.StretchBlt.call_args_list], [0, 360])
                cap(self.window)
                self.assertEqual(gdi.CreateDIBSection.call_count, 2)
                cap(dict(self.window, width=1440))
                self.assertEqual(gdi.CreateDIBSection.call_count, 3)
                user.PrintWindow.return_value = 0
                with self.assertRaises(OSError):
                    cap(dict(self.window, width=1440))
            finally:
                cap.close()
            self.assertEqual(gdi.DeleteDC.call_count, 3)
            self.assertEqual(gdi.DeleteObject.call_count, 3)

    def test_seats_and_key_permissions(self):
        for screen in ("top", "bottom"):
            for layout in ("arrows", "wasd"):
                seat = screen + "_" + layout
                game._configure(self.config, dict(kingdom_seat=seat))
                s = kg.Session(self.engine, self.config, self.save)
                self.assertEqual(s.state()["screen"], screen)
                self.assertEqual(s.save_seat, "p1" if screen == "top" else "p2")
                self.assertEqual(s.keyboard.allowed, set(kg.P2 if layout == "arrows" else kg.P1))
                self.assertEqual(s.keyboard.allowed, set(s.trackers[0].keys) | {s.tap_up, s.tap_down})
                with self.assertRaises(ValueError):
                    s.keyboard.set_keys({"a" if layout == "arrows" else "left"})
        with self.assertRaises(ValueError):
            game._configure(self.config, dict(kingdom_seat="top_bad"))

    def test_auto_screen_requires_two_clean_votes(self):
        s = kg.Session(self.engine, dict(self.config, kingdom_seat="bottom_arrows"), self.save)
        s.reason = ""
        s.keyboard = kg.Keyboard(Mock(), pet_seat="bottom_arrows")
        self.assertEqual(s.pet_seat, "bottom_arrows")
        s.keyboard.set_keys({"right"})
        a, b = frame(110, 110, 110), frame(150, 150, 150)
        s.check_screen(1, (a, a))
        s.check_screen(1.5, (b, a), partner_at=1.4)
        self.assertEqual(s.votes, 0)
        s.check_screen(2, (a, a))
        s.check_screen(2.4, (b, a))
        self.assertEqual(s.votes, 0)
        s.check_screen(2.5, (b, a))
        self.assertEqual(s.half_slot, "bottom")
        s.plan_steps.append(("pay_coins", 1))
        s.check_screen(3, (a, a))
        self.assertEqual((s.pet_seat, s.screen_name, s.save_seat), ("top_arrows", "上屏", "p1"))
        self.assertEqual(s.trackers[0].keys, ("left", "right", "rshift"))
        self.assertEqual(s.trackers[0].position.x, -3)
        self.assertFalse(s.plan_steps or s.keyboard.held_keys)
        self.assertEqual(s.chat[-1]["text"], "我刚确认自己在上屏啦。")

    def test_pay_after_stop(self):
        self.assertEqual(kg.parse_fast_command("pay_coins"), {"action": "pay_coins"})
        steps = kg._decision('{"plan":[{"action":"pay_coins","sec":0},{"action":"pay_coins","sec":9}]}')[1]
        self.assertEqual(steps, [("pay_coins", .4)])
        self.assertEqual(kg._decision('{"step":{"action":"pay_coins","sec":9}}')[1], [("pay_coins", 2.2)])
        for seat, move, coin in (("bottom_hjk", "h", "j"), ("bottom_arrows", "left", "down"), ("top_wasd", "a", "s")):
            s = kg.Session(self.engine, dict(self.config, kingdom_seat=seat), self.save)
            s.reason = ""
            s.keyboard.send = Mock()
            s.keyboard.set_keys({move})
            s.plan_steps.append(("pay_coins", 1.2))
            for now, held in [(1, set()), (1.119, set()), (1.12, {coin}), (2.319, {coin}), (2.321, set())]:
                s.drive(now)
                self.assertEqual(s.keyboard.held_keys, held)
            self.assertEqual(s.keyboard.send.call_args_list,
                             [call(move, True), call(move, False), call(coin, True), call(coin, False)])

    def test_scan_flags(self):
        # Inspect exactly what would cross the OS boundary, even on non-Windows hosts.
        with patch.multiple(win, create=True, _INPUT=SimpleNamespace, INPUT_KEYBOARD=1,
                            _KEYBDINPUT=lambda *args: args, SELF_INJECT_TAG=123),                 patch.object(win, "_send_inputs", return_value=1) as send:
            for key, scan in dict(left=0x4B, right=0x4D, down=0x50, up=0x48, rshift=0x36,
                                  h=0x23, k=0x25, j=0x24, u=0x16).items():
                for down in (True, False):
                    kg._send(key, down)
                    flags = (9 if key in ("left", "right", "down", "up") else 8) | (0 if down else 2)
                    self.assertEqual(send.call_args.args[0][0].ki, (0, scan, flags, 0, 123))

    def test_key_ownership(self):
        send = Mock()
        keyboard = kg.Keyboard(send)
        for key in kg.P1:
            with self.assertRaises(ValueError):
                keyboard.set_keys({key})
        keyboard.set_keys({"h"})
        keyboard.set_keys({"h"})
        keyboard.release()
        keyboard.release()
        self.assertEqual(send.call_args_list, [call("h", True), call("h", False)])
        dual = kg.Keyboard(send, "pet_vs_pet")
        dual.set_keys({"a", "k"})
        self.assertEqual(dual.held_keys, {"a", "k"})
        dual.release()
        self.assertFalse(dual.held_keys)
        kg.Keyboard().set_keys({"h"})
        win._send_inputs.assert_not_called()

    def test_portal_brake_before_turn(self):
        for direction, inward in ((1, "left"), (-1, "right")):
            t = kg.Tracker(self.save)
            t.direction = direction
            t.position.x = direction * 26
            t.intent = "sprint_right" if direction > 0 else "sprint_left"
            self.assertEqual(t.plan(), (set(), True))
            self.assertEqual(t.intent, "retreat")
            self.assertEqual(t.plan(), ({inward}, False))
        t.integrate({"right", "rshift"}, .5)
        self.assertEqual(t.position.x, -22)
        self.assertEqual(t.plan(), (set(), False))
        self.assertEqual(t.intent, "hold")
        t = kg.Tracker(dict(castle_x=0, p2=dict(x=1)))
        t.intent = "patrol_right"
        self.assertEqual(t.plan(), (set(), False))
        t = kg.Tracker({})
        t.intent, t.burst_until = "patrol_right", 11
        self.assertEqual(t.plan(10), ({"right"}, False))
        self.assertEqual(t.plan(11), (set(), False))

    def test_fast_commands(self):
        for text, action in (("巡西", "patrol_left"), ("巡东", "patrol_right"), ("回防", "retreat"),
                             ("投一枚", "drop_coin"), ("左冲", "sprint_left"), ("右冲", "sprint_right"),
                             ("放技能", "mount_ability"), ("别向右", "hold"), ("左右", "hold")):
            for phrase in (text, action):
                started = time.perf_counter()
                result = kg.parse_fast_command(phrase)
                self.assertLess(time.perf_counter() - started, .05)
                self.assertEqual(result, {"action": action})
        self.assertIsNone(kg.parse_fast_command("你好"))

    def test_cooldown_and_priority(self):
        for mode, seconds in (("normal", 50), ("chatty", 18)):
            s = self.session()
            s.config["speech_mode"] = mode
            with patch.object(kg.time, "monotonic", return_value=100) as clock:
                s.say("停", "brake")
                clock.return_value += seconds - .1
                s.say("暂停", "pause")
                self.assertEqual(len(s.chat), 1)
                clock.return_value = 100 + seconds
                s.say("暂停", "pause")
                self.assertEqual(len(s.chat), 2)
                s.receive("回城", "voice")
                self.assertEqual(s.chat[-1]["event"], "reply")
                for sky in ("dusk", "blood_moon", "blood_moon"):
                    s.observe(dict(black=False, paused=False, sky=sky))
                self.assertEqual(sum("血月" in m["text"] for m in s.chat), 1)
                self.assertEqual(s.trackers[0].intent, "retreat")

    def test_simulated_capture_brakes(self):
        s = self.session()
        s.keyboard.set_keys({"k"})
        physical = Mock(side_effect=["", "esc"])
        physical.user.GetForegroundWindow.return_value = self.window["hwnd"]
        capture = Mock(return_value=frame(0, 0, 0))
        with patch.object(kg, "_disabled", return_value=False):
            s.loop(capture, physical)
        capture.assert_called_once_with(self.window, "bottom")
        bottom_kb = kg.Keyboard(Mock(), pet_seat="bottom_wasd")
        bottom_kb.set_keys({"d", "s"})
        self.assertEqual(bottom_kb.held_keys, {"d", "s"})
        with self.assertRaises(ValueError):
            bottom_kb.set_keys({"right"})
        self.assertEqual(s.reason, "black")
        self.assertFalse(s.keyboard.held_keys)
        s.keyboard.send.assert_called_with("k", False)

    def vision_session(self, answer):
        s = self.session()
        s.frame = frame(104, 150, 180)
        s.observe(kg.analyze_frame(s.frame))
        self.engine.cloud_models = Mock()
        self.engine.cloud_models.sync.return_value = answer
        self.enterContext(patch.object(kg, "bgra_to_jpeg_b64", return_value="jpeg"))
        self.enterContext(patch.object(game, "_character_profile", return_value="守护宝藏的龙娘"))
        return s

    def assign(self, s, focus="explore", **kw):
        s.strategy.install(kg._directive(dict(goal="看清前方", focus=focus, **kw)))

    def think(self, s, now):
        with s.lock:
            s.drive(now)
        s.brain.worker.join(2)
        self.assertFalse(s.brain.worker.is_alive())

    def strategy_tick(self, s, now):
        with s.lock:
            s.strategy.tick(now)
        s.strategy.worker.join(2)
        self.assertFalse(s.strategy.worker.is_alive())

    def test_strategy_to_vision_and_ledger(self):
        s = self.vision_session("")
        sync = self.engine.cloud_models.sync
        sync.side_effect = [
            '{"thought":"缺工匠","goal":"去工匠铺买锤","focus":"buy_hammer","avoid":["弓箭铺"],"max_spend":1}',
            '{"see":"锤子旗","step":{"action":"pay_coins","sec":0.4},"done":"buy_hammer","goal_done":true}',
            '{"goal":"去捡钱","focus":"collect_coins","max_spend":0}',
        ]
        self.strategy_tick(s, 100)
        self.assertEqual(s.strategy.next_at, 116)
        self.think(s, 101)
        strategy, hand = sync.call_args_list
        self.assertEqual(strategy.args[0], "video_vision")
        self.assertEqual(strategy.kwargs["images"], ["jpeg"])
        self.assertIn("守护宝藏的龙娘", strategy.kwargs["system"])
        self.assertEqual((strategy.kwargs["tokens"], strategy.kwargs["timeout"]), (260, 9))
        self.assertEqual(hand.args[0], "video_vision")
        self.assertTrue(hand.kwargs["no_thinking"])
        ctx = json.loads(hand.args[1])
        self.assertEqual(ctx["directive"]["goal"], "去工匠铺买锤")
        self.assertEqual(ctx["directive"]["avoid"], ["弓箭铺"])
        self.assertEqual(set(ctx), {"directive"})
        self.assertNotIn("缺工匠", hand.args[1])
        self.assertEqual(s.state()["ledger"]["hammers"], 0)
        s.vision.update(coin_prompt=True)
        s.drive(101.1)
        s.drive(101.3)
        action_id = s.pending_action["action_id"]
        self.assertEqual(s.budget()["spend"], 0)
        s.observe(dict(s.vision, coin_prompt=False))
        self.assertFalse(s.event_ledger)
        s.drive(101.8)
        s.verify()
        self.assertFalse(s.event_ledger)
        s.observe(s.vision.copy())
        s.verify()
        s.observe(s.vision.copy())
        self.assertIsNone(s.pending_action)
        self.assertEqual(len(s.event_ledger), 1)
        event = s.event_ledger[0]
        self.assertEqual((event.action_id, event.result["status"], event.result["cost"]),
                         (action_id, "confirmed", 1))
        self.assertTrue(s.state()["goal_completed"])
        self.assertEqual(s.state()["thought"], "缺工匠")
        self.assertEqual(s.state()["ledger"]["hammers"], 1)
        self.assertEqual(s.directive["spent_on_goal"], 1)
        self.assertLessEqual(s.strategy.next_at, 101)
        self.strategy_tick(s, 102)
        self.assertEqual(json.loads(sync.call_args.args[1])["ledger"]["recent_done"], ["买了锤"])
        self.assertEqual(s.state()["focus"], "collect_coins")
        self.assertFalse(s.allowed_steps([("pay_coins", 1), ("drop_coin", 1)]))

    def test_strategy_offline_balance_and_budget(self):
        s = self.vision_session("")
        self.engine.cloud_models.sync.side_effect = ValueError
        s.keyframe_due = False
        self.assign(s, "buy_bow", max_spend=2)
        for _ in range(2):
            s.begin("pay_coins", 1)
            s.resolve()
        self.strategy_tick(s, 100)
        self.assertEqual([c.args[0] for c in self.engine.cloud_models.sync.call_args_list],
                         ["leisure", "city_script", "watch_chat", "video_vision"])
        self.assertEqual(s.state()["focus"], "buy_hammer")
        self.assertEqual(s.state()["avoid"], ["弓箭铺"])
        s.begin("pay_coins", 1)
        s.resolve()
        self.assertEqual(s.ledger_snapshot()["hammers"], 1)
        self.assertFalse(s.allowed_steps([("pay_coins", 1)]))
        self.assertLessEqual(s.strategy.next_at, 100)
        s.brain.history.append("钱袋空了")
        self.strategy_tick(s, 101)
        self.assertEqual(s.state()["focus"], "collect_coins")
        s.vision["sky"] = "night"
        self.strategy_tick(s, 117)
        self.assertEqual(s.state()["focus"], "defend")

    def test_owner_replans_with_and_without_history(self):
        for cold in (False, True):
            s = self.vision_session("")
            sync = self.engine.cloud_models.sync
            answers = ['{"goal":"去买两把锤","focus":"buy_hammer","max_spend":2,"speech":"好，龙娘去找锤子旗！"}']
            s.keyframe_due = cold
            if not cold:
                s.brain.history.append("弓架满了")
            sync.side_effect = answers
            s.strategy.next_at = 999
            text = "别再买弓了去买两把锤"
            self.assertIsNone(s.receive(text, "voice"))
            self.strategy_tick(s, 101)
            self.assertEqual(sync.call_args.args[0], "video_vision" if cold else "leisure")
            self.assertEqual("images" in sync.call_args.kwargs, cold)
            ctx = json.loads(sync.call_args.args[1])
            self.assertEqual(ctx["owner_message"], text)
            self.assertEqual(ctx["history"], [] if cold else ["弓架满了"])
            self.assertEqual(s.state()["goal"], "去买两把锤")
            self.assertEqual([m["text"] for m in s.chat if m["role"] == "pet"], ["好，龙娘去找锤子旗！"])

    def test_slow_strategy_does_not_block_or_override_stop(self):
        s = self.vision_session("")
        entered, release = threading.Event(), threading.Event()

        def sync(role, prompt, *args, **kwargs):
            if '"directive":' in prompt and '"goal_id":' in prompt and '"ledger":' not in prompt:
                return '{"see":"草地","plan":[{"action":"walk_right","sec":1}]}'
            entered.set()
            release.wait(3)
            return '{"goal":"旧任务","focus":"explore","speech":"旧台词"}'

        self.engine.cloud_models.sync.side_effect = sync
        with s.lock:
            s.strategy.tick(100)
        try:
            self.assertTrue(entered.wait(1))
            worker = s.strategy.worker
            s.strategy.tick(120)
            self.assertIs(worker, s.strategy.worker)
            self.think(s, 100)
            s.drive(100.1)
            self.assertEqual(s.keyboard.held_keys, {"k"})
            s.receive("停下", "voice")
        finally:
            release.set()
            s.strategy.worker.join(2)
        self.assertFalse(s.keyboard.held_keys)
        self.assertNotEqual(s.state()["goal"], "旧任务")
        self.assertEqual(s.chat[-1]["text"], "好，我停下。")

    def test_visual_plan_timing(self):
        s = self.vision_session('结果 {"see":"东边有营地","speech":"看见营火啦","plan":'
                                '[{"action":"walk_right","sec":2.2},{"action":"drop_coin","count":2}]}。')
        self.assign(s)
        self.think(s, 100)
        self.assertEqual(s.state()["observation"], "东边有营地")
        self.assertFalse(s.chat)
        for i in range(11):
            s.drive(100 + i * .2)
            self.assertEqual(s.keyboard.held_keys, {"k"})
        for dt in (2.21, 2.37, 2.45, 2.74):
            s.drive(100 + dt)
            self.assertFalse(s.keyboard.held_keys)
        self.assertFalse(s.plan_steps)
        self.engine.cloud_models.sync.assert_called_once()
        s.observe(dict(s.vision, delta=2.0))
        self.think(s, 106)
        self.assertEqual(self.engine.cloud_models.sync.call_count, 2)
        self.assertFalse(any(m["event"] == "brake" for m in s.chat))

    def test_owner_vision_and_persona(self):
        s = self.vision_session('{"goal":"看营地","focus":"explore","speech":"我瞧见帐篷啦！"}')
        s.set_autonomous(False)
        s.drive(1)
        self.assertIsNone(s.brain.worker)
        s.keyframe_due = False
        for now, text in ((2, "你看到啥了？"), (14, "左边有没有游民")):
            self.assertIsNone(s.receive(text, "voice"))
            self.strategy_tick(s, now)
            self.assertEqual(s.chat[-1]["text"], "我瞧见帐篷啦！")
            args, kw = self.engine.cloud_models.sync.call_args
            self.assertEqual(args[0], "video_vision")
            self.assertTrue(kw.get("no_thinking"))
            self.assertEqual((kw["tokens"], kw["timeout"]), (260, 9))
            self.assertIn(text, args[1])
            self.assertIn("守护宝藏的龙娘", kw["system"])
            self.assertEqual(kw["images"], ["jpeg"])
        self.assertIsNone(s.brain.worker)

    def test_vision_speech_cooldown(self):
        for mode, interval in (("normal", 45), ("chatty", 15)):
            s = self.session()
            s.config["speech_mode"] = mode
            with patch.object(kg.time, "monotonic", return_value=100) as clock:
                s.say("营地", "vision")
                clock.return_value += interval - .1
                s.say("巡逻", "vision")
                s.say("在呢", "reply")
                clock.return_value = 100 + interval
                s.say("血月", "vision")
                self.assertEqual([m["text"] for m in s.chat], ["营地", "在呢", "血月"])

    def test_pending_command_after_focus(self):
        s = self.session()
        s.brake("focus")
        for _ in range(2):
            s.receive("往右走", "voice")
        self.assertEqual(sum(m["role"] == "pet" for m in s.chat), 1)
        self.assertEqual(s.pending_command[0], "patrol_right")
        s.observe(dict(black=False, paused=True))
        s.drive(time.monotonic())
        self.assertFalse(s.keyboard.held_keys)
        s.observe(dict(black=False, paused=False, sky="day"))
        s.drive(time.monotonic())
        self.assertIsNone(s.pending_command)
        self.assertEqual(s.keyboard.held_keys, {"k"})

    def test_moving_vision_survives_focus_loss(self):
        s = self.vision_session("")
        entered, release = threading.Event(), threading.Event()
        def slow(role, prompt, stopped, **kw):
            entered.set()
            release.wait(2)
            if not stopped():
                return '{"see":"城墙","speech":"我瞧见城墙啦","mission":"explore_west","plan":[{"action":"drop_coin"}]}'
        self.engine.cloud_models.sync.side_effect = slow
        self.assign(s)
        s.keyboard.set_keys({"k"})
        with s.lock:
            s.brain.tick(1, s.frame)
        self.assertTrue(entered.wait(1))
        self.assertEqual(s.keyboard.held_keys, {"k"})
        with s.lock:
            s.brake("focus")
        release.set()
        s.brain.worker.join(2)
        self.assertFalse(s.observation or s.brain.history or s.chat)
        self.assertFalse(s.plan_steps or s.keyboard.held_keys)
        self.assertEqual(s.mission, "patrol_kingdom")

    def test_wait_for_vision_without_blind_inputs(self):
        s = self.vision_session("")
        self.assign(s)
        release = threading.Event()
        self.engine.cloud_models.sync.side_effect = lambda *a, **k: release.wait(2) and '{"see":"草地"}'
        try:
            s.drive(1)
            s.vision.update(coin_prompt=True, has_coins=True, delta=.9)
            for now in (1.1, 2.41, 3.31):
                s.drive(now)
            s.keyboard.send.assert_not_called()
        finally:
            release.set()
            s.brain.worker.join(2)

    def test_missions_and_portal_turn(self):
        s = self.vision_session('{"mission":"explore_west","goal":"改写","see":"森林","step":{"action":"walk_left"}}')
        self.assign(s)
        self.think(s, 1)
        s.drive(1.1)
        self.assertEqual((s.mission, s.keyboard.held_keys), ("patrol_kingdom", {"h"}))
        self.assertEqual(s.directive["goal"], "看清前方")
        s.trackers[0].position.x = -29
        s.drive(1.2)
        self.assertFalse(s.keyboard.held_keys)
        s.drive(1.3)
        self.assertFalse(s.keyboard.held_keys)
        self.assertEqual(s.last_fail_reason, "BLOCKED")
        for text, mission in [("停步", "hold"), ("巡东", "explore_east"), ("回城", "retreat"),
                              ("继续巡逻", "patrol_kingdom")]:
            s.receive(text, "voice")
            self.assertEqual(s.state()["mission"], mission)

    def test_vision_interval_during_active_plan(self):
        s = self.vision_session('{"see":"林子"}')
        self.assign(s)
        s.save = dict(self.save, portals=dict(left=[-200], right=[200]))
        s.trackers[0] = kg.Tracker(s.save, "p2", keys=("h", "k", "rshift"))
        s.plan_steps.append(("walk_right", 4))
        s.drive(1)
        for t in (2.0, 3.0, 4.0, 4.69):
            s.last_tick = t - 0.1
            s.drive(t)
        self.assertIsNone(s.brain.worker)
        s.last_tick = 4.69
        s.drive(4.71)
        self.assertEqual(s.keyboard.held_keys, {"k"})
        s.last_tick = 5.05
        s.drive(5.1)
        self.assertFalse(s.keyboard.held_keys)
        self.engine.cloud_models.sync.assert_not_called()
        s.observe(dict(s.vision, delta=2.0))
        self.think(s, 5.92)
        self.engine.cloud_models.sync.assert_called_once()

    def test_hand_failure_releases_and_wakes_strategy(self):
        for code in ("TARGET_NOT_VISIBLE", "NO_PROGRESS", "BLOCKED"):
            with self.subTest(code=code):
                s = self.vision_session(json.dumps(dict(status="failed", fail_reason=code,
                                                       step=dict(action="pay_coins"))))
                self.assign(s)
                s.strategy.next_at = 999
                s.keyboard.set_keys({"k"})
                s.wake.clear()
                with s.lock:
                    s.brain.tick(10, s.frame)
                s.brain.worker.join(2)
                self.assertFalse(s.keyboard.held_keys or s.plan_steps)
                self.assertTrue(s.wake.is_set() and s.strategy.failed)
                self.assertEqual(s.strategy.next_at, 0)
                self.assertEqual(s.event_ledger[-1].result["reason"], code)
                self.assertEqual(s.state()["ledger"]["failed"], 1)
                self.strategy_tick(s, 11)
                ctx = json.loads(self.engine.cloud_models.sync.call_args.args[1])
                self.assertEqual(ctx["last_failure"], code)

    def test_payment_uncertain_freezes_and_no_double_count(self):
        s = self.session()
        self.assign(s, "buy_hammer", max_spend=1, avoid=["工匠铺"])
        self.assertFalse(s.allowed_steps([("pay_coins", 1)]))
        s.directive["avoid"] = []
        s.begin("pay_coins", .5)
        s.pending_action["released"] = s.frame_id
        s.observe(dict(black=False, paused=False, sky="day", delta=25))
        s.verify()
        self.assertEqual(len(s.event_ledger), 1)
        self.assertEqual(s.event_ledger[0].result["status"], "failed")
        self.assertEqual(s.reserved_spend, 1)
        self.assertEqual(s.directive["spent_on_goal"], 0)
        self.assertEqual(s.state()["ledger"]["hammers"], 0)
        self.assertFalse(s.allowed_steps([("pay_coins", 1)]))
        # Installing a fresh directive resets reserved_spend and allows pouch_appeared / gold_dropped verification.
        self.assign(s, "buy_hammer", max_spend=1)
        self.assertEqual(s.reserved_spend, 0)
        s.vision.update(has_coins=True, gold_ratio=0.016, coin_prompt=False)
        s.begin("pay_coins", .5)
        s.pending_action["released"] = s.frame_id
        s.observe(dict(black=False, paused=False, sky="day", has_coins=True, gold_ratio=0.011, coin_prompt=False, delta=2.0))
        self.assertEqual(s.event_ledger[-1].result["status"], "confirmed")
        self.assertEqual(s.state()["ledger"]["hammers"], 1)
        self.assertEqual(s.reserved_spend, 0)

    def test_night_allows_short_walk_and_blocks_sprint_only_blood_moon_blocks_all(self):
        s = self.vision_session('{"see":"城墙","step":{"action":"walk_right","sec":3.0}}')
        self.assign(s, "defend")
        s.observe(dict(black=False, paused=False, sky="night", delta=2.0))
        self.assertFalse(s.danger)
        self.assertTrue(s.night_warned)
        self.think(s, 10)
        self.assertEqual(list(s.plan_steps), [("walk_right", 1.5)])
        s.plan_steps.clear()
        self.engine.cloud_models.sync.return_value = '{"see":"城外","step":{"action":"sprint_right","sec":2.0}}'
        self.think(s, 15)
        self.assertEqual(s.last_fail_reason, "BLOCKED")
        s.observe(dict(black=False, paused=False, sky="blood_moon", delta=2.0))
        self.assertTrue(s.danger)
        s.strategy.failed = False
        self.engine.cloud_models.sync.return_value = '{"see":"城内","step":{"action":"walk_right","sec":1.0}}'
        self.think(s, 20)
        self.assertEqual(s.last_fail_reason, "BLOCKED")

    def test_campfire_anchor_calibrates_and_navigates_to_shop(self):
        s = self.vision_session('{"see":"弓箭铺正下方2个圈","step":{"action":"pay_coins","sec":0.9}}')
        s.save = dict(self.save, castle_x=10.0, shops={"hammer": 5.5, "bow": 14.5})
        s.trackers[0].position.x = None
        # Campfire at cx=140 -> est_x = 10.0 + (320 - 140)/20 = 19.0
        s.observe(dict(black=False, paused=False, sky="day", campfire_x=140.0, campfire_dark=0.92, delta=2.0))
        self.assertAlmostEqual(s.trackers[0].position.x, 19.0)
        self.assertAlmostEqual(s.trackers[0].position.uncertainty, 0.4)
        self.assign(s, "buy_bow", max_spend=1)
        s.drive(10)
        # Should step left locally via campfire anchor without calling cloud vision
        self.assertEqual(s.keyboard.held_keys, {"h"})
        self.assertEqual(s.state()["last_hand_role"], "anchor")
        self.assertLessEqual(s.step_until - 10, 0.76)
        self.engine.cloud_models.sync.assert_not_called()
        # Once arrived at Bow Shop (campfire_x=230 -> est_x=14.5), hand off to cloud VisionBrain for coin check
        s.drive(11)
        s.observe(dict(black=False, paused=False, sky="day", campfire_x=230.0, campfire_dark=0.92, delta=5.0))
        self.think(s, 11.5)
        self.assertEqual(list(s.plan_steps), [("pay_coins", 0.9)])
        self.assertIn("已站在弓箭铺正下方附近", self.engine.cloud_models.sync.call_args.kwargs["system"])

    def test_strategy_cools_down_dead_text_role_and_falls_back_fast(self):
        s = self.vision_session("")
        s.keyframe_due = False
        calls = []

        def sync(role, *args, **kwargs):
            calls.append(role)
            if role in ("leisure", "city_script", "watch_chat"):
                raise TimeoutError("dead provider")
            return '{"goal":"去弓箭铺买弓","focus":"buy_bow","max_spend":1}'

        self.engine.cloud_models.sync.side_effect = sync
        self.strategy_tick(s, 100)
        self.assertEqual(calls, ["leisure", "city_script", "watch_chat", "video_vision"])
        self.assertEqual(s.state()["last_brain_role"], "video_vision")
        calls.clear()
        self.strategy_tick(s, 120)
        # Dead roles are skipped immediately via cooldown -> goes straight to fast video_vision!
        self.assertEqual(calls, ["video_vision"])

    def test_recruit_navigates_to_nearest_safe_camp_and_collect_patrols_hunters(self):
        s = self.vision_session('{"see":"流民营地旁有游民","step":{"action":"drop_coin","count":1}}')
        s.save = dict(self.save, castle_x=10.0, camps=[-16.0, 120.0],
                      walls={"left": -18.0, "right": 27.0},
                      portals={"left": [-80.0], "right": [80.0]})
        s.trackers[0] = kg.Tracker(s.save, "p2", keys=("h", "k", "rshift"))
        s.trackers[0].position.x = 10.0
        s.trackers[0].position.uncertainty = 0.5
        s.vision.update(sky="day", has_coins=True, gold_ratio=0.02, ground_coin_dir=None)
        # 1. Recruit navigates briskly toward nearest safe camp (-16.0), ignoring unsafe camp (120.0)
        self.assign(s, "recruit", max_spend=1)
        s.drive(10)
        self.assertEqual(s.keyboard.held_keys, {"h"})
        self.assertEqual(s.state()["last_hand_role"], "anchor")
        self.assertGreater(s.step_until - 10, 0.8)
        self.engine.cloud_models.sync.assert_not_called()
        # Once arrived near camp (-15.0), hand off to VisionBrain to drop_coin on vagrant
        s.drive(12)
        s.trackers[0].position.x = -15.0
        s.trackers[0].position.uncertainty = 3.0
        s.observe(dict(black=False, paused=False, sky="day", has_coins=True, gold_ratio=0.02, delta=5.0))
        self.think(s, 12.5)
        self.assertEqual(list(s.plan_steps), [("drop_coin", 1)])
        self.assertIn("流民营地附近", self.engine.cloud_models.sync.call_args.kwargs["system"])
        # 2. Collect coins with no ground coin patrols outer walls/hunters and confirms when archer tosses coins!
        s.plan_steps.clear()
        s.trackers[0].position.x = 10.0
        self.assign(s, "collect_coins", target_dir="right")
        s.drive(20)
        self.assertEqual(s.keyboard.held_keys, {"k"})
        self.assertEqual(s.state()["last_hand_role"], "patrol")
        s.drive(21.4)
        s.observe(dict(black=False, paused=False, sky="day", has_coins=True, gold_ratio=0.025,
                       ground_coin_dir=None, delta=6.0))
        self.assertEqual(s.ledger_snapshot()["coins_runs"], 1)
        self.assertTrue(s.strategy.completed)

    def test_empty_camp_escapes_wait_and_panel_task_commands(self):
        s = self.vision_session('{"see":"流民营地空无一人","step":{"action":"wait","sec":2.0}}')
        s.save = dict(self.save, castle_x=10.0, camps=[-16.0], shops={"hammer": 5.5, "bow": 14.5})
        s.trackers[0].position.x = -15.5
        s.trackers[0].position.uncertainty = 1.0
        s.vision.update(sky="day", has_coins=True)
        self.assign(s, "recruit", max_spend=1)
        # Returning wait at an empty camp immediately resolves TARGET_NOT_VISIBLE & cools down that camp!
        self.think(s, 10)
        self.assertEqual(s.last_fail_reason, "TARGET_NOT_VISIBLE")
        self.assertEqual(s.context()["camps"], [])
        self.assertEqual(s.context().get("empty_camps"), [-16.0])
        self.assertEqual(s.brain._shop_target("recruit"), (None, ""))
        # Panel one-click task command installs directive immediately & works after focus return too!
        self.assertEqual(s.receive("task_buy_hammer", "panel"), {"action": "task_buy_hammer"})
        self.assertEqual(s.state()["focus"], "buy_hammer")
        self.assertEqual(s.chat[-1]["text"], "好，我去工匠铺买锤！")
        # Clicking panel while unfocused queues pending_command and executes on focus return
        s.brake("focus")
        self.assertEqual(s.receive("task_recruit", "panel"), {"action": "task_recruit"})
        self.assertEqual(s.pending_command[0], "task_recruit")
        self.assertFalse(s.empty_camps)  # Explicit owner override clears empty_camps cooldown
        s.observe(dict(black=False, paused=False, sky="day"))
        s.drive(time.monotonic())
        self.assertEqual(s.state()["focus"], "recruit")

    def test_sunrise_after_night_promotes_dusk_to_day(self):
        s = self.session()
        s.observe(dict(black=False, paused=False, sky="night"))
        self.assertTrue(s.after_night and s.night_warned)
        # Morning dawn warm sky right after night must be treated as "day", never evening "dusk"!
        s.observe(dict(black=False, paused=False, sky="dusk"))
        self.assertEqual(s.vision["sky"], "day")
        self.assertFalse(s.night_warned or s.danger)
        # After daytime has settled past 25s, a subsequent warm sky is genuine evening dusk.
        s.day_since -= 30.0
        s.observe(dict(black=False, paused=False, sky="day"))
        self.assertFalse(s.after_night)
        s.observe(dict(black=False, paused=False, sky="dusk"))
        self.assertEqual(s.vision["sky"], "dusk")
        self.assertTrue(s.night_warned)

    def test_recruit_prefers_camp_with_live_beggar_and_brisk_travel_budget(self):
        s = self.vision_session('{"see":"流民营地帐篷前","step":{"action":"drop_coin","count":1}}')
        s.save = dict(self.save, castle_x=10.0, camps=[-16.0, 28.0], beggars=[-19.1],
                      portals={"left": [-80.0], "right": [80.0]})
        s.trackers[0] = kg.Tracker(s.save, "p2", keys=("h", "k", "rshift"))
        s.trackers[0].position.x = 12.0
        s.trackers[0].position.uncertainty = 0.5
        s.vision.update(sky="day", has_coins=True)
        self.assign(s, "recruit", max_spend=1)
        self.assertGreaterEqual(s.directive["budget_sec"], 36.0)
        self.assertGreaterEqual(s.directive["budget_steps"], 14)
        # Targets the camp with an actual beggar (-19.1) rather than empty camp (28.0) even though 28.0 is closer!
        tx, label = s.brain._shop_target("recruit")
        self.assertEqual((tx, label), (-19.1, "流民营地"))
        s.drive(10)
        self.assertEqual(s.keyboard.held_keys, {"h"})
        self.assertAlmostEqual(s.step_until - 10, 1.8)

    def test_recruit_blocks_premature_drop_coin_at_home_or_far_from_camp(self):
        s = self.vision_session('{"see":"看到火堆直接投币","step":{"action":"drop_coin","count":1}}')
        s.save = dict(self.save, castle_x=10.0, camps=[-16.0], beggars=[-19.1],
                      portals={"left": [-80.0], "right": [80.0]})
        s.trackers[0] = kg.Tracker(s.save, "p2", keys=("h", "k", "rshift"))
        s.trackers[0].position.x = 10.5
        s.trackers[0].position.uncertainty = 10.0  # Skip local anchor so VisionBrain runs directly
        s.vision.update(sky="day", has_coins=True, campfire_x=310.0, campfire_dark=0.95)
        self.assign(s, "recruit", max_spend=1)
        self.think(s, 10)
        # Premature drop_coin at home must be converted to walking left toward camp instead of wasting a coin!
        self.assertEqual(s.plan_steps[0][0], "walk_left")
        # Once actually beside the camp (-18.0, no castle campfire), drop_coin succeeds!
        s.plan_steps.clear()
        s.trackers[0].position.x = -18.0
        s.trackers[0].position.uncertainty = 3.0
        s.vision.update(campfire_x=None, campfire_dark=None)
        s.brain.next_at = 0.
        self.think(s, 12)
        self.assertEqual(list(s.plan_steps), [("drop_coin", 1)])

    def test_forest_camp_fire_pixel_lock_aligns_and_drops_coin(self):
        s = self.vision_session("")
        s.save = dict(self.save, castle_x=10.0, camps=[-16.0], portals={"left": [-80.0], "right": [80.0]})
        s.trackers[0] = kg.Tracker(s.save, "p2", keys=("h", "k", "rshift"))
        s.trackers[0].position.x = -12.0
        s.trackers[0].position.uncertainty = 10.0
        s.vision.update(sky="day", has_coins=True, campfire_x=None, camp_fire_x=220.0)
        self.assign(s, "recruit", max_spend=1)
        # Step 1: Camp fire is to the left (220 < 320) -> micro-step left via camp_lock without cloud vision
        s.drive(10)
        self.assertEqual(s.keyboard.held_keys, {"h"})
        self.assertEqual(s.state()["last_hand_role"], "camp_lock")
        self.engine.cloud_models.sync.assert_not_called()
        # Step 2: Camp fire is centered (310 within +-42 of 320) -> immediately drop_coin right at the camp fire!
        s.drive(11)
        s.observe(dict(black=False, paused=False, sky="day", has_coins=True, campfire_x=None, camp_fire_x=310.0, delta=5.0))
        s.drive(11.1)
        s.drive(11.3)
        self.assertEqual(s.keyboard.held_keys, {"j"})
        self.assertEqual(s.state()["last_hand_role"], "camp_lock")
        self.engine.cloud_models.sync.assert_not_called()

    def test_wall_anchor_long_pay_night_retreat_and_daily_merchant(self):
        # 1. Wall anchor navigates to nearest wall & clamps upgrade_wall pay_coins to >= 2.0s
        s = self.vision_session('{"see":"右侧石墙头顶5个投币圈","step":{"action":"pay_coins","sec":1.0}}')
        s.save = dict(self.save, day=9.2, castle_x=10.0, walls={"left": -18.0, "right": 26.0},
                      shops={"hammer": 5.5, "bow": 14.5, "merchant": 8.9},
                      portals={"left": [-80.0], "right": [80.0]})
        s.trackers[0] = kg.Tracker(s.save, "p2", keys=("h", "k", "rshift"))
        s.trackers[0].position.x = 18.0
        s.trackers[0].position.uncertainty = 0.8
        s.vision.update(sky="day", has_coins=True)
        self.assign(s, "upgrade_wall", max_spend=1)
        s.drive(10)
        self.assertEqual(s.keyboard.held_keys, {"k"})
        self.assertEqual(s.state()["last_hand_role"], "anchor")
        # Once arrived at right wall (25.5), pay_coins is upgraded to >= 2.0s for multi-coin stone wall!
        s.drive(11.5)
        s.trackers[0].position.x = 25.5
        s.trackers[0].position.uncertainty = 1.0
        s.observe(dict(black=False, paused=False, sky="day", has_coins=True, delta=5.0))
        self.think(s, 12.0)
        self.assertEqual(list(s.plan_steps), [("pay_coins", 2.0)])
        # 2. Outside outer wall at blood_moon -> immediately retreats inward toward castle instead of freezing!
        s.plan_steps.clear()
        s.trackers[0].position.x = 32.0
        s.trackers[0].position.uncertainty = 1.5
        s.observe(dict(black=False, paused=False, sky="blood_moon", has_coins=True, delta=2.0))
        self.assertTrue(s.danger)
        s.drive(15.0)
        self.assertEqual(s.keyboard.held_keys, {"h"})
        self.assertEqual(s.state()["last_hand_role"], "retreat_safe")
        # Finish retreat step, then test merchant once-per-day & short pay_coins hold (<= 0.75s)
        s.drive(16.5)
        s.observe(dict(black=False, paused=False, sky="day", has_coins=True, delta=4.0))
        self.assertTrue(s.context()["merchant_available"])
        self.assign(s, "pay_merchant", max_spend=1)
        s.trackers[0].position.x = 8.9
        s.trackers[0].position.uncertainty = 0.5
        self.engine.cloud_models.sync.return_value = '{"see":"驴车商人1个圈","step":{"action":"pay_coins","sec":1.5}}'
        self.think(s, 20.0)
        self.assertEqual(list(s.plan_steps), [("pay_coins", 0.75)])
        s.begin("pay_coins", 0.75)
        s.resolve()
        self.assertFalse(s.context()["merchant_available"])

    def test_hand_context_and_cadence(self):
        s = self.vision_session("")
        sync = self.engine.cloud_models.sync
        sync.return_value = json.dumps(dict(goal="向东", focus="explore", thought="内部判断", speech="角色台词"))
        self.strategy_tick(s, 10)
        sync.return_value = json.dumps(dict(step=dict(action="wait"), speech="手的台词",
                                            mission="hold", goal="接管"))
        for now, delta, interval in [(11, 2, 2.5), (13.5, 0, 6), (14, 4, 2.5)]:
            s.observe(dict(s.vision, delta=delta))
            if delta == 4:
                self.assertEqual(s.brain.next_at, 0)
            self.think(s, now)
            self.assertEqual(s.brain.next_at, now + interval)
            prompt = sync.call_args.args[1] + sync.call_args.kwargs["system"]
            for secret in ("内部判断", "角色台词", "speech", "thought"):
                self.assertNotIn(secret, prompt)
            self.assertEqual((s.mission, s.directive["goal"]), ("patrol_kingdom", "向东"))
            self.assertEqual(s.plan_steps.popleft(), ("wait", 1))
        self.assertEqual(sync.call_count, 4)
        self.assertEqual([m["text"] for m in s.chat], ["角色台词"])

    def test_action_and_goal_breakers(self):
        s = self.vision_session('{"goal":"重找目标","focus":"explore"}')
        self.assign(s)
        goal = s.directive["goal_id"]
        for index, action in enumerate(("walk_left", "walk_left", "walk_right"), 1):
            s.begin(action, .5)
            s.pending_action["released"] = s.frame_id
            s.observe(s.vision.copy())
            self.assertEqual(s.last_fail_reason, "NO_PROGRESS")
            self.assertEqual("walk_left" in s.blocked_actions, index >= 2)
            self.assertEqual(s.strategy.replace, index == 3)
            self.strategy_tick(s, index)
            self.assertEqual(s.directive["goal_id"] == goal, index < 3)
        self.assertEqual(list(s.failed_goals), [goal])
        self.assertFalse(s.blocked_actions)

    def test_budget_breakers(self):
        for field in ("budget_steps", "budget_sec"):
            s = self.vision_session("")
            self.assign(s, **{field: 1})
            if field == "budget_steps":
                s.steps = 1
            else:
                s.goal_start -= 2
            s.drive(10)
            s.drive(11)
            self.assertTrue(s.strategy.replace)
            self.assertEqual(s.last_fail_reason, "BUDGET_EXCEEDED")
            self.assertEqual(len(s.event_ledger), 1)
            self.engine.cloud_models.sync.assert_not_called()

    def test_three_distinct_goals_stall_until_owner_command(self):
        s = self.vision_session('{"goal":"新目标","focus":"explore"}')
        self.assign(s)
        for index in range(3):
            s.keyboard.set_keys({"h"})
            s.resolve("BLOCKED")
            self.assertEqual(s.stalled, index == 2)
            if index < 2:
                self.strategy_tick(s, 100 + index)
        self.assertEqual(len(set(s.failed_goals)), 3)
        self.assertEqual(s.chat[-1]["event"], "stalled")
        s.strategy.tick(200)
        s.drive(200)
        self.assertFalse(s.keyboard.held_keys)
        self.assertEqual(self.engine.cloud_models.sync.call_count, 2)
        s.receive("继续巡逻", "voice")
        self.assertFalse(s.stalled or s.failed_goals)

    def test_strategy_keyframes_and_cooldown(self):
        s = self.vision_session('{"goal":"观察","focus":"explore"}')
        sync = self.engine.cloud_models.sync

        def check(now, image):
            count = sync.call_count
            self.strategy_tick(s, now)
            self.assertEqual(sync.call_count, count + 1)
            self.assertEqual(sync.call_args.kwargs.get("images"), ["jpeg"] if image else None)
            self.assertEqual(sync.call_args.args[0], "video_vision" if image else "leisure")

        check(100, True)
        check(116, False)
        s.observe(dict(s.vision, sky="dusk"))
        check(117, True)
        s.receive("你看到了什么？", "voice")
        check(128.99, False)
        s.receive("你看到了什么？", "voice")
        check(129, True)
        s.resolve("TARGET_NOT_VISIBLE")
        check(141, True)
        check(157, False)

    def test_local_coin_direction_and_confirmation(self):
        for dx, direction in ((-32, "left"), (0, "center"), (32, "right")):
            s = self.vision_session("")
            blank = s.frame.copy()
            paint(s.frame, kg.W // 2 + dx, int(kg.H * .57), 4, 4)
            s.observe(kg.analyze_frame(s.frame))
            self.assertEqual(s.vision["ground_coin_dir"], direction)
            if dx == 0:
                continue
            self.assign(s, "collect_coins")
            s.drive(1)
            self.assertEqual(s.keyboard.held_keys, {"h" if dx < 0 else "k"})
            self.assertAlmostEqual(s.step_until, 1.45)
            self.assertEqual(s.state()["last_hand_role"], "local")
            s.drive(1.46)
            s.observe(kg.analyze_frame(blank, s.frame))
            self.assertEqual(s.ledger_snapshot()["coins_runs"], 1)
            self.assertTrue(s.strategy.completed)
            self.assertFalse(s.keyboard.held_keys)
            self.engine.cloud_models.sync.assert_not_called()

    def test_ledger_json_replay(self):
        s = self.session()
        for focus in ("buy_bow", "buy_hammer", "upgrade_wall", "recruit"):
            self.assign(s, focus, max_spend=1)
            s.begin("drop_coin" if focus == "recruit" else "pay_coins", 1)
            s.resolve()
        before = s.state()["recent_events"]
        s.resolve("BLOCKED")
        entries = json.loads(json.dumps(s.state()["recent_events"]))
        self.assertEqual(entries[:-1], before)
        self.assertEqual([e["seq"] for e in entries], list(range(1, 6)))
        self.assertEqual(len({e["action_id"] for e in entries}), 5)
        for _ in range(2):
            counts = kg.Session.replay_ledger(entries)
            self.assertEqual(counts, s.ledger_snapshot())
            for key in ("bows", "hammers", "walls", "recruits", "failed"):
                self.assertEqual(counts[key], 1)
        entries[0]["result"]["status"] = "failed"
        self.assertEqual(s.ledger_snapshot()["bows"], 1)

    def test_fast_route_provider_and_http(self):
        reply = SimpleNamespace(completion_text="ok")
        routes = model_routes.Routes(Mock(), None, None)
        routes.pick = Mock(return_value=("pid", "", "QwEn-vl", ""))
        for error in (TypeError(), RuntimeError()):
            generate = AsyncMock(side_effect=[error, reply])
            routes.context.llm_generate = generate
            self.assertEqual(asyncio.run(routes.ask("video_vision", "?", images=["YWJj"],
                                                   tokens=200, no_thinking=True)), "ok")
            first, second = [c.kwargs for c in generate.await_args_list]
            self.assertEqual(first, dict(second, enable_thinking=False, max_tokens=200))
            self.assertIn("image_urls", second)
        with patch.object(model_routes.http.client, "HTTPSConnection") as connection:
            connection.return_value.getresponse.return_value = SimpleNamespace(
                status=200, read=lambda n: b'{"choices":[{"message":{"content":"ok"}}]}')
            for model, fast in [("Qwen", True), ("Qwen", False), ("other", True)]:
                model_routes.chat("https://example.com", "", model, "?", "", [], 200, no_thinking=fast)
                body = json.loads(connection.return_value.request.call_args.args[2])
                self.assertIs(body.get("enable_thinking"), False if fast and model == "Qwen" else None)

    def test_stop_preempts_slow_vision(self):
        s = self.vision_session("")
        entered, release = threading.Event(), threading.Event()
        def slow(*args, **kwargs):
            entered.set()
            release.wait(2)
            return '{"see":"过期","plan":[{"action":"walk_right"}]}'
        self.engine.cloud_models.sync.side_effect = slow
        self.assign(s)
        s.drive(1)
        self.assertTrue(entered.wait(1))
        s.drive(8)
        s.receive("停步", "voice")
        release.set()
        s.brain.worker.join(2)
        s.drive(20)
        self.engine.cloud_models.sync.assert_called_once()
        self.assertFalse(s.observation or s.plan_steps or s.keyboard.held_keys)

    def test_limits_and_fallback(self):
        _, steps, _, _ = kg._decision('{"plan":[{"action":"walk_left","sec":20},{"action":"wait","sec":0},'
                                    '{"action":"drop_coin","count":8},{"action":"esc"},{"action":"hold"}]}')
        self.assertEqual(steps, [("walk_left", 4)])
        self.assertEqual(kg._decision('{"step":{"action":"wait","sec":0}}')[1], [("wait", .3)])
        self.assertEqual(kg._decision('{"step":{"action":"drop_coin","count":8}}')[1], [("drop_coin", 4)])
        self.assertFalse(kg._decision('{"step":{"action":"esc"}}')[1])
        s = self.vision_session("")
        self.assign(s)
        self.engine.cloud_models.sync.side_effect = RuntimeError
        self.think(s, 1)
        self.assertEqual([a.args[0] for a in self.engine.cloud_models.sync.call_args_list],
                         ["video_vision", "map_vision", "city_script"])
        s.drive(1.1)
        self.assertFalse(s.keyboard.held_keys)

    @unittest.skipUnless(os.name == "nt", "GDI+ requires Windows")
    def test_native_jpeg(self):
        data = base64.b64decode(kg.bgra_to_jpeg_b64(frame(140, 170, 255), kg.W, kg.H))
        self.assertTrue(data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"))

    def test_gateway_and_persistence(self):
        self.engine.storage = CityLifeStorage(self.root / "test.sqlite")
        self.enterContext(patch.object(kg, "read_save_snapshot", return_value=self.save))
        self.enterContext(patch.object(kg.Session, "run", return_value=None))
        address = self.start_gateway()

        def request(action=None, **payload):
            conn = HTTPConnection(*address, timeout=3)
            try:
                conn.request("POST" if action else "GET", "/api/v2/real-game/" + ("action" if action else "state"),
                             json.dumps(dict(action=action, **payload)) if action else None,
                             {"Content-Type": "application/json", "X-CityLife-Server-Id": "test-instance"})
                response = conn.getresponse()
                result = json.load(response)
                self.assertEqual(response.status, 200, result)
                return result["data"]
            finally:
                conn.close()

        self.assertEqual(request("select_game", game_id=game.KINGDOM)["active_game"], game.KINGDOM)
        self.assertEqual(game._state(SimpleNamespace(storage=self.engine.storage))["active_game"], game.KINGDOM)
        request("kingdom_probe")
        self.assertEqual(request()["kingdom"]["save"]["day"], 8)
        with patch.object(kg, "launch_game") as launch:
            request("kingdom_launch")
            launch.assert_called_once_with(self.engine)
        started = request("kingdom_start", voice_enabled=False, autonomous=False)["kingdom"]
        self.assertTrue(started["running"])
        self.assertFalse(started["autonomous"])
        self.assertTrue(request("kingdom_config", autonomous=True)["kingdom"]["autonomous"])
        self.assertFalse(request("configure", autonomous=False)["kingdom"]["autonomous"])
        self.assertFalse(game._state(SimpleNamespace(storage=self.engine.storage))["autonomous"])
        session = self.engine._kingdom_session
        session.reason = ""
        request("kingdom_command", command="patrol_left")
        self.assertEqual(session.commands[-1][0], "patrol_left")
        chat = request("owner_chat", game_id=game.KINGDOM, text="回城")["kingdom"]["chat"]
        self.assertEqual([m["role"] for m in chat], ["owner", "pet", "owner", "pet"])
        self.assertEqual(session.commands[-1][0], "retreat")
        self.assertFalse(request("kingdom_clear_chat")["kingdom"]["chat"])
        self.assertFalse(request("kingdom_stop")["kingdom"]["running"])
        self.assertEqual(request("select_game", game_id=game.BUCKSHOT)["active_game"], game.BUCKSHOT)

    def test_ptt_auto_fast_lane(self):
        self.engine.storage = CityLifeStorage(self.root / "test.sqlite")
        self.engine._kingdom_session = session = self.session()
        self.addCleanup(stt.shutdown, self.engine)
        speech = stt._session(self.engine)
        rec = self.enterContext(patch.object(stt, "Recorder")).return_value
        rec.level.return_value = .2
        rec.stop.return_value = stt._wav(bytes([0, 8, 0, 248]) * 3200)
        self.enterContext(patch.object(speech.worker, "recognize", return_value="巡西"))
        self.enterContext(patch.object(stt.voice_hub, "stop_local_playback"))
        self.enterContext(patch.object(stt.voice_hub, "_bridge", return_value=None))
        self.enterContext(patch.object(game, "get_state", side_effect=AssertionError("slow route")))
        stt.handle_action(self.engine, dict(action="set_config", config=dict(
            backend="local_paraformer", ptt_target="auto", send_mode_game="direct", beep_enabled=False)))
        token = stt.handle_action(self.engine, dict(action="record_start"))["token"]
        speech.started -= .5
        stt.handle_action(self.engine, dict(action="record_stop", token=token))
        self.assertEqual(session.commands[-1][0], "patrol_left")
        self.assertEqual(session.chat[0]["source"], "voice")
