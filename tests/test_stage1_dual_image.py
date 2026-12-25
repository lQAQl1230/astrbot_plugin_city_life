"""Stage 1 tests: dual-backend image generation, atomic per-character quotas & 4D composition diversity."""

from __future__ import annotations

import base64
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from core.comfy_bridge import ComfyLifeBridge, read_daily_manifest
from core.engine import CityLifeEngine
from core.image_composition import CompositionPlanner, build_cloud_natural_prompt
from core.image_quota import ImageQuotaLedger

TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\x0bIDATx\x9cc\x60\x00"
    b"\x02\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class Stage1DualImageTests(unittest.TestCase):
    def test_secret_key_never_leaks_in_panel_settings_and_quotas_validate(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = CityLifeEngine(data_dir=Path(tmp))
            res = eng.update_panel_settings({
                "image_backend": "cloud",
                "cloud_image_api_base": "https://api.example.com/v1",
                "cloud_image_api_key": "sk-secret-test-9999",
                "cloud_image_model": "gpt-image-1",
                "character_daily_image_quotas": {"hajimi": 0, "dafeiyu": 4, "gpt": 2, "mang": 3},
                "character_weekly_comic_quotas": {"hajimi": 1, "dafeiyu": 3},
            })
            self.assertNotIn("cloud_image_api_key", res)
            self.assertTrue(res["has_cloud_image_key"])
            self.assertEqual(res["character_daily_image_quotas"]["hajimi"], 0)
            self.assertEqual(res["character_daily_image_quotas"]["dafeiyu"], 4)
            # Saving blank key with same base does NOT wipe existing secret
            res2 = eng.update_panel_settings({"cloud_image_api_key": "", "cloud_image_model": "gpt-image-1.5"})
            self.assertTrue(res2["has_cloud_image_key"])
            self.assertFalse(res2["cloud_image_use_ref"], "cloud_image_use_ref defaults off (opt-in)")
            self.assertEqual(eng._private_panel_settings()["cloud_image_api_key"], "sk-secret-test-9999")
            # Changing cloud_image_api_base without new key clears old secret so it is never leaked to new host
            res3 = eng.update_panel_settings({"cloud_image_api_base": "https://other.example.com/v1"})
            self.assertFalse(res3["has_cloud_image_key"])
            self.assertEqual(eng._private_panel_settings()["cloud_image_api_key"], "")

    def test_cloud_backend_renders_respects_zero_quota_and_releases_on_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = ComfyLifeBridge(Path(tmp))
            calls = []

            def fake_http(url, headers, body, method, timeout):
                calls.append((url, method))
                if url.endswith("/images/edits"):
                    return 404, b'{"error":"edits unsupported"}'
                payload = json.dumps({"data": [{"b64_json": base64.b64encode(TINY_PNG).decode()}]}).encode()
                return 200, payload

            bridge.cloud_http_fn = fake_http
            settings_zero = {
                "enable_comfy_render": True, "image_backend": "cloud",
                "cloud_image_api_base": "https://api.example.com/v1", "cloud_image_api_key": "sk-test",
                "image_window_start": "07:00", "image_window_end": "22:00",
                "character_daily_image_quotas": {"hajimi": 0, "dafeiyu": 2},
            }
            blk = {"block_id": "b1", "poi_id": "cafe", "start_at": "2026-12-25T10:00:00", "activity": "喝拿铁", "mood": "开心", "is_indoor": True}
            r0 = bridge.ensure_block_image_result("hajimi", "2026-12-25", blk, "晴", settings=settings_zero, now_dt=datetime(2026, 12, 25, 10, 0))
            self.assertEqual(r0["render_status"], "quota_exhausted")
            self.assertEqual(len(calls), 0)

            # dafeiyu has quota=2 -> succeeds via /edits 404 -> /generations 200, records backend=cloud + composition
            r1 = bridge.ensure_block_image_result("dafeiyu", "2026-12-25", blk, "晴", settings=settings_zero, now_dt=datetime(2026, 12, 25, 10, 0))
            self.assertEqual(r1["render_status"], "rendered")
            self.assertTrue(Path(r1["path"]).is_file())
            rows = read_daily_manifest(bridge.cache_dir, "2026-12-25", "dafeiyu")
            self.assertEqual(rows[-1]["backend"], "cloud")
            self.assertIn("signature", rows[-1]["composition"])
            # Cache hit does not consume extra quota
            r1_cache = bridge.ensure_block_image_result("dafeiyu", "2026-12-25", blk, "晴", settings=settings_zero, now_dt=datetime(2026, 12, 25, 10, 0))
            self.assertEqual(r1_cache["render_status"], "cache_hit")
            self.assertEqual(bridge.quota.usage_snapshot("dafeiyu", "2026-12-25", settings_zero)["daily_used"], 1)

            # Cloud 500 error releases quota & does not silently return placeholder
            bridge.cloud_http_fn = lambda *a: (500, b"boom")
            blk2 = dict(blk, block_id="b2")
            r_err = bridge.ensure_block_image_result("dafeiyu", "2026-12-25", blk2, "晴", settings=settings_zero, now_dt=datetime(2026, 12, 25, 11, 0))
            self.assertEqual(r_err["render_status"], "render_failed")
            self.assertIsNone(r_err["path"])
            self.assertEqual(bridge.quota.usage_snapshot("dafeiyu", "2026-12-25", settings_zero)["daily_remaining"], 1)

    def test_composition_30_renders_diversity_and_cloud_prompt_strips_lora(self):
        with tempfile.TemporaryDirectory() as tmp:
            planner = CompositionPlanner(Path(tmp))
            sigs = []
            for i in range(30):
                blk = {"block_id": f"b{i}", "start_at": f"2026-12-25T{8 + (i % 12):02d}:00:00", "is_indoor": i % 2 == 0}
                comp = planner.pick("hajimi", blk, "晴" if i % 3 else "小雨", seed_hint=f"s{i}")
                planner.record_committed("hajimi", comp)
                sigs.append(comp["signature"])
                if i > 0:
                    self.assertNotEqual(sigs[-1], sigs[-2], "Consecutive renders should not repeat identical composition")
            self.assertGreaterEqual(len(set(sigs)), 12, "30 renders should span >=12 distinct 4D compositions")
            p = build_cloud_natural_prompt("hajimi", "cream knit cardigan", "corner cafe", "cheerful", comp["prompt"], "sunny")
            self.assertNotIn("gemini_ai", p)
            self.assertIn("zero embedded text", p)

    def test_ref_upload_opt_in_order_and_batch_failure_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = ComfyLifeBridge(Path(tmp))
            ref_file = Path(tmp) / "pet_dafeiyu_avatar.png"
            ref_file.write_bytes(TINY_PNG)
            bridge.avatar_dir = Path(tmp)
            calls = []

            def fake_http(url, headers, body, method, timeout):
                calls.append(url)
                if url.endswith("/images/edits"):
                    return 404, b'{"error":"no edits"}'
                return 200, json.dumps({"data": [{"b64_json": base64.b64encode(TINY_PNG).decode()}]}).encode()

            bridge.cloud_http_fn = fake_http
            settings_ref = {
                "enable_comfy_render": True, "image_backend": "cloud",
                "cloud_image_api_base": "https://api.example.com/v1", "cloud_image_api_key": "sk-test",
                "cloud_image_use_ref": True,
                "image_window_start": "07:00", "image_window_end": "22:00",
                "character_daily_image_quotas": {"dafeiyu": 3},
            }
            blk1 = {"block_id": "b1", "poi_id": "cafe", "start_at": "2026-12-25T10:00:00", "activity": "喝茶", "mood": "开心", "is_indoor": True}
            r1 = bridge.ensure_block_image_result("dafeiyu", "2026-12-25", blk1, "晴", settings=settings_ref, now_dt=datetime(2026, 12, 25, 10, 0))
            self.assertEqual(r1["render_status"], "rendered")
            self.assertEqual(calls, ["https://api.example.com/v1/images/edits", "https://api.example.com/v1/images/generations"])

            err_calls = []
            bridge.cloud_http_fn = lambda url, *a: (err_calls.append(url), (500, b"err"))[1]
            blk2 = dict(blk1, block_id="b2")
            blk3 = dict(blk1, block_id="b3")
            with self.assertRaises(RuntimeError):
                bridge.render_plan_blocks("dafeiyu", "2026-12-25", [blk2, blk3], "晴", settings={**settings_ref, "cloud_image_use_ref": False}, now_dt=datetime(2026, 12, 25, 11, 0))
            self.assertEqual(len(err_calls), 1)


if __name__ == "__main__":
    unittest.main()
