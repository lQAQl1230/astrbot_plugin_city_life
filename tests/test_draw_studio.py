"""Tests for Drawing Studio (ComfyUI + Cloud GPT, album archive, pet autonomy) and Sticker free-send mode."""
import io
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock
from urllib.request import Request, urlopen

from PIL import Image

from core import album, app_presence, comfy_bridge, draw_studio, phone_wallpaper, stickers
from core.engine import CityLifeEngine
from core.models import CharacterProfile
from core.server import CityLifeHTTPServer
from tests.echo_probe import EchoProbe


def _sample_png(color=(120, 180, 240), size=(256, 256)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class DrawStudioTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.engine = CityLifeEngine(
            data_dir=Path(tmp.name) / "data",
            backup_dir=Path(tmp.name) / "bak",
            enable_desktop_toast=False,
        )
        self.cid = "hajimi"
        self.engine.storage.save_profile(CharacterProfile(
            character_id=self.cid, display_name="哈基米", persona_summary="爱画画的活泼猫娘"
        ))
        self.engine.update_panel_settings({
            "enable_comfy_render": True,
            "cloud_image_api_base": "https://api.example.com/v1",
            "cloud_image_api_key": "test-key",
            "cloud_image_model": "gpt-image-1",
        })

    def _wait_done(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = draw_studio.state(self.engine, self.cid)
            if st["job"]["status"] in ("done", "failed", "idle"):
                return st
            time.sleep(0.05)
        self.fail("draw job timed out")

    def test_daily_and_studio_share_manifest_during_concurrent_archive(self):
        bridge = self.engine.comfy
        day = str(draw_studio.now_in_tz(self.engine.tz_name).date())
        folder = draw_studio._folder(self.engine, day, self.cid)
        folder.mkdir(parents=True)
        primary, extra = folder / "daily.png", folder / "extra.png"
        records = [dict(block_id="local", image_path=str(path)) for path in (primary, extra)]
        png = _sample_png()
        for path in (primary, extra):
            path.write_bytes(png)
        manifest = folder / "manifest.json"
        draw_studio.atomic_json(manifest, records)
        task = dict(job_id="a" * 32, cid=self.cid, title="雨", prompt="rain", style="default",
                    ratio="1:1", by_pet=False, mood="平静", character_preset="default")
        cloud = dict(block_id="cloud", image_path=str(folder / "cloud.png"))
        # Hold the real studio writer between its read and replace. Both daily
        # edits must wait for that replace and then merge the newest snapshot.
        writing = threading.Event()
        waiting = threading.Barrier(3)
        atomic = draw_studio.atomic_json
        acquire = draw_studio.GlobalVramLock.acquire

        def studio_write(*args):
            writing.set()
            waiting.wait(5)
            atomic(*args)

        def track_lock(lock):
            if writing.is_set() and lock.path == folder / ".manifest.lock":
                waiting.wait(5)
            return acquire(lock)

        with mock.patch.object(draw_studio, "atomic_json", studio_write), \
                mock.patch.object(draw_studio.GlobalVramLock, "acquire", track_lock), \
                ThreadPoolExecutor(3) as pool:
            studio = pool.submit(draw_studio._publish, self.engine, task, "cloud", png)
            self.assertTrue(writing.wait(5))
            daily = pool.submit(bridge._append_manifest_row, day, self.cid, cloud)
            local = pool.submit(bridge._finalize_comfy_rows, folder, records, "local", {"angle": "wide"})
            for job in (studio, daily, local):
                job.result(timeout=8)
        rows = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertCountEqual([r["block_id"] for r in rows], ["local", "cloud", "draw:" + task["job_id"]])
        self.assertEqual(next(r for r in rows if r["block_id"] == "local")["composition"], {"angle": "wide"})
        self.assertFalse(extra.exists())
        self.assertTrue(primary.is_file())

    def test_daily_cloud_render_holds_neither_gpu_nor_album_lock(self):
        bridge = self.engine.comfy
        day = str(draw_studio.now_in_tz(self.engine.tz_name).date())
        folder = draw_studio._folder(self.engine, day, self.cid)
        def generate(request):
            self.assertFalse(bridge._render_lock.locked())
            with draw_studio.GlobalVramLock(folder / ".manifest.lock", timeout_sec=0):
                return mock.Mock(ok=True, ext=".png", model="cloud", image_bytes=_sample_png())
        settings = dict(enable_comfy_render=True, image_backend="cloud", auto_fill_images=True,
                        enable_composition_diversity=False)
        with mock.patch.object(comfy_bridge, "CloudOpenAIImageBackend") as backend:
            backend.return_value.generate.side_effect = generate
            path = bridge.ensure_block_image(self.cid, day, {"block_id": "daily"}, settings=settings)
        self.assertTrue(path.is_file())
        self.assertEqual(comfy_bridge.read_daily_manifest(bridge.cache_dir, day, self.cid)[0]["block_id"], "daily")

    def test_daily_writer_never_truncates_corrupt_manifest(self):
        day = "2026-12-29"
        folder = draw_studio._folder(self.engine, day, self.cid)
        folder.mkdir(parents=True)
        manifest = folder / "manifest.json"
        manifest.write_bytes(b"[{")
        with self.assertRaises(RuntimeError):
            self.engine.comfy._append_manifest_row(day, self.cid, {"block_id": "daily"})
        self.assertEqual(manifest.read_bytes(), b"[{")

    def test_shutdown_discards_inflight_and_queued_draws(self):
        started, release = threading.Event(), threading.Event()
        def render(*args):
            started.set()
            release.wait(5)
            return _sample_png()
        with mock.patch.object(draw_studio, "_local", side_effect=render) as local, \
                mock.patch.object(draw_studio, "_publish") as publish:
            draw_studio.start_job(self.engine, self.cid, prompt="first")
            self.assertTrue(started.wait(3))
            draw_studio.start_job(self.engine, self.cid, prompt="second")
            self.engine.shutdown(0)
            release.set()
            worker = self.engine._draw_jobs.worker
            worker.join(4)
            self.assertFalse(worker.is_alive())
            local.assert_called_once()
            publish.assert_not_called()
            with self.assertRaises(ValueError):
                draw_studio.start_job(self.engine, self.cid, prompt="third")

    def test_echo_shutdown_during_delivery(self):
        echo = EchoProbe(self, self.engine, self.cid)
        echo.enable(True)
        started, release = threading.Event(), threading.Event()
        def respond(*args):
            started.set()
            release.wait(5)
            return dict(enabled=True, character_id=self.cid)
        echo.local.side_effect = respond
        module = draw_studio.digital_echo
        module.emit(self.engine, self.cid, "drawing", "sample")
        self.assertTrue(started.wait(3))
        self.engine.shutdown(0)
        with mock.patch.object(module, "save") as save:
            release.set()
            echo.join()
            save.assert_not_called()
        echo.local.assert_called_once()
        self.assertFalse(self.engine._echo_workers)

    def test_drawing_echo(self):
        echo = EchoProbe(self, self.engine, self.cid)
        with mock.patch.object(draw_studio, "_local", return_value=_sample_png()):
            for enabled in (False, True, True):
                echo.enable(enabled)
                draw_studio.start_job(self.engine, self.cid, prompt="私人画稿提示词")
                self.assertEqual(self._wait_done()["job"]["status"], "done")
                if not enabled:
                    echo.assert_silent()
        echo.assert_only("digital_drawing", "在画室完成了一幅画，很有成就感。")

    def test_config_validation_and_unlimited_zero(self):
        cfg = draw_studio.config(self.engine)
        self.assertFalse(cfg["auto_enabled"])
        self.assertFalse(cfg["auto_allow_cloud"])
        updated = draw_studio.update_config(self.engine, {
            "auto_enabled": True,
            "auto_daily_limit": 0,
            "cloud_daily_limit": 0,
            "auto_backend": "cloud",
            "auto_allow_cloud": True,
            "auto_cooldown_min": 30,
        })
        self.assertEqual(updated["auto_daily_limit"], 0)
        self.assertEqual(updated["cloud_daily_limit"], 0)
        self.assertEqual(updated["auto_backend"], "cloud")
        with self.assertRaises(ValueError):
            draw_studio.update_config(self.engine, {"auto_daily_limit": -1})
        with self.assertRaises(ValueError):
            draw_studio.update_config(self.engine, {"auto_backend": "invalid"})

    def test_comfy_generate_saves_to_album_wallpaper_sticker_and_delete(self):
        png = _sample_png((200, 110, 150))
        with mock.patch.object(draw_studio, "_local", return_value=png) as m_local:
            res = draw_studio.start_job(
                self.engine, self.cid,
                prompt="星海湾雨后的咖啡馆", title="雨后咖啡馆",
                style="watercolor", ratio="9:16", backend="comfy", include_character=True,
            )
            self.assertEqual(res["status"], "queued")
            st = self._wait_done()
            self.assertEqual(st["job"]["status"], "done")
            self.assertEqual(st["job"]["backend"], "comfy")
            self.assertEqual(m_local.call_count, 1)

        works = st["works"]
        self.assertEqual(len(works), 1)
        work = works[0]
        self.assertEqual(work["title"], "雨后咖啡馆")
        self.assertEqual(work["ratio"], "9:16")

        # Verify saved into Virtual Phone Album with draw_studio label
        alb = album.browse(self.engine, {"character_id": self.cid})
        photos = [p for g in alb["groups"] for p in g["photos"]]
        self.assertTrue(any(p["poi_name"] == "灵感画室" and p["activity"] == "雨后咖啡馆" for p in photos))

        # One-click set wallpaper (phone, pc, tv)
        for dev, subdir in (("phone", "wallpapers"), ("pc", "pc_wallpapers"), ("tv", "tv_wallpapers")):
            draw_studio.set_wallpaper(self.engine, self.cid, work["id"], dev)
            wp = phone_wallpaper.get_wallpaper(self.engine.data_dir, self.cid, subdir=subdir)
            self.assertIsNotNone(wp)

        # One-click add to stickers
        stk = draw_studio.add_sticker(self.engine, self.cid, work["id"], category="happy", caption="画室新图")
        self.assertIsNotNone(stk)
        s_state = stickers.state(self.engine, self.cid)
        self.assertEqual(s_state["total"], 1)

        # Delete removes from works & album
        draw_studio.delete_work(self.engine, self.cid, work["id"])
        self.assertEqual(draw_studio.state(self.engine, self.cid)["works"], [])
        alb2 = album.browse(self.engine, {"character_id": self.cid})
        photos2 = [p for g in alb2["groups"] for p in g["photos"]]
        self.assertFalse(any(p["activity"] == "雨后咖啡馆" for p in photos2))

    def test_cloud_fallback_and_cloud_daily_limit(self):
        png = _sample_png((80, 210, 170))
        draw_studio.update_config(self.engine, {"cloud_daily_limit": 1})
        with mock.patch.object(draw_studio, "_local", side_effect=RuntimeError("comfy offline")), \
             mock.patch.object(draw_studio, "_cloud", side_effect=lambda eng, task, now: (
                 draw_studio._reserve(eng, task["cid"], now, cloud=True, pet=task["by_pet"], force=task["force"]),
                 png,
             )[1]):
            draw_studio.start_job(self.engine, self.cid, prompt="夜景霓虹", backend="auto", ratio="16:9")
            st1 = self._wait_done()
            self.assertEqual(st1["job"]["status"], "done")
            self.assertEqual(st1["job"]["backend"], "cloud")
            self.assertEqual(st1["usage"]["cloud"], 1)

        # Second cloud request hits cloud_daily_limit=1
        with mock.patch.object(draw_studio, "_local", side_effect=RuntimeError("comfy offline")):
            draw_studio.start_job(self.engine, self.cid, prompt="第二张云端", backend="cloud", ratio="1:1")
            st2 = self._wait_done()
            self.assertEqual(st2["job"]["status"], "failed")
            self.assertEqual(st2["job"]["error"], "cloud_limit")

    def test_pet_autonomy_guards_and_presence_inspiration(self):
        # Default OFF
        r0 = draw_studio.pet_decide_once(self.engine, self.cid)
        self.assertEqual(r0["status"], "skipped")
        self.assertEqual(r0["reason"], "disabled")

        # Presence inspiration reacts to owner using Krita/Photoshop/Jianying
        app_presence.update_config(self.engine, {"enabled": True, "apps": {"krita": True}})
        with mock.patch.object(app_presence, "presence_owner_live",
                               return_value={"active": True, "app_id": "krita", "label": "Krita", "category": "creative"}):
            ins = draw_studio.inspire(self.engine, self.cid)
            self.assertEqual(ins["style"], "watercolor")
            self.assertIn("Krita", ins["prompt"])

        # Pet autonomy respects auto_allow_cloud=False when backend="cloud"
        draw_studio.update_config(self.engine, {"auto_enabled": True, "auto_allow_cloud": False, "auto_backend": "cloud"})
        with mock.patch("core.draw_studio.digital.window", return_value=("free", "")):
            r_cloud = draw_studio.pet_decide_once(self.engine, self.cid)
            self.assertEqual(r_cloud["status"], "skipped")
            self.assertEqual(r_cloud["reason"], "backend_unavailable")

        # Pet autonomy succeeds on ComfyUI and enforces daily limit
        draw_studio.update_config(self.engine, {"auto_backend": "comfy", "auto_daily_limit": 1, "auto_cooldown_min": 10})
        with mock.patch("core.draw_studio.digital.window", return_value=("free", "")), \
             mock.patch.object(draw_studio, "_local", return_value=_sample_png()):
            r1 = draw_studio.pet_decide_once(self.engine, self.cid)
            self.assertEqual(r1["status"], "queued")
            st = self._wait_done()
            self.assertEqual(st["job"]["status"], "done")
            self.assertTrue(st["works"][0]["by_pet"])
            r2 = draw_studio.pet_decide_once(self.engine, self.cid)
            self.assertEqual(r2["status"], "skipped")
            self.assertEqual(r2["reason"], "daily_limit")

    def test_http_endpoints_and_sticker_free_mode(self):
        srv = CityLifeHTTPServer(self.engine, host="127.0.0.1", port=0)
        srv.start()
        self.addCleanup(srv.stop)
        base = f"http://127.0.0.1:{srv.port}"
        headers = {"X-CityLife-Server-Id": srv.server_id, "Content-Type": "application/json"}

        req = Request(f"{base}/api/v2/draw/state?character_id={self.cid}", headers={"X-CityLife-Server-Id": srv.server_id})
        with urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8"))["data"]
        self.assertIn("config", body)
        self.assertIn("backends", body)
        self.assertIn("inspiration", body)

        post = Request(
            f"{base}/api/v2/draw/action",
            data=json.dumps({"action": "update_config", "config": {"auto_enabled": True, "auto_daily_limit": 5}}).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urlopen(post, timeout=5) as resp:
            updated = json.loads(resp.read().decode("utf-8"))["data"]
        self.assertTrue(updated["auto_enabled"])
        self.assertEqual(updated["auto_daily_limit"], 5)

        # Sticker free-send mode transitions & backward compatibility
        stickers.action(self.engine, self.cid, {"action": "update_settings", "settings": {
            "real_qq_send_mode": "free", "real_qq_free_cooldown": 0
        }})
        st = stickers.state(self.engine, self.cid)["settings"]
        self.assertEqual(st["real_qq_send_mode"], "free")
        self.assertFalse(st["real_qq_auto_send"])
        self.assertEqual(st["real_qq_free_cooldown"], 0)

        stickers.action(self.engine, self.cid, {"action": "update_settings", "settings": {"real_qq_send_mode": "both"}})
        st2 = stickers.state(self.engine, self.cid)["settings"]
        self.assertEqual(st2["real_qq_send_mode"], "both")
        self.assertTrue(st2["real_qq_auto_send"])

        with self.assertRaises(ValueError):
            stickers.action(self.engine, self.cid, {"action": "update_settings", "settings": {"real_qq_send_mode": "bad"}})

    def test_comfy_lora_discovery_extra_paths_and_workflow_overrides(self):
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            comfy_root = Path(tmp) / "ComfyUI"
            comfy_root.mkdir()
            (comfy_root / "main.py").write_text("# stub", encoding="utf-8")
            shared = Path(tmp) / "shared_models" / "loras"
            shared.mkdir(parents=True)
            for fname in (
                "style_水墨浓郁_Anima.safetensors",
                "像素画风（轻像素），anima.safetensors",
                "角色。崩铁。流萤，anima.safetensors",
                "ILL_冷调电影_SDXL.safetensors",
                "krea2.画风。偏油画.safetensors",
                "工具_加速8步_Anima.safetensors",
            ):
                (shared / fname).write_bytes(b"0")
            (comfy_root / "extra_model_paths.yaml").write_text(
                f"shared:\n  base_path: {shared.parent.as_posix()}\n  loras: loras\n",
                encoding="utf-8",
            )
            self.engine.comfy.main_py = str(comfy_root / "main.py")
            with mock.patch.object(draw_studio, "_probe_live_loras", return_value=[]):
                cat = draw_studio.discover_comfy_loras(self.engine, force=True)
            self.assertEqual(cat["source"], "disk")
            self.assertEqual(cat["model_family"], "anima")
            style_loras = {x["lora"] for x in cat["style_loras"]}
            char_loras = {x["lora"] for x in cat["char_loras"]}
            self.assertIn("style_水墨浓郁_Anima.safetensors", style_loras)
            self.assertIn("像素画风（轻像素），anima.safetensors", style_loras)
            self.assertIn("角色。崩铁。流萤，anima.safetensors", char_loras)
            # Incompatible SDXL / Krea / utility LoRAs filtered out for anima
            self.assertNotIn("ILL_冷调电影_SDXL.safetensors", style_loras)
            self.assertNotIn("krea2.画风。偏油画.safetensors", style_loras)
            self.assertNotIn("工具_加速8步_Anima.safetensors", style_loras)

            # Workflow override injects Node 90 (character) and Node 95 (style) cleanly
            anima_graph = {
                "90": {"class_type": "LoraLoader", "inputs": {"lora_name": "old_c", "strength_model": 0.9, "strength_clip": 0.75}},
                "95": {"class_type": "LoraLoader", "inputs": {"lora_name": "old_s", "strength_model": 0.0, "strength_clip": 0.0}},
            }
            draw_studio._apply_lora_overrides(anima_graph, {
                "style": "lora:style_水墨浓郁_Anima.safetensors",
                "character_preset": "lora:角色。崩铁。流萤，anima.safetensors",
                "style_strength": 0.6,
                "character_strength": 0.8,
                "include_character": True,
            }, "anima")
            self.assertEqual(anima_graph["90"]["inputs"]["lora_name"], "角色。崩铁。流萤，anima.safetensors")
            self.assertEqual(anima_graph["90"]["inputs"]["strength_model"], 0.8)
            self.assertEqual(anima_graph["95"]["inputs"]["lora_name"], "style_水墨浓郁_Anima.safetensors")
            self.assertEqual(anima_graph["95"]["inputs"]["strength_model"], 0.6)

            # SDXL chains Node 95 cleanly when both character & style LoRA are selected
            sdxl_graph = {
                "90": {"class_type": "LoraLoader", "inputs": {"lora_name": "old", "strength_model": 0.0, "strength_clip": 0.0, "model": ["4", 0], "clip": ["4", 1]}},
                "67": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["90", 1], "text": ""}},
                "70": {"class_type": "KSampler", "inputs": {"model": ["90", 0]}},
            }
            draw_studio._apply_lora_overrides(sdxl_graph, {
                "style": "lora:ILL_冷调电影_SDXL.safetensors",
                "character_preset": "lora:角色_星见雅_SDXL.safetensors",
                "style_strength": 0.5,
                "character_strength": 0.85,
                "include_character": True,
            }, "sdxl")
            self.assertEqual(sdxl_graph["95"]["inputs"]["lora_name"], "ILL_冷调电影_SDXL.safetensors")
            self.assertEqual(sdxl_graph["67"]["inputs"]["clip"], ["95", 1])
            self.assertEqual(sdxl_graph["70"]["inputs"]["model"], ["95", 0])

            # Reject arbitrary unknown LoRA names
            with self.assertRaises(ValueError):
                draw_studio.start_job(self.engine, self.cid, prompt="test", style="lora:../evil.safetensors")

            # Advanced LoRA model/clip & KSampler overrides (steps, cfg, seed)
            adv_graph = {
                "90": {"class_type": "LoraLoader", "inputs": {"lora_name": "c", "strength_model": 0.9, "strength_clip": 0.75}},
                "95": {"class_type": "LoraLoader", "inputs": {"lora_name": "s", "strength_model": 0.45, "strength_clip": 0.45}},
                "70": {"class_type": "KSampler", "inputs": {"steps": 20, "cfg": 5.0, "seed": 1}},
            }
            draw_studio._apply_lora_overrides(adv_graph, {
                "style": "default", "character_preset": "default", "include_character": True,
                "style_strength_model": 0.65, "style_strength_clip": 0.35, "explicit_style_strength": True,
                "character_strength_model": 1.05, "character_strength_clip": 0.6, "explicit_char_strength": True,
                "steps": 28, "cfg": 6.5, "seed": 4242,
            }, "anima")
            self.assertEqual((adv_graph["90"]["inputs"]["strength_model"], adv_graph["90"]["inputs"]["strength_clip"]), (1.05, 0.6))
            self.assertEqual((adv_graph["95"]["inputs"]["strength_model"], adv_graph["95"]["inputs"]["strength_clip"]), (0.65, 0.35))
            self.assertEqual((adv_graph["70"]["inputs"]["steps"], adv_graph["70"]["inputs"]["cfg"], adv_graph["70"]["inputs"]["seed"]), (28, 6.5, 4242))

            # Daily plan ComfyUI style linkage (fixed & rotate modes) applies cleanly to _prepare_temp_workflow
            draw_studio.update_config(self.engine, {
                "daily_style_mode": "fixed",
                "daily_style_lora": "style_水墨浓郁_Anima.safetensors",
                "daily_style_strength_model": 0.7,
                "daily_style_strength_clip": 0.5,
                "daily_char_strength_model": 0.95,
                "daily_char_strength_clip": 0.65,
            })
            wf_path = self.engine.comfy._prepare_temp_workflow(self.cid, "anima", seed_hint="2026-12-29:blk1")
            try:
                wf_data = json.loads(wf_path.read_text(encoding="utf-8"))
                self.assertEqual(wf_data["95"]["inputs"]["lora_name"], "style_水墨浓郁_Anima.safetensors")
                self.assertEqual(wf_data["95"]["inputs"]["strength_model"], 0.7)
                self.assertEqual(wf_data["95"]["inputs"]["strength_clip"], 0.5)
                self.assertEqual(wf_data["90"]["inputs"]["strength_model"], 0.95)
                self.assertEqual(wf_data["90"]["inputs"]["strength_clip"], 0.65)
            finally:
                wf_path.unlink(missing_ok=True)

            # Rotate mode deterministically picks from configured pool
            draw_studio.update_config(self.engine, {
                "daily_style_mode": "rotate",
                "daily_style_pool": ["style_水墨浓郁_Anima.safetensors", "像素画风（轻像素），anima.safetensors"],
            })
            picked = {
                draw_studio.resolve_daily_lora_override(self.engine, self.cid, "anima", f"2026-12-29:blk{i}")["style_lora"]
                for i in range(12)
            }
            self.assertEqual(picked, {"style_水墨浓郁_Anima.safetensors", "像素画风（轻像素），anima.safetensors"})


if __name__ == "__main__":
    unittest.main()
