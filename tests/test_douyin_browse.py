"""Offline contract & HTTP tests for Douyin Edge browsing, login profiles, and gate stops."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from core import digital, douyin_browse, douyin_video
from core.engine import CityLifeEngine
from core.models import now_in_tz
from core.server import CityLifeHTTPServer


def _wait_idle(engine, cid, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = douyin_browse.status_snapshot(engine, cid)
        if not snap["busy"] and not snap["login_busy"]:
            return snap
        time.sleep(0.02)
    raise AssertionError("Douyin job did not finish in time")


class DouyinBrowseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.engine = CityLifeEngine(data_dir=self.base / "data", enable_desktop_toast=False)
        self.engine.get_or_create_profile("hajimi", "哈基米", "喜欢猫咪和钢琴音乐")
        self.engine.get_or_create_profile("dafeiyu", "大肥鱼", "喜欢摄影")
        self.local_root = self.base / "localappdata"
        p = patch.dict("os.environ", {"LOCALAPPDATA": str(self.local_root)})
        p.start()
        self.addCleanup(p.stop)
        self.server = CityLifeHTTPServer(self.engine, port=0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.opener = build_opener(ProxyHandler({}))
        self.url = f"http://127.0.0.1:{self.server.port}/api/v2/phone/douyin"

    def post(self, cid, action, **fields):
        body = json.dumps(dict(fields, character_id=cid, action=action)).encode("utf-8")
        req = Request(self.url, body, {
            "Content-Type": "application/json",
            "X-CityLife-Server-Id": self.server.server_id,
        })
        with self.opener.open(req, timeout=5) as resp:
            return json.load(resp)["data"]

    def get(self, cid):
        with self.opener.open(self.url + "?character_id=" + cid, timeout=5) as resp:
            return json.load(resp)["data"]

    def test_allowlist_and_query_choice(self):
        self.assertTrue(douyin_browse.permitted_browse_url("https://www.douyin.com/search/cat?type=video", "document"))
        self.assertTrue(douyin_browse.permitted_browse_url("https://v3.douyinvod.com/clip.mp4", "media"))
        self.assertFalse(douyin_browse.permitted_browse_url("http://www.douyin.com/", "document"))
        self.assertFalse(douyin_browse.permitted_browse_url("https://evil.example/video/123", "document"))
        self.assertFalse(douyin_browse.permitted_browse_url("https://evil.example/a.js", "script"))
        q = douyin_browse.choose_query(self.engine, "hajimi")
        self.assertTrue(isinstance(q, str) and q.strip())
        self.assertEqual(douyin_browse.choose_query(self.engine, "hajimi", "街头吉他"), "街头吉他")

    def test_profile_login_and_mode_switch(self):
        with self.assertRaises(HTTPError) as exc:
            self.post("hajimi", "set_mode", mode="personal")
        self.assertEqual(exc.exception.code, 400)

        def fake_login(path, stop):
            path.mkdir(parents=True, exist_ok=True)

        with patch.object(douyin_browse, "open_login_window", fake_login):
            self.post("hajimi", "open_login")
            snap = _wait_idle(self.engine, "hajimi")
        self.assertTrue(snap["has_profile"])
        data = self.post("hajimi", "set_mode", mode="personal")
        self.assertEqual(data["browse"]["mode"], "personal")
        data = self.post("hajimi", "set_mode", mode="guest")
        self.assertEqual(data["browse"]["mode"], "guest")

    def test_browse_once_commits_and_unlocks_notes_and_memo(self):
        def fake_runner(query, *, profile_path, seconds, stop_event, seen_ids, target_url):
            self.assertIsNone(profile_path)
            self.assertEqual(seconds, 25)
            return dict(
                status="watched",
                video_id="douyin:7345678901234567890",
                url="https://www.douyin.com/video/7345678901234567890",
                title="街头钢琴弹唱",
                author="夜风乐手",
                watched_sec=18.5,
                duration_sec=60.0,
                query=query,
            )

        self.post("hajimi", "set_auto", enabled=True, watch_seconds=25)
        with patch.object(douyin_browse, "browse_and_watch", fake_runner):
            self.post("hajimi", "browse_once", query="钢琴弹唱", watch_seconds=25)
            snap = _wait_idle(self.engine, "hajimi")
        self.assertIn("18.5", snap["status_text"])
        data = self.get("hajimi")
        self.assertEqual(len(data["videos"]), 1)
        self.assertEqual(data["videos"][0]["watched_sec"], 18.5)
        self.assertTrue(data["browse"]["auto_browse"])
        # Real watch unlocks note & memo
        noted = self.post("hajimi", "add_note", video_id="douyin:7345678901234567890", text="旋律好听")
        self.assertEqual(len(noted["notes"]), 1)
        self.post("hajimi", "save_to_memo", video_id="douyin:7345678901234567890", quote="夜风钢琴")

    def test_captcha_block_never_writes_progress(self):
        def blocked_runner(query, **kw):
            return dict(status="blocked", error=douyin_browse.BLOCKED)

        with patch.object(douyin_browse, "browse_and_watch", blocked_runner):
            self.post("hajimi", "browse_once", query="猫咪")
            snap = _wait_idle(self.engine, "hajimi")
        self.assertIn("验证码", snap["status_text"])
        self.assertEqual(self.get("hajimi")["videos"], [])

    def test_cancel_concurrent_and_forget_in_flight(self):
        started = threading.Event()
        release = threading.Event()

        def slow_runner(query, *, stop_event, **kw):
            started.set()
            while not stop_event.is_set() and not release.is_set():
                time.sleep(0.01)
            if stop_event.is_set():
                return dict(status="cancelled", error="抖音试播已取消")
            return dict(
                status="watched", video_id="douyin:7345678901234567891",
                url="https://www.douyin.com/video/7345678901234567891",
                title="不会写入", author="", watched_sec=12.0, duration_sec=30.0, query=query,
            )

        with patch.object(douyin_browse, "browse_and_watch", slow_runner):
            self.post("hajimi", "browse_once", query="夜景")
            self.assertTrue(started.wait(2))
            # Concurrent browse rejected while busy
            with self.assertRaises(HTTPError) as exc:
                self.post("hajimi", "browse_once", query="重复")
            self.assertEqual(exc.exception.code, 400)
            # Cancel stops cleanly
            self.post("hajimi", "cancel_browse")
            snap = _wait_idle(self.engine, "hajimi")
            self.assertIn("取消", snap["status_text"])
            self.assertEqual(self.get("hajimi")["videos"], [])

            # Forget while running prevents any stale commit
            started.clear()
            self.post("hajimi", "browse_once", query="夜景")
            self.assertTrue(started.wait(2))
            digital.device(self.engine, "hajimi", now_in_tz(self.engine.tz_name), "forget")
            release.set()
            _wait_idle(self.engine, "hajimi")
            self.assertEqual(self.get("hajimi")["videos"], [])

    def test_watch_queued_video_action(self):
        self.post("hajimi", "add_video", url_or_id="douyin:7345678901234567899", title="待看视频")

        def watch_runner(query, *, target_url, **kw):
            self.assertEqual(target_url, "https://www.douyin.com/video/7345678901234567899")
            return dict(
                status="watched", video_id="douyin:7345678901234567899",
                url=target_url, title="待看视频", author="作者A",
                watched_sec=15.0, duration_sec=45.0, query="",
            )

        with patch.object(douyin_browse, "browse_and_watch", watch_runner):
            self.post("hajimi", "watch_video", video_id="douyin:7345678901234567899", watch_seconds=20)
            _wait_idle(self.engine, "hajimi")
        v = self.get("hajimi")["videos"][0]
        self.assertEqual(v["watched_sec"], 15.0)


if __name__ == "__main__":
    unittest.main()
