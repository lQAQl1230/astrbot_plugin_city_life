"""Tests for compliant Douyin video support inside the virtual phone."""
import json
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from core import digital, douyin_video, memo
from core.engine import CityLifeEngine
from core.models import now_in_tz
from core.server import CityLifeHTTPServer


class DouyinVideoTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.td.cleanup)
        self.engine = CityLifeEngine(data_dir=Path(self.td.name), enable_desktop_toast=False)
        for cid in ("a", "b"):
            self.engine.get_or_create_profile(cid, cid)
        self.now = now_in_tz(self.engine.tz_name)
        self.stamp = self.now.isoformat()

    def test_canonical_allowlist_and_gate_detection(self):
        vid, url = douyin_video.canonical("https://www.douyin.com/video/7345678901234567890?from=share")
        self.assertEqual(vid, "douyin:7345678901234567890")
        self.assertEqual(url, "https://www.douyin.com/video/7345678901234567890")
        vid2, _ = douyin_video.canonical("https://www.iesdouyin.com/share/video/7345678901234567890/")
        self.assertEqual(vid2, vid)
        vid3, _ = douyin_video.canonical("douyin:7345678901234567890")
        self.assertEqual(vid3, vid)

        for bad in (
            "https://v.douyin.com/shortlink/",
            "http://www.douyin.com/video/7345678901234567890",
            "https://evil.example.com/video/7345678901234567890",
            "https://127.0.0.1/video/7345678901234567890",
            "douyin:123",
        ):
            with self.assertRaises(ValueError):
                douyin_video.canonical(bad)

        self.assertTrue(douyin_video.permitted(url, "document", url))
        self.assertFalse(douyin_video.permitted("https://evil.example.com/x", "document", url))
        self.assertTrue(douyin_video.permitted("https://v26.douyinvod.com/clip.mp4", "media", url))
        self.assertFalse(douyin_video.permitted("https://127.0.0.1/clip.mp4", "media", url))

        self.assertTrue(douyin_video.detect_gate("请拖动滑块完成安全验证"))
        self.assertTrue(douyin_video.detect_gate("Captcha required before login"))
        self.assertEqual(douyin_video.detect_gate("海边日落随拍"), "")

    def test_resource_targets_and_progress_boundaries(self):
        target = "https://www.douyin.com/video/7345678901234567890"
        for url in ("https://example.org/", target+"?x=1", "https://[", "https://www.douyin.com:443/"):
            self.assertFalse(douyin_video.permitted(url, "document", url))
            self.assertFalse(douyin_video.permitted(url, "media", url))
        for host in ("bad..douyinvod.com", "www.douyin.com.evil", "user@www.douyin.com", "["):
            self.assertFalse(douyin_video.permitted("https://"+host+"/", "media", target))
        with self.engine.storage._connect(immediate=True) as db:
            vid = douyin_video.add_video(db, "a", target, duration_sec=60)["id"]
            for value in (True, -1, float("nan"), float("inf"), 10**500, 61):
                with self.assertRaises(ValueError):
                    douyin_video.record_watch(db, "a", vid, value)
            with self.assertRaises(ValueError):
                douyin_video.record_watch(db, "a", vid, 1, completed=True)
            douyin_video.record_watch(db, "a", vid, 30)
            with self.assertRaises(ValueError):
                douyin_video.add_video(db, "a", target, duration_sec=29)
            douyin_video.add_video(db, "b", target)
            with self.assertRaises(ValueError):
                memo.add_excerpt(db, "b", "无效", "Douyin ", "伪造", ref=vid)
            self.assertEqual(memo.add_excerpt(db, "a", "有效", "douyin", "伪造", ref=vid)["source_title"], vid)

    def test_real_watch_notes_memo_and_forget(self):
        with self.engine.storage._connect(immediate=True) as db:
            item = douyin_video.add_video(
                db, "a", "https://www.douyin.com/video/7345678901234567890",
                title="街头吉他翻唱", author="旅人", duration_sec=90, now_iso=self.stamp,
            )
            self.assertEqual(item["status"], "queued")
            # Cannot write note or save excerpt before watching.
            with self.assertRaises(ValueError):
                douyin_video.add_note(db, "a", item["id"], "编造的观后感", now_iso=self.stamp)
            with self.assertRaises(ValueError):
                douyin_video.save_to_memo(db, "a", item["id"], "未看摘抄", now_iso=self.stamp)
            with self.assertRaises(ValueError):
                douyin_video.record_watch(db, "a", item["id"], 120, now_iso=self.stamp)
            with self.assertRaises(ValueError):
                douyin_video.record_watch(db, "a", item["id"], 0, completed=True, now_iso=self.stamp)

            watched = douyin_video.record_watch(db, "a", item["id"], 45, completed=False, now_iso=self.stamp)
            self.assertEqual(watched["status"], "watched")
            note = douyin_video.add_note(db, "a", item["id"], "副歌转调很自然", now_iso=self.stamp)
            self.assertEqual(note["text"], "副歌转调很自然")
            ex = douyin_video.save_to_memo(db, "a", item["id"], "这句和弦走向很舒服", note="写歌参考", now_iso=self.stamp)
            self.assertEqual(ex["source_kind"], "douyin")
            self.assertEqual(douyin_video.view(db, "b")["videos"], [])
            douyin_video.add_video(db, "b", "douyin:7999999999999999999", title="B的视频", now_iso=self.stamp)

        digital.device(self.engine, "a", self.now, "forget")
        with self.engine.storage._connect() as db:
            self.assertEqual(douyin_video.view(db, "a")["videos"], [])
            self.assertEqual(len(douyin_video.view(db, "b")["videos"]), 1)
            self.assertEqual(memo.view(db, "a")["excerpts"], [])

    def test_http_api_and_readonly_concurrency(self):
        srv = CityLifeHTTPServer(self.engine, port=0)
        srv.start()
        self.addCleanup(srv.stop)
        base = f"http://127.0.0.1:{srv.port}"

        def call(path, payload=None):
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
            headers = {"Content-Type": "application/json", "X-CityLife-Server-Id": srv.server_id} if data else {}
            req = Request(base + path, data=data, headers=headers)
            with urlopen(req, timeout=5) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(parsed.get("ok"))
                return resp.status, parsed["data"]

        with self.engine.storage._connect(immediate=True):
            st, body = call("/api/v2/phone/douyin?character_id=a")
            self.assertEqual(st, 200)
            self.assertEqual(body["videos"], [])

        _, d1 = call("/api/v2/phone/douyin", dict(
            character_id="a", action="add_video",
            url_or_id="https://www.douyin.com/video/7345678901234567890",
            title="晚风吉他", author="街头乐手", duration_sec=60,
        ))
        vid = d1["videos"][0]["id"]
        path = "/api/v2/phone/douyin"
        watch = dict(character_id="a", action="record_watch", video_id=vid, watched_sec=30)
        for extra in ({"page_text": "需登录后观看"}, {"page_text": "滑块验证码"},
                      {"status": "completed"}, {"completed": 1}, {"now_iso": "fake"},
                      {"character_id": "b"}, {"action": "clear_all"}):
            with self.assertRaises(HTTPError) as err:
                call(path, {**watch, **extra})
            self.assertEqual(err.exception.code, 400)
        with self.assertRaises(HTTPError) as err:
            call("/api/v2/phone/memo", dict(character_id="a", action="add_excerpt",
                 quote="未看", source_kind="douyin", source_title="假标题", ref=vid))
        self.assertEqual(err.exception.code, 400)
        self.assertEqual(call(path+"?character_id=a")[1], d1)
        _, d2 = call("/api/v2/phone/douyin", dict(
            character_id="a", action="record_watch", video_id=vid, watched_sec=30, completed=False,
        ))
        self.assertEqual(d2["videos"][0]["status"], "watched")
        _, d3 = call("/api/v2/phone/douyin", dict(
            character_id="a", action="add_note", video_id=vid, text="节奏轻快",
        ))
        self.assertEqual(len(d3["notes"]), 1)
        call("/api/v2/phone/douyin", dict(
            character_id="a", action="save_to_memo", video_id=vid, quote="副歌节奏很亮", note="给哈基米",
        ))
        with self.engine.storage._connect() as db:
            self.assertEqual(len(memo.view(db, "a")["excerpts"]), 1)


if __name__ == "__main__":
    unittest.main()
