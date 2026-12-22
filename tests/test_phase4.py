"""Owner observation, live interactions and private photo delivery."""
import io
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch
from urllib.request import urlopen

from core.models import DailyPlan, PlanBlock
from core.owner_observer import OwnerObserverService, extract_owner_state_from_text
from core.scene_cache import SceneCache
from tests import test_phase3


class Phase4Tests(unittest.TestCase):
    setUp = test_phase3.Phase3Tests.setUp
    request = test_phase3.Phase3Tests.request

    def test_observation(self):
        for text, activity in (("我在写代码", "写代码"), ("在宿舍修bug", "写代码"),
                               ("我刚回宿舍", "回家"), ("我出门上课", "上课"),
                               ("好累，准备睡觉", "准备睡觉"), ("晚安", "准备睡觉"),
                               ("我在剪视频", "剪视频"), ("我在喝奶茶", "喝奶茶")):
            self.assertEqual(extract_owner_state_from_text(text)["activity"], activity)
        for text in ("今天真不错", "你在写代码吗", "他在打游戏", "我没在剪视频", "明天出门"):
            self.assertIsNone(extract_owner_state_from_text(text))
        self.assertFalse(extract_owner_state_from_text("去食堂")["is_home"])
        self.assertTrue(extract_owner_state_from_text("回到家了")["is_home"])

    def test_state_api(self):
        route = "owner/state"
        self.request(route, {"text": "困了"}, 409, identity=False)
        self.assertEqual(self.request(route)["source"], "default")
        state = self.request(route, dict(is_home=False, note="别忘带伞", activity="散步"))
        self.assertEqual(state["source"], "manual")
        self.assertEqual(OwnerObserverService(self.engine.storage).get_owner_state(), state)
        chat = self.request(route, {"text": "我在写代码"})
        self.assertFalse(chat["is_home"])
        self.assertEqual(chat["source"], "chat")
        self.assertEqual(chat, self.request("home/hub")["owner"])
        self.request(route, {"is_home": "false"}, 400)
        self.engine.update_panel_settings({"enable_owner_observation": False})
        self.assertIsNone(self.request(route, {"text": "我刚回家"}))
        self.assertEqual(self.request(route), chat)

    def test_live_interaction(self):
        now = datetime.fromisoformat("2026-12-19T19:00:00+08:00")
        storage = self.engine.storage
        block = PlanBlock("study", now.isoformat(), (now + timedelta(hours=4)).isoformat(),
                          "home", "小窝", True, "看书")
        storage.save_plan(DailyPlan("mang", now.date().isoformat(), "", [block]))
        with patch.object(storage, "_now", return_value=now.isoformat()):
            OwnerObserverService(storage).observe_chat_message("我在写代码")
        with patch("core.engine.now_in_tz", return_value=now):
            hub = self.server.phase2.home
            hub.sync_live_household(now)
            state = hub.get_home_hub()
            self.assertIn("陪着主人", state["members"]["mang"]["activity"])
            self.assertEqual(sum(e["event_type"] == "owner_interaction" for e in state["timeline"]), 1)
            with patch("core.home_service.crc32", return_value=0):
                hub.sync_live_household(now + timedelta(hours=3))
            self.assertEqual(sum(e["event_type"] == "owner_interaction" for e in hub.list_recent_events(10)), 1)

    def reference(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Photo sanitization requires Pillow")
        raw = io.BytesIO()
        Image.new("RGB", (3, 3)).save(raw, format="PNG")
        places = self.server.places
        pid = places.create_place(name="公园", poi_id="home")["id"]
        return pid, places.add_photo(pid, raw.getvalue())["id"]

    def test_vision(self):
        pid, photo = self.reference()
        callback = Mock(return_value="wooden benches, tall trees")
        cache = SceneCache(self.engine.storage, vision_fn=callback)
        result = cache.get_scene_prompt(pid, photo)
        self.assertIn("wooden benches", result["scene_prompt"])
        self.assertTrue(cache.get_scene_prompt(pid, photo)["cache_hit"])
        callback.assert_called_once()
        path, place = callback.call_args.args
        self.assertTrue(path.is_file())
        self.assertEqual(place["name"], "公园")
        for bucket, fn in (("rain", Mock(side_effect=RuntimeError)), ("snow", Mock(return_value=""))):
            prompt = cache.get_scene_prompt(pid, photo, bucket, vision_fn=fn)["scene_prompt"]
            self.assertIn("park", prompt)
            self.assertIn(bucket, prompt)

    def test_photo_api(self):
        route = "today/photo"
        self.request(route, {}, 409, identity=False)
        self.assertEqual(self.request(route, {})["render_status"], "policy_skipped")
        pid, photo = self.reference()
        def render(cid, date, block, *args, **kwargs):
            path = self.root / "daily_cache" / date / cid / "scene.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"character")
            return dict(render_status="rendered", reason="ok", path=path)
        with patch.object(self.engine.comfy, "ensure_block_image_result", side_effect=render):
            data = self.request(route, dict(place_id=pid, character_id="gpt", force=True))
            self.assertTrue(data["dual_mode"])
            self.assertEqual(data["real_place_photo_url"], f"/api/v2/places/{pid}/photos/{photo}")
            for key in ("character_photo_url", "real_place_photo_url"):
                with urlopen(f"http://127.0.0.1:{self.server.port}" + data[key], timeout=3) as resp:
                    self.assertTrue(resp.read())
            self.assertTrue(self.request(route, {})["dual_mode"])
            self.engine.update_panel_settings({"send_dual_real_place_photo": False})
            single = self.request(route, dict(place_id=pid))
            self.assertFalse(single["dual_mode"] or single["real_place_photo_url"])
