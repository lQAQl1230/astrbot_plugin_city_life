"""Wave 2 integration tests. Providers return metadata only."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from core import commute, digital, growth, memo, music_room as music
from core.engine import CityLifeEngine
from core.models import DailyPlan, PlanBlock, now_in_tz
from core.server import CityLifeHTTPServer


class PhoneTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.engine = CityLifeEngine(data_dir=Path(tmp.name), enable_desktop_toast=False)
        for cid in ("a", "b"):
            self.engine.get_or_create_profile(cid, cid)
        self.connect = self.engine.storage._connect
        self.addCleanup(music.clear_providers)

    def test_as_of_and_last_bus(self):
        day = "2026-12-24"

        def block(hour, status="planned"):
            return PlanBlock(hour, day+"T"+hour+":00", day+"T"+hour+":30",
                             "park", "公园", False, hour, status=status)

        self.engine.storage.save_plan(DailyPlan("a", day, "", [
            block("22"), block("21", "cancelled"), block("20")]))
        with self.connect(immediate=True):
            data = commute.snapshot(self.engine, "a", day+"T12:05:30Z")
            self.assertEqual(data["as_of"], day+"T20:05:30+08:00")
            self.assertEqual(data["current_block"]["activity"], "20")
            self.assertEqual(data["next_block"]["activity"], "22")
            self.assertEqual(data["next_in_minutes"], 114)
            self.assertEqual(data["last_bus_in_minutes"], 174)
            for hour in ("23:00", "23:45"):
                data = commute.snapshot(self.engine, "a", day+"T"+hour)
                self.assertEqual(data["last_bus_in_minutes"], 0)
                self.assertEqual(data["last_bus_label"], "已过末班车")
                self.assertIsNone(data["next_in_minutes"])

    def test_listening(self):
        with self.connect(True) as db:
            for kind in ("local", "public_domain", "bilibili"):
                t = music.add_track(db, "a", "海边", source_kind=kind, duration_sec=60)
            for kind in ("", "stream", "LOCAL", None):
                with self.assertRaises(ValueError):
                    music.add_track(db, "a", "歌", source_kind=kind)
            zero = music.add_track(db, "a", "静默")
            with self.assertRaises(ValueError):
                music.update_playback(db, "a", zero["id"], 1)
            for pos in (-1, 61, float("nan"), True, "1"):
                with self.assertRaises(ValueError):
                    music.update_playback(db, "a", t["id"], pos)
            music.update_playback(db, "a", t["id"], 60)
            music.save_inspiration(db, "a", t["id"], "听感", "留给草稿")
            item = memo.view(db, "a")["excerpts"][0]
            self.assertEqual((item["source_kind"], item["ref"], item["quote"]), ("music", t["id"], "听感"))
            with self.assertRaises(ValueError):
                music.save_inspiration(db, "b", t["id"], "听感")

    def test_revision_and_practice(self):
        with self.connect(True) as db:
            key = music.create_song(db, "a", "草稿", ["第一句", "第二句"])["id"]
            for lines in ("字符串", [], [""], [1], ["行"]*65):
                with self.assertRaises(ValueError):
                    music.revise_lyrics(db, "a", key, lines)
            music.revise_lyrics(db, "a", key, [" 第 一句 ", "第二句"])
            entry = growth.view(db, "a")["entries"][0]
            self.assertEqual(entry["status"], "no_change")
            self.assertFalse(entry["verified"])
            result = music.revise_lyrics(db, "a", key, ["第一句", "修订"])
            self.assertEqual(result["changed_count"], 1)
            entry = growth.view(db, "a")["entries"][0]
            self.assertEqual(entry["status"], "verified_change")
            self.assertTrue(entry["verified"])
            self.assertEqual(entry["proof"]["diffs"], [dict(line_index=1, before="第二句", after="修订")])
            for mode in ("spoken_tts", "rehearsal"):
                self.assertFalse(music.record_vocal_practice(db, "a", key, mode)["is_real_singing"])
            with self.assertRaises(ValueError):
                music.record_vocal_practice(db, "a", key, "sung")
            self.assertEqual(len(growth.view(db, "a")["entries"]), 2)

    def test_provider(self):
        with self.connect(True) as db:
            key = music.create_song(db, "a", "草稿", ["文本"])["id"]
            event = threading.Event()

            def render(status, **options):
                row = music.request_song_render(db, "a", key, "test", "voice", **options)
                self.assertEqual(row["status"], status)
                self.assertEqual(row["is_real_singing"], status == "rendered")
                return row

            render("provider_unconfigured")
            music.register_provider("test", lambda *_: 1/0)
            render("vram_busy", vram_busy_fn=lambda: True)
            with music._render_lock:
                render("vram_busy")
            event.set()
            render("cancelled", cancel_event=event)
            event.clear()
            render("failed")
            for output in (None, {"audio_path": "x"}, {"model_name": "m", "audio_path": " "}):
                music.register_provider("test", lambda *_: output)
                render("failed")
            good = dict(audio_path="fixture.wav", model_name="fixture")
            music.register_provider("test", lambda *_: event.set() or good)
            render("cancelled", cancel_event=event)
            self.assertEqual(growth.view(db, "a")["entries"], [])
            row = render("rendered")
            self.assertEqual((row["mode"], row["voice_model"], row["model_name"], row["audio_path"]),
                             ("sung", "voice", "fixture", "fixture.wav"))
            self.assertEqual(music.view(db, "a")["sessions"][-1], row)

    def test_http_and_forget(self):
        srv = CityLifeHTTPServer(self.engine, port=0)
        srv.start()
        self.addCleanup(srv.stop)

        def call(section="music", action=None, cid="a", identity=True, **fields):
            url = f"http://127.0.0.1:{srv.port}/api/v2/phone/{section}"
            body = None
            headers = {}
            if action:
                body = json.dumps(dict(fields, character_id=cid, action=action)).encode()
                headers["Content-Type"] = "application/json"
                if identity:
                    headers["X-CityLife-Server-Id"] = srv.server_id
            else:
                url += "?character_id="+cid
            with urlopen(Request(url, data=body, headers=headers), timeout=4) as response:
                return json.load(response)["data"]

        with self.connect(immediate=True):
            self.assertIn("as_of", call("commute"))
            self.assertEqual(call()["tracks"], [])
        for code, args in [(409, dict(action="add_track", identity=False)),
                           (405, dict(section="commute", action="add_track")),
                           (400, dict(action="clear_all")),
                           (400, dict(action="create_song", title="x", lines=["x"], now_iso="fake"))]:
            with self.assertRaises(HTTPError) as err:
                call(**args)
            self.assertEqual(err.exception.code, code)
        for cid in ("a", "b"):
            t = call(action="add_track", cid=cid, title=cid, duration_sec=50, source_kind="local")["tracks"][0]
            call(action="update_playback", cid=cid, track_id=t["id"], position_sec=10, playing=True)
            call(action="save_inspiration", cid=cid, track_id=t["id"], quote=cid)
            self.assertEqual(call(cid=cid)["tracks"][0]["position_sec"], 10)
            self.assertEqual(call("memo", cid=cid)["excerpts"][0]["quote"], cid)
        key = call(action="create_song", title="稿", lines=["原稿"])["songs"][0]["id"]
        self.assertTrue(call(action="revise_lyrics", song_id=key, new_lines=["修改"])["result"]["verified"])
        call(action="record_vocal_practice", song_id=key, mode="rehearsal")
        digital.device(self.engine, "a", now_in_tz(self.engine.tz_name), "forget")
        self.assertEqual(call(), dict(tracks=[], songs=[], sessions=[]))
        self.assertEqual(call("memo")["excerpts"], [])
        self.assertEqual(call(cid="b")["tracks"][0]["title"], "b")
        with self.connect() as db:
            self.assertEqual(growth.view(db, "a")["entries"], [])
