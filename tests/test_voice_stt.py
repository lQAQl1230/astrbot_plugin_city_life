"""Offline STT contracts. Only the gateway test uses a loopback socket."""
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import voice_hub as hub, voice_stt as stt
from core.storage import CityLifeStorage


WAV = stt._wav(b"\x00\x08\x00\xf8" * 3200)
UPLOAD = base64.b64encode(WAV).decode()


class VoiceSTTTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CITYLIFE_DISABLE_LOCAL_AUDIO="1"))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.engine = SimpleNamespace(data_dir=self.root, storage=CityLifeStorage(self.root / "db.sqlite"),
                                      cloud_models=Mock())
        self.engine.cloud_models.sync.return_value = "听见了"
        self.enterContext(patch.object(hub, "_bridge", return_value=None))
        self.request = self.enterContext(patch.object(hub, "_request", side_effect=AssertionError("network")))
        self.s = stt._session(self.engine)
        self.addCleanup(stt.shutdown, self.engine)

    def act(self, action, **kw):
        return stt.handle_action(self.engine, dict(action=action, **kw))

    def config(self, **kw):
        return self.act("set_config", config=kw)

    def test_settings_and_origin(self):
        state = self.config(backend="openai_stt", ptt_key="F8", local_paraformer={"idle_timeout_sec": 17},
                            openai_stt={"api_key": "test-secret"})
        self.assertNotIn("test-secret", json.dumps(state))
        self.assertNotIn("api_key", state["openai_stt"])
        saved = stt.get_state(self.engine)
        self.assertEqual(saved["ptt_key"], "F8")
        self.assertEqual(saved["local_paraformer"]["idle_timeout_sec"], 17)
        self.assertTrue(self.config(openai_stt={"base_url": "https://api.openai.com:443/v2",
                                               "api_key": ""})["openai_stt"]["api_key_set"])
        for url in ("https://127.0.0.1", "https://192.168.1.1", "https://[::1]", "http://example.com"):
            with self.subTest(url=url), self.assertRaises(hub.VoiceError):
                self.config(openai_stt={"base_url": url})
        self.assertEqual(stt._load(self.engine)["openai_stt"]["api_key"], "test-secret")
        self.assertFalse(self.config(openai_stt={"base_url": "https://example.com/v1"})["openai_stt"]["api_key_set"])
        self.request.assert_not_called()

    def test_browser_no_upload_and_stale_backend(self):
        self.config(backend="browser_speech", openai_stt={"api_key": "dummy"})
        with self.assertRaises(stt.STTError):
            self.act("transcribe_upload", audio_base64=UPLOAD)
        self.config(backend="openai_stt")
        with patch.object(stt, "Recorder") as recorder, self.assertRaisesRegex(stt.STTError, "变更"):
            self.act("record_start", backend="local_paraformer")
        recorder.assert_not_called()
        with self.assertRaises(stt.STTError):
            self.act("transcribe_upload", backend="local_paraformer", audio_base64=UPLOAD)
        self.request.assert_not_called()

    def test_legacy_phone_and_interrupt(self):
        with patch.object(hub, "_legacy", return_value=True), patch.object(hub, "_render", return_value=WAV):
            hub.handle_action(self.engine, dict(action="set_master", master="all_on"))
            self.assertFalse(hub.get_state(self.engine)["takeover_legacy_voice_switch"])
            clip = hub.speak_for_scene(self.engine, "mang", "你好", scene="phone_talk")
            self.assertEqual(clip["source"], "phone_talk")
            with self.assertRaises(hub.VoiceError):
                hub.speak_for_scene(self.engine, "mang", "你好", scene="real_chat")
        other = (object(), "other")
        with patch.object(hub, "_play_queue", [(self.engine, "mine"), other]), \
             patch.object(hub, "_playing", (self.engine, "playing")), patch.object(hub, "_interrupt_playback") as stop:
            self.act("interrupt")
            stop.assert_called_once_with("playing")
            self.assertEqual(hub._play_queue, [other])

    def test_recording(self):
        self.config(backend="local_paraformer", ptt_target="phone_talk")
        rec = self.enterContext(patch.object(stt, "Recorder")).return_value
        rec.level.return_value = .2
        interrupt = self.enterContext(patch.object(hub, "stop_local_playback"))
        recognize = self.enterContext(patch.object(self.s.worker, "recognize", return_value="你好"))
        self.enterContext(patch.object(self.s.stop, "wait", return_value=False))
        for duration, raw, reason in ((.1, WAV, "太短"), (1, stt._wav(bytes(12800)), "人声"),
                                      (1, stt._wav(bytes(12798)), "太短"), (31, WAV, "超时")):
            rec.stop.return_value = raw
            token = self.act("record_start")["token"]
            self.s.started -= duration
            with self.assertRaisesRegex(stt.STTError, reason):
                self.act("record_stop", token=token)
        recognize.assert_not_called()
        token = self.act("record_start")["token"]
        self.assertEqual(interrupt.call_count, 5)
        self.s.started -= .5
        result = self.act("record_stop", token=token)
        self.assertEqual(result["runtime"]["draft"]["text"], "你好")
        self.assertEqual(recognize.call_args.args[1], WAV)
        self.assertEqual(result["talk_history"], [])

    def test_single_flight(self):
        self.config(backend="local_paraformer")
        entered, release = threading.Event(), threading.Event()

        def recognize(*args):
            entered.set()
            release.wait(5)
            return "你好"

        with patch.object(self.s.worker, "recognize", recognize), ThreadPoolExecutor(1) as pool:
            task = pool.submit(self.act, "transcribe_upload", audio_base64=UPLOAD)
            try:
                self.assertTrue(entered.wait(3))
                with self.assertRaisesRegex(stt.STTError, "忙"):
                    self.act("transcribe_upload", audio_base64=UPLOAD)
            finally:
                release.set()
            self.assertEqual(task.result()["text"], "你好")

    def test_worker_protocol_idle_and_shutdown(self):
        # Run the real JSON-lines protocol in an isolated interpreter with a fake model.
        for name in ("model.pt", "config.yaml"):
            (self.root / name).touch()
        local = dict(python_path=sys.executable, model_dir=str(self.root), idle_timeout_sec=1)
        bootstrap = """
import runpy, sys, types
class Model:
    def __init__(self, **kw):
        assert kw['device'] == 'cpu'
        print('model startup noise')
    def generate(self, input):
        with open(input, 'rb') as f:
            assert f.read(4) == b'RIFF'
        return [dict(text=' 你 好 ')]
sys.modules['funasr'] = types.SimpleNamespace(AutoModel=Model)
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        spawn = subprocess.Popen

        def fake(args, **kw):
            return spawn(args[:2] + ["-c", bootstrap] + args[2:], **kw)

        worker = self.s.worker
        with patch.object(subprocess, "Popen", fake):
            self.assertEqual(worker.recognize(local, WAV), "你好")
            first = worker.process
            self.assertEqual(worker.recognize(local, WAV), "你好")
            self.assertIs(worker.process, first)
            worker.timer.join(5)
            self.assertIsNone(worker.process)
            self.assertEqual(first.poll(), 0)
            worker.recognize(local, WAV)
            proc = worker.process
            stt.shutdown(self.engine)
            self.assertIsNotNone(proc.poll())
            self.assertIsNone(worker.timer)
            self.assertIsNone(worker.process)
            with self.assertRaises(stt.STTError):
                worker.recognize(local, WAV)

    def test_shutdown_recording(self):
        self.config(backend="local_paraformer")
        with patch.object(stt, "Recorder") as recorder:
            self.act("record_start", target="phone_talk")
            stt.shutdown(self.engine)
            recorder.return_value.stop.assert_called_once()
            self.assertTrue(self.s.timeout.finished.is_set())
            self.assertIsNone(self.s.recorder)

    def test_history_clip_undo_clear(self):
        self.config(backend="browser_speech")
        draft = self.act("browser_result", text="你好")["runtime"]["draft"]
        with patch.object(hub, "speak_for_scene", return_value={"id": "clip"}) as speak, \
             patch.object(threading.Thread, "start", lambda thread: thread.run()):
            state = self.act("send_talk", text="你好", source="voice", id=draft["id"])
            speak.assert_called_once_with(self.engine, "hajimi", "听见了", scene="phone_talk", play_local=True)
        self.assertIsNone(state["runtime"]["draft"])
        rows = self.engine.storage.get_setting(stt.KEY, {})["talk_history"]
        self.assertEqual([(r["role"], r["source"], r["clip_id"]) for r in rows],
                         [("owner", "voice", ""), ("pet", "text", "clip")])
        self.config(auto_reply_voice=False)
        self.act("send_talk", character_id="mang", text="晚安")
        self.act("send_talk", text="再见")
        self.assertEqual(len(self.act("undo_last_talk", character_id="hajimi")["talk_history"]), 4)
        left = self.act("clear_talk", character_id="hajimi")["talk_history"]
        self.assertEqual([r["character_id"] for r in left], ["mang", "mang"])
        self.assertEqual(self.act("clear_talk")["talk_history"], [])

    def test_game_routing(self):
        self.config(backend="browser_speech")
        draft = self.act("browser_result", text="手机")["runtime"]["draft"]
        game = dict(game_running=True, live={"in_match": True})
        with patch.object(stt.real_game, "get_state", return_value=game), patch.object(stt.real_game, "handle_action") as send:
            result = self.act("browser_result", target="auto", text="开局")
            send.assert_called_once_with(self.engine, dict(action="owner_chat", text="开局", source="voice"))
            self.assertEqual(result["talk_history"], [])
            self.assertEqual(result["runtime"]["draft"], draft)
            self.config(send_mode_game="confirm")
            game_draft = self.act("browser_result", target="real_game", text="等等")["runtime"]["draft"]
            self.assertEqual(game_draft["target"], "real_game")
            self.assertEqual(self.act("dismiss_draft", id=draft["id"])["runtime"]["draft"], game_draft)
            send.assert_called_once()
        self.engine.cloud_models.sync.assert_not_called()

    def test_gateway(self):
        from core.engine import CityLifeEngine
        from core.server import CityLifeHTTPServer
        engine = CityLifeEngine(self.root / "data", backup_dir=self.root / "backup", enable_desktop_toast=False)
        server = CityLifeHTTPServer(engine, port=0)
        server.start()
        self.addCleanup(server.stop)

        def exchange(payload=None):
            conn = HTTPConnection("127.0.0.1", server.port, timeout=5)
            try:
                headers = {"Content-Type": "application/json", "X-CityLife-Server-Id": server.server_id,
                           "Origin": f"http://127.0.0.1:{server.port}"}
                conn.request("POST" if payload else "GET", "/api/v2/voice/stt/" + ("action" if payload else "state"),
                             json.dumps(payload) if payload else None, headers)
                response = conn.getresponse()
                raw = response.read()
                self.assertEqual(response.status, 200, raw[:200])
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                self.assertNotIn(b"gateway-secret", raw)
                return json.loads(raw)["data"]
            finally:
                conn.close()

        self.assertEqual(exchange()["server_id"], server.server_id)
        result = exchange(dict(action="set_config", config={"openai_stt": {"api_key": "gateway-secret"}}))
        self.assertTrue(result["openai_stt"]["api_key_set"])
        self.assertTrue(exchange()["openai_stt"]["api_key_set"])
