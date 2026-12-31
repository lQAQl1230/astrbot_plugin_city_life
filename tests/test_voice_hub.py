"""Offline voice contracts using temporary SQLite databases and a loopback gateway."""
import io
import json
import sys
import tempfile
import threading
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import real_game, tool_policy, voice_hub as hub
from core.storage import CityLifeStorage


def wav_sample():
    out = io.BytesIO()
    with wave.open(out, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", ""))
        audio.writeframes(bytes(4000))
    return out.getvalue()


WAV = wav_sample()
ROLES = ("dafeiyu", "hajimi", "gpt", "mang")


class Bridge:
    drawing = False
    free = 3500

    def __init__(self):
        self.master_disable()

    def master_disable(self):
        self.locked = True
        self.mics = set()

    def master_allow_only(self):
        self.locked = False

    def master_enable(self):
        self.locked = False
        self.mics = {"feiyu", "hajimi", "gpt", "mang"}

    def set_bot_voice(self, name, enabled):
        (self.mics.add if enabled else self.mics.discard)(name)
        return True, ""

    def is_master_locked(self):
        return self.locked

    def is_bot_enabled(self, name):
        return not self.locked and not self.drawing and name in self.mics

    def is_draw_mode(self):
        return self.drawing

    def check_vram_for_tts(self, min_free_mb=3500):
        return self.free >= min_free_mb, ""


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.engine = SimpleNamespace(data_dir=self.root, storage=CityLifeStorage(self.root / "test.sqlite"))
        self.bridge = self.enterContext(patch.object(hub, "_bridge", return_value=None))
        self.legacy = self.enterContext(patch.object(hub, "_legacy", return_value=False))
        self.request = self.enterContext(patch.object(hub, "_request", return_value=WAV))
        async def stream():
            yield {"type": "WordBoundary"}
            yield {"type": "audio", "data": WAV[:20]}
            yield {"type": "audio", "data": WAV[20:]}

        self.edge = Mock(return_value=SimpleNamespace(stream=stream))
        self.enterContext(patch.dict(sys.modules, edge_tts=SimpleNamespace(Communicate=self.edge)))

    def act(self, action, **data):
        return hub.handle_action(self.engine, dict(action=action, **data))

    def master(self, mode):
        return self.act("set_master", master=mode)

    def preview(self):
        return self.act("preview", cid="dafeiyu", text="你好")

    def state(self):
        return hub.get_state(self.engine)

    def check_switches(self):
        self.assertEqual(self.state()["master"], "locked")
        with self.assertRaises(hub.VoiceError):
            self.preview()
        with self.assertRaises(hub.VoiceError):
            self.act("set_bot", cid="gpt", enabled=True)
        self.assertEqual(self.master("standby")["master"], "standby")
        for cid in ROLES:
            bots = self.act("set_bot", cid=cid, enabled=True)["bots"]
            self.assertEqual({c for c in bots if bots[c]["enabled"]}, {cid})
            self.act("set_bot", cid=cid, enabled=False)
        state = self.master("all_on")
        self.assertEqual(state["master"], "all_on")
        self.assertTrue(all(state["bots"][c]["enabled"] for c in ROLES))
        self.assertFalse(any(b["enabled"] for b in self.master("standby")["bots"].values()))
        self.assertEqual(self.master("locked")["master"], "locked")

    def test_sqlite_switches(self):
        self.check_switches()
        self.master("standby")
        self.act("set_bot", cid="feiyu", enabled=True)
        self.engine.storage = CityLifeStorage(self.root / "test.sqlite")
        self.assertTrue(self.state()["bots"]["dafeiyu"]["enabled"])
        self.assertFalse(self.state()["bridge_active"])

    def test_bridge_switches(self):
        bridge = self.bridge.return_value = Bridge()
        self.check_switches()
        saved = self.engine.storage.get_setting(hub.KEY)
        self.assertNotIn("master", saved)
        self.assertTrue(all("enabled" not in b for b in saved["bots"].values()))
        bridge.master_enable()
        self.assertEqual(self.state()["master"], "all_on")
        self.act("set_bot", cid="dafeiyu", enabled=False)
        self.assertNotIn("feiyu", bridge.mics)

    def test_local_guard_and_draw_fallback(self):
        bridge = self.bridge.return_value = Bridge()
        self.master("standby")
        bridge.free = 3499
        for call in (self.preview, lambda: self.master("all_on"),
                     lambda: self.act("set_bot", cid="gpt", enabled=True)):
            with self.assertRaisesRegex(hub.VoiceError, "显存"):
                call()
        bridge.free = 3500
        self.master("all_on")
        path = self.root / "voice.wav"
        path.write_bytes(WAV)
        self.request.side_effect = [b'{"ok":true}', json.dumps(dict(ok=True, wav=str(path))).encode()]
        self.check_clip(self.preview(), "local_8097")
        self.request.assert_called_with(hub.LOCAL + "/say", dict(text="你好", speaker="feiyu", emotion="neutral"))
        self.request.reset_mock()
        bridge.drawing = True
        self.assertTrue(self.state()["draw_mode"])
        with self.assertRaisesRegex(hub.VoiceError, "画图"):
            self.preview()
        self.act("save_config", auto_fallback_edge=True)
        clip = self.preview()
        self.check_clip(clip, "edge_tts", True)
        self.assertIn("画图", clip["fallback_reason"])
        # A bridge masks mic consent while drawing. Only explicit previews bypass the mic.
        with self.assertRaises(hub.VoiceError):
            hub.speak_for_scene(self.engine, "gpt", "你好")
        self.request.assert_not_called()
        self.edge.assert_called_once()

    def check_clip(self, clip, backend, fallback=False):
        self.assertEqual(clip["backend_used"], backend)
        self.assertIs(clip["fell_back"], fallback)
        self.assertEqual(clip["duration_sec"], .25)
        self.assertEqual(hub.read_audio(self.engine, clip["id"]), (WAV, "audio/wav"))

    def test_community_backends(self):
        self.master("standby")
        self.check_clip(self.preview(), "edge_tts")
        self.edge.assert_called_once_with("你好", "zh-CN-XiaoyiNeural", rate="+0%")
        self.act("save_config", backend="gptsovits_v2", base_url="http://127.0.0.1:9880")
        self.act("set_bot", cid="dafeiyu", ref_audio_path="reference.wav", speed=1.2)
        self.check_clip(self.preview(), "gptsovits_v2")
        url, payload = self.request.call_args.args
        self.assertEqual(url, "http://127.0.0.1:9880/tts")
        self.assertEqual(payload["ref_audio_path"], "reference.wav")
        self.assertEqual(payload["speed_factor"], 1.2)
        self.act("save_config", backend="openai_tts", api_key="dummy-key")
        self.check_clip(self.preview(), "openai_tts")
        self.assertEqual(self.request.call_args.args[0], "https://api.openai.com/v1/audio/speech")
        self.assertEqual(self.request.call_args.kwargs, dict(public=True, key="dummy-key"))

    def test_failure_fallback_and_probe(self):
        self.master("all_on")
        self.act("save_config", backend="openai_tts", auto_fallback_edge=True)
        self.request.side_effect = OSError("private-error")
        clip = self.act("chat", cid="gpt", text="你好", scene="real_qq")
        self.check_clip(clip, "edge_tts", True)
        self.assertNotIn("private-error", json.dumps(self.state()))
        self.assertEqual(self.state()["history"][0], clip)
        with self.assertRaises(hub.VoiceError):
            self.act("test_backend")
        self.edge.assert_called_once()

    def test_scenes(self):
        self.master("all_on")
        for scene, default in hub.SCENES.items():
            state = self.act("set_scene", cid="gpt", scene=scene, enabled=not default)
            self.assertTrue(state["bots"]["gpt"]["scenes_customized"])
            self.assertEqual(state["bots"]["mang"]["scenes"], hub.SCENES)
            if default:
                with self.assertRaisesRegex(hub.VoiceError, "场景"):
                    hub.speak_for_scene(self.engine, "gpt", "你好", scene=scene)
            else:
                self.check_clip(hub.speak_for_scene(self.engine, "gpt", "你好", scene=scene), "edge_tts")
        bot = self.act("reset_scenes", cid="gpt")["bots"]["gpt"]
        self.assertEqual(bot["scenes"], hub.SCENES)
        self.assertFalse(bot["scenes_customized"])

    def test_tools(self):
        def check(on):
            for mode in ("all", "dynamic"):
                allowed = tool_policy.allowed_tools("语音", owner_private=True, embedded=True,
                    state={"tool_context": hub.tool_context(self.engine)}, album={}, config={"tool_mount_mode": mode})
                self.assertEqual(allowed & tool_policy.VOICE_TOOLS, tool_policy.VOICE_TOOLS if on else set())
        check(False)
        self.act("save_config", allow_pet_autonomy=True)
        check(False)
        self.master("standby")
        check(True)
        self.legacy.return_value = True
        check(False)
        self.act("save_config", takeover_legacy_voice_switch=True)
        check(True)
        self.act("save_config", allow_pet_autonomy=False)
        check(False)

    def test_key_origin(self):
        secret = "only-for-this-test"
        saved = self.act("save_config", backend="openai_tts", api_key=secret)
        for state in (saved, self.state(), self.act("save_config", base_url="https://api.openai.com/v2")):
            self.assertNotIn(secret, json.dumps(state))
            self.assertTrue(state["openai_tts"]["api_key_set"])
            self.assertNotIn("api_key", state["openai_tts"])
        self.assertEqual(self.engine.storage.get_setting(hub.KEY)["openai_tts"]["api_key"], secret)
        self.act("save_config", base_url="https://another.invalid/v1")
        self.assertFalse(self.state()["openai_tts"]["api_key_set"])
        self.assertEqual(self.engine.storage.get_setting(hub.KEY)["openai_tts"]["api_key"], "")

    def test_endpoint_boundaries(self):
        for backend, urls in {
            "openai_tts": ["http://example.org", "https://127.0.0.1", "https://[::1]", "https://10.0.0.1",
                           "https://169.254.169.254", "https://168.63.129.16", "https://user@example.org",
                           "https://example.org/?token=x"],
            "gptsovits_v2": ["file:///tmp/a", "http://169.254.169.254", "http://[fd00:ec2::254]", "http://8.8.8.8"]
        }.items():
            for url in urls:
                with self.subTest(url=url), self.assertRaises(hub.VoiceError):
                    self.act("save_config", backend=backend, base_url=url)
        for public, ip in [(True, "10.0.0.1"), (False, "169.254.169.254"), (False, "fd00:ec2::254")]:
            with patch.object(hub.socket, "getaddrinfo", return_value=[(0, 0, 0, "", (ip, 443))]):
                with self.assertRaises(hub.VoiceError):
                    hub._endpoint("https://example.invalid", public, resolve=True)

    def test_cache(self):
        for bad in ("../outside", "..\\outside", "a"*32 + ".wav", "%2e%2e%2f", "f"*33, None):
            for method in (hub.read_audio, hub.delete_clip):
                with self.subTest(bad=bad), self.assertRaises(hub.VoiceError):
                    method(self.engine, bad)
        self.master("standby")
        ids = [self.preview()["id"] for _ in range(51)]
        folder = self.root / "voice_cache"
        self.assertEqual([c["id"] for c in self.state()["history"]], ids[:0:-1])
        self.assertEqual({p.stem for p in folder.iterdir()}, set(ids[1:]))
        with self.assertRaises(FileNotFoundError):
            hub.read_audio(self.engine, ids[0])
        state = self.act("delete_clip", clip_id=ids[1])
        self.assertEqual(len(state["history"]), 49)
        self.assertFalse((folder / (ids[1] + ".wav")).exists())
        self.assertEqual(self.act("clear_history")["history"], [])
        self.assertEqual(list(folder.iterdir()), [])

    def test_serial_queue(self):
        self.master("all_on")
        started, release, waiting = threading.Event(), threading.Event(), threading.Event()
        lock = hub._queue

        def acquire(**kwargs):
            if lock.locked():
                waiting.set()
            return lock.acquire(**kwargs)

        def render(*args):
            started.set()
            if not release.wait(5):
                raise TimeoutError
            return WAV

        queue = SimpleNamespace(acquire=acquire, release=lock.release)
        with patch.object(hub, "_queue", queue), patch.object(hub, "_render", side_effect=render) as synth, \
                ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.preview)
            try:
                self.assertTrue(started.wait(3))
                second = pool.submit(hub.speak_for_scene, self.engine, "mang", "你好", scene="real_qq")
                self.assertTrue(waiting.wait(3))
                self.assertEqual(synth.call_count, 1)
            finally:
                release.set()
            self.check_clip(first.result(), "edge_tts")
            self.check_clip(second.result(), "edge_tts")
            self.assertEqual(len(self.state()["history"]), 2)

    def test_shutdown_before_commit(self):
        self.check_shutdown(False)

    def test_shutdown_before_fallback(self):
        self.check_shutdown(True)

    def blocked_playback(self):
        self.master("all_on")
        self.enterContext(patch.dict(hub.os.environ, CITYLIFE_DISABLE_LOCAL_AUDIO="0"))
        started, release = threading.Event(), threading.Event()

        def play(path, mime):
            started.set()
            release.wait(5)

        player = self.enterContext(patch.object(hub, "_play_file", side_effect=play))
        hub.speak_for_scene(self.engine, "gpt", "默认不外放")
        player.assert_not_called()
        real_game._speak("feiyu", "开始", "neutral", self.engine)
        worker = hub._play_worker
        self.addCleanup(worker.join, 5)
        self.addCleanup(release.set)
        self.assertTrue(started.wait(3))
        path, mime = player.call_args.args
        self.assertEqual((path.read_bytes(), mime), (WAV, "audio/wav"))
        return player, worker, release

    def test_serial_local_playback_drops_oldest(self):
        player, worker, release = self.blocked_playback()
        clips = [hub.speak_for_scene(self.engine, "gpt", str(i), play_local=True) for i in range(4)]
        self.assertEqual(player.call_count, 1)
        release.set()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual([c.args[0].stem for c in player.call_args_list[1:]], [c["id"] for c in clips[1:]])

    def test_stop_local_playback(self):
        player, worker, release = self.blocked_playback()
        hub.speak_for_scene(self.engine, "gpt", "待播", play_local=True)
        with patch.object(hub, "_interrupt_playback", side_effect=lambda mime: release.set()) as stop:
            hub.stop_game_speech(self.engine)
            stop.assert_called_once_with("audio/wav")
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertFalse(hub._play_queue)
        player.assert_called_once()

    def test_mute_before_playback(self):
        player, worker, release = self.blocked_playback()
        hub.speak_for_scene(self.engine, "gpt", "待播", play_local=True)
        self.master("locked")
        release.set()
        worker.join(5)
        player.assert_called_once()

    @unittest.skipUnless(hub.os.name == "nt", "Windows audio APIs")
    def test_windows_audio_commands(self):
        import winsound
        self.enterContext(patch.dict(hub.os.environ, CITYLIFE_DISABLE_LOCAL_AUDIO="0"))
        with patch.object(winsound, "PlaySound") as play:
            wav = self.root / "测试.wav"
            hub._play_file(wav, "audio/wav")
            play.assert_called_once_with(str(wav), winsound.SND_FILENAME | winsound.SND_NODEFAULT)
            hub._interrupt_playback("audio/wav")
            play.assert_called_with(None, 0)
        mp3 = self.root / "测试 1.mp3"
        alias = hub._mci_alias
        with patch.object(hub, "_mci", return_value=0) as send:
            hub._play_file(mp3, "audio/mpeg")
            self.assertEqual([call.args[0] for call in send.call_args_list], [
                f'open "{mp3}" type mpegvideo alias {alias}', f"play {alias} wait", f"close {alias}"])
            send.reset_mock()
            hub._interrupt_playback("audio/mpeg")
            send.assert_called_once_with(f"close {alias}")

    def test_disable_local_audio(self):
        self.master("all_on")
        with patch.dict(hub.os.environ, CITYLIFE_DISABLE_LOCAL_AUDIO="1"), patch.object(hub, "_play_file") as play:
            clip = hub.speak_for_scene(self.engine, "gpt", "静默", play_local=True)
            self.assertTrue(clip["ok"])
            self.assertFalse(hub._play_queue)
            self.assertIsNone(hub._play_worker)
            play.assert_not_called()

    def check_shutdown(self, fail):
        self.master("all_on")
        self.act("save_config", backend="gptsovits_v2", auto_fallback_edge=True)
        started, release = threading.Event(), threading.Event()

        def render(*args):
            started.set()
            release.wait(5)
            if fail:
                raise OSError
            return WAV

        with patch.object(hub, "_render", side_effect=render), ThreadPoolExecutor(1) as pool:
            worker = pool.submit(real_game._speak, "mang", "你好", "neutral", self.engine)
            try:
                self.assertTrue(started.wait(3))
                real_game.shutdown(self.engine)
                self.engine.storage = Mock()
            finally:
                release.set()
            worker.result()
            real_game._speak("mang", "你好", "neutral", self.engine)
            self.assertEqual(self.engine.storage.mock_calls, [])
            self.assertFalse((self.root / "voice_cache").exists())

    def test_gateway(self):
        from core.engine import CityLifeEngine
        from core.server import CityLifeHTTPServer
        engine = CityLifeEngine(self.root / "data", backup_dir=self.root / "backup", enable_desktop_toast=False)
        server = CityLifeHTTPServer(engine, port=0)
        server.start()
        self.addCleanup(server.stop)

        def exchange(route, payload=None, mime="application/json", status=200):
            conn = HTTPConnection("127.0.0.1", server.port, timeout=5)
            try:
                headers = {"Content-Type": "application/json", "X-CityLife-Server-Id": server.server_id,
                           "Origin": f"http://127.0.0.1:{server.port}"}
                body = json.dumps(payload).encode() if payload else None
                conn.request("POST" if body else "GET", "/api/v2/voice/" + route, body, headers)
                response = conn.getresponse()
                raw = response.read()
                self.assertEqual(response.status, status, raw[:200])
                self.assertEqual(response.headers.get_content_type(), mime)
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                if mime != "application/json":
                    return raw
                result = json.loads(raw)
                self.assertEqual(result["ok"], status == 200)
                self.assertNotIn(b"gateway-secret", raw)
                return result["data"]
            finally:
                conn.close()

        self.assertEqual(exchange("state")["master"], "locked")
        exchange("action", dict(action="save_config", openai_tts={"api_key": "gateway-secret"}))
        self.assertTrue(exchange("state")["openai_tts"]["api_key_set"])
        exchange("action", dict(action="set_master", master="standby"))
        clip = exchange("action", dict(action="preview", cid="gpt", text="网关试听"))
        self.assertEqual(exchange("state")["history"][0], clip)
        route = "audio/" + clip["id"]
        self.assertEqual(exchange(route, mime="audio/wav"), WAV)
        exchange("action", dict(action="delete_clip", id=clip["id"]))
        exchange(route, status=404)


if __name__ == "__main__":
    unittest.main()
