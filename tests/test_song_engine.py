"""Offline contract tests for the ACE-Step adapter and the private phone API."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from core import digital, growth, music_room, song_engine as songs
from core.engine import CityLifeEngine
from core.models import now_in_tz
from core.server import CityLifeHTTPServer


class AceHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_body(self, body, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        server = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server.calls.append((self.path, body))
        if self.path == "/release_task":
            data = {"task_id": "t"}
        elif self.path == "/query_result":
            if server.on_query:
                server.on_query()
            data = [{"task_id": "t", "status": server.status, "result": server.result}]
        else:
            return self.send_error(404)
        self.send_body(json.dumps({"code": 200, "data": data}).encode(), "application/json")

    def do_GET(self):
        self.server.calls.append((self.path, None))
        if self.server.redirect:
            self.send_response(302)
            self.send_header("Location", "/forbidden")
            self.end_headers()
            return
        self.send_body(self.server.audio, self.server.kind)


class LocalService(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.folder = self.base / "audio" / "songs" / "a"
        ace = self.ace = ThreadingHTTPServer(("127.0.0.1", 0), AceHandler)
        ace.calls, ace.status, ace.on_query = [], 1, None
        ace.result = [{"file": "clip.wav"}]
        ace.audio, ace.kind, ace.redirect = b"audio-fixture", "audio/wav", False
        threading.Thread(target=ace.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(ace.server_close)
        self.addCleanup(ace.shutdown)
        self.cfg = songs.SongEngineConfig(
            acestep_url=f"http://localhost:{ace.server_port}", timeout_sec=2,
            poll_interval_sec=.01, vram_lock_path=str(self.base / "vram.lock"))

    def render(self, **kw):
        song = dict(id="s", title="题目", style=" ", lines=["中文", "world"])
        return songs.render_song(song, data_dir=self.base, cid="a", config=self.cfg, **kw)

    def assert_clean(self):
        self.assertEqual(list(self.folder.glob("*")), [])
        with songs.GlobalVramLock(self.cfg.vram_lock_path, timeout_sec=0):
            pass


class SongEngineTests(LocalService):
    def test_loopback(self):
        for host in ("127.0.0.1", "localhost", "[::1]"):
            self.assertEqual(songs.validate_loopback_url("http://" + host + ":80/"),
                             "http://" + host.replace("localhost", "127.0.0.1") + ":80")
        for url in ("http://example.com", "https://localhost", "http://user@localhost",
                    "http://[::ffff:127.0.0.1]", "http://[::1]x", "http://localhost:",
                    "http://localhost:0", "http://localhost:65536", "http://localhost?",
                    "http://localhost/#", "http://localhost/a", "http://localhost\n"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                songs.validate_loopback_url(url)

    def test_config(self):
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "_conf_schema.json").read_text(encoding="utf8"))
        main = (root / "main.py").read_text(encoding="utf8")
        for key in ("acestep_url", "acestep_model", "applio_dir", "applio_python", "song_voice_models_json"):
            self.assertIn(f'self._cfg("{key}"', main)
            self.assertEqual(schema[key]["default"], getattr(songs.SongEngineConfig(), key, ""))
        for raw in ("{", "null", "[]", "[" * 2000):
            self.assertEqual(songs.parse_voice_models(raw), {})
        self.assertEqual(songs.parse_voice_models('{"a":{}}'), {"a": {}})

    def test_sandbox(self):
        for name in ("../x", "..\\x", "x/y", "C:x", "nul", "AUX ", "COM¹", "LPT9", ".", ".."):
            with self.subTest(name=name), self.assertRaises(ValueError):
                songs.safe_song_audio_path(self.base, "a", name if name in (".", "..") else name + ".wav")
            with self.assertRaises(ValueError):
                songs.safe_song_audio_path(self.base, name, "x.wav")
        self.folder.mkdir(parents=True)
        outside = self.base / "other.wav"
        outside.write_bytes(b"other")
        (self.folder / "link.wav").hardlink_to(outside)
        with self.assertRaises(ValueError):
            songs.safe_song_audio_path(self.base, "a", "link.wav")
        with patch.object(Path, "is_symlink", lambda p: p == self.folder):
            with self.assertRaises(ValueError):
                songs.safe_song_audio_path(self.base, "a", "x.wav")
        songs.remove_song_files(self.base, "a", ["link.wav", "../other.wav"])
        self.assertEqual(outside.read_bytes(), b"other")

    def test_list_result_and_no_proxy(self):
        with patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            out = self.render()
        self.assertEqual(out["status"], "rendered")
        self.assertEqual(Path(out["audio_path"]).read_bytes(), self.ace.audio)
        release, query, audio = self.ace.calls
        self.assertEqual(release[1]["prompt"], "题目")
        self.assertEqual(release[1]["vocal_language"], "zh")
        self.assertEqual(json.loads(query[1]["task_id_list"]), ["t"])
        self.assertEqual(audio[0], "/v1/audio?path=clip.wav")

    def test_redirect_size_and_bad_results(self):
        self.ace.redirect = True
        self.assertEqual(self.render()["status"], "failed")
        self.assertEqual(len(self.ace.calls), 3)
        self.ace.redirect = False
        with patch.object(songs, "MAX_AUDIO_BYTES", 3):
            self.assertEqual(self.render()["status"], "failed")
        self.ace.kind = "text/html"
        self.assertEqual(self.render()["status"], "failed")
        self.ace.kind = "audio/wav"
        for ref in ("https://example.com/a.wav", "//localhost/a.wav", "../x.wav",
                    "/v1/audio?path=x.wav&path=y.wav", "/v1/audio?path=http://localhost/a.wav"):
            self.ace.result = [{"file": ref}]
            self.assertEqual(self.render()["status"], "failed")
            self.assertEqual(self.ace.calls[-1][0], "/query_result")
        self.assert_clean()

    def test_busy_and_cancel(self):
        with songs.GlobalVramLock(self.cfg.vram_lock_path, timeout_sec=0):
            self.assertEqual(self.render()["status"], "vram_busy")
        self.assertEqual(self.render(vram_query_fn=lambda: 1)["status"], "vram_busy")
        self.assertFalse(self.ace.calls)
        event = threading.Event()
        self.ace.on_query = event.set
        self.ace.status = 0
        self.assertEqual(self.render(cancel_event=event)["status"], "cancelled")
        self.assert_clean()

    def voice(self):
        self.cfg.applio_python = sys.executable
        self.cfg.applio_dir = str(self.base)
        (self.base / "core.py").touch()
        model = self.base / "voice one.pth"
        model.touch()
        self.cfg.voice_models = {"a": {"pth_path": str(model)}}

    def test_applio(self):
        self.voice()
        def runner(args, **opts):
            self.assertFalse(opts["shell"])
            self.assertEqual(args[2::2], ["infer", str(self.base / "voice one.pth"), "",
                                           args[8], args[10], "WAV"])
            self.assertEqual(args[3::2], ["--pth-path", "--index-path", "--input-path",
                                         "--output-path", "--export-format"])
            self.assertTrue(Path(args[8]).is_file())
            Path(args[10]).write_bytes(b"converted")

        out = self.render(voice_model="a", subprocess_runner=runner)
        self.assertEqual(out["status"], "rendered")
        self.assertEqual(out["voice_model"], "a")
        self.assertEqual(list(self.folder.iterdir()), [Path(out["audio_path"])])
        self.assertEqual(Path(out["audio_path"]).read_bytes(), b"converted")

    def test_conversion_cancel_and_timeout(self):
        self.voice()
        event = threading.Event()
        with patch.object(subprocess, "Popen") as popen:
            proc = popen.return_value
            proc.poll.return_value = None
            proc.wait.side_effect = lambda **kw: event.set()
            self.assertEqual(self.render(voice_model="a", cancel_event=event)["status"], "cancelled")
            self.assertIs(popen.call_args.kwargs["shell"], False)
            proc.kill.assert_called_once()
        self.assert_clean()

        def timeout(args, **kw):
            Path(args[10]).write_bytes(b"partial")
            raise subprocess.TimeoutExpired(args, 1)

        self.assertEqual(self.render(voice_model="a", subprocess_runner=timeout)["status"], "timeout")
        self.assert_clean()


class SongApiTests(LocalService):
    def setUp(self):
        super().setUp()
        self.engine = CityLifeEngine(data_dir=self.base, enable_desktop_toast=False)
        for cid in ("a", "b"):
            self.engine.get_or_create_profile(cid, cid)
        self.server = CityLifeHTTPServer(self.engine, port=0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.addCleanup(music_room.clear_providers)
        self.url = f"http://127.0.0.1:{self.server.port}/api/v2/phone/music"
        self.opener = build_opener(ProxyHandler({}))
        self.key = self.post("create_song", title="题目", lines=["中文"])["result"]["id"]

    def post(self, action, **fields):
        body = json.dumps(dict(fields, character_id="a", action=action)).encode()
        req = Request(self.url, body, {"Content-Type": "application/json",
                                       "X-CityLife-Server-Id": self.server.server_id})
        with self.opener.open(req, timeout=5) as response:
            return json.load(response)["data"]

    def request_song(self, provider="acestep"):
        return self.post("request_song_render", song_id=self.key, provider_name=provider)["result"]

    def audio(self, query, code, **headers):
        request = Request(self.url + "/audio?" + query, headers=headers)
        try:
            response = self.opener.open(request, timeout=3)
        except HTTPError as exc:
            response = exc
        with response:
            self.assertEqual(response.status, code, (query, headers))
            if code == 200:
                self.assertEqual(response.headers["Content-Type"], "audio/wav")
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response.read(), self.ace.audio)

    def forget(self):
        digital.device(self.engine, "a", now_in_tz(self.engine.tz_name), "forget")

    def test_end_to_end_and_forget(self):
        self.engine.song_engine_config = self.cfg
        self.ace.result = json.dumps([{"file": "/v1/audio?path=F%3A%5Ctmp%5Ca%2Bb%20c.wav"}])
        row = self.request_song()
        self.assertIs(row["is_real_singing"], True)
        self.assertNotIn("audio_path", row)
        self.assertEqual(parse_qs(urlsplit(self.ace.calls[-1][0]).query),
                         {"path": [r"F:\tmp\a+b c.wav"]})
        name = row["audio_file"]
        other = self.folder.parent / "b" / name
        other.parent.mkdir()
        other.write_bytes(b"other")
        query = "character_id=a&file=" + name
        self.audio(query, 200)
        self.audio(query, 200, Origin="http://[::1]:8000")
        for origin in ("null", "https://other.invalid", "http://user@localhost",
                       "http://localhost:bad", "http://localhost/path"):
            self.audio(query, 403, Origin=origin)
        self.audio(query, 403, Host="other.invalid")
        self.audio("character_id=b&file=" + name, 404)
        self.forget()
        self.audio(query, 404)
        self.assertFalse((self.folder / name).exists())
        self.assertEqual(other.read_bytes(), b"other")
        self.folder.mkdir(exist_ok=True)
        (self.folder / name).write_bytes(b"restored")
        self.audio(query, 404)

    def test_parameters_and_strict_boolean(self):
        for query in ("", "character_id=a", "file=x.wav", "character_id=a&file=",
                      "character_id=a&file=x.wav&file=y.wav", "character_id=a&file=x.wav&extra=1"):
            self.audio(query, 400)
        for name in ("../x.wav", "..\\x.wav", "NUL.wav", "x.py"):
            self.audio(urlencode(dict(character_id="a", file=name)), 400)
        self.folder.mkdir(parents=True)
        (self.folder / "x.wav").write_bytes(self.ace.audio)
        with self.engine.storage._connect(True) as db:
            music_room.save_render_session(db, "a", dict(song_id=self.key, audio_file="x.wav",
                                                        is_real_singing=1))
        self.audio("character_id=a&file=x.wav", 404)

    def test_failure_no_growth(self):
        self.assertEqual(self.request_song()["status"], "provider_unconfigured")
        self.engine.song_engine_config = self.cfg
        self.cfg.timeout_sec = .15
        for status, expected in ((2, "failed"), (0, "timeout")):
            self.ace.status = status
            row = self.request_song()
            self.assertEqual(row["status"], expected)
            self.assertIs(row["is_real_singing"], False)
            self.assert_clean()
        with self.engine.storage._connect() as db:
            self.assertEqual(growth.view(db, "a")["entries"], [])

    def test_short_transaction(self):
        def provider(*_):
            with self.engine.storage._connect(True) as db:
                music_room.create_song(db, "b", "Concurrent", ["ok"])
            return dict(audio_path="fixture.wav", model_name="fixture")

        music_room.register_provider("test", provider)
        self.assertEqual(self.request_song("test")["status"], "rendered")
        with self.engine.storage._connect() as db:
            self.assertEqual(music_room.view(db, "b")["songs"][0]["title"], "Concurrent")

    def test_forget_in_flight(self):
        self.engine.song_engine_config = self.cfg
        self.ace.on_query = self.forget
        with self.assertRaises(HTTPError) as error:
            self.request_song()
        self.assertEqual(error.exception.code, 400)
        self.assert_clean()
        with self.engine.storage._connect() as db:
            self.assertEqual(music_room.view(db, "a")["sessions"], [])

    def test_revision_in_flight(self):
        self.engine.song_engine_config = self.cfg

        def revise():
            with self.engine.storage._connect(True) as db:
                music_room.revise_lyrics(db, "a", self.key, ["修订"])

        self.ace.on_query = revise
        with self.assertRaises(HTTPError) as error:
            self.request_song()
        self.assertEqual(error.exception.code, 400)
        self.assert_clean()


if __name__ == "__main__":
    unittest.main()
