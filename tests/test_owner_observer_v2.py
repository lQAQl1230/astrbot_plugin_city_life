import asyncio
import importlib.util
import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import core
from core.client import EngineGateway
from core.owner_observer import OwnerObserverService, extract_owner_state_from_text
from tests import test_phase3


class ExtractionTests(unittest.TestCase):
    def test_spoken_activities(self):
        for activity, phrases in {
            "吃饭": ["去吃个饭", "吃午饭", "我正在吃晚饭呢"],
            "打游戏": ["刚打完一把游戏", "在开黑"],
            "准备睡觉": ["准备去洗漱睡觉了"],
            "休息": ["今天好累啊想休息"],
            "起床": ["刚起床"],
            "听歌": ["在听歌"],
            "刷视频": ["在刷B站", "刷短视频"],
            "看电影": ["在看电影"],
            "学习": ["在学习"],
            "忙碌": ["在忙"],
            "外出": ["准备出门"],
            "洗澡": ["我去洗澡啦"],
            "开会": ["我在公司开会"],
        }.items():
            for text in phrases:
                with self.subTest(text=text):
                    self.assertEqual(extract_owner_state_from_text(text)["activity"], activity)

    def test_locations(self):
        for text, expected in (("到学校了", "学校"), ("在教室", "教室"),
                               ("在图书馆复习", "图书馆"), ("在公司", "公司")):
            state = extract_owner_state_from_text(text)
            self.assertEqual(state["location"], expected)
            self.assertFalse(state["is_home"])

    def test_unrelated(self):
        for text in ("你在忙，去吃饭", "他在学习", "她在开会", "如果有空，去吃个饭",
                     "昨天，刚起床", "明天出门", "听说，在学习", "刚才有人说，去吃饭",
                     "桌宠正在写代码", "这个角色，准备出门", "澜，去吃饭", "我没在工作", "在忙吗",
                     "刚起床，吃饭？", "准备出门?", "我在研究看电影和打游戏对学习的影响",
                     "在公司制度中写代码是一个例子", "我在学习如何教别人写代码"):
            with self.subTest(text=text):
                self.assertIsNone(extract_owner_state_from_text(text))


def load_plugin():
    """Load the real adapter with AstrBot registration disabled."""
    modules = {name: MagicMock() for name in (
        "astrbot", "astrbot.api", "astrbot.api.event", "astrbot.api.event.filter",
        "astrbot.api.message_components", "astrbot.api.provider", "astrbot.api.star",
    )}
    modules["astrbot.api.star"].Star = object
    modules["astrbot.api.star"].register.return_value = lambda cls: cls
    modules["astrbot.api.event"].filter.llm_tool.return_value = lambda fn: fn
    modules["astrbot.api.event"].filter.on_llm_request.return_value = lambda fn: fn
    modules["astrbot.api.event"].filter.event_message_type.return_value = lambda fn: fn
    modules["astrbot.api.event"].filter.on_decorating_result.return_value = lambda fn: fn
    modules["tests.core"] = core
    modules.update({"tests." + name: module for name, module in sys.modules.items()
                    if name.startswith("core.")})
    spec = importlib.util.spec_from_file_location("tests.city_main", Path(__file__).parents[1] / "main.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module.CityLifePlugin


class OwnerTests(unittest.TestCase):
    setUp = test_phase3.Phase3Tests.setUp

    def tool_plugin(self, remote):
        plugin = object.__new__(load_plugin())
        plugin.config = {}
        plugin.engine = None if remote else self.engine
        plugin.client = EngineGateway(remote_url=f"http://127.0.0.1:{self.server.port}")
        event = Mock()
        event.is_private_chat.return_value = event.is_admin.return_value = True
        return plugin, event

    def test_tool_guards(self):
        for remote in (False, True):
            plugin, event = self.tool_plugin(remote)
            with patch.object(plugin, "_observe_private_message") as local, \
                    patch.object(plugin.client, "observe_owner_state") as send:
                for private, admin, enabled, fields in (
                    (False, True, True, {"activity": "学习"}),
                    (True, False, True, {"activity": "学习"}),
                    (True, True, False, {"activity": "学习"}),
                    (True, True, True, {}),
                    (True, True, True, {"location": " ", "mood": "  "}),
                    (True, True, True, {"is_home": 0}),
                    (True, True, True, {"activity": []}),
                ):
                    event.is_private_chat.return_value = private
                    event.is_admin.return_value = admin
                    plugin.config["enable_owner_observation"] = enabled
                    reply = asyncio.run(plugin.city_life_update_owner_state(event, **fields))
                    self.assertTrue(reply and "已更新" not in reply)
                local.assert_not_called()
                send.assert_not_called()

    def test_tool_local_and_http(self):
        storage = self.engine.storage
        observer = OwnerObserverService(storage)
        for remote in (False, True):
            plugin, event = self.tool_plugin(remote)
            def update(**kwargs):
                return asyncio.run(plugin.city_life_update_owner_state(event, **kwargs))
            with patch.object(storage, "_now", return_value="2026-12-20T22:00:00+08:00"):
                self.assertIn("位置=图书馆", update(is_home=False, location=" 图书馆 ",
                                               activity=" 学习 ", mood=" 专注 "))
                state = observer.get_owner_state()
                self.assertEqual(state, dict(state, is_home=False, location="图书馆",
                                             activity="学习", mood="专注", source="chat"))
                self.assertIn("已更新", update(is_home=False, location=" "))
                self.assertEqual(observer.get_owner_state(), state)
            with patch.object(storage, "_now", return_value="2026-12-21T01:00:01+08:00"):
                self.assertIn("已更新", update(activity="写代码"))
                state = observer.get_owner_state()
                self.assertEqual(state, dict(state, is_home=True, location="家", activity="写代码", mood=""))
                self.assertIn("已更新", update(location="地"*21, activity="事"*25, mood="喜"*13))
                state = observer.get_owner_state()
                self.assertEqual(state, dict(state, location="地"*20, activity="事"*24, mood="喜"*12))

    def test_tool_disabled_panel_and_timeout(self):
        self.engine.update_panel_settings({"enable_owner_observation": False})
        for remote in (False, True):
            plugin, event = self.tool_plugin(remote)
            reply = asyncio.run(plugin.city_life_update_owner_state(event, is_home=False))
            self.assertIn("未更新", reply)
            self.assertTrue(OwnerObserverService(self.engine.storage).get_owner_state()["is_home"])
        with patch.object(plugin.client, "_http_post", side_effect=TimeoutError) as send:
            reply = asyncio.run(plugin.city_life_update_owner_state(event, is_home=False))
            self.assertIn("无法确认", reply)
            send.assert_called_once_with("/owner_state/observe", {"is_home": False}, timeout=3)

    def test_read_only_fallback(self):
        storage = self.engine.storage
        observer = OwnerObserverService(storage)
        for start, hours, expected in (("09:00", 6, "空闲"), ("22:00", 3, "休息")):
            stamp = "2026-12-20T" + start + ":00+08:00"
            with patch.object(storage, "_now", return_value=stamp):
                original = observer.observe_chat_message("我在公司写代码")
            boundary = datetime.fromisoformat(stamp) + timedelta(hours=hours)
            self.assertEqual(observer.get_owner_state(now=boundary), original)
            with patch.object(storage, "_now", return_value=(boundary + timedelta(seconds=1)).isoformat()):
                state = observer.get_owner_state()
            self.assertEqual(state, dict(original, is_home=True, location="家", activity=expected,
                                         mood="平静", stale=True, last_updated_at=stamp))
            self.assertEqual(observer.get_owner_state(now=boundary), original)
            self.assertTrue(observer.get_owner_state(1, now=boundary)["stale"])

    def test_partial_update_after_expiry(self):
        storage = self.engine.storage
        observer = OwnerObserverService(storage)
        for start, hours in (("22:00", 3), ("09:00", 6)):
            stamp = "2026-12-20T" + start + ":00+08:00"
            with patch.object(storage, "_now", return_value=stamp):
                observer.update_owner_state(is_home=False, location="公司", note="旧备注",
                                            activity="开会", mood="疲惫")
            now = datetime.fromisoformat(stamp) + timedelta(hours=hours, seconds=1)
            with patch.object(storage, "_now", return_value=now.isoformat()):
                observer.observe_chat_message("我在写代码")
                self.assertEqual(observer.get_owner_state(), dict(
                    is_home=True, location="家", note="", activity="写代码", mood="专注",
                    source="chat", updated_at=now.isoformat()))

    def test_structured_observe(self):
        client = EngineGateway(remote_url=f"http://127.0.0.1:{self.server.port}")
        def post(data):
            return client._http_post("/owner_state/observe", data)
        fields = dict(is_home=False, location="公司", activity="开会", mood="专注")
        result = post(fields)
        self.assertEqual(result, {"ok": True, "updated": True})
        state = OwnerObserverService(self.engine.storage).get_owner_state()
        self.assertEqual(state, dict(state, **fields, source="chat"))
        for invalid in ({}, {"note": "隐私"}, dict(fields, source="manual"),
                        dict(fields, text="我回家了"), {"is_home": 1}, {"location": []},
                        {"activity": False}, {"mood": None}, {"text": "字" * 301},
                        {"location": "地"*21}, {"activity": "事"*25}, {"mood": "喜"*13}):
            with self.subTest(invalid=invalid), self.assertRaises(HTTPError) as error:
                post(invalid)
            self.assertEqual(error.exception.code, 400)
            error.exception.close()
        self.assertEqual(post({"text": "字" * 300}), dict(result, updated=False))

    def test_http_observe(self):
        client = EngineGateway(remote_url=f"http://127.0.0.1:{self.server.port}")
        def post(text):
            return client._http_post("/owner_state/observe", {"text": text})
        result = post("我在图书馆写作业")
        self.assertEqual(result, {"ok": True, "updated": True})
        state = OwnerObserverService(self.engine.storage).get_owner_state()
        self.assertEqual(state["activity"], "写作业")
        self.assertEqual(state["source"], "chat")
        self.assertEqual(post("你睡了吗"), dict(result, updated=False))
        with self.assertRaises(HTTPError) as error:
            post(42)
        self.assertEqual(error.exception.code, 400)
        error.exception.close()

    def test_observe_disabled(self):
        observer = OwnerObserverService(self.engine.storage)
        before = observer.update_owner_state(is_home=False, location="公司")
        self.engine.update_panel_settings({"enable_owner_observation": False})
        client = EngineGateway(remote_url=f"http://127.0.0.1:{self.server.port}")
        with self.assertRaises(HTTPError) as error:
            client._http_post("/owner_state/observe", {"is_home": True}, timeout=3)
        with error.exception as response:
            self.assertEqual(response.code, 403)
            self.assertEqual(json.load(response), {"ok": False, "updated": False,
                                                   "error": "owner_observation_disabled"})
        self.assertEqual(observer.get_owner_state(), before)

    def test_observe_cross_origin(self):
        observer = OwnerObserverService(self.engine.storage)
        before = observer.update_owner_state(is_home=False, location="公司")
        url = f"http://127.0.0.1:{self.server.port}/owner_state/observe"
        for origin in ("https://evil.example", "http://localhost.evil.example", "null"):
            req = Request(url, data=b'{"is_home":true}',
                          headers={"Origin": origin, "Content-Type": "application/json"})
            with self.subTest(origin=origin), self.assertRaises(HTTPError) as error:
                urlopen(req, timeout=3).close()
            with error.exception as response:
                self.assertEqual(response.code, 403)
                self.assertNotIn("Access-Control-Allow-Origin", response.headers)
                self.assertEqual(json.load(response), {"ok": False, "updated": False, "error": "forbidden"})
            self.assertEqual(observer.get_owner_state(), before)

    def test_remote_report(self):
        client = EngineGateway(remote_url=f"http://127.0.0.1:{self.server.port}")
        async def report():
            client.report_owner_message("刚起床，其他私人内容")
            await asyncio.gather(*client._reports)
        asyncio.run(report())
        self.assertEqual(OwnerObserverService(self.engine.storage).get_owner_state()["activity"], "起床")
        with patch.object(client, "_http_post", side_effect=TimeoutError) as send:
            asyncio.run(report())
            send.assert_called_once_with("/owner_state/observe", {"activity": "起床", "mood": "平静"}, timeout=3)
