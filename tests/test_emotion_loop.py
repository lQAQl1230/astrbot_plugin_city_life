import io
import json
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import leisure_ai, starpost_board as board
from core.engine import CityLifeEngine, media_preferences


class EmotionLoop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = {}
        self.engine = SimpleNamespace(
            data_dir=tmp.name, _career_now=lambda _: datetime.now(),
            memory=Mock(), storage=Mock(), social_cid="mang",
            emotion_engine_url="http://example.invalid", emit_life_emotion=Mock())
        self.engine.storage.get_setting.return_value = self.state

    def test_hint(self):
        data = dict(ok=True, media_preferences=[{}, "非法", "自主阅读", "自主阅读", "观影", "音乐同听"])
        with patch("core.engine.urlopen", return_value=io.BytesIO(json.dumps(data).encode())):
            mood = CityLifeEngine._fetch_emotion_mood_hint(self.engine, "mang")
        self.assertEqual(mood["media_preferences"], ["自主阅读", "观影"])
        allowed = ["rest", "read"]
        self.assertIn("自主阅读", leisure_ai.preference_hint(mood, allowed))
        self.assertEqual(allowed, ["rest", "read"])
        self.assertFalse(leisure_ai.preference_hint(mood, ["rest"]))
        for bad in ("自主阅读", ["非法"], [], None):
            self.assertEqual(media_preferences(dict(media_preferences=bad)), [])
        self.assertFalse(media_preferences(dict(data, enabled=False)))
        with patch("core.engine.urlopen", side_effect=TimeoutError):
            self.assertFalse(media_preferences(CityLifeEngine._fetch_emotion_mood_hint(self.engine, "mang")))

    def test_permissions(self):
        now = datetime.now()
        for enabled, slot in [(False, {"key": "a"}), (True, None)]:
            state = dict(enabled=enabled, online=True)
            self.assertEqual(leisure_ai.options(self.engine, "mang", state, now, slot), [])

    def save(self):
        pid = board.create_post(self.engine, content="秘密正文")["post_id"]
        self.engine.emit_life_emotion.assert_not_called()
        for _ in range(2):
            self.assertTrue(board.save_post_to_memory(self.engine, pid, "mang")["saved_to_memory"])

    def test_explicit_only(self):
        self.save()
        note = "在星邮树洞收到主人分享的心事，认真记在了心里。"
        self.engine.emit_life_emotion.assert_called_once_with(
            "mang", "starpost", note, [dict(axis="valence", dir="up", tier="low")],
            memory_note=note, life_tag="starpost")

    def test_disabled_or_wrong_role(self):
        self.state["digital_echo"] = False
        self.save()
        self.state.clear()
        self.engine.social_cid = "gpt"
        self.save()
        self.engine.emit_life_emotion.assert_not_called()

    def test_offline(self):
        self.engine.emit_life_emotion.side_effect = TimeoutError
        self.save()
        self.engine.emit_life_emotion.assert_called_once()
