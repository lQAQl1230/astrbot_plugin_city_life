import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from core import real_game as game, real_game_buckshot as mod
from core.api import places
from core.api.gateway import GatewayHandler

EXE = Path(game._catalog()[game.BUCKSHOT]["exe"])
SHOTS = ["shoot:player", "shoot:self"]


class SteamTests(unittest.TestCase):
    def test_exe_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "custom.exe"
            exe.touch()
            with patch.dict(os.environ, CITY_BUCKSHOT_EXE=str(exe)), patch.object(mod, "_steam_root") as root:
                self.assertEqual(mod.find_exe(), exe)
                self.assertEqual(game._catalog()[game.BUCKSHOT]["exe"], str(exe))
                root.assert_not_called()

    def test_registry_libraryfolders(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, CITY_BUCKSHOT_EXE=""):
            root = Path(tmp)
            library = root / "自定义 Steam 库"
            exe = library / "steamapps/common/Buckshot Roulette/Buckshot Roulette_windows/Buckshot Roulette.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            vdf = root / "steamapps/libraryfolders.vdf"
            vdf.parent.mkdir()
            vdf.write_text('"libraryfolders" { "0" { "path" "C:\\\\missing" } "1" { "path" '
                           + json.dumps(str(library), ensure_ascii=False) + ' } }', encoding="utf-8")
            registry = Mock()
            registry.OpenKey.return_value = unittest.mock.MagicMock()
            registry.QueryValueEx.return_value = (str(root), 1)
            with patch.dict("sys.modules", winreg=registry):
                self.assertEqual(mod.find_exe(), exe)
                registry.OpenKey.assert_called_once_with(registry.HKEY_CURRENT_USER, r"Software\Valve\Steam")
                self.assertEqual(game._catalog()[game.BUCKSHOT]["exe"], str(exe))


class GatewayTests(unittest.TestCase):
    def start_gateway(self):
        class Handler(GatewayHandler):
            app = SimpleNamespace(engine=self.engine, server_id="test-instance")

            def log_message(self, *args):
                pass

        http = HTTPServer(("127.0.0.1", 0), Handler)
        Handler.app.port = http.server_port
        thread = threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        return http.server_address


class SeatTests(GatewayTests):
    def setUp(self):
        self.engine = SimpleNamespace()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(game, "_WORKSPACES", dict.fromkeys(game.CHARACTERS, self.root)))
        self.bridge = Mock()
        self.enterContext(patch.object(game, "_bridge", return_value=self.bridge))
        self.enterContext(patch.object(game, "BRIDGE", self.root))
        game.handle_action(self.engine, dict(action="configure", bubble_enabled=False, voice_enabled=False,
                                             speech_mode="chatty"))

    def decide(self, shell, actions=SHOTS):
        return game.decide_buckshot(self.engine, dict(
            known_shell=shell, allowed_actions=actions, live_count=2, blank_count=1))

    def test_speech_mode_persistence(self):
        from core.storage import CityLifeStorage
        storage = CityLifeStorage(self.root / "speech.sqlite")
        engine = SimpleNamespace(storage=storage)
        self.assertEqual(game.get_state(engine)["speech_mode"], "normal")
        game.handle_action(engine, dict(action="configure", speech_mode="chatty"))
        self.assertEqual(game.get_state(SimpleNamespace(storage=storage))["speech_mode"], "chatty")
        with self.assertRaises(ValueError):
            game.handle_action(engine, dict(action="configure", speech_mode="always"))

    def test_speech_threshold(self):
        for kind in ("decide", "shot", "player_shot", "player_item"):
            with patch.object(game.random, "random", side_effect=[0.4999, 0.5]):
                self.assertTrue(game._should_speak({}, kind))
                self.assertFalse(game._should_speak(dict(speech_mode="normal"), kind))
                self.assertTrue(game._should_speak(dict(speech_mode="chatty"), kind))
                self.assertTrue(game._should_speak({}, kind, simulated=True))
        for kind in ("owner_chat", "result"):
            with patch.object(game.random, "random", return_value=1):
                self.assertTrue(game._should_speak({}, kind))

    def test_silent_turn_keeps_board_and_chat(self):
        game.handle_action(self.engine, dict(action="configure", speech_mode="normal"))
        with patch.object(game.random, "random", return_value=0.9), patch.object(game, "_bubble") as bubble, \
                patch.object(game, "_reaction", return_value="赢啦") as react:
            answer = self.decide("live")
            self.assertEqual((answer["action"], answer["speech"]), ("shoot:player", ""))
            shot = dict(event="shot", target="player", shell="live", health_player=2)
            self.assertEqual(game.handle_buckshot_event(self.engine, shot)["speech"], "")
            live = game.get_state(self.engine)["live"]
            self.assertEqual((live["live_count"], live["health_player"], live["event"]["event"]), (1, 2, "shot"))
            bubble.assert_not_called()
            react.assert_not_called()
            chat = game.handle_action(self.engine, dict(action="owner_chat", text="加油"))
            self.assertTrue(chat["live"]["last_chat"]["speech"])
            self.assertEqual(game.handle_buckshot_event(self.engine, dict(event="result", result="win"))["speech"], "赢啦")
            self.assertEqual(bubble.call_count, 2)
            for call in bubble.call_args_list:
                self.assertIs(call.kwargs["engine"], self.engine)
            game.handle_action(self.engine, dict(action="configure", speech_mode="chatty"))
            self.assertTrue(self.decide("live")["speech"])
            self.assertIs(bubble.call_args.kwargs["engine"], self.engine)
            self.assertTrue(game.handle_buckshot_event(self.engine, shot)["speech"])

    def test_choices_and_events(self):
        self.assertEqual(self.decide("blank")["action"], "shoot:self")
        self.assertEqual(self.decide("live", SHOTS + ["use:handsaw"])["action"], "use:handsaw")
        self.assertEqual(self.decide("live")["action"], "shoot:player")
        game.handle_buckshot_event(self.engine, dict(event="shot", target="player", shell="live",
                                                     health_player=2))
        live = game.get_state(self.engine)["live"]
        self.assertTrue(live["in_match"])
        self.assertEqual((live["live_count"], live["health_player"], live["known_shell"]), (1, 2, ""))
        for result in ("win", "loss"):
            game.handle_buckshot_event(self.engine, dict(event="result", result=result))
        state = game.get_state(self.engine)
        self.assertEqual(state["stats"]["gpt"], dict(wins=1, losses=1, takeover_turns=3))
        self.assertFalse(state["live"]["in_match"])
        self.assertTrue(set(game.PUBLIC_FIELDS).isdisjoint(state["live"]))

    def test_board_lifecycle(self):
        from core.storage import CityLifeStorage
        storage = self.engine.storage = CityLifeStorage(self.root / "board.sqlite")
        state = game._state(self.engine)
        state["live"].update(health_player=4, blank_count=9, known_shell="live")
        state["live"].pop("in_match")
        game._save(self.engine, state)
        self.engine = SimpleNamespace(storage=storage, cloud_models=Mock())
        sync = self.engine.cloud_models.sync
        event = dict(event="round_start", health_player=3, health_dealer=2, max_health=4,
                     live_count=1, blank_count=2, match_id="first", dealer_cid="gpt")
        silent = {"ok": True, "speech": ""}
        def saved_live():
            with storage._connect() as db:
                return json.loads(db.execute("SELECT value FROM meta WHERE key=?", (game.KEY,)).fetchone()[0])["live"]

        self.assertFalse(game._state(self.engine)["live"]["in_match"])
        self.assertTrue(set(game.PUBLIC_FIELDS).isdisjoint(game._state(self.engine)["live"]))
        with patch.object(game, "_bubble") as bubble, patch.object(game, "launch_game") as launch:
            for action in ("launch_game", "clear_log", "match_reset", "result"):
                self.assertEqual(game.handle_buckshot_event(self.engine, event), silent)
                live = saved_live()
                self.assertIs(live["in_match"], True)
                self.assertEqual(live["known_shell"], "")
                for k in event.keys() - {"event"}:
                    self.assertEqual(live[k], event[k])
                self.assertEqual(live["recent_log"], [])
                sync.assert_not_called()
                bubble.assert_not_called()
                if action == "result":
                    game.handle_buckshot_event(self.engine, dict(result="win", match_id="first"))
                    self.assertEqual(saved_live()["recent_log"][-1]["result"], "win")
                elif action == "match_reset":
                    self.assertEqual(game.handle_buckshot_event(self.engine, dict(event=action)), silent)
                    self.assertEqual(saved_live()["recent_log"], [])
                    sync.assert_not_called()
                    bubble.assert_not_called()
                else:
                    game.handle_action(self.engine, dict(action=action, overlay=False))
                live = saved_live()
                self.assertIs(live["in_match"], False)
                self.assertTrue(set(game.PUBLIC_FIELDS).isdisjoint(live))
            launch.assert_called_once()

    def test_late_decision_cannot_reopen_finished_board(self):
        def finish(*args):
            game.handle_buckshot_event(self.engine, dict(result="win"))
            return dict(action="shoot:self", speech="迟到的决策")

        with patch.object(game, "_decision", side_effect=finish):
            self.assertEqual(self.decide("blank"), {"mode": "vanilla"})
        self.assertFalse(game._state(self.engine)["live"]["in_match"])

    def test_round_start_validation(self):
        start = dict(event="round_start", health_player=0, health_dealer=100, live_count=1, blank_count=0)
        for key in ("health_player", "health_dealer", "live_count", "blank_count", "max_health"):
            for value in (-1, 101, False, 1.5, "1"):
                with self.assertRaises(ValueError):
                    game.handle_buckshot_event(self.engine, dict(start, **{key: value}))
        for invalid in ({"event": "round_start"}, dict(start, match_id=123), dict(start, dealer_cid="unknown")):
            with self.assertRaises(ValueError):
                game.handle_buckshot_event(self.engine, invalid)
        self.assertFalse(game._state(self.engine)["live"]["in_match"])
        game.handle_buckshot_event(self.engine, start)
        self.assertTrue(game._state(self.engine)["live"]["in_match"])

    def test_waiting_chat_and_shot_perspective(self):
        self.engine.cloud_models = Mock()
        sync = self.engine.cloud_models.sync
        sync.return_value = "好呀，主人，我们先坐下来准备一下吧。"
        live = game._state(self.engine)["live"]
        live.update(health_player=4, health_dealer=3, live_count=2, blank_count=1)
        game._record(live, event="shot", health_player=4, shell="live")
        game.handle_action(self.engine, dict(action="owner_chat", text="准备好了吗"))
        prompt = sync.call_args.args[1]
        self.assertIn("不要编造或提及剩余子弹和血量", prompt)
        for key in ("health_player", "health_dealer", "live_count", "blank_count"):
            self.assertNotIn(key, prompt)
        game.handle_buckshot_event(self.engine, dict(event="player_shot", target="self", shell="blank"))
        self.assertIn("刚才开枪的是主人（不是你），主人朝自己开了一枪，结果是空包弹，主人没掉血还可以继续行动",
                      sync.call_args.args[1])
        self.assertTrue(live["in_match"])
        self.assertEqual(live["blank_count"], 0)
        row = game._context(live)[-1]
        self.assertEqual((row["shooter"], row["target_desc"]), ("主人", "主人自己"))
        game.handle_buckshot_event(self.engine, dict(event="player_item", item="adrenaline"))
        self.assertEqual(game._context(live)[-1]["actor"], "主人")
        game.handle_buckshot_event(self.engine, dict(event="shot", target="self", shell="blank"))
        self.assertIn("刚才开枪的是你自己", sync.call_args.args[1])
        row = game._context(live)[-1]
        self.assertEqual((row["shooter"], row["target_desc"]), ("龙娘GPT", "庄家自己"))

    def test_panel_board_and_log(self):
        panel = Path(__file__).resolve().parents[1] / "views/city_life_panel"
        js = (panel / "app.js").read_text(encoding="utf-8")
        helpers = js[js.index("const rgShell="):js.index("function renderRealGame(")]
        render = js[js.index("const inMatch=live.in_match"):js.index('rgButton("clear_log").disabled')]
        probe = helpers + """
const assert=require("node:assert/strict");
const characters={gpt:"龙娘GPT",mang:"芒"}, duel=false;
const label=(tag,textContent)=>({textContent,children:[],append(...children){this.children.push(...children)}});
const document={createElement:label}, nodes={};
const rg=k=>nodes[k]??={replaceChildren(...children){this.children=children}};
const shot={event:"player_shot",dealer_cid:"gpt",target:"self",shell:"blank"};
const live={health_player:3,health_dealer:2,live_count:1,blank_count:0,known_shell:"live",
  recent_log:[{...shot,speech:"呼"}]};
function paint(){
""" + render + """
}
paint();
assert.equal(rg(".rg-shell").textContent,"等待开局");
const cells=()=>rg(".rg-board").children.map(c=>c.children[0].textContent);
assert.deepEqual(cells(),["—","—","—","—"]);
assert.equal(rg(".rg-log").children[0].children[0].textContent,"主人向自己开枪（空弹） · 龙娘GPT回应");
live.in_match=true;
paint();
assert.deepEqual(cells(),[3,2,1,0]);
assert.equal(rg(".rg-shell").textContent,"已知弹种 · 实弹");
const title=entry=>rgActionLabel({dealer_cid:"gpt",...entry},characters);
assert.equal(title(shot),"主人 · 向自己开枪（空弹）");
assert.equal(title({...shot,player_cid:"mang",target:"dealer"}),"芒 · 向龙娘GPT开枪（空弹）");
assert.equal(title({...shot,event:"shot",target:"player"}),"龙娘GPT · 向主人开枪（空弹）");
assert.equal(title({event:"player_item",item:"adrenaline",speech:"啊"}),"主人使用肾上腺素 · 龙娘GPT回应");
assert.equal(title({seat:"player",player_cid:"mang",action:"shoot:dealer"}),"芒 · 向龙娘GPT开枪");
assert.equal(title({seat:"dealer",player_cid:"mang",match_mode:"human_vs_pet",action:"shoot:player"}),"龙娘GPT · 向主人开枪");
"""
        subprocess.run(["node"], input=probe.encode(), check=True, timeout=10)

    def test_cloud_context_and_reaction(self):
        sync = Mock(return_value='{"action":"shoot:player","speech":"第一句我刚才还在跟你一起数弹壳呢。"}')
        self.engine.cloud_models = SimpleNamespace(sync=sync)
        self.assertEqual(self.decide("live")["dealer_name"], "龙娘GPT")
        self.assertEqual(sync.call_args.kwargs, dict(tokens=260, timeout=15.0))
        sync.return_value = "居然空了！我刚才还在跟你一起数弹壳呢。"
        with patch.object(game, "_bubble") as bubble:
            answer = game.handle_buckshot_event(self.engine, dict(target="player", shell="blank", health_player=3))
            self.assertEqual(answer, dict(ok=True, dealer_cid="gpt", dealer_name="龙娘GPT", speech="居然空了！我刚才还在跟你一起数弹壳呢。"))
            self.assertEqual(sync.call_args.kwargs, dict(tokens=120, timeout=8.0))
            self.assertEqual(bubble.call_args.args[1:], ("居然空了！我刚才还在跟你一起数弹壳呢。", "gpt"))
        self.assertEqual(game.get_state(self.engine)["live"]["recent_log"][-1]["speech"], answer["speech"])
        for line in ("第二句我刚才还在跟你一起数弹壳呢。", "第三句我刚才还在跟你一起数弹壳呢。", "第四句我刚才还在跟你一起数弹壳呢。", "第四句我刚才还在跟你一起数弹壳呢。"):
            sync.return_value = json.dumps(dict(action="shoot:player", speech=line))
            choice = self.decide("live")
        prompt = sync.call_args.args[1]
        self.assertNotIn("第一句我刚才还在跟你一起数弹壳呢。", prompt)
        for text in ("居然空了！我刚才还在跟你一起数弹壳呢。", "blank", '"health_player": "3"', "第二句我刚才还在跟你一起数弹壳呢。", "第三句我刚才还在跟你一起数弹壳呢。", "第四句我刚才还在跟你一起数弹壳呢。"):
            self.assertIn(text, prompt)
        self.assertNotEqual(choice["speech"], "第四句我刚才还在跟你一起数弹壳呢。")
        sync.return_value = "赢" * 60
        self.assertEqual(len(game.handle_buckshot_event(self.engine, dict(result="win"))["speech"]), 50)
        self.decide("blank")
        self.assertNotIn("第四句我刚才还在跟你一起数弹壳呢。", sync.call_args.args[1])

    def test_reaction_fallbacks(self):
        self.engine.cloud_models = SimpleNamespace(sync=Mock(side_effect=TimeoutError))
        events = [dict(target=t, shell=s) for t in ("self", "player") for s in ("blank", "live")]
        events.extend([dict(result="win"), dict(result="loss")])
        for cid, name in game.CHARACTERS.items():
            for event in events:
                payload = dict(event, dealer_cid=cid)
                first = game.handle_buckshot_event(self.engine, payload)
                second = game.handle_buckshot_event(self.engine, payload)
                self.assertEqual(first["dealer_name"], name)
                self.assertTrue(15 <= len(first["speech"]) <= 50)
                self.assertNotEqual(first["speech"], second["speech"])

    def test_late_shot_keeps_log_order_and_does_not_replace_result_bubble(self):
        def reply(*args, **kwargs):
            if kwargs["timeout"] == 8.0:
                self.engine.cloud_models = None
                game.handle_buckshot_event(self.engine, dict(result="win"))
            return "这一发中了！我刚才还在跟你一起数弹壳呢。"

        self.engine.cloud_models = SimpleNamespace(sync=reply)
        with patch.object(game, "_bubble") as bubble:
            game.handle_buckshot_event(self.engine, dict(target="player", shell="live"))
            shot, result = game.get_state(self.engine)["live"]["recent_log"]
            self.assertEqual(shot["speech"], "这一发中了！我刚才还在跟你一起数弹壳呢。")
            self.assertEqual(result["result"], "win")
            bubble.assert_called_once()
            self.assertEqual(bubble.call_args.args[1], result["speech"])

    def test_persona_and_memory_in_both_prompts(self):
        (self.root / "PERSONA.md").write_text("银龙喜欢数星星" + "甲"*500, "utf8")
        (self.root / "PARTNER.md").write_text("习惯叫主人小伙伴" + "乙"*500, "utf8")
        self.engine.memory = Mock()
        retrieve = self.engine.memory.retrieve_memories
        retrieve.return_value = {str(i): [{"summary": f"散步记忆{i}"}] for i in range(4)}
        game.handle_buckshot_event(self.engine, dict(result="loss"))
        sync = Mock(side_effect=TimeoutError)
        self.engine.cloud_models = SimpleNamespace(sync=sync)
        self.decide("blank")
        game.handle_buckshot_event(self.engine, dict(target="self", shell="blank"))
        self.assertEqual(sync.call_count, 2)
        retrieve.assert_called_with("gpt", limit_per_category=1)
        for call in sync.call_args_list:
            prompt = call.args[1]
            for text in ("银龙喜欢数星星", "习惯叫主人小伙伴", "散步记忆0", "主人赢了",
                         "0胜1负", "主人 QAQ", "15～50字", "自然温和"):
                self.assertIn(text, prompt)
            for text in ("毒舌", "吐槽", "散步记忆3", "甲"*301, "乙"*151):
                self.assertNotIn(text, prompt)
        self.assertNotIn("银龙喜欢数星星", json.dumps(game.get_state(self.engine), ensure_ascii=False))

    def test_profile_fallback_and_memory_failures(self):
        self.engine.storage = Mock()
        self.engine.storage.load_profile.return_value.persona_summary = "爱听雨声"
        self.engine.memory = Mock()
        self.engine.memory.retrieve_memories.side_effect = OSError
        self.engine.memory.record_long_term_memory.side_effect = OSError
        self.bridge.push_event.side_effect = OSError
        self.assertIn("爱听雨声", game._persona_and_memory_context(self.engine, "gpt", game._state(self.engine)))
        self.engine.storage = None
        self.assertTrue(game.handle_buckshot_event(self.engine, dict(result="win"))["ok"])
        self.bridge.push_event.assert_called_once()

    def test_match_emotion_seats(self):
        host = "http://127.0.0.1:19001"
        peer = "http://127.0.0.1:19002"
        self.engine.social_cid = "gpt"
        self.engine.emotion_engine_url = " " + host + " "
        self.engine._local_peer_views = {"dafeiyu": SimpleNamespace(emotion_engine_url=peer)}
        workers = []

        def worker(**kwargs):
            workers.append(threading.Thread(**kwargs))
            return workers[-1]

        def local(base, path, body=None):
            return dict(enabled=True, character_id={host: "gpt", peer: "dafeiyu"}[base])

        with patch("core.video_feedback._local", side_effect=local) as http, \
                patch.object(game, "threading", Thread=worker):
            for mode, result, winner in (("human_vs_pet", "win", "gpt"),
                                         ("pet_vs_pet", "win", "gpt"),
                                         ("pet_vs_pet", "loss", "dafeiyu")):
                game.handle_action(self.engine, dict(action="configure", match_mode=mode))
                game.handle_buckshot_event(self.engine, dict(result=result))
                for thread in workers:
                    thread.join(2)
                    self.assertFalse(thread.is_alive())
                    self.assertTrue(thread.daemon)
                summary = game.get_state(self.engine)["match_history"][-1]["summary"]
                seats = {host: "gpt"}
                if mode == "pet_vs_pet":
                    seats[peer] = "dafeiyu"
                self.assertEqual(len(workers), len(seats))
                self.assertEqual(http.call_count, 2 * len(seats))
                for base, cid in seats.items():
                    deltas = [dict(axis="valence", dir="up", tier="low")]
                    if cid == winner:
                        deltas.append(dict(axis="energy", dir="up", tier="low"))
                    self.assertEqual([c for c in http.call_args_list if c.args[0] == base], [
                        call(base, "/mood_prompt_hint?character_id=" + cid),
                        call(base, "/actions/life_event?character_id=" + cid, dict(
                            character_id=cid, event_type="digital_game_companion",
                            reason=summary[:40], memory_note=summary[:120], deltas=deltas))])
                workers.clear()
                http.reset_mock()

    @patch("core.video_feedback._local")
    def test_match_emotion_gates_and_limits(self, http):
        from core import local_peers
        match = dict(summary="  " + "局" * 150 + "  ", result="loss", dealer_cid="gpt")
        engine = SimpleNamespace(_digital_host=self.engine)
        game._emit_emotion_memory(engine, match, "gpt")
        http.assert_not_called()
        self.engine.emotion_engine_url = "http://localhost:19001"
        base = f"http://127.0.0.1:{local_peers.REMOTE_PORTS['gpt']}"
        for enabled, cid in ((False, "gpt"), (1, "gpt"), (True, "mang")):
            http.return_value = dict(enabled=enabled, character_id=cid)
            game._emit_emotion_memory(engine, match, "gpt")
            http.assert_called_once_with(base, "/mood_prompt_hint?character_id=gpt")
            http.reset_mock()
        http.return_value = dict(enabled=True, character_id="gpt")
        game._emit_emotion_memory(engine, match, "gpt")
        body = http.call_args.args[2]
        self.assertEqual(body["reason"], "局" * 40)
        self.assertEqual(body["memory_note"], "局" * 120)
        http.side_effect = TimeoutError
        game._emit_emotion_memory(engine, match, "gpt")

    def test_private_match_memory_and_persistence(self):
        from core.memory import MemoryManager
        from core.storage import CityLifeStorage
        storage = CityLifeStorage(self.root / "test.sqlite")
        self.engine.storage = storage
        self.engine.memory = MemoryManager(storage)
        game.handle_action(self.engine, dict(action="configure", dealer_cid="dafeiyu"))
        game.handle_action(self.engine, dict(action="simulate_turn"))
        self.decide("blank")
        game.handle_buckshot_event(self.engine, dict(result="win"))
        match = game.get_state(self.engine)["match_history"][-1]
        self.assertEqual(match["turns"], 1)
        self.assertIn("我赢了", match["summary"])
        self.assertEqual(self.engine.memory.retrieve_memories("dafeiyu")["relation"][0]["summary"],
                         match["summary"])
        self.bridge.push_event.assert_called_once_with(
            "feiyu", source="real_game:buckshot", label="和主人玩恶魔轮盘",
            summary=match["summary"], targets=("desktop", "qq_private"),
            origin_channel="real_game", is_private=True, dedupe_ttl=30.0)
        for _ in range(21):
            game.handle_buckshot_event(self.engine, dict(result="loss"))
        restored = SimpleNamespace(storage=storage)
        self.assertEqual(len(game._state(restored)["match_history"]), 20)
        state = game.get_state(restored)
        self.assertEqual(len(state["match_history"]), 8)
        self.assertEqual(state["match_history"][-1]["turns"], 0)
        self.assertFalse(state["voice_enabled"])

    def test_emotion_and_voice_gates(self):
        state = game.get_state(SimpleNamespace())
        self.assertTrue(state["voice_enabled"])
        self.bridge.classify.return_value = "shy"
        with patch.object(game, "HTTPConnection") as http:
            for enabled, unmuted in [(False, True), (True, False), (True, True)]:
                state["voice_enabled"] = enabled
                self.bridge.is_bot_enabled.return_value = unmuted
                done = threading.Event()
                def speak(*args):
                    game_speak(*args)
                    done.set()
                game_speak = game._speak
                with patch.object(game, "_speak", side_effect=speak) as worker:
                    game._bubble(state, "还想再玩一局吗？", "dafeiyu")
                    if enabled:
                        self.assertTrue(done.wait(2))
                    else:
                        worker.assert_not_called()
                if not (enabled and unmuted):
                    http.assert_not_called()
            self.bridge.is_bot_enabled.assert_called_with("feiyu")
            http.assert_called_once_with("127.0.0.1", 8097, timeout=15)
            args = http.return_value.request.call_args.args
            self.assertEqual(args[:2], ("POST", "/say"))
            self.assertEqual(json.loads(args[2]), dict(text="还想再玩一局吗？", emotion="shy", speaker="feiyu"))
        self.assertEqual(json.loads((self.root / "replies.jsonl").read_text("utf8").splitlines()[0])["emotion"], "shy")
        self.bridge.classify.side_effect = OSError
        state["voice_enabled"] = False
        game._bubble(state, "有点可惜", "mang", event="loss")
        self.assertEqual(json.loads((self.root / "mang_replies.jsonl").read_text("utf8"))["emotion"], "sad")
        with self.assertRaises(ValueError):
            game.handle_action(self.engine, dict(action="configure", voice_enabled="false"))

    def test_online_cache(self):
        paths = [Path("Coopanion") / d / "Coopanion.exe" for d in ("app", "GPT", "mang")]
        with patch.object(game, "_online_until", 0), patch.object(game, "_online", {}), \
                patch.object(game, "_process_paths", return_value=paths) as scan:
            for _ in range(2):
                self.assertEqual(game.get_state(self.engine)["coopanion_online"],
                                 dict(feiyu=True, gpt=True, hajimi=False, mang=True))
            scan.assert_called_once()

    def test_illegal_actions(self):
        with self.assertRaises(ValueError):
            self.decide("blank", ["shoot:other"])
        self.engine.cloud_models = SimpleNamespace(sync=lambda *a, **k: '{"action":"use:handsaw"}')
        self.assertEqual(self.decide("live")["action"], "shoot:player")

    def test_release_during_and_before_decision(self):
        def release(*args, **kwargs):
            game.handle_action(self.engine, dict(action="toggle_takeover", value=False))
            return '{"action":"shoot:self"}'

        self.engine.cloud_models = SimpleNamespace(sync=release)
        self.assertEqual(self.decide("blank"), {"mode": "vanilla"})
        with patch.object(game, "_decision") as decision:
            self.assertEqual(self.decide("live"), {"mode": "vanilla"})
            decision.assert_not_called()
        self.assertEqual(game.get_state(self.engine)["stats"]["gpt"]["takeover_turns"], 0)

    def test_owner_chat(self):
        for file, text in (("PERSONA.md", "温柔龙娘"), ("PARTNER.md", "喜欢数弹壳")):
            (self.root / file).write_text(text, encoding="utf-8")
        self.decide("live")
        self.engine.cloud_models = Mock()
        sync = self.engine.cloud_models.sync
        sync.return_value = "一起慢慢数，我陪着你。"
        msg = "我有一点紧张"
        state = game.handle_action(self.engine, dict(action="owner_chat", text="  " + msg + " "))
        live = state["live"]
        owner, reply = live["recent_log"][-2:]
        self.assertEqual((owner["event"], owner["speaker"], owner["speech"]), ("owner_chat", "主人", msg))
        self.assertEqual((reply["event"], reply["dealer_cid"], reply["speech"]),
                         ("pet_reply", state["dealer_cid"], sync.return_value))
        self.assertEqual(live["last_chat"], reply)
        self.assertEqual(sync.call_args.kwargs["timeout"], 15.0)
        for part in (msg, "温柔龙娘", "喜欢数弹壳", '"live_count": 2'):
            self.assertIn(part, sync.call_args.args[1])
        self.decide("")
        self.assertIn(msg, sync.call_args.args[1])
        self.assertIn(reply["speech"], sync.call_args.args[1])
        sync.side_effect = TimeoutError
        game.handle_action(self.engine, dict(action="configure", bubble_enabled=True))
        self.bridge.classify.return_value = "neutral"
        state = game.handle_action(self.engine, dict(action="owner_chat", text="好"*200, target_cid="mang"))
        last = state["live"]["last_chat"]
        self.assertEqual(last["dealer_cid"], "mang")
        self.assertTrue(last["speech"])
        self.assertEqual(json.loads((self.root / "mang_replies.jsonl").read_text(encoding="utf-8"))["text"],
                         last["speech"])
        self.assertNotIn("last_chat", game.handle_action(self.engine, dict(action="clear_log"))["live"])

    def test_owner_chat_invalid(self):
        handler = SimpleNamespace(parsed=SimpleNamespace(path="/api/v2/real-game/action"))
        for text in ("", "  \t", None, 1, "字"*201):
            response = places.real_game(handler, SimpleNamespace(engine=self.engine),
                                        dict(action="owner_chat", text=text), lambda code, error: (code, error))
            self.assertEqual(response, (400, "请输入聊天内容"))
        self.assertEqual(game.get_state(self.engine)["live"]["recent_log"], [])

    def test_owner_wins_exclude_pet_duels(self):
        game.handle_buckshot_event(self.engine, dict(result="loss"))
        game.handle_action(self.engine, dict(action="configure", match_mode="pet_vs_pet"))
        game.handle_buckshot_event(self.engine, dict(result="loss"))
        state = game.get_state(self.engine)
        self.assertEqual(state["player_wins"], 1)
        self.assertEqual(state["stats"][state["player_cid"]]["wins"], 1)

    def test_handler_errors(self):
        handler = SimpleNamespace(parsed=SimpleNamespace(path="/api/v2/real-game/action"))
        server = SimpleNamespace(engine=self.engine)
        def reply(code, error):
            return code, error
        self.assertEqual(places.real_game(handler, server, [], reply)[0], 400)
        with patch.object(game, "handle_action", side_effect=RuntimeError("private")):
            self.assertEqual(places.real_game(handler, server, {}, reply),
                             (503, "真实游戏服务暂不可用"))

    def test_loopback_gateway(self):
        address = self.start_gateway()

        def call(path, data=None, identity=None):
            headers = {"Content-Type": "application/json"}
            if identity:
                headers["X-CityLife-Server-Id"] = identity
            conn = HTTPConnection(*address, timeout=2)
            try:
                conn.request("GET" if data is None else "POST", "/api/v2/real-game/" + path,
                             None if data is None else json.dumps(data), headers)
                res = conn.getresponse()
                return res.status, json.load(res)["data"]
            finally:
                conn.close()

        code, state = call("state")
        self.assertEqual(code, 200)
        sid = state["server_id"]
        self.assertEqual(sid, "test-instance")
        for path, data in (("buckshot/decide", dict(allowed_actions=SHOTS)),
                           ("buckshot/event", dict(result="win")),
                           ("action", dict(action="toggle_takeover", value=False))):
            self.assertEqual(call(path, data)[0], 409)
            self.assertEqual(call(path, data, "old")[0], 409)
            self.assertEqual(call(path, data, sid)[0], 200)

    @unittest.skipUnless(os.name == "nt", "Windows Tk overlay")
    def test_overlay(self):
        from core import real_game_overlay as overlay

        address = self.start_gateway()
        self.decide("live")
        with patch.object(overlay, "HTTPConnection", lambda *a, **kw: HTTPConnection(*address, **kw)):
            bar = overlay.RealGameOverlay()
            bar.root.withdraw()
            bar.key_state = None

            def wait_ready():
                deadline = time.monotonic() + 2
                while bar.pending or not bar.state:
                    self.assertLess(time.monotonic(), deadline)
                    bar.root.update()
                    time.sleep(0.01)

            try:
                wait_ready()
                self.assertEqual(bar.dot["fg"], overlay.AMBER)
                self.assertIn("实2/空1", bar.info["text"])
                for cid in ("dafeiyu", "hajimi", "mang", "gpt"):
                    bar.swap.invoke()
                    wait_ready()
                    self.assertEqual(bar.state["dealer_cid"], cid)
                self.assertTrue(bar.root.bind("<Escape>"))
                bar.send(action="configure", match_mode="pet_vs_pet")
                wait_ready()
                self.assertEqual(bar.name["text"], f"{bar.state['player_name']} vs {bar.state['dealer_name']}")
                bar.release()
                wait_ready()
                self.assertFalse(game.get_state(self.engine)["takeover"])
                self.assertEqual(bar.speech["text"], "已交还原版 AI")
                bar.control.invoke()
                wait_ready()
                self.assertTrue(game.get_state(self.engine)["takeover"])
            finally:
                bar.close()


class AutoMatchTests(unittest.TestCase):
    def setUp(self):
        from core.storage import CityLifeStorage
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.engine = SimpleNamespace(storage=CityLifeStorage(root / "auto.sqlite"), memory=Mock())
        self.proc = Mock(pid=12345)
        self.proc.poll.return_value = None
        self.spawn = self.enterContext(patch.object(game, "spawn_game", return_value=self.proc))
        self.scan = self.enterContext(patch.object(game, "_windows_process_paths", return_value=[]))
        self.bus = self.enterContext(patch.object(game, "_bridge", return_value=Mock())).return_value
        self.overlay = self.enterContext(patch.object(game, "open_overlay"))
        self.state = game._state(self.engine)
        self.state["catalog"][game.BUCKSHOT].update(ready=True, installed=True)
        self.state.update(takeover=False, player_cid="mang", dealer_cid="hajimi", bubble_enabled=False)
        self.addCleanup(game.shutdown, self.engine)

    def act(self, action="configure", **data):
        return game.handle_action(self.engine, dict(action=action, **data))

    def test_config_and_persistence(self):
        self.assertFalse(self.state["idle_autoplay"])
        self.assertEqual((self.state["idle_minutes"], self.state["idle_cooldown_minutes"]), (10, 90))
        for field, values in [("idle_autoplay", [1, "false"]), ("idle_minutes", [2, 61, 4.0, True]),
                              ("idle_cooldown_minutes", [14, 721, "30"])]:
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    self.act(**{field: value})
        for key in ("auto_session_active", "game_running", "auto_close_pending", "idle_last_started_at"):
            with self.assertRaises(ValueError):
                self.act(**{key: True})
        for minutes, cooldown in ((3, 15), (60, 720)):
            self.act(idle_autoplay=True, idle_minutes=minutes, idle_cooldown_minutes=cooldown)
            saved = game.get_state(SimpleNamespace(storage=self.engine.storage))
            self.assertTrue(saved["idle_autoplay"])
            self.assertEqual((saved["idle_minutes"], saved["idle_cooldown_minutes"]), (minutes, cooldown))

    def test_idle_gates_and_reap(self):
        from core import idle_couse_lab
        from core.desktop_couse import win_dpi
        def tick():
            return game.maybe_trigger_idle_autoplay(self.engine)

        with patch.object(idle_couse_lab, "state", return_value={"running": False}) as lab, \
                patch.object(win_dpi, "is_desktop_locked", return_value=False) as locked, \
                patch.object(win_dpi, "get_system_idle_seconds", return_value=600) as idle:
            self.assertFalse(tick())
            self.act(idle_autoplay=True)
            with patch.dict(self.state["catalog"][game.BUCKSHOT], ready=False):
                self.assertFalse(tick())
            self.scan.return_value = [EXE]
            self.assertFalse(tick())
            self.scan.return_value = []
            lab.return_value["running"] = True
            self.assertFalse(tick())
            lab.return_value["running"] = False
            with patch.dict(self.state, idle_last_started_at=time.time()):
                self.assertFalse(tick())
            locked.return_value = True
            self.assertFalse(tick())
            locked.return_value = False
            idle.return_value = 599
            self.assertFalse(tick())
            self.spawn.assert_not_called()
            idle.return_value = 600
            self.assertTrue(tick())
            self.assertFalse(tick())
            self.spawn.assert_called_once()
            self.overlay.assert_not_called()
            self.assertEqual(self.state["match_mode"], "pet_vs_pet")
            pair = self.state["player_cid"], self.state["dealer_cid"]
            self.assertNotEqual(pair[0], pair[1])
            self.assertNotEqual(pair, ("mang", "hajimi"))
            self.assertTrue(self.state["takeover"])
            self.proc.poll.return_value = 0
            self.assertFalse(tick())
            self.assertFalse(self.state["takeover"])
            self.assertEqual(self.state["match_mode"], "human_vs_pet")
            restored = game._state(SimpleNamespace(storage=self.engine.storage))
            self.assertGreater(restored["idle_last_started_at"], 0)
            self.assertEqual((restored["player_cid"], restored["dealer_cid"]), ("mang", "hajimi"))

    def settle(self):
        state = self.act("launch_auto_match", open_overlay=True)
        self.overlay.assert_called_once_with(self.engine)
        self.assertTrue(state["auto_session_active"] and state["game_running"])
        self.assertEqual((state["player_cid"], state["dealer_cid"]), ("mang", "hajimi"))
        self.assertEqual(state["idle_last_started_at"], 0)
        with self.assertRaises(ValueError):
            self.act("launch_auto_match")
        event = dict(event="result", result="win", match_id="single")
        game.handle_buckshot_event(self.engine, event)
        self.assertTrue(game.handle_buckshot_event(self.engine, event)["duplicate"])
        self.assertTrue(game.get_state(self.engine)["auto_close_pending"])
        return self.engine._real_game_timer

    def test_fallback_and_memory(self):
        with patch.object(game, "_AUTO_CLOSE_FALLBACK_SEC", 0.25):
            timer = self.settle()
            timer.join(3)
        self.assertFalse(timer.is_alive())
        self.proc.terminate.assert_called_once()
        self.proc.wait.assert_called_once_with(timeout=2)
        self.proc.kill.assert_not_called()
        self.assertEqual(self.engine.memory.record_long_term_memory.call_count, 2)
        self.assertEqual(self.bus.push_event.call_count, 2)
        self.assertFalse(game.get_state(self.engine)["auto_session_active"])
        saved = game._state(SimpleNamespace(storage=self.engine.storage))
        self.assertFalse(saved["takeover"])
        self.assertEqual(saved["match_mode"], "human_vs_pet")
        self.assertEqual(saved["stats"]["hajimi"]["wins"], 1)
        self.assertEqual(saved["stats"]["mang"]["losses"], 1)
        self.assertEqual(len(saved["match_history"]), 1)

    def test_timeout_kill(self):
        self.proc.wait.side_effect = [subprocess.TimeoutExpired("game", 2), 0]
        timer = self.settle()
        timer.function()
        self.proc.kill.assert_called_once()

    def test_escape_cancels_even_queued_timeout(self):
        timer = self.settle()
        state = self.act("toggle_takeover", value=False)
        self.assertFalse(state["auto_close_pending"] or state["auto_session_active"] or state["takeover"])
        self.assertTrue(state["game_running"])
        self.assertEqual(state["match_mode"], "pet_vs_pet")
        timer.function()
        self.proc.terminate.assert_not_called()

    def test_graceful_quit(self):
        timer = self.settle()
        self.proc.poll.return_value = 0
        state = game.get_state(self.engine)
        self.assertFalse(state["auto_session_active"] or state["auto_close_pending"] or state["game_running"])
        self.assertEqual(state["match_mode"], "human_vs_pet")
        timer.function()
        self.proc.terminate.assert_not_called()

    def test_shutdown_leaves_game_open(self):
        timer = self.settle()
        game.shutdown(self.engine)
        timer.function()
        self.proc.terminate.assert_not_called()
        self.assertFalse(game.get_state(self.engine)["auto_close_pending"])

    def test_launch_failure(self):
        self.spawn.side_effect = OSError("unavailable")
        with self.assertRaises(OSError):
            self.act("launch_auto_match")
        self.assertFalse(game.get_state(self.engine)["auto_session_active"])
        self.assertFalse(self.state["takeover"])


class PackTests(GatewayTests):
    @unittest.skipUnless(EXE.is_file(), "Buckshot Roulette required")
    def test_dual_turn_hooks(self):
        files = mod._patched_files(EXE)

        def patched(name):
            return files[f"res://scripts/{name}.gd"].decode()

        manager = patched("RoundManager")
        loader = mod.extract_from_exe(EXE, "res://scripts/ShellLoader.gd")
        self.assertIn("roundManager.SetupDeskUI()", loader.split("func LoadShells():")[1].split("\nfunc ")[0])
        self.assertIn("\n\tSetupDeskUI()", manager.split("func BeginPlayerTurn():")[1].split("\nfunc ")[0])
        setup = manager.split("func SetupDeskUI(auto_play = true):")[1].split("\nfunc ")[0]
        self.assertTrue(setup.rstrip().endswith("controller.previousFocus = deskUI_shotgun\n"
                                              "\tif auto_play: dealerAI._pet_run_player_turn()"))
        self.assertEqual(manager.count("_pet_run_player_turn()"), 1)
        interaction = patched("ItemInteraction")
        enable = interaction.split("func EnablePermissions(auto_play = true):")[1].split("\nfunc ")[0]
        self.assertIn("roundManager.SetupDeskUI(auto_play)", enable)
        self.assertNotIn("_pet_run_player_turn", interaction)
        dealer = patched("DealerIntelligence")
        self.assertIn("itemManager.interaction.EnablePermissions(false)", dealer)
        turn = dealer.split("func _pet_run_player_turn():")[1]
        self.assertLess(turn.index("_pet_turn_checking = true"), turn.index("await _pet_ensure_session()"))
        self.assertLess(turn.index("_pet_turn_checking = false"), turn.index("if not _pet_dual(state)"))
        self.assertIn("_pet_grabbing = true\n\tawait _pet_grab_once()\n\t_pet_grabbing = false", patched("ItemManager"))

    def test_dual_scene_hooks(self):
        boot = mod._BOOT.decode()
        self.assertIn('if mounted and DisplayServer.get_name() != "headless": _auto_loop()', boot)
        self.assertIn("func _advance(node, state):\n\tif not _auto_allowed(state): return", boot)
        for call in ("SkipIntro()", "Start()", "Interaction_BathroomDoor()", "Interaction_BackroomDoor()",
                     "PickUpWaiver()", 'GetInput(ch, "")', 'GetInput("", "enter")', "Response(false)",
                     'OpenLatch("L")', 'OpenLatch("R")', "OpenLid()", "ExitGame()", "Fly()", "Button_Retry()",
                     "_pet_grab_ready()", "_pet_auto_grab()", "_pet_turn_ready()", "_pet_run_player_turn()",
                     "_pet_release()"):
            self.assertIn("node." + call, boot)
        for cid, name in dict(dafeiyu="feiyu", hajimi="hajimi", gpt="gpt", mang="mang").items():
            self.assertIn(f'"{cid}": "{name}"', boot)
        self.assertIn('PET_NAMES.get(cid, "pet")', boot)


    def test_round_trip(self):
        files = {mod.TARGET: b"extends Node", "res://中文": bytes(range(256)), "empty": b""}
        blob = mod.build_pck_v2(files)
        self.assertEqual(mod.parse_gdpc(blob), files)
        with self.assertRaises(ValueError):
            mod.parse_gdpc(blob[:-1])

    @unittest.skipUnless(EXE.is_file(), "Buckshot Roulette 未安装")
    def test_real_script(self):
        script = mod.patch_dealer_script(mod.extract_from_exe(EXE))
        self.assertIn("await _pet_decide(", script)
        self.assertIn("req.timeout = 18.0", script)
        self.assertIn("bridge.show_thinking(dealer_cid, dealer_name)", script)
        self.assertEqual(script.count("bridge.hide_bubble()"), 3)
        for func, target in (("_pet_decide", "bridge"), ("_pet_run_player_turn", "bridge.player")):
            body = script.split("func " + func + "(", 1)[1].split("\nfunc ", 1)[0]
            self.assertIn('var speech = str(answer.get("speech", "")).strip_edges()', body)
            self.assertIn('if speech != "":\n\t\t\t' + target + '.show_speech(', body)
            self.assertIn('else:\n\t\t\t' + target + '.hide_bubble()', body)
        self.assertIn('str(answer.get("thought", "")), 7.5)', script)
        self.assertIn('speech, "", 6.0)', script)
        self.assertNotIn("await _pet_event", script)
        self.assertIn('await _pet_request(PET_URL + "event", extra)', script)
        base = script.split('const PET_URL = "')[1].split('"')[0]
        self.assertTrue(base.endswith("/api/v2/real-game/buckshot/"))
        self.assertIn('await _pet_request(PET_URL + "decide", snapshot)', script)
        helpers = script.split("func _pet_snapshot", 1)[1]
        for call in ('.size()', '.count("live")', '.count("blank")'):
            helpers = helpers.replace("shellSpawner.sequenceArray" + call, "")
        self.assertNotIn("sequenceArray", helpers)
        self.assertIn('knownShell if dealerKnowsShell else ""', helpers)

    @unittest.skipUnless(EXE.is_file(), "Buckshot Roulette 未安装")
    def test_headless_mount(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, APPDATA=tmp):
            self.engine = SimpleNamespace()
            self.enterContext(patch.object(game, "_WORKSPACES", dict.fromkeys(game.CHARACTERS, Path(tmp))))
            self.enterContext(patch.object(game, "BRIDGE", Path(tmp)))
            self.enterContext(patch.object(game, "_bridge", return_value=Mock()))
            game.handle_action(self.engine, dict(action="configure", match_mode="pet_vs_pet",
                                                 takeover=True, player_cid="dafeiyu", dealer_cid="gpt",
                                                 speech_mode="chatty", voice_enabled=False))
            host, port = self.start_gateway()
            root = Path(tmp)
            exe = root / EXE.name
            shutil.copyfile(EXE, exe)
            for dll in EXE.parent.glob("*.dll"):
                shutil.copyfile(dll, root / dll.name)
            pack, boot, cfg = mod._paths(exe)
            try:
                mod.install_mod(exe)
                self.assertTrue(mod.mod_status(exe)["installed"])
                # Windows Godot can resolve user:// via Known Folders despite APPDATA.
                # Point both references at the isolated sidecars for this probe.
                config = cfg.read_bytes().replace(b"user://pet_buckshot_boot.gd", boot.as_posix().encode())
                cfg.write_bytes(config)
                probe = boot.read_bytes().replace(b"user://pet_buckshot_patch.pck", pack.as_posix().encode())
                probe = probe.replace(b"127.0.0.1:8765", f"{host}:{port}".encode())
                # Drive the production close loop with a local pending-state fixture after the HTTP probe.
                probe = probe.replace(b"func _read_state():", b'''var close_reads = -1
func _read_state():
\tif close_reads >= 0:
\t\tclose_reads += 1
\t\tif close_reads == 3: print("CITY_CLOSE_RECHECK_OK")
\t\treturn {"auto_close_pending": true, "auto_game_pid": OS.get_process_id()}''')
                probe = probe.replace(b"get_tree().quit()", b'print("CITY_QUIT_OK"); get_tree().quit()')
                boot.write_bytes(probe + '''
        if mounted:
            var hooks = {"DealerIntelligence": "_pet_run_player_turn", "RoundManager": "_pet_reset_match", "ItemManager": "_pet_auto_grab", "ItemInteraction": "_pet_player_item", "ShotgunShooting": "_pet_player_shot"}
            for key in hooks:
                var patched = load("res://scripts/" + key + ".gd")
                if not patched or not patched.can_instantiate() or not patched.source_code.contains(hooks[key]): return
                if key == "RoundManager" and not patched.source_code.contains("func LoadShells():\\n\\tdealerAI._pet_round_start()"): return
                var instance = patched.new()
                if not instance: return
                instance.free()
                print("CITY_LOADED_", key)
            var script = load("res://scripts/DealerIntelligence.gd")
            if script and script.can_instantiate():
                for method in script.get_script_method_list():
                    if method.name == "_pet_decide":
                        var dealer = script.new()
                        if not dealer or not dealer.has_method("_pet_event_async"): return
                        if not dealer.has_method("_pet_round_start"): return
                        dealer.free()
                        print("CITY_PATCH_LOADED")
                        call_deferred("_finish_probe")

class MockMenu extends Node:
    var currentScreen = "main"
    var viewing_intro = true
    var assigningFocus = true
    var starts = 0
    func SkipIntro(): viewing_intro = false
    func Start(): starts += 1

class MockWaiver extends Node:
    var intrbranch_waiver = {"interactionAllowed": false}
    var btnParent_signature = {"visible": true}
    var intbranches = [{"interactionAllowed": true}]
    var typed = ""
    func PickUpWaiver(): pass
    func GetInput(ch, special): typed += ch + special

func _probe_watchdog():
    var dealer = load("res://scripts/DealerIntelligence.gd").new()
    var desk = load("res://scripts/RoundManager.gd").new()
    var items = load("res://scripts/ItemManager.gd").new()
    var interaction = load("res://scripts/ItemInteraction.gd").new()
    var intake = load("res://scripts/InteractionBranch.gd").new()
    var shells = load("res://scripts/ShellSpawner.gd").new()
    var button = Control.new()
    dealer.roundManager = desk
    dealer.itemManager = items
    dealer.shellSpawner = shells
    desk.deskUI_shotgun = button
    items.interaction = interaction
    items.interaction_intake = intake
    if dealer._pet_turn_ready(): return
    shells.sequenceArray.append("blank")
    if not dealer._pet_turn_ready(): return
    for flag in ["_pet_busy", "_pet_finished", "_pet_escape", "_pet_turn_checking"]:
        dealer.set(flag, true)
        if dealer._pet_turn_ready(): return
        dealer.set(flag, false)
    interaction.stealing = true
    if dealer._pet_turn_ready(): return
    interaction.stealing = false
    button.hide()
    if dealer._pet_turn_ready(): return
    intake.interactionAllowed = true
    items.moving = true
    items.lerpDuration = 1.0
    if items._pet_grab_ready(): return
    items.elapsed = 1.1
    if not items._pet_grab_ready(): return
    items._pet_grabbing = true
    if items._pet_grab_ready(): return
    for obj in [dealer, desk, items, interaction, intake, shells, button]: obj.free()
    print("CITY_WATCHDOG_OK")

func _probe_auto():
    if _pet_server != "": return
    var state = await _read_state()
    if not _auto_allowed(state) or _pet_server != "test-instance": return
    var menu = MockMenu.new()
    add_child(menu)
    _advance(menu, {"takeover": true, "match_mode": "human_vs_pet"})
    _advance(menu, {"takeover": false, "match_mode": "pet_vs_pet"})
    if not menu.viewing_intro: return
    for i in range(4): _advance(menu, state)
    if menu.starts != 1: return
    var waiver = MockWaiver.new()
    add_child(waiver)
    _advance(waiver, state)
    _advance(waiver, state)
    while _signing_waiver: await get_tree().process_frame
    if waiver.typed != "feiyuenter": return
    var second = MockWaiver.new()
    add_child(second)
    _advance(second, state)
    var key = InputEventKey.new()
    key.keycode = KEY_ESCAPE
    key.pressed = true
    show_thinking("gpt", "P2")
    player.show_thinking("dafeiyu", "P1")
    _input(key)
    if card.visible or player.card.visible or _auto_allowed(state): return
    while _signing_waiver or _stopping: await get_tree().process_frame
    if second.typed != "f" or _escape_active: return
    if (await _read_state()).get("takeover") != false: return
    print("CITY_AUTO_OK")

func _finish_probe():
    if get_node("/root/PetGameBridge") != self or not mounted: return
    if not load(get_script().resource_path).can_instantiate(): return
    player.show_speech("dafeiyu", "大肥鱼", "我先来啦！")
    if player.card.position != Vector2(24, 20) or player.card.position.x + player.card.size.x >= card.position.x: return
    if not (layer is CanvasLayer) or layer.layer != 128: return
    for control in [card, card.get_child(0), title, headline, detail]:
        if control.mouse_filter != Control.MOUSE_FILTER_IGNORE: return
    for label in [title, headline, detail]:
        var font = label.get_theme_font("font")
        if not (font is SystemFont) or font.font_names[0] != "Microsoft YaHei UI": return
    if title.get_theme_font_size("font_size") != 13 or headline.get_theme_font_size("font_size") != 17 or detail.get_theme_font_size("font_size") != 12: return
    var panel = card.get_theme_stylebox("panel")
    if panel.border_width_left != 2 or panel.corner_radius_top_left != 14 or panel.content_margin_left != 16: return
    for theme in [["dafeiyu", "12131a", "f2f3f7", "4d6bfe"], ["gpt", "161424", "f4f1ff", "b695ff"], ["hajimi", "171226", "f6f1ff", "9a6aff"], ["mang", "1f1714", "fff4ec", "d97757"]]:
        show_thinking(theme[0], "庄家")
        if not card.visible or headline.text != "正在端详牌桌、算这一枪……": return
        if panel.bg_color.to_html(false) != theme[1] or not is_equal_approx(panel.bg_color.a, 0.92): return
        if headline.get_theme_color("font_color").to_html(false) != theme[2]: return
        if panel.border_color.to_html(false) != theme[3] or title.get_theme_color("font_color") != panel.border_color: return
    hide_bubble()
    if card.visible or not player.card.visible or player.headline.text != "我先来啦！": return
    player.hide_bubble()
    show_speech("mang", "芒", "上一条", "", 0.001)
    show_speech("gpt", "龙娘GPT", "算好了", "实弹两发")
    for frame in range(25):
        await get_tree().process_frame
    if not card.visible or not detail.visible or title.text != "● 龙娘GPT" or headline.text != "算好了": return
    if card.size.x != 440 or card.position.y != 20: return
    if card.position.x + card.size.x != get_viewport().get_visible_rect().size.x - 24: return
    var short_height = card.size.y
    show_speech("hajimi", "哈基米", "这一枪空了".repeat(11), "剩下的弹数".repeat(24))
    for frame in range(5):
        await get_tree().process_frame
    if card.size.y <= short_height or card.size.x != 440: return
    show_speech("mang", "芒", "即将淡出", "", 0.001)
    await get_tree().create_timer(0.08).timeout
    if not card.visible or card.size.y >= short_height: return
    show_speech("gpt", "龙娘GPT", "下一枪")
    await get_tree().create_timer(0.3).timeout
    if not card.visible or card.modulate.a < 0.99 or headline.text != "下一枪": return
    show_speech("mang", "芒", "收桌。", "", 0.001)
    await get_tree().create_timer(0.35).timeout
    if card.visible or detail.visible: return
    print("CITY_BUBBLES_OK")
    _probe_watchdog()
    await _probe_auto()
    print("CITY_FRAME_25")
    close_reads = 0
    Engine.time_scale = 8.0
    _auto_loop()
    while close_reads == 0: await get_tree().process_frame
    _escape_generation += 1
    await get_tree().create_timer(4.5).timeout
    if close_reads != 1: return
    print("CITY_CLOSE_CANCEL_OK")

'''.replace("    ", "\t").encode())
                result = subprocess.run([str(exe), "--headless", "--quit-after", "1200"],
                                        cwd=root, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, timeout=45)
                output = result.stdout.decode(errors="replace")
                self.assertIn("Godot Engine v4.1.1", output, output[-2000:])
                self.assertEqual(result.returncode, 0, output[-2000:])
                for name in ("DealerIntelligence", "ShotgunShooting", "ItemInteraction", "RoundManager", "ItemManager"):
                    self.assertIn("CITY_LOADED_" + name, output, output[-3000:])
                self.assertIn("CITY_PATCH_LOADED", output, output[-2000:])
                self.assertIn("CITY_BUBBLES_OK", output, output[-2000:])
                self.assertIn("CITY_AUTO_OK", output, output[-3000:])
                self.assertIn("CITY_WATCHDOG_OK", output, output[-3000:])
                self.assertIn("CITY_FRAME_25", output, output[-2000:])
                self.assertIn("CITY_CLOSE_CANCEL_OK", output, output[-2000:])
                self.assertIn("CITY_CLOSE_RECHECK_OK", output, output[-2000:])
                self.assertIn("CITY_QUIT_OK", output, output[-2000:])
                self.assertNotRegex(output, r"SCRIPT ERROR|Parse Error|Compile Error")
            finally:
                if cfg.exists():
                    cfg.write_bytes(mod._CONFIG)
                mod.uninstall_mod(exe)
                for path in (pack, boot, cfg):
                    self.assertFalse(path.exists(), path)

