"""Owner identity checks shared by observation and the private chat tools."""

import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from tests.test_owner_observer_v2 import load_plugin


class OwnerPrivateEventTests(unittest.TestCase):
    def setUp(self):
        plugin = self.plugin = object.__new__(load_plugin())
        plugin.config = {"owner_user_ids": [" test-owner "], "character_id": "dafeiyu"}
        plugin.engine = None
        plugin.client = Mock()
        plugin.client.observe_owner_state.return_value = {"ok": True, "updated": True}
        plugin.gateway = Mock()
        plugin.gateway.get_state = AsyncMock(return_value={})
        plugin.gateway.tavern_action.return_value = {"invites": [], "cards": []}
        plugin.gateway.trpg_action.return_value = {"invites": [], "modules": []}
        self.event = Mock()
        self.event.get_platform_name.return_value = "aiocqhttp"
        self.event.get_message_str.return_value = "我在图书馆复习"
        self.event.get_sender_id.return_value = "test-owner"
        self.event.is_admin.return_value = False
        self.event.is_private_chat.return_value = True

    def observe_and_update(self):
        asyncio.run(self.plugin.inject_city_life_context(self.event, Mock()))
        return asyncio.run(self.plugin.city_life_update_owner_state(self.event, activity="学习"))

    def list_tools(self):
        return [asyncio.run(tool(self.event, "list")) for tool in (
            self.plugin.city_life_tavern_author, self.plugin.city_life_tavern_invite,
            self.plugin.city_life_trpg_author, self.plugin.city_life_trpg_invite,
        )]

    def test_configured_non_admin_private_chat(self):
        self.assertIn("已更新主人状态", self.observe_and_update())
        self.plugin.client.report_owner_message.assert_called_once_with(
            dict(is_home=False, location="图书馆", activity="复习", mood="专注"))
        self.plugin.client.observe_owner_state.assert_called_once_with(activity="学习")
        for reply in self.list_tools():
            self.assertIn("暂无", reply)
        self.assertEqual(self.plugin.gateway.tavern_action.call_count, 2)
        self.assertEqual(self.plugin.gateway.trpg_action.call_count, 2)

    def test_unlisted_private_chat_and_all_groups_are_denied(self):
        for private, admin, sender in ((True, False, "guest"), (False, False, "test-owner"),
                                       (False, True, "test-owner"), (False, True, "guest")):
            with self.subTest(private=private, admin=admin, sender=sender):
                self.event.is_private_chat.return_value = private
                self.event.is_admin.return_value = admin
                self.event.get_sender_id.return_value = sender
                for reply in [self.observe_and_update(), *self.list_tools()]:
                    self.assertIn("管理员私聊", reply)
        self.plugin.client.report_owner_message.assert_not_called()
        self.plugin.client.observe_owner_state.assert_not_called()
        self.plugin.gateway.tavern_action.assert_not_called()
        self.plugin.gateway.trpg_action.assert_not_called()

    def test_empty_or_invalid_list_requires_admin_even_on_desktop(self):
        schema = json.loads((Path(__file__).parents[1] / "_conf_schema.json").read_text("utf-8"))
        setting = schema["owner_user_ids"]
        self.assertEqual((setting["type"], setting["default"]), ("list", []))
        self.event.get_platform_name.return_value = "desktop"
        for value in ([], None, "test-owner", ["", None], ["test-owner-extra"]):
            self.plugin.config["owner_user_ids"] = value
            self.assertFalse(self.plugin._is_owner_private_event(self.event))
        self.plugin.config.clear()
        for reply in self.list_tools():
            self.assertIn("管理员私聊", reply)
        self.event.is_admin.return_value = True
        self.assertIn("已更新主人状态", self.observe_and_update())
        self.plugin.client.report_owner_message.assert_called_once()
        for reply in self.list_tools():
            self.assertIn("暂无", reply)

    def test_numeric_ids_and_disabled_observation(self):
        for configured, sender in (([42], "42"), (["42"], 42)):
            self.plugin.config["owner_user_ids"] = configured
            self.event.get_sender_id.return_value = sender
            self.assertTrue(self.plugin._is_owner_private_event(self.event))
        self.plugin.config["enable_owner_observation"] = False
        self.assertIn("已关闭", self.observe_and_update())
        self.plugin.client.report_owner_message.assert_not_called()
        self.plugin.client.observe_owner_state.assert_not_called()
