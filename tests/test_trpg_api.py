"""TRPG integration against the local HTTP server and SQLite."""
import asyncio
import json
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from core import pc_autonomy as pc
from core.client import EngineGateway
from core.engine import CityLifeEngine
from core.server import CityLifeHTTPServer


MODULE = dict(name="雨夜", acts=[dict(title=t, scene="查找足迹") for t in "甲乙丙"],
              clues=[dict(title="信", detail="没有署名")])


class TrpgAPI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = CityLifeEngine(tmp.name)
        server = CityLifeHTTPServer(self.engine, port=0)
        self.addCleanup(server.stop)
        server.start()
        self.httpd = server._httpd
        self.url = f"http://127.0.0.1:{server.port}"
        self.client = EngineGateway(remote_url=self.url)

    def post(self, action, **fields):
        return self.client.trpg_action(dict(action=action, **fields))

    def snapshot(self, cid=""):
        return self.client._http_get("/trpg", {"character_id": cid})

    def test_iframe(self):
        for method in ("OPTIONS", "POST", "GET"):
            body = b'{"action":"update_settings","daily_limit":3}' if method == "POST" else None
            req = Request(self.url + "/trpg", body, {"Origin": "null", "Content-Type": "application/json"},
                          method=method)
            with urlopen(req, timeout=3) as response:
                self.assertEqual(response.headers["Access-Control-Allow-Origin"], "*")
                self.assertEqual(response.headers["Cross-Origin-Resource-Policy"], "cross-origin")
                if method == "GET":
                    data = json.load(response)
                    self.assertEqual(data["settings"]["daily_limit"], 3)
                    self.assertEqual(len(data["presets"]), 5)
                    self.assertEqual(data["presets"]["hajimi"]["coc"]["luck"], 90)

    def test_origin_host_and_peer(self):
        accept = self.httpd.get_request

        def remote():
            sock, (_, port) = accept()
            return sock, ("192.0.2.1", port)

        for body in (None, b'{"action":"update_settings","daily_limit":0}'):
            for headers in ({"Origin": "https://example.org"}, {"Host": "example.org"}, {"Origin": "null"}):
                peer = remote if headers.get("Origin") == "null" else accept
                with patch.object(self.httpd, "get_request", peer), self.assertRaises(HTTPError) as err:
                    urlopen(Request(self.url + "/trpg", body, headers), timeout=3)
                self.assertEqual(err.exception.code, 403)
                self.assertIsNone(err.exception.headers.get("Access-Control-Allow-Origin"))
        self.assertEqual(self.snapshot()["settings"]["daily_limit"], 2)

    def test_oneshot_and_leisure_model(self):
        sid = self.post("create_session", participants=["owner", "mang"], module_id="power_outage",
                        max_rounds=4)["session"]["session_id"]
        self.post("player_action", session_id=sid, player_id="owner", text="点灯")
        self.post("run_pet_turn", session_id=sid, character_id="mang")
        self.engine.leisure_ai_ids = {"mang"}
        self.engine.cloud_models = Mock()
        self.engine.cloud_models.sync.side_effect = ["翻开日记", "有脚步声", TimeoutError(), "骰点成功"]
        for _ in range(2):
            s = self.post("run_pet_turn", session_id=sid, cid="mang")["session"]
        self.assertEqual(s["report"]["audit_count"], 4)
        self.assertEqual(s["audit_log"][2]["excerpt"], "翻开日记")
        self.assertNotIn("骰点成功", str(s))
        self.assertEqual(self.snapshot("mang")["sessions"], [s])
        self.assertTrue(self.post("delete_session", session_id=sid)["deleted"])
        self.assertFalse(self.snapshot()["sessions"])

    def test_only_kp_can_override_scene(self):
        for mid, key, override in (("starfall_ruins", "dc", 1), ("power_outage", "mod", 100)):
            s = self.post("create_session", participants=["gpt"], module_id=mid, kp_mode="owner")["session"]
            fields = dict(session_id=s["session_id"], player_id="gpt", text="调查", dc_or_mod=override)
            expected = s["module"]["acts"][0]["dc_or_mod"]
            self.assertNotEqual(expected, override)
            check = self.post("player_action", **fields)["session"]["audit_log"][-1]
            self.assertEqual(check[key], expected)
            check = self.post("kp_narrate", **fields)["session"]["audit_log"][-1]
            self.assertEqual(check[key], override)

    def test_campaign_controls(self):
        s = self.post("create_session", participants=["mang"], module_id="power_outage",
                      campaign_mode="campaign")["session"]
        self.assertFalse(s["paused"] or s["autonomous"])
        sid = s["session_id"]
        for changes in (dict(autonomous=True), dict(paused=True)):
            self.post("set_campaign_controls", session_id=sid, **changes)
        with self.assertRaises(HTTPError):
            self.post("set_campaign_controls", session_id=sid, paused="false")
        saved = self.snapshot()["sessions"][0]
        self.assertTrue(saved["paused"] and saved["autonomous"])

    def test_campaign_kp_and_order(self):
        sid = self.post("create_session", participants=["gpt"], module_id="starfall_ruins",
                        campaign_mode="campaign", kp_mode="owner")["session"]["session_id"]
        self.post("create_session", participants=["mang"], module_id="power_outage")
        with self.assertRaises(HTTPError):
            self.post("kp_narrate", session_id=sid, kp_id="gpt", text="越权")
        s = self.post("kp_narrate", session_id=sid, text="检查石门", player_id="gpt",
                      skill="wis", dc_or_mod=12, advance_act=True)["session"]
        self.assertEqual(len(s["audit_log"]), 1)
        s = self.post("advance_chapter", session_id=sid, title="石门")["session"]
        self.assertEqual(s["chapter"], 2)
        self.assertEqual(self.snapshot()["sessions"][0], s)
        self.assertEqual(self.snapshot("owner")["sessions"], [s])
        self.assertFalse(self.snapshot("hajimi")["sessions"])
        self.assertEqual(self.post("finish_session", session_id=sid)["session"]["report"]["chapters"], 2)

    def test_module_exchange(self):
        mid = self.post("create_module", module=MODULE)["module"]["module_id"]
        raw = self.post("export_module_json", module_id=mid)["raw_json"]
        imported = self.post("import_module_json", raw_json=raw)["module"]
        self.assertEqual(imported["source"], "imported")
        self.assertNotEqual(mid, imported["module_id"])
        self.assertTrue(self.post("delete_module", module_id=mid)["deleted"])

    def test_author_identity(self):
        m = self.post("author_pet_module", character_id="gpt", author_id="gpt", module=MODULE)["module"]
        for fields in (dict(author_id="mang"), dict(character_id="owner"), dict(character_id="unknown"),
                       dict(character_id="unknown", author_id="unknown"),
                       dict(character_id="gpt", author_name="芒"),
                       dict(character_id="gpt", author_id="mang"), dict(character_id="mang", module_id=m["module_id"]),
                       dict(character_id="gpt", module=dict(MODULE, author_id="mang"))):
            with self.assertRaises(HTTPError) as err:
                self.post("author_pet_module", **{"module": MODULE, **fields})
            self.assertEqual(err.exception.code, 400)
        self.assertEqual(self.snapshot()["modules"][-1], m)

    def test_late_host(self):
        inv = self.post("create_invite", from_id="owner", to_ids=["mang", "gpt"], module_id="after_closing",
                        kp_mode="pet", kp_id="gpt", campaign_mode="campaign")["invite"]
        for cid in ("mang", "gpt"):
            s = self.post("respond_invite", invite_id=inv["invite_id"], responder_id=cid, accept=True)["session"]
            self.assertEqual(s["kp_id"], "gpt")
            self.assertEqual(s["campaign_mode"], "campaign")
            self.assertNotIn("gpt", s["sheets"])
            self.assertNotIn("gpt", s["participants"])

    def test_pc_switches_auto_and_quota(self):
        db = self.engine.storage
        db.set_setting("digital:v1:mang", {"enabled": True})
        with patch.object(self.engine, "is_character_sleeping", return_value=False):
            with db._connect() as conn:
                pc.update_settings(conn, "mang", **dict.fromkeys(pc.FLAGS, False))
            self.assertFalse(pc.run_now(self.engine, "mang", "trpg")["acted"])
            with db._connect() as conn:
                pc.update_settings(conn, "mang", trpg_auto=True)
            self.post("update_settings", trpg_auto=False)
            self.assertFalse(pc.run_now(self.engine, "mang")["acted"])
            self.post("update_settings", trpg_auto=True, daily_limit=2)
            result = pc.run_now(self.engine, "mang")
            self.assertEqual(result["kind"], "trpg")
            self.assertEqual(result["session"]["status"], "finished")
            self.assertTrue(pc.run_now(self.engine, "mang", "trpg")["acted"])
            self.assertFalse(pc.run_now(self.engine, "mang", "trpg")["acted"])
            self.assertEqual(self.snapshot()["daily_counts"], {"mang": 2})

    def test_tools_local_and_remote(self):
        from tests.test_owner_observer_v2 import load_plugin

        plugin = object.__new__(load_plugin())
        plugin.config = {"character_id": "hajimi"}
        event = Mock()
        event.get_platform_name.return_value = "aiocqhttp"
        event.is_admin.return_value = True
        event.is_private_chat.return_value = False

        def author(action, **kwargs):
            return asyncio.run(plugin.city_life_trpg_author(event, action, **kwargs))

        def invite(action, **kwargs):
            return asyncio.run(plugin.city_life_trpg_invite(event, action, **kwargs))

        self.assertIn("管理员私聊", author("list"))
        self.assertIn("管理员私聊", invite("invite"))
        event.is_private_chat.return_value = True
        for plugin.gateway in (self.client, EngineGateway(engine=self.engine)):
            reply = author("create", module_json=json.dumps(dict(MODULE, recommended_mode="campaign")))
            m = self.snapshot()["modules"][4]
            mid = m["module_id"]
            self.assertIn(mid, reply)
            self.assertEqual(m["author_id"], "hajimi")
            self.assertIn(mid, author("list"))
            self.assertIn("更新", author("update", module_id=mid, module_json='{"name":"夜雨"}'))
            self.assertIn("未完成", author("update", module_id=mid, module_json='{"author_id":"gpt"}'))
            self.assertIn("发出", invite("invite", module_id=mid, invite_targets="owner,mang",
                                        campaign_mode="campaign", kp_mode="pet"))
            inv = self.snapshot("owner")["invites"][0]
            self.assertEqual(inv["kp_id"], "hajimi")
            plugin.config["character_id"] = "mang"
            self.assertNotIn(mid, author("list"))
            self.assertIn(inv["invite_id"], invite("list"))
            self.assertIn("接受", invite("accept", invite_id=inv["invite_id"]))
            self.assertEqual(self.snapshot("mang")["sessions"][0]["module"]["name"], "夜雨")
            plugin.config["character_id"] = "hajimi"
