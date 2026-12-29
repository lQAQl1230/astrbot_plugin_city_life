import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from core import creator_studio as studio, video_backends as video
from core.engine import CityLifeEngine
from core.models import CharacterProfile


MP4 = b"\x00\x00\x00\x0cftypisom"
BASE = "https://video.example"
CDN = "https://cdn.example/clip.mp4"


class VideoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.e = CityLifeEngine(data_dir=self.root / "data", backup_dir=self.root / "bak",
                                enable_desktop_toast=False)
        self.frame = self.root / "frame.png"
        Image.new("RGB", (32, 32), "blue").save(self.frame)
        self.enterContext(patch.object(video.socket, "getaddrinfo",
                                       return_value=[(None, None, None, None, ("8.8.8.8", 443))]))
        self.enterContext(patch.object(video.http.client, "HTTPSConnection", side_effect=AssertionError))
        self.enterContext(patch.object(self.e._shutdown_event, "wait", return_value=False))
        self.configure(enabled=True, default_provider="jimeng", providers={
            **{name: dict(api_base=BASE, api_key="dummy-secret", model="test")
               for name in ("openai_compat", "jimeng", "veo")},
            "custom_http": dict(submit_url=BASE + "/submit", poll_url_template=BASE + "/poll/{id}",
                                api_key="dummy-secret", auth_header="X-Auth")})

    def configure(self, **config):
        return studio.action(self.e, dict(action="update_video_config", config=config))

    def test_query_redaction_roundtrip(self):
        urls = {"custom_http": {"submit_url": BASE + "/submit?auth=private-value&x=hidden",
                                "poll_url_template": BASE + "/{id}?sig=hidden"},
                "veo": {"api_base": BASE + "?apikey=hidden"}}
        public = self.configure(providers=urls)
        self.assertNotIn("hidden", str(public))
        self.assertNotIn("private-value", str(video.public_config(self.e)))
        self.configure(**public)
        for name, fields in urls.items():
            self.assertTrue(video.public_config(self.e)["providers"][name]["has_api_key"])
            for key, original in fields.items():
                self.assertEqual(video.config(self.e)["providers"][name][key], original)
        with self.assertRaises(ValueError):
            self.configure(providers={"veo": {"api_base": BASE + "/changed?apikey=***"}})

    def test_key_lifecycle(self):
        for name in ("openai_compat", "jimeng", "veo", "custom_http"):
            public = self.configure(providers={name: dict(api_key="")})
            self.assertEqual(public, video.public_config(self.e))
            self.assertNotIn("dummy-secret", json.dumps(public))
            self.assertNotIn("api_key", public["providers"][name])
            self.assertTrue(public["providers"][name]["has_api_key"])
            self.assertEqual(video.config(self.e)["providers"][name]["api_key"], "dummy-secret")
            cleared = self.configure(providers={name: dict(clear_api_key=True)})
            self.assertFalse(cleared["providers"][name]["has_api_key"])
            self.assertEqual(video.config(self.e)["providers"][name]["api_key"], "")

    def test_key_cleared_on_api_base_change(self):
        public = self.configure(providers={"veo": dict(api_base="https://other.example/v1", api_key="")})
        self.assertFalse(public["providers"]["veo"]["has_api_key"])
        self.assertFalse(video.config(self.e)["providers"]["veo"]["api_key"])
        self.assertTrue(public["providers"]["jimeng"]["has_api_key"])

    def test_key_cleared_on_custom_submit_change(self):
        public = self.configure(providers={"custom_http": dict(submit_url="https://other.example/submit",
                                                               api_key="   ")})
        self.assertFalse(public["providers"]["custom_http"]["has_api_key"])
        self.assertFalse(video.config(self.e)["providers"]["custom_http"]["api_key"])

    def test_key_cleared_when_only_poll_port_changes(self):
        public = self.configure(providers={"custom_http": dict(poll_url_template=BASE + ":8443/{id}")})
        self.assertFalse(public["providers"]["custom_http"]["has_api_key"])

    def test_same_origin_path_and_explicit_replacement(self):
        public = self.configure(providers={"jimeng": dict(api_base=BASE + "/new", api_key="")})
        self.assertTrue(public["providers"]["jimeng"]["has_api_key"])
        public = self.configure(providers={"jimeng": dict(api_key="replacement", api_base="https://new.example")})
        self.assertTrue(public["providers"]["jimeng"]["has_api_key"])
        self.assertNotIn("replacement", json.dumps(public))
        self.assertTrue(video.config(self.e)["providers"]["jimeng"]["api_key"] == "replacement")

    def test_target_restrictions(self):
        for url in ("http://video.example", "https://127.0.0.1", "https://[::1]",
                    "https://192.168.0.1", "https://169.254.169.254", "https://localhost"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.configure(providers={"jimeng": dict(api_base=url)})
        local = "http://127.0.0.1:5678/webhook"
        with self.assertRaises(ValueError):
            self.configure(providers={"custom_http": dict(submit_url=local)})
        with self.assertRaises(ValueError):
            self.configure(providers={"custom_http": dict(submit_url="https://10.0.0.1", allow_local_webhook=True)})
        self.configure(providers={"custom_http": dict(submit_url=local, allow_local_webhook=True)})
        http = Mock(return_value=MP4)
        self.assertEqual(self.clip("custom_http", http), (MP4, ".mp4"))
        self.assertEqual(http.call_args.args, ("POST", local))

    def test_dns_and_redirect_checks(self):
        video.socket.getaddrinfo.return_value.append((None, None, None, None, ("10.0.0.1", 443)))
        http = Mock()
        with self.assertRaises(ValueError):
            self.clip("jimeng", http)
        http.assert_not_called()
        video.socket.getaddrinfo.return_value.pop()
        redirect = Mock(status=302)
        redirect.getheader.return_value = "https://127.0.0.1/private"
        http.side_effect = [{"url": CDN}, redirect]
        with self.assertRaises(ValueError):
            self.clip("jimeng", http)
        self.assertEqual(http.call_count, 2)
        self.assertEqual(http.call_args.kwargs["headers"], {})

    def test_atomic_limit(self):
        def reserve(_):
            try:
                video._reserve(self.e, cfg)
                return True
            except ValueError as exc:
                self.assertIn("额度", str(exc))
                return False

        for limit, expected in ((3, 3), (0, 12)):
            self.configure(daily_limit=limit)
            cfg = video.config(self.e)
            with ThreadPoolExecutor(max_workers=6) as pool:
                self.assertEqual(sum(pool.map(reserve, range(12))), expected)
        self.assertEqual(video.usage(self.e)["count"], 15)

    def clip(self, name, http):
        return video.generate_clip(self.e, provider=name, prompt="pan", image_path=self.frame,
                                   duration_sec=10, http_fn=http)

    def test_timeout_no_resubmit(self):
        http = Mock(side_effect=TimeoutError("dummy-secret"))
        with self.assertRaisesRegex(TimeoutError, "未自动重投") as raised:
            self.clip("jimeng", http)
        self.assertNotIn("dummy-secret", str(raised.exception))
        http.assert_called_once()
        self.assertEqual(video.usage(self.e)["count"], 1)

    def test_cloud_protocols(self):
        tasks = "/contents/generations/tasks"
        cases = {
            "openai_compat": ("/v1/videos", "/v1/videos/job", BASE + "/v1/videos/job/content",
                              {"status": "completed"}),
            "jimeng": (tasks, tasks + "/job", CDN, {"content": {"video_url": CDN}}),
            "veo": ("/models/test:predictLongRunning", "/operations/job", CDN,
                    {"done": True, "response": {"generatedVideos": [{"video": {"uri": CDN}}]}}),
            "custom_http": ("/submit", "/poll/job", CDN, {"output": {"url": CDN}}),
        }
        for name, (submit, poll, download, result) in cases.items():
            with self.subTest(name=name):
                task = {"name": "operations/job"} if name == "veo" else {"id": "job"}
                http = Mock(side_effect=[task, {"status": "running"}, result, MP4])
                self.assertEqual(self.clip(name, http), (MP4, ".mp4"))
                self.assertEqual([c.args for c in http.call_args_list], [
                    ("POST", BASE + submit), ("GET", BASE + poll), ("GET", BASE + poll), ("GET", download)])
                first = http.call_args_list[0].kwargs
                self.assertIn("dummy-secret", str(first["headers"]))
                if download == CDN:
                    self.assertEqual(http.call_args.kwargs["headers"], {})
                if name == "openai_compat":
                    self.assertIn(b"input_reference", first["body"])
                    self.assertEqual(first["json"]["seconds"], "6")
                elif name == "veo":
                    self.assertIn("image", first["json"]["instances"][0])
                elif name == "jimeng":
                    self.assertEqual(first["json"]["content"][1]["role"], "first_frame")
                else:
                    self.assertTrue(first["json"]["image"].startswith("data:image/png;base64,"))
        self.assertEqual(video.usage(self.e)["count"], 4)

    def test_invalid_download_and_keyframe_opt_out(self):
        self.configure(send_keyframe_image=False)
        for raw in (b"<html>error</html>", MP4[:8] + b"fake", b""):
            http = Mock(side_effect=[{"url": CDN}, raw])
            with self.assertRaises(ValueError):
                self.clip("custom_http", http)
            self.assertNotIn("image", http.call_args_list[0].kwargs["json"])

    def test_comfy_i2v(self):
        graph = {"1": dict(class_type="CLIPTextEncode", inputs={"text": ""}),
                 "2": dict(class_type="LoadImage", inputs={"image": ""}),
                 "3": dict(class_type="KSampler", inputs={"seed": -1})}
        upload = dict(action="upload_i2v_workflow", filename="motion.json")
        with self.assertRaises(ValueError):
            studio.action(self.e, dict(upload, workflow_json='{"nodes": []}'))
        studio.action(self.e, dict(upload, workflow_json=json.dumps(graph)))
        self.configure(providers={"comfy_i2v": dict(workflow_name="motion.json", positive_node_id="1",
                                                    image_node_id="2", seed_node_id="3")})
        info = next(p for p in video.providers(self.e) if p["id"] == "comfy_i2v")
        self.assertTrue(info["ready"])
        self.assertIn("motion.json", info["workflows"])
        self.enterContext(patch.object(video.comic_studio, "_open_local_comfy", return_value=(None, False)))
        upload_image = self.enterContext(patch.object(video.comic_studio, "_upload_comfy_image",
                                                     return_value="uploaded.png"))
        self.enterContext(patch("comfy_renderer.vram_guard.check_vram_available", return_value=(True, "")))
        self.enterContext(patch.object(video.secrets, "randbits", return_value=1234))
        history = {"job": {"outputs": {"4": {"gifs": [{"filename": "out.mp4"}]}}}}
        http = Mock(side_effect=[{"prompt_id": "job"}, {}, history, MP4])
        self.assertEqual(self.clip("comfy_i2v", http), (MP4, ".mp4"))
        base = self.e.comfy.comfy_url.rstrip("/")
        upload_image.assert_called_once_with(base, self.frame)
        self.assertEqual([c.args for c in http.call_args_list], [
            ("POST", base + "/prompt"), ("GET", base + "/history/job"), ("GET", base + "/history/job"),
            ("GET", base + "/view?filename=out.mp4&subfolder=&type=output")])
        sent = http.call_args_list[0].kwargs["json"]["prompt"]
        self.assertEqual(sent["1"]["inputs"]["text"], "pan")
        self.assertEqual(sent["2"]["inputs"]["image"], "uploaded.png")
        self.assertEqual(sent["3"]["inputs"]["seed"], 1234)

    def project(self):
        self.cid = "hajimi"
        self.e.storage.save_profile(CharacterProfile(character_id=self.cid, display_name="哈基米",
                                                     persona_summary="爱拍短片的猫"))
        pid = studio.create_draft(self.e, self.cid)["project_id"]
        studio.self_review(self.e, self.cid, pid)
        return dict(character_id=self.cid, project_id=pid)

    def wait(self, status):
        worker = self.e._creator_worker
        if worker:
            worker.join(8)
            self.assertFalse(worker.is_alive())
        p = studio.state(self.e, self.cid)["projects"][0]
        self.assertEqual(p["status"], status, p["error"])
        return p

    def test_shot_and_reencode(self):
        project = self.project()
        with self.assertRaises(ValueError):
            studio.action(self.e, dict(project, action="reencode"))
        with patch.object(video, "generate_clip", return_value=(MP4, ".mp4")) as generate, \
                patch.object(studio, "_render") as render:
            studio.action(self.e, dict(project, action="generate_shot_video", shot_index=1, provider="veo"))
            p = self.wait("reviewed")
            self.assertEqual(p["shots"][0]["video_provider"], "veo")
            self.assertEqual(p["shots"][0]["clip_file"], "clip_01.mp4")
            self.assertEqual(generate.call_args.kwargs["provider"], "veo")
            for s in p["shots"][1:]:
                studio.attach_clip(self.e, self.cid, project["project_id"], s["index"], MP4, "clip.mp4")
            studio.self_review(self.e, self.cid, project["project_id"])

            def encode(args, **kwargs):
                Path(args[-1]).write_bytes(self.frame.read_bytes())
                next(Path(arg) for arg in args if arg.endswith(".mp4") and not Path(arg).exists()).write_bytes(MP4)

            with patch.object(studio.shutil, "which", return_value="ffmpeg"), \
                    patch.object(studio.subprocess, "run", side_effect=encode) as run:
                studio.action(self.e, dict(project, action="reencode"))
                result = self.wait("ready")
            self.assertTrue(result["outputs"]["has_video"])
            folder = studio._folder(self.e, self.cid, project["project_id"])
            self.assertEqual((folder / "cover.png").read_bytes(), self.frame.read_bytes())
            self.assertEqual((folder / "final.mp4").read_bytes(), MP4)
            self.assertIn(str(folder / "clip_01.mp4"), run.call_args.args[0])
            generate.assert_called_once()
            render.assert_not_called()

    def test_autonomous_video_off(self):
        project = self.project()
        studio.update_config(self.e, dict(auto_enabled=True, auto_produce=True))
        self.configure(allow_autonomous_video=False)
        with self.assertRaises(ValueError):
            video.generate_clip(self.e, provider="jimeng", prompt="pan", autonomous=True)
        with patch.object(video, "generate_clip") as generate, \
                patch.object(studio, "_render", return_value=self.frame.read_bytes()), \
                patch.object(studio, "_encode", return_value=True):
            studio._enqueue(self.e, self.cid, project["project_id"], None, autonomous=True)
            self.wait("ready")
            generate.assert_not_called()
        self.assertEqual(video.usage(self.e)["count"], 0)


if __name__ == "__main__":
    unittest.main()
