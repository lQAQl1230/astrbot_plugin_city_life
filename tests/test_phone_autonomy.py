"""Phone idle activity and HTTP regressions with offline fixtures."""
import io
import json
import socket
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from core import digital, douyin_browse, growth, memo, music_room, novel, song_engine
from core import phone_autonomy as auto
from core.api import phone
from core.engine import CityLifeEngine
from core.models import now_in_tz
from core.server import CityLifeHTTPServer


class PhoneAutonomyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.engine = CityLifeEngine(data_dir=Path(tmp.name), enable_desktop_toast=False)
        self.engine.get_or_create_profile("a", "伙伴")
        self.connect = self.engine.storage._connect
        self.now = now_in_tz(self.engine.tz_name)
        self.stamp = self.now.isoformat()
        self.day = self.now.date().isoformat()

    def settings(self, **flags):
        with self.connect(immediate=True) as db:
            auto.update_settings(db, "a", **flags)

    def state(self):
        with self.connect() as db:
            return auto.view(db, "a", self.day)

    def test_cached_reading_and_daily_limit(self):
        with self.connect(immediate=True) as db:
            novel.import_local_txt(db, "a", "小记", "\n".join(
                f"第{i}章\n第{i}天清风轻轻拂过窗台。" for i in range(1, 4)
            ), now_iso=self.stamp)
        self.settings(novel_auto=False)
        self.assertFalse(auto.run_novel_step(self.engine, "a", self.stamp)["acted"])
        self.assertEqual(self.state()["novel_today"], 0)
        self.settings(novel_auto=True)
        self.assertTrue(auto.run_novel_step(self.engine, "a", self.stamp)["acted"])
        self.assertTrue(auto.run_novel_step(self.engine, "a", self.stamp)["acted"])
        self.assertFalse(auto.run_novel_step(self.engine, "a", self.stamp)["acted"])
        with self.connect() as db:
            shelf = novel.view(db, "a")
            chapters = sorted(shelf["chapters"].values(), key=lambda chapter: chapter["index"])
            self.assertEqual([c["status"] for c in chapters],
                             ["read", "read", "cached"])
            self.assertEqual(len(shelf["notes"]), 2)
            self.assertEqual(len(memo.view(db, "a")["excerpts"]), 2)
            for item in memo.view(db, "a")["excerpts"]:
                self.assertIn(item["quote"], shelf["chapters"][item["ref"]]["text"])
            tomorrow = (self.now.date() + timedelta(days=1)).isoformat()
            self.assertEqual(auto.view(db, "a", tomorrow)["novel_today"], 0)

    def test_public_source_and_block(self):
        self.settings(novel_fetch_public=True)
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        seen = []

        def fetch(url):
            seen.append(url)
            # The caller must release the write transaction before fetching.
            with self.connect(immediate=True):
                pass
            return "<p>山间一片清风，正吹过幽静的小路。</p>"

        with patch.object(novel.socket, "getaddrinfo", return_value=addresses):
            self.assertFalse(auto.run_novel_step(self.engine, "a", self.stamp, fetcher=fetch)["acted"])
            self.assertEqual(seen, [])
            self.assertTrue(auto.run_novel_step(self.engine, "a", self.stamp, online=True,
                                               fetcher=fetch)["acted"])
            blocked = auto.run_novel_step(
                self.engine, "a", self.stamp, online=True,
                fetcher=lambda _: "请先登录并完成验证码后继续阅读VIP章节",
            )
            paid = auto.run_novel_step(self.engine, "a", self.stamp, online=True,
                                       fetcher=lambda _: "<p>付费后继续阅读</p>")
            self.assertEqual(paid, blocked)
        with self.connect() as db:
            shelf = novel.view(db, "a")
            self.assertEqual(len(shelf["chapters"]), 1)
            self.assertEqual(next(iter(shelf["chapters"].values()))["status"], "read")
            self.assertEqual(memo.view(db, "a")["excerpts"][0]["quote"], "山间一片清风，正吹过幽静的小路。")
        self.assertEqual(seen, [auto.PUBLIC_BOOKS[0][2]])
        self.assertEqual(blocked, dict(acted=False, reason="公版书源未拉取到可用正文"))
        self.assertEqual(self.state()["novel_today"], 1)
        self.assertEqual(self.state()["fetched_urls"], seen)

    def test_import_during_download_takes_priority(self):
        self.settings(novel_fetch_public=True)

        def download(url, **kwargs):
            with self.connect(immediate=True) as db:
                novel.import_local_txt(db, "a", "短篇", "月出。")
            return "公版正文"

        with patch.object(novel, "download_chapter", side_effect=download):
            self.assertTrue(auto.run_novel_step(self.engine, "a", self.stamp, online=True)["acted"])
        with self.connect() as db:
            self.assertEqual(memo.view(db, "a")["excerpts"][0]["quote"], "月出。")
            self.assertEqual(auto.view(db, "a")["fetched_urls"], [])

    def test_reenable_does_not_revive_cancelled_download(self):
        self.settings(novel_fetch_public=True)

        def download(url, **kwargs):
            for enabled in (False, True):
                body = dict(character_id="a", action="update", novel_fetch_public=enabled)
                phone.handle(self.engine, "autonomy", "POST", "/api/v2/phone/autonomy",
                             json.dumps(body).encode())
            return "已经取消的正文"

        with patch.object(novel, "download_chapter", side_effect=download):
            self.assertFalse(auto.run_novel_step(self.engine, "a", self.stamp, online=True)["acted"])
        with self.connect() as db:
            self.assertFalse(novel.view(db, "a")["chapters"])
        self.assertEqual(self.state()["novel_today"], 0)

    def test_draft_and_verified_revision(self):
        self.assertFalse(self.state()["auto_sing_render"])
        self.engine.song_engine_config = song_engine.SongEngineConfig(acestep_url="http://127.0.0.1:8001")
        create = auto.run_music_step(self.engine, "a", self.stamp)
        revise = auto.run_music_step(self.engine, "a", self.stamp)
        self.assertEqual(create["action"], "create")
        self.assertFalse(create["render_started"])
        self.assertEqual(revise["changed_count"], 1)
        self.assertFalse(auto.run_music_step(self.engine, "a", self.stamp)["acted"])
        with self.connect() as db:
            state = music_room.view(db, "a")
            self.assertEqual(len(state["songs"][0]["lines"]), 4)
            self.assertEqual(state["sessions"][0]["mode"], "rehearsal")
            entry = growth.view(db, "a")["entries"][-1]
            self.assertEqual(entry["kind"], "lyric_revision")
            self.assertTrue(entry["verified"])
            self.assertEqual(entry["proof"]["changed_count"], 1)
            diff = entry["proof"]["diffs"][0]
            self.assertNotEqual(diff["before"], diff["after"])
            self.assertEqual(memo.view(db, "a")["notes"][0]["tag"], "写歌灵感")

    def wait_render(self):
        deadline = time.monotonic() + 4
        while auto.runtime_status(self.engine, "a")["rendering"]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def test_render_uses_global_lock_daily_cap_and_forget(self):
        self.engine.song_engine_config = song_engine.SongEngineConfig(
            acestep_url="http://127.0.0.1:8001",
            vram_lock_path=str(self.engine.data_dir / "vram.lock"),
        )
        self.settings(auto_sing_render=True)
        calls = []

        def open_fixture(req, **kwargs):
            path = req.selector.split("?")[0]
            calls.append(path)
            reply = {
                "/release_task": {"task_id": "fixture"},
                "/query_result": [{"status": 1, "result": [{"file": "fixture.mp3"}]}],
            }
            return io.BytesIO(json.dumps({"data": reply[path]}).encode()
                              if path in reply else b"fixture")

        lock = song_engine.GlobalVramLock(path=self.engine.song_engine_config.vram_lock_path)
        with patch.object(song_engine, "build_opener", return_value=open_fixture):
            lock.acquire()
            try:
                self.assertTrue(auto.run_music_step(self.engine, "a", self.stamp)["render_started"])
                self.wait_render()
                self.assertEqual(calls, [])
                self.assertEqual(self.state()["sing_today"], 0)
            finally:
                lock.release()
            self.assertTrue(auto.run_music_step(self.engine, "a", self.stamp)["render_started"])
            self.wait_render()
            self.assertEqual(self.state()["sing_today"], 1)
            self.assertEqual(calls, ["/release_task", "/query_result", "/v1/audio"])
            with self.connect(immediate=True) as db:
                state = auto.view(db, "a")
                state["music_today"] = 1
                auto._save(db, "a", state)
            self.assertFalse(auto.run_music_step(self.engine, "a", self.stamp)["render_started"])
            self.assertEqual(len(calls), 3)

        started, release, cleaned = threading.Event(), threading.Event(), threading.Event()
        tomorrow = (self.now + timedelta(days=1)).isoformat()
        late_file = song_engine.safe_song_audio_path(self.engine.data_dir, "a", "late.mp3")
        remove = song_engine.remove_song_files

        def late_provider(draft, model):
            started.set()
            if not release.wait(4):
                raise TimeoutError
            late_file.parent.mkdir(parents=True, exist_ok=True)
            late_file.write_bytes(b"fixture")
            return dict(audio_path=str(late_file), audio_file=late_file.name, model_name="fixture")

        def track_cleanup(data_dir, cid, names):
            remove(data_dir, cid, names)
            if late_file.name in names:
                cleaned.set()

        with patch.object(song_engine, "make_provider", return_value=late_provider), \
                patch.object(song_engine, "remove_song_files", side_effect=track_cleanup):
            try:
                self.assertTrue(auto.run_music_step(self.engine, "a", tomorrow)["render_started"])
                self.assertTrue(started.wait(4))
                self.assertFalse(auto.run_music_step(self.engine, "a", tomorrow)["acted"])
                self.assertEqual(self.state()["music_today"], 1)
                self.assertTrue(auto.runtime_status(self.engine, "a")["rendering"])
                digital.device(self.engine, "a", self.now, "forget")
            finally:
                release.set()
            self.assertTrue(cleaned.wait(4))
        self.assertFalse(late_file.exists())
        self.assertFalse(auto.runtime_status(self.engine, "a")["rendering"])
        with self.connect() as db:
            self.assertEqual(auto.view(db, "a")["daily_day"], "")
            self.assertEqual(music_room.view(db, "a")["sessions"], [])
        self.assertEqual(list(self.engine.data_dir.rglob("*.mp3")), [])

    def test_verified_douyin_watch_extracts_original_title(self):
        title = "雨后的小路"
        number = "7341234567890123456"
        vid = f"douyin:{number}"
        clip = dict(url=f"https://www.douyin.com/video/{number}", video_id=vid,
                    watched_sec=10, duration_sec=30, title=title, author="作者")
        self.settings(memo_auto=False)
        douyin_browse._commit(self.engine, "a", clip, "", 10, self.stamp)
        self.assertEqual(self.state()["memo_today"], 0)
        self.settings(memo_auto=True)
        for _ in range(4):
            douyin_browse._commit(self.engine, "a", clip, "", 10, self.stamp)
        with self.connect() as db:
            items = memo.view(db, "a")["excerpts"]
            self.assertEqual(len(items), 3)
            self.assertTrue(all(i["quote"] == title and i["ref"] == vid for i in items))
        self.assertEqual(self.state()["memo_today"], 3)

    def test_device_tick_runs_once_per_idle_block(self):
        block = dict(key="idle", end=int(self.now.timestamp()) + 1800, revision=1)
        with patch.object(digital, "window", return_value=(block, "")):
            digital.device(self.engine, "a", self.now, "enable")
            # Existing digital activity consumes the first ten minutes.
            digital.device(self.engine, "a", self.now, "tick")
            self.assertEqual(self.state()["music_today"], 0)
            later = self.now + timedelta(minutes=11)
            digital.device(self.engine, "a", later, "tick")
            digital.device(self.engine, "a", later, "tick")
        with self.connect() as db:
            state = auto.view(db, "a", later.date().isoformat())
        self.assertEqual((state["music_today"], state["last_block_key"]), (1, "idle"))

    def test_http_settings_and_run_now(self):
        server = CityLifeHTTPServer(self.engine, port=0)
        server.start()
        self.addCleanup(server.stop)
        url = f"http://127.0.0.1:{server.port}/api/v2/phone/autonomy"

        def call(action=None, **fields):
            if action:
                req = Request(url, data=json.dumps(dict(fields, action=action, character_id="a")).encode(),
                              headers={"Content-Type": "application/json",
                                       "X-CityLife-Server-Id": server.server_id})
            else:
                req = Request(url + "?character_id=a")
            with urlopen(req, timeout=4) as response:
                return json.load(response)["data"]

        state = call()
        self.assertTrue(state["novel_auto"])
        self.assertFalse(state["runtime"]["rendering"])
        for fields in ({}, {"memo_auto": 1}, {"other": False}):
            with self.assertRaises(HTTPError) as error:
                call("update", **fields)
            self.assertEqual(error.exception.code, 400)
        self.assertFalse(call("update", memo_auto=False)["memo_auto"])
        for fields in (dict(kind="unknown"), dict(kind="music", online=True)):
            with self.assertRaises(HTTPError) as error:
                call("run_now", **fields)
            self.assertEqual(error.exception.code, 400)
        self.assertTrue(call("run_now", kind="music")["result"]["acted"])
        self.assertEqual(call()["music_today"], 1)


if __name__ == "__main__":
    unittest.main()
