import base64
import io
import json
import tempfile
import threading
import unittest
import zipfile
from datetime import timedelta
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PIL import Image

from core import creator_studio as studio
from core.engine import CityLifeEngine
from core.models import CharacterProfile, now_in_tz
from core.server import CityLifeHTTPServer
from tests.echo_probe import EchoProbe


class CreatorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.e = CityLifeEngine(data_dir=Path(tmp.name) / "data", backup_dir=Path(tmp.name) / "bak",
                                enable_desktop_toast=False)
        self.cid = "hajimi"
        self.e.storage.save_profile(CharacterProfile(character_id=self.cid, display_name="哈基米",
                                                      persona_summary="爱画画的猫"))
        self.e.update_panel_settings({"enable_comfy_render": True})
        self.args = self.e, self.cid
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), "blue").save(buf, "PNG")
        self.png = buf.getvalue()
        self.clip = b"\x00\x00\x00\x0cftypisom"
        self.local = self.enter_patch(studio.draw_studio, "_local", return_value=self.png)
        self.which = self.enter_patch(studio.shutil, "which", return_value=None)

    def enter_patch(self, obj, name, **kw):
        patch = mock.patch.object(obj, name, **kw)
        self.addCleanup(patch.stop)
        return patch.start()

    def wait(self, expected="ready"):
        worker = self.e._creator_worker
        if worker:
            worker.join(8)
            self.assertFalse(worker.is_alive())
        p = studio.state(*self.args)["projects"][0]
        self.assertEqual(p["status"], expected, p["error"])
        return p

    def test_creator_echo(self):
        echo = EchoProbe(self, self.e, self.cid)
        for enabled in (False, True):
            echo.enable(enabled)
            pid = studio.create_draft(*self.args, kind="graphic_set")["project_id"]
            studio.update_draft(*self.args, pid, {"title": "私人作品", "shots": [{"caption": "私密脚本"}]})
            studio.start_produce(*self.args, pid, force_approve=True)
            self.assertTrue(self.wait()["outputs"]["bundle_ready"])
            if not enabled:
                echo.assert_silent()
        echo.assert_only("digital_creator", "独立完成了一部创作作品，期待主人的审片。")

    def test_mixed_draft_edit_review_resume_and_redraw(self):
        with self.e.storage._connect() as db:
            db.execute("INSERT INTO timeline_events(id,character_id,event_type,occurred_at,summary) "
                       "VALUES ('ev',?,'walk','2020-01-01','偶遇白鹭')", (self.cid,))
        self.e.storage.set_setting(studio.open_reader.PREFIX + "articles:" + self.cid,
                                   [dict(read=True, title="迁徙路线", excerpt="南飞")])
        draft = studio.create_draft(*self.args)
        pid = draft["project_id"]
        self.assertIn("偶遇白鹭", draft["shots"][0]["visual_prompt"])
        self.assertIn("迁徙路线", draft["shots"][2]["caption"])
        studio.update_draft(*self.args, pid, {"title": "归途", "shots": [{"duration_sec": 3}]})
        with self.assertRaisesRegex(ValueError, "请先让伙伴自审确认草稿再出片"):
            studio.start_produce(*self.args, pid)
        p = studio.self_review(*self.args, pid)
        self.assertEqual(p["title"], "归途")
        self.assertTrue(p["review"]["approved"])
        self.local.side_effect = [self.png, RuntimeError()]
        studio.start_produce(*self.args, pid)
        self.assertTrue(self.wait("failed")["shots"][0]["image_file"])
        self.local.side_effect = None
        studio.start_produce(*self.args, pid)
        out = self.wait()["outputs"]
        self.assertTrue(out["bundle_ready"])
        self.assertFalse(out["has_video"])
        self.assertEqual(self.local.call_count, 5)
        studio.redraw_shot(*self.args, pid, 2)
        self.wait()
        self.assertEqual(self.local.call_count, 6)
        self.assertEqual(self.local.call_args.args[1]["prompt"], p["shots"][1]["visual_prompt"])

    def test_clip_zip_and_encoder_failure(self):
        pid = studio.create_draft(*self.args)["project_id"]
        for raw, name in [(b"a" * 20, "x.mp4"), (self.clip, "x.webm"), (self.clip, "../x.mp4")]:
            with self.assertRaises(ValueError):
                studio.attach_clip(*self.args, pid, 1, raw, name)
        studio.attach_clip(*self.args, pid, 1, self.clip, "ok.mp4")
        self.which.return_value = "ffmpeg"
        with mock.patch.object(studio.subprocess, "run", side_effect=OSError) as run:
            studio.start_produce(*self.args, pid, force_approve=True)
            result = self.wait("partial_ready")
            self.assertFalse(result["outputs"]["has_video"])
            self.assertIn("FFmpeg", result["outputs"]["video_error"])
            self.assertIn("clip_01.mp4", " ".join(run.call_args.args[0]))
        with zipfile.ZipFile(io.BytesIO(studio.build_export_zip(*self.args, pid))) as z:
            self.assertEqual(z.read("clip_01.mp4"), self.clip)
            self.assertTrue({"cover.png", studio.COPY, studio.PROMPTS, "storyboard.json",
                             "shot_01.png"}.issubset(z.namelist()))
            self.assertNotIn("final.mp4", z.namelist())

    def test_autonomy(self):
        now = now_in_tz(self.e.tz_name).replace(hour=10)
        def tick(minutes):
            return studio.pet_autonomy_once(*self.args, now=now + timedelta(minutes=minutes))
        self.assertEqual(tick(0)["reason"], "disabled")
        studio.update_config(self.e, dict(auto_enabled=True, auto_daily_limit=1, auto_cooldown_min=15))
        window = self.enter_patch(studio.digital, "window", return_value=(None, "sleep"))
        self.assertEqual(tick(0)["reason"], "sleep")
        window.return_value = (True, "")
        self.assertEqual(tick(0)["status"], "draft")
        self.assertEqual(tick(2)["status"], "reviewed")
        self.assertEqual(tick(4)["reason"], "daily_limit")
        studio.update_config(self.e, dict(auto_daily_limit=0, auto_produce=True))
        self.assertEqual(tick(6)["reason"], "cooldown")
        self.assertEqual(tick(15)["status"], "draft")
        self.assertEqual(tick(17)["status"], "producing")
        self.wait()
        self.assertEqual(studio.state(*self.args)["usage"]["count"], 2)

    def test_single_worker_and_bounded_queue(self):
        release = threading.Event()
        self.local.side_effect = lambda *_: release.wait(5) and self.png
        ids = [studio.create_draft(*self.args, kind="graphic_set")["project_id"] for _ in range(5)]
        try:
            for pid in ids[:4]:
                studio.start_produce(*self.args, pid, force_approve=True)
            with self.assertRaisesRegex(ValueError, "队列已满"):
                studio.start_produce(*self.args, ids[4], force_approve=True)
            with self.assertRaises(ValueError):
                studio.delete_project(*self.args, ids[0])
        finally:
            release.set()
            self.e._creator_worker.join(10)
        self.assertEqual(self.local.call_count, 12)
        self.assertTrue(all(p["status"] == "ready" for p in studio.state(*self.args)["projects"][1:]))

    def test_clip_invalidation(self):
        p = studio.create_draft(*self.args)
        pid = p["project_id"]
        for change in ({"visual_prompt": "新画面"}, {"video_prompt": "新运镜"}, {"duration_sec": 8}):
            p["shots"][0].update(image_file="old.png", clip_file="old.mp4", video_provider="veo", duration_sec=3)
            p["shots"][0].pop("clip_source", None)
            studio._save(*self.args, p)
            p = studio.update_draft(*self.args, pid, {"shots": [change]})
            self.assertFalse(p["shots"][0]["clip_file"])
            self.assertFalse(p["shots"][0]["video_provider"])
            self.assertEqual(bool(p["shots"][0]["image_file"]), "visual_prompt" not in change)
        p["shots"][1].update(image_file="old.png", clip_file="old.mp4", clip_source="generated", video_provider="veo")
        studio._save(*self.args, p)
        ratio = "16:9" if p["ratio"] == "9:16" else "9:16"
        p = studio.update_draft(*self.args, pid, {"ratio": ratio})
        self.assertFalse(any(s["clip_file"] or s["image_file"] for s in p["shots"]))
        studio.attach_clip(*self.args, pid, 1, self.clip, "ok.mp4")
        p = studio.update_draft(*self.args, pid, {"style": "watercolor"})
        self.assertTrue(p["shots"][0]["manual_clip_stale"])
        self.assertEqual(p["shots"][0]["clip_file"], "clip_01.mp4")
        self.assertFalse(p["shots"][0]["image_file"])

    def test_redraw_invalidates_generated_and_legacy_clips_before_encoding(self):
        pid = studio.create_draft(*self.args)["project_id"]
        studio.start_produce(*self.args, pid, force_approve=True)
        p = self.wait()
        for source in ("generated", None):
            with self.subTest(source=source):
                shot = p["shots"][0]
                shot.update(clip_file="old.mp4", video_provider="veo", clip_source=source)
                if source is None:
                    del shot["clip_source"]
                p["outputs"].update(has_video=True, video_file="final.mp4")
                studio._save(*self.args, p)
                with mock.patch.object(studio, "_encode", return_value=False) as encode:
                    queued = studio.redraw_shot(*self.args, pid, 1)
                    self.assertFalse(queued["outputs"]["has_video"])
                    p = self.wait()
                encode.assert_called_once()
                for project in (encode.call_args.args[-1], p):
                    self.assertFalse(project["outputs"]["has_video"])
                    self.assertFalse(project["outputs"]["video_file"])
                    for key in ("clip_file", "clip_source", "video_provider"):
                        self.assertEqual(project["shots"][0][key], "")
                    self.assertNotIn("old.mp4", studio._assets(project))

    def test_redraw_preserves_manual_clip_and_only_marks_on_success(self):
        pid = studio.create_draft(*self.args)["project_id"]
        studio.attach_clip(*self.args, pid, 1, self.clip, "one.mp4")
        studio.attach_clip(*self.args, pid, 2, self.clip, "two.mp4")
        studio.start_produce(*self.args, pid, force_approve=True)
        self.assertFalse(self.wait()["shots"][0]["manual_clip_stale"])
        self.local.side_effect = RuntimeError()
        studio.redraw_shot(*self.args, pid, 1)
        self.assertFalse(self.wait("failed")["shots"][0]["manual_clip_stale"])
        self.local.side_effect = None
        studio.redraw_shot(*self.args, pid, 1)
        p = self.wait()
        shot = p["shots"][0]
        self.assertEqual(shot["clip_source"], "manual")
        self.assertEqual(shot["video_provider"], "manual")
        self.assertTrue(shot["manual_clip_stale"])
        self.assertFalse(p["shots"][1]["manual_clip_stale"])
        self.assertEqual(studio.safe_asset_path(*self.args, pid, shot["clip_file"]).read_bytes(), self.clip)

    def test_creator_ui_download_and_preview(self):
        ui = (Path(__file__).parents[1] / "views/city_life_panel/creator_ui.js").read_text(encoding="utf8")
        self.assertRegex(ui, r'<video [^>]*crossorigin="anonymous"')
        self.assertIn('button("export_ticket"', ui)
        self.assertIn("ticket:result.ticket", ui)
        self.assertIn("manual_clip_stale", ui)
        self.assertIn("partial_ready", ui)

    def test_export_limits_cleanup_and_expiry(self):
        pid = studio.create_draft(*self.args)["project_id"]
        studio.start_produce(*self.args, pid, force_approve=True)
        self.wait()
        ticket = studio.export_ticket(*self.args, pid)["ticket"]
        with mock.patch.object(studio.time, "monotonic", return_value=float("inf")):
            self.assertFalse(studio.consume_ticket(*self.args, pid, ticket))
        with studio.export_archive(*self.args, pid) as path, studio.export_archive(*self.args, pid):
            with self.assertRaises(studio.ExportError), studio.export_archive(*self.args, pid):
                pass
            with zipfile.ZipFile(path) as archive:
                self.assertEqual(archive.getinfo("cover.png").compress_type, zipfile.ZIP_STORED)
                self.assertEqual(archive.getinfo(studio.COPY).compress_type, zipfile.ZIP_DEFLATED)
        self.assertFalse(path.exists())
        with mock.patch.object(studio, "MAX_EXPORT", 10), self.assertRaises(studio.ExportError):
            studio.build_export_zip(*self.args, pid)

    def test_shutdown_and_run_guard(self):
        pid = studio.create_draft(*self.args)["project_id"]
        started, release = threading.Event(), threading.Event()
        def render(*args):
            started.set()
            release.wait(4)
            return self.png
        self.local.side_effect = render
        old = studio.start_produce(*self.args, pid, force_approve=True)
        self.assertTrue(started.wait(3))
        worker = self.e._creator_worker
        new = dict(old, status="reviewed")
        studio._save(*self.args, new, start=True)
        with self.assertRaises(ValueError):
            studio._save(*self.args, old)
        self.e.shutdown(0)
        release.set()
        worker.join(4)
        self.assertFalse(worker.is_alive())
        self.assertEqual(studio._projects(*self.args)[0], new)
        with self.assertRaises(ValueError):
            studio.start_produce(*self.args, pid)

    def test_video_failure_and_fallback_silent(self):
        pid = studio.create_draft(*self.args)["project_id"]
        with mock.patch.object(studio.digital_echo, "emit") as emit:
            studio.start_produce(*self.args, pid, force_approve=True)
            self.wait()
            with mock.patch.object(studio, "_encode", side_effect=OSError("private-value")):
                studio.reencode_project(*self.args, pid)
                p = self.wait("partial_ready")
                self.assertNotIn("private-value", str(p))
                self.assertTrue(p["outputs"]["bundle_ready"])
            emit.assert_not_called()
            with mock.patch.object(studio, "_encode", return_value=True):
                studio.reencode_project(*self.args, pid)
                self.wait()
            emit.assert_called_once()

    def test_http(self):
        srv = CityLifeHTTPServer(self.e, host="127.0.0.1", port=0)
        srv.start()
        self.addCleanup(srv.stop)
        def call(route, body=None, ident=True, origin="null", span=None):
            headers = {"Origin": origin, "Sec-Fetch-Site": "cross-site"}
            if origin is None:
                headers.pop("Origin")
            if ident:
                headers["X-CityLife-Server-Id"] = srv.server_id
            if span:
                headers["Range"] = span
            raw = json.dumps(dict(character_id=self.cid, **body)).encode() if body else None
            req = Request(f"http://127.0.0.1:{srv.port}/api/v2/creator/{route}", raw, headers)
            with urlopen(req, timeout=5) as response:
                return response.status, response.headers, response.read()
        state = "state?character_id=hajimi"
        self.assertIn("songs", json.loads(call(state, origin="http://localhost:8899")[2])["data"])
        for code, route, kwargs in [(409, state, dict(ident=False)), (403, state, dict(origin="https://example.org")),
                                    (409, "action", dict(body=dict(action="create_draft"), ident=False)),
                                    (413, "action", dict(body=dict(action="create_draft", topic="a"*65536)))]:
            with self.assertRaises(HTTPError) as err:
                call(route, **kwargs)
            self.assertEqual(err.exception.code, code)
        def post(op, **data):
            return json.loads(call("action", dict(action=op, **data))[2])["data"]
        pid = post("create_draft")["project_id"]
        post("attach_clip", project_id=pid, filename="ok.mp4", shot_index=1,
             data_base64=base64.b64encode(self.clip).decode())
        post("self_review", project_id=pid)
        post("produce", project_id=pid)
        self.wait()
        query = f"?character_id=hajimi&project_id={pid}"
        asset = "asset" + query + "&file="
        self.assertEqual(call(asset+"cover.png", ident=False)[2][:4], b"\x89PNG")
        for span, expected in [("bytes=4-7", b"ftyp"), ("bytes=-4", b"isom"), ("bytes=8-", b"isom")]:
            status, headers, raw = call(asset+"clip_01.mp4", ident=False, span=span)
            self.assertEqual((status, raw), (206, expected))
            self.assertIn("Content-Range", headers)
            self.assertEqual(headers["Access-Control-Allow-Origin"], "*")
            self.assertEqual(headers["Cross-Origin-Resource-Policy"], "cross-origin")
        for name, span, code in [("clip_01.mp4", "bytes=20-", 416), ("..%2fcover.png", None, 400)]:
            with self.assertRaises(HTTPError) as err:
                call(asset+name, span=span)
            self.assertEqual(err.exception.code, code)
            if code == 416:
                self.assertEqual(err.exception.headers["Access-Control-Allow-Origin"], "*")
                self.assertEqual(err.exception.headers["Cross-Origin-Resource-Policy"], "cross-origin")
        ticket = post("export_ticket", project_id=pid)["ticket"]
        route = "export.zip" + query
        download = route + "&ticket=" + ticket
        self.assertEqual(call(download, ident=False, origin=None)[0], 200)
        for invalid in (download, route, route + "&ticket=bad", asset + "cover.png"):
            with self.assertRaises(HTTPError) as denied:
                call(invalid, ident=False, origin=None)
            self.assertEqual(denied.exception.code, 403)
        _, headers, content = call("export.zip"+query, ident=False)
        self.assertEqual(headers["Content-Type"], "application/zip")
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(content)))
        post("mark_status", project_id=pid, status="published")
        post("delete_project", project_id=pid)
        srv.stop()
        self.assertFalse(srv._creator_thread.is_alive())
