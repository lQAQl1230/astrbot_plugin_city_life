"""Integration & security tests for cohesive 5.9 Idle Co-use inside astrbot_plugin_city_life."""

from __future__ import annotations

from pathlib import Path
import unittest

from core import digital_echo, idle_couse_lab, tool_policy
from core.api import routes
from core.desktop_couse.ai_decider import (
    build_decision_prompt,
    parse_ai_decision,
    sanitize_controls_for_ai,
)
from core.desktop_couse.win_dpi import Rect


class IdleCousePluginTests(unittest.TestCase):
    def test_zero_hardcoded_user_paths_in_plugin_couse_modules(self):
        plugin_root = Path(__file__).resolve().parent.parent
        files = [plugin_root / "core" / "idle_couse_lab.py"] + list(
            (plugin_root / "core" / "desktop_couse").glob("*.py")
        )
        for path in files:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("C:\\Users\\666", text, f"Hardcoded user path in {path.name}")
            self.assertNotIn("city_life_59_lab", text, f"Hardcoded scratch lab path in {path.name}")

    def test_routes_and_tool_zero_leakage(self):
        for method, path in (
            ("GET", "/api/v2/presence/couse/state"),
            ("POST", "/api/v2/presence/couse/action"),
            ("POST", "/api/v2/presence/couse/decide"),
            ("POST", "/api/v2/presence/couse/complete"),
        ):
            self.assertIn((method, path), routes.ROUTES)
        leaked = [
            t for t in tool_policy.ALL_TOOLS
            if any(k in t.lower() for k in ("desktop", "mouse", "keyboard", "couse", "skydive", "click"))
        ]
        self.assertEqual(leaked, [])

    def test_digital_echo_includes_idle_couse(self):
        self.assertIn("idle_couse", digital_echo.EVENTS)
        self.assertTrue(digital_echo.eligible({"enabled": True, "digital_echo": True}, "idle_couse"))
        self.assertFalse(digital_echo.eligible({"enabled": False, "digital_echo": True}, "idle_couse"))

    def test_ai_decider_sanitizes_and_validates_proposals(self):
        raw_controls = [
            {"type": "Button", "name": "挥爪打招呼", "x": 100, "y": 200},
            {"type": "Button", "name": "清空删除所有数据", "x": 300, "y": 200},
            {"type": "Edit", "name": "输入密码", "x": 400, "y": 200},
        ]
        safe = sanitize_controls_for_ai(raw_controls)
        self.assertEqual(len(safe), 1)
        self.assertEqual(safe[0]["name"], "挥爪打招呼")
        self.assertNotIn("x", safe[0])

        prompt = build_decision_prompt(
            pet_id="hajimi", target_kind="edge", step_index=0, max_steps=5,
            controls=raw_controls, history=[],
        )
        self.assertNotIn("密码", prompt)

        rect = Rect(0, 0, 900, 700)
        # Valid click
        d1 = parse_ai_decision('{"op":"click","control_index":0,"note":"挥爪"}', controls_count=2, target_kind="edge", window_rect=rect)
        self.assertIsNotNone(d1)
        self.assertEqual((d1.op, d1.control_index), ("click", 0))
        # Out-of-range control index rejected
        self.assertIsNone(parse_ai_decision('{"op":"click","control_index":9}', controls_count=2, target_kind="edge", window_rect=rect))
        # Canvas click forbidden on non-paint target
        self.assertIsNone(parse_ai_decision('{"op":"canvas_click","rx":0.5,"ry":0.5}', controls_count=2, target_kind="edge", window_rect=rect))
        # Canvas click allowed in safe band on paint target
        d2 = parse_ai_decision('{"op":"canvas_click","rx":0.5,"ry":0.6,"note":"盖爪"}', controls_count=2, target_kind="paint", window_rect=rect)
        self.assertIsNotNone(d2)
        self.assertEqual(d2.op, "canvas_click")
        # Type forbidden on non-notepad or with forbidden keyword
        self.assertIsNone(parse_ai_decision('{"op":"type_sandbox","text":"hello"}', controls_count=2, target_kind="edge"))
        self.assertIsNone(parse_ai_decision('{"op":"type_sandbox","text":"我的密码是123"}', controls_count=2, target_kind="notepad"))
        d3 = parse_ai_decision('{"op":"finish","note":"玩开心了"}', controls_count=2, target_kind="paint")
        self.assertIsNotNone(d3)
        self.assertEqual(d3.op, "finish")

    def test_internal_decide_and_complete_require_valid_session_token(self):
        with self.assertRaises(PermissionError):
            idle_couse_lab.decide(None, "wrong-token", {})
        with self.assertRaises(PermissionError):
            idle_couse_lab.complete(None, "", {})


if __name__ == "__main__":
    unittest.main()
