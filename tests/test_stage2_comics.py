"""Stage 2+3 tests: Four-panel memory comics, Pillow 2x2/1x4 composition, weekly quota, redraw, cloud-direct, explicit share & HTTP path jail."""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image

from core.comic_studio import (
    compose_comic_image,
    create_draft,
    delete_comic,
    list_candidate_events,
    list_comics,
    list_shared_comics,
    redraw_panel,
    render_comic,
    safe_comic_image_path,
    share_comic,
    update_draft,
)
from core.engine import CityLifeEngine
from core.server import CityLifeHTTPServer


def _make_png_bytes(color: tuple[int, int, int], size: tuple[int, int] = (256, 256)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class Stage2ComicsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.engine = CityLifeEngine(data_dir=self.data_dir)
        self.engine.update_panel_settings({
            "enable_comfy_render": True,
            "image_backend": "cloud",
            "cloud_image_api_base": "https://api.example.com/v1",
            "cloud_image_api_key": "sk-comic-secret-999",
            "cloud_image_model": "gpt-image-1",
            "character_weekly_comic_quotas": {"hajimi": 1, "mang": 2},
        })
        self.engine.memory.record_long_term_memory(
            character_id="hajimi", category="mood", event_type="mood_spike",
            summary="在猫咖喝奶茶时把吸管插反了，自己笑到停不下来",
            poi_id="cafe_1", dedup_key="evt_comic_1",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_four_panel_cloud_render_compose_redraw_and_weekly_quota(self) -> None:
        colors = [(230, 160, 140), (150, 200, 170), (160, 180, 230), (240, 210, 130), (200, 150, 210)]
        calls = {"n": 0}

        def fake_cloud_http(url, headers, body, content_type, timeout):
            idx = calls["n"]
            calls["n"] += 1
            b64 = base64.b64encode(_make_png_bytes(colors[idx % len(colors)])).decode("ascii")
            return 200, json.dumps({"data": [{"b64_json": b64}]}).encode("utf-8")

        self.engine.comfy.cloud_http_fn = fake_cloud_http

        cands = list_candidate_events(self.engine, "hajimi")
        self.assertTrue(len(cands) >= 1)
        draft = create_draft(self.engine, "hajimi", event_id=cands[0]["event_id"], layout="2x2", mode="four_panel", backend="cloud")
        self.assertEqual(len(draft["panels"]), 4)
        self.assertFalse(draft["shared"])
        self.assertFalse(draft["quota_charged"])

        # Edit caption before rendering
        draft = update_draft(self.engine, "hajimi", draft["comic_id"], {
            "title": "猫咖吸管大乌龙",
            "panels": [{"panel_index": 2, "caption": "诶？怎么越吸越像在吹泡泡！"}],
        })
        self.assertEqual(draft["title"], "猫咖吸管大乌龙")
        self.assertIn("吹泡泡", draft["panels"][2]["caption"])

        res = render_comic(self.engine, "hajimi", draft["comic_id"], resume=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(calls["n"], 4)
        comic = res["comic"]
        self.assertTrue(comic["quota_charged"])
        self.assertEqual(comic["status"], "rendered")
        composed_2x2 = safe_comic_image_path(self.engine, "hajimi", comic["comic_id"], comic["composed_file"])
        self.assertIsNotNone(composed_2x2)
        with Image.open(composed_2x2) as img2x2:
            self.assertEqual(img2x2.size, (1408, 1398))

        # Switch to 1x4 vertical strip without re-rendering panels
        updated = update_draft(self.engine, "hajimi", comic["comic_id"], {"layout": "1x4"})
        composed_1x4 = safe_comic_image_path(self.engine, "hajimi", comic["comic_id"], updated["composed_file"])
        self.assertIsNotNone(composed_1x4)
        with Image.open(composed_1x4) as img1x4:
            self.assertEqual(img1x4.size, (1016, 2214))

        # Single-panel redraw must NOT double-charge weekly quota (cap=1)
        redrawn = redraw_panel(self.engine, "hajimi", comic["comic_id"], 1)
        self.assertTrue(redrawn["ok"], redrawn)
        self.assertEqual(calls["n"], 5)

        # A second comic for hajimi this week MUST be rejected by comic_weekly=1
        draft2 = create_draft(self.engine, "hajimi", summary="另一件小事", backend="cloud")
        res2 = render_comic(self.engine, "hajimi", draft2["comic_id"])
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["status"], "quota_exhausted")

        # Private by default; only shared after explicit share_comic
        self.assertEqual(list_shared_comics(self.engine), [])
        sh = share_comic(self.engine, "hajimi", comic["comic_id"], target="city_feed", note="太好笑了")
        self.assertTrue(sh["ok"])
        self.assertTrue(sh["comic"]["shared"])
        self.assertEqual(len(list_shared_comics(self.engine)), 1)

    def test_cloud_direct_and_local_partial_resume_and_http_path_jail(self) -> None:
        calls = {"cloud": 0, "local": 0}

        def fake_cloud_http(url, headers, body, content_type, timeout):
            calls["cloud"] += 1
            b64 = base64.b64encode(_make_png_bytes((190, 210, 240), (512, 512))).decode("ascii")
            return 200, json.dumps({"data": [{"b64_json": b64}]}).encode("utf-8")

        def fake_local_panel(cid, comic, panel, settings):
            calls["local"] += 1
            # Fail panel 2 on first pass, succeed on resume
            if panel["panel_index"] == 2 and calls["local"] == 3:
                return False, b"", "simulated_vram_oom"
            return True, _make_png_bytes((220, 200, 180)), ".png"

        self.engine.comfy.cloud_http_fn = fake_cloud_http
        self.engine.comfy.comic_local_render_fn = fake_local_panel

        # 1. Cloud direct mode: 1 single API call
        d_direct = create_draft(self.engine, "mang", summary="在书店买到绝版画集", mode="cloud_direct", backend="cloud")
        r_direct = render_comic(self.engine, "mang", d_direct["comic_id"])
        self.assertTrue(r_direct["ok"], r_direct)
        self.assertEqual(calls["cloud"], 1)
        self.assertTrue(r_direct["comic"]["direct_file"].startswith("direct_"))

        # 2. Local comfy partial failure + resume (only 1 weekly quota used)
        d_local = create_draft(self.engine, "mang", summary="傍晚散步遇上橘猫", mode="four_panel", backend="comfy")
        r_part = render_comic(self.engine, "mang", d_local["comic_id"], resume=True)
        self.assertFalse(r_part["ok"])
        self.assertEqual(r_part["status"], "partial")
        self.assertTrue(r_part["comic"]["quota_charged"])
        r_full = render_comic(self.engine, "mang", d_local["comic_id"], resume=True)
        self.assertTrue(r_full["ok"], r_full)
        self.assertEqual(calls["local"], 5)  # 4 initial (1 failed) + 1 resumed

        # 3. HTTP routes + path traversal rejection
        srv = CityLifeHTTPServer(self.engine, host="127.0.0.1", port=0)
        srv.start()
        try:
            base = f"http://127.0.0.1:{srv.port}"
            with urllib.request.urlopen(f"{base}/comics?character_id=mang", timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertEqual(len(data["comics"]), 2)
                # Ensure API key never leaks into comics payload
                self.assertNotIn("sk-comic-secret-999", json.dumps(data))

            cm = r_full["comic"]
            img_url = f"{base}/comics/image?character_id=mang&comic_id={cm['comic_id']}&file={cm['composed_file']}"
            with urllib.request.urlopen(img_url, timeout=5) as resp:
                raw = resp.read()
                self.assertTrue(raw.startswith(b"\x89PNG"))

            bad_url = f"{base}/comics/image?character_id=mang&comic_id={cm['comic_id']}&file=../../comics.json"
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_url, timeout=5)
            self.assertEqual(ctx.exception.code, 400)
        finally:
            srv.stop()

        self.assertTrue(delete_comic(self.engine, "mang", d_direct["comic_id"]))
        self.assertEqual(len(list_comics(self.engine, "mang")), 1)

    def test_codex_security_and_edge_regressions(self) -> None:
        # 1. Forged event_id rejected even with summary
        with self.assertRaises(ValueError):
            create_draft(self.engine, "hajimi", event_id="blk:2099-01-01:fake", summary="编造事件")

        # 2. Cloud direct resume must NOT call paid API twice
        calls = {"n": 0}
        def fake_http(url, headers, body, content_type, timeout):
            calls["n"] += 1
            if calls["n"] == 1:
                b64 = base64.b64encode(_make_png_bytes((120, 180, 210), (512, 512))).decode("ascii")
                return 200, json.dumps({"data": [{"b64_json": b64}]}).encode("utf-8")
            return 500, b'{"error": {"message": "Upstream rejected sk-comic-secret-999"}}'

        self.engine.comfy.cloud_http_fn = fake_http
        d1 = create_draft(self.engine, "mang", summary="窗边听雨", mode="cloud_direct", backend="cloud")
        r1 = render_comic(self.engine, "mang", d1["comic_id"], resume=True)
        self.assertTrue(r1["ok"])
        r1_again = render_comic(self.engine, "mang", d1["comic_id"], resume=True)
        self.assertTrue(r1_again["ok"])
        self.assertEqual(calls["n"], 1)  # Did NOT call cloud API twice!

        # 3. Cross-character ownership & unregistered file blocked
        cm = r1["comic"]
        self.assertIsNone(safe_comic_image_path(self.engine, "hajimi", cm["comic_id"], cm["composed_file"]))
        rogue = self.data_dir / "comics" / "mang" / cm["comic_id"] / "unregistered.png"
        rogue.write_bytes(_make_png_bytes((0, 0, 0)))
        self.assertIsNone(safe_comic_image_path(self.engine, "mang", cm["comic_id"], "unregistered.png"))

        # 4. Upstream error redacts API key + incomplete comic cannot be shared
        d2 = create_draft(self.engine, "mang", summary="测试脱敏", mode="four_panel", backend="cloud")
        r2 = render_comic(self.engine, "mang", d2["comic_id"], resume=True)
        self.assertFalse(r2["ok"])
        self.assertNotIn("sk-comic-secret-999", r2["reason"])
        with self.assertRaises(ValueError):
            share_comic(self.engine, "mang", d2["comic_id"], target="city_feed")

        # 5. Corrupt comics.json raises RuntimeError instead of clobbering
        store_file = self.data_dir / "comics" / "gpt" / "comics.json"
        store_file.parent.mkdir(parents=True, exist_ok=True)
        store_file.write_text("{corrupt json", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            list_comics(self.engine, "gpt")

    def test_dedicated_comic_workflows_ref_adapter_and_portable_fallback(self) -> None:
        from core.comic_studio import _prepare_comic_workflow
        draft = create_draft(self.engine, "hajimi", summary="在剪辑室画漫画", layout="2x2", comic_style="ba", backend="comfy")

        # 1. Full capabilities: anchor (panel 0) + AnimaRefAdapter (panels 1-3)
        caps_full = {
            "has_ref_adapter": True,
            "available_loras": {"角色。Gemini，Anima-v1.0.safetensors", "蔚蓝档案画风_Anima.safetensors", "线条处理器，anima.safetensors"},
        }
        wf0_path, used_ref0 = _prepare_comic_workflow(self.engine, "hajimi", draft, "anima", caps_full, ref_upload_name="")
        try:
            self.assertFalse(used_ref0)
            wf0 = json.loads(wf0_path.read_text(encoding="utf-8"))
            self.assertEqual(wf0["95"]["inputs"]["lora_name"], "蔚蓝档案画风_Anima.safetensors")
            self.assertEqual(wf0["68"]["inputs"]["width"], 1152)
            self.assertEqual(wf0["68"]["inputs"]["height"], 864)
        finally:
            wf0_path.unlink(missing_ok=True)

        wf1_path, used_ref1 = _prepare_comic_workflow(self.engine, "hajimi", draft, "anima", caps_full, ref_upload_name="anchor_p0.png")
        try:
            self.assertTrue(used_ref1)
            wf1 = json.loads(wf1_path.read_text(encoding="utf-8"))
            self.assertEqual(wf1["98"]["inputs"]["image"], "anchor_p0.png")
            self.assertEqual(wf1["99"]["class_type"], "AnimaRefAdapter")
            self.assertEqual(wf1["70"]["inputs"]["model"], ["99", 0])
        finally:
            wf1_path.unlink(missing_ok=True)

        # 2. Portable fallback on another PC without Ref-Adapter or style LoRAs
        caps_bare = {"has_ref_adapter": False, "available_loras": {"角色。Gemini，Anima-v1.0.safetensors"}}
        wfb_path, used_ref_b = _prepare_comic_workflow(self.engine, "hajimi", draft, "anima", caps_bare, ref_upload_name="anchor_p0.png")
        try:
            self.assertFalse(used_ref_b)
            wfb = json.loads(wfb_path.read_text(encoding="utf-8"))
            self.assertEqual(wfb["95"]["inputs"]["strength_model"], 0.0)
            self.assertEqual(wfb["96"]["inputs"]["strength_model"], 0.0)
        finally:
            wfb_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
