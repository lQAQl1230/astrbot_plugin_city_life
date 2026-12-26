"""Mini Tavern HTTP bridge and idle PC integration with real SQLite storage."""
import asyncio
import base64
import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from core import pc_autonomy as pc, tavern
from core.client import EngineGateway
from core.engine import CityLifeEngine
from core.models import CharacterProfile
from core.server import CityLifeHTTPServer
from tests.test_tavern import CARD, png


class TavernAPI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = CityLifeEngine(tmp.name)
        self.db = self.engine.storage
        server = CityLifeHTTPServer(self.engine, port=0)
        self.addCleanup(server.stop)
        server.start()
        self.httpd = server._httpd
        self.url = f"http://127.0.0.1:{server.port}"
        self.client = EngineGateway(remote_url=self.url)

    def post(self, action, **fields):
        result = self.client.tavern_action(dict(action=action, **fields))
        self.assertTrue(result["ok"])
        return result

    def snapshot(self, cid=""):
        return self.client._http_get("/tavern", {"character_id": cid})

    def test_get_and_list_project_expiry_on_read_only_sqlite(self):
        with patch.object(tavern, "_now", return_value="2001-01-01T12:00:00+08:00"):
            invite = tavern.create_invite(self.db, "owner", ["dafeiyu"], CARD)

        @contextmanager
        def read_only(immediate=False):
            self.assertFalse(immediate)
            conn = sqlite3.connect(self.db.db_path.as_uri() + "?mode=ro", uri=True)
            try:
                yield conn
                self.assertEqual(conn.total_changes, 0)
            finally:
                conn.close()

        with patch.object(self.db, "_connect", read_only):
            self.assertEqual(self.snapshot("dafeiyu")["invites"][0]["responses"]["dafeiyu"], "expired")
            self.assertEqual(self.post("list_invites", character_id="dafeiyu")["invites"][0]["status"], "expired")
            self.assertEqual(self.post("list_invites", character_id="dafeiyu", pending_only=True)["invites"], [])
        with self.db._connect() as conn:
            self.assertEqual(tavern._read(conn, "invites", []), [invite])
        tavern.create_invite(self.db, "owner", ["mang"], CARD)
        with self.db._connect() as conn:
            self.assertEqual(tavern._read(conn, "invites", [])[1]["status"], "expired")

    def test_pet_writes_require_explicit_matching_character(self):
        c = self.post("create_pet_card", character_id="mang", name="秋信")["card"]
        self.assertEqual(c["author_id"], "mang")
        for action in ("create_pet_card", "update_pet_card"):
            for identity in ({"author_id": "mang"}, {"character_id": "", "author_id": ""},
                             {"character_id": "owner"}, {"character_id": "unknown"},
                             {"character_id": "mang", "author_id": "gpt"}):
                body = dict(action=action, name="伪造", **identity)
                if action == "update_pet_card":
                    body["card_id"] = c["card_id"]
                with self.subTest(body=body), self.assertRaises(HTTPError) as err:
                    self.client._http_post("/tavern", body)
                self.assertEqual(err.exception.code, 400)
        self.assertEqual(self.snapshot()["cards"][5:], [c])

    def test_owner_routes_protect_pet_and_builtin_cards(self):
        c = self.post("create_pet_card", character_id="mang", name="秋信")["card"]
        key = c["card_id"]
        builtin = self.snapshot()["cards"][0]["card_id"]
        for action, target, fields in (
                ("update_card", key, {}), ("update_card", key, {"character_id": "gpt"}),
                ("update_card", key, {"character_id": "owner", "source": "custom"}),
                ("delete_card", key, {"character_id": "gpt"}),
                ("update_card", builtin, {}), ("delete_card", builtin, {})):
            with self.subTest(action=action, fields=fields), self.assertRaises(HTTPError) as err:
                self.post(action, card_id=target, name="篡改", **fields)
            self.assertEqual(err.exception.code, 400)
        self.assertEqual(self.snapshot()["cards"][-1], c)
        self.assertTrue(self.post("delete_card", card_id=key)["deleted"])

    def test_panel_with_selected_pet_can_only_delete_original(self):
        key = self.post("create_pet_card", character_id="mang", name="秋信")["card"]["card_id"]

        def panel(action, **fields):
            body = dict(action=action, character_id="gpt", card_id=key, **fields)
            req = Request(self.url + "/tavern", data=json.dumps(body).encode(), headers={
                "Content-Type": "application/json", "Origin": "null",
                "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"})
            with urlopen(req, timeout=3) as response:
                return json.load(response)

        with self.assertRaises(HTTPError) as err:
            panel("update_card", name="篡改")
        self.assertEqual(err.exception.code, 400)
        with self.assertRaises(HTTPError) as err:
            panel("delete_card", author_id="gpt")
        self.assertEqual(err.exception.code, 400)
        self.assertTrue(panel("delete_card")["deleted"])

    def test_pet_api_rejects_spoofing_and_invalid_fields(self):
        c = self.post("create_pet_card", author_id="mang", name="秋信")["card"]
        for fields in (dict(author_id="owner"), dict(author_id="unknown"), dict(author_id="gpt"),
                       dict(author_id="mang", character_id="gpt"), dict(author_id="mang", source="custom")):
            with self.assertRaises(HTTPError) as err:
                self.post("update_pet_card", card_id=c["card_id"], name="伪造", **fields)
            self.assertEqual(err.exception.code, 400)
        with self.assertRaises(HTTPError):
            self.post("create_pet_card", author_id="gpt", card=dict(name="卡", author_name="假名"))
        with self.assertRaises(HTTPError):
            self.post("delete_card", author_id="gpt", card_id=c["card_id"])
        self.assertEqual(self.snapshot()["cards"][-1], c)

    def test_pet_author_tool_local_remote(self):
        from tests.test_owner_observer_v2 import load_plugin

        plugin = object.__new__(load_plugin())
        plugin.config = {"character_id": "hajimi"}
        plugin.gateway = self.client
        event = Mock()
        event.get_platform_name.return_value = "aiocqhttp"

        def tool(action, **kwargs):
            return asyncio.run(plugin.city_life_tavern_author(event, action, **kwargs))

        for private, admin in ((True, False), (False, True), (False, False)):
            event.is_private_chat.return_value = private
            event.is_admin.return_value = admin
            self.assertIn("管理员私聊", tool("create", name="拒绝"))
        self.assertEqual(len(self.snapshot()["cards"]), 5)
        event.is_private_chat.return_value = event.is_admin.return_value = True
        reply = tool("create", name="猫岛", tags="冒险，航海;猫", invite_targets="dafeiyu,gpt")
        c = self.snapshot()["cards"][-1]
        key = c["card_id"]
        self.assertIn(key, reply)
        self.assertIn("发出邀请", reply)
        self.assertEqual(c["tags"], ["冒险", "航海", "猫"])
        invite = self.snapshot()["invites"][0]
        self.assertEqual((invite["card_id"], invite["to_ids"]), (key, ["dafeiyu", "gpt"]))
        self.assertIn(key, tool("list"))
        self.assertIn("更新", tool("update", card_id=key, persona="船长"))
        plugin.gateway = EngineGateway(engine=self.engine)
        event.get_platform_name.return_value = "desktop"
        event.is_admin.return_value = False
        self.assertIn("管理员私聊", tool("update", card_id=key, name="拒绝"))
        event.is_admin.return_value = True
        self.assertIn("发出邀请", tool("update", card_id=key, name="猫湾", invite_targets="owner"))
        self.assertIn("猫湾", tool("list"))
        self.assertEqual(self.snapshot()["cards"][-1]["persona"], "船长")
        self.assertEqual(self.snapshot("owner")["invites"][0]["card_id"], key)
        plugin.config["character_id"] = "gpt"
        self.assertNotIn(key, tool("list"))
        self.assertIn("未完成", tool("update", card_id=key, name="改名", invite_targets="owner"))
        self.assertEqual(len(self.snapshot()["invites"]), 2)

    def test_pc_author_invites_roommates(self):
        for cid in ("hajimi", "mang", "gpt"):
            self.db.save_profile(CharacterProfile(character_id=cid, display_name=cid, persona_summary="安静"))
            self.db.set_setting(f"digital:v1:{cid}", {"enabled": True, "online": True})
        with patch.object(pc, "_pick_idx", return_value=1), patch.object(
                self.engine, "is_character_sleeping", return_value=False):
            result = pc.run_now(self.engine, "hajimi", "tavern")
        self.assertEqual(result["sub"], "author")
        invite = self.snapshot()["invites"][0]
        self.assertEqual(set(invite["to_ids"]), {"gpt", "mang"})
        self.assertEqual(invite["from_id"], "hajimi")
        self.assertEqual(invite["card_id"], self.snapshot()["cards"][-1]["card_id"])

    def test_pc_accepts_roommate_original_before_random_actions(self):
        for cid, name in (("hajimi", "哈基米"), ("dafeiyu", "澜")):
            self.db.save_profile(CharacterProfile(character_id=cid, display_name=name, persona_summary="安静"))
            self.db.set_setting(f"digital:v1:{cid}", {"enabled": True})
        self.post("update_settings", daily_limit=1)
        with patch.object(self.engine, "is_character_sleeping", return_value=False):
            with patch.object(pc, "_pick_idx", side_effect=lambda seed, n: n - 1 if n != 5 else 1):
                created = pc.run_now(self.engine, "hajimi", "tavern")
            self.assertEqual(created["sub"], "author")
            self.assertEqual(created["invite"]["to_ids"], ["dafeiyu"])
            with patch.object(pc, "_pick_idx", side_effect=AssertionError("应约优先")):
                joined = pc.run_now(self.engine, "dafeiyu", "tavern")
        self.assertEqual(joined["invite"]["invite_id"], created["invite"]["invite_id"])
        self.assertEqual(joined["invite"]["responses"]["dafeiyu"], "accepted")
        state = self.snapshot()
        session, = state["sessions"]
        self.assertEqual(session["participants"], ["hajimi", "dafeiyu"])
        self.assertEqual(session["card_id"], created["card"]["card_id"])
        self.assertEqual((session["status"], session["round_count"]), ("active", 1))
        self.assertEqual(session["messages"][-2]["speaker_id"], "dafeiyu")
        self.assertEqual(state["daily_counts"], {"hajimi": 1, "dafeiyu": 1})
        with self.db._connect() as conn:
            self.assertEqual(pc.view(conn, "dafeiyu")["tavern_today"], 1)

    def test_pc_continues_invited_table_and_emits_feedback_once(self):
        for cid in ("hajimi", "dafeiyu"):
            self.db.set_setting(f"digital:v1:{cid}", {"enabled": True})
        self.post("update_settings", daily_limit=1, max_rounds=4)
        tavern.create_invite(self.db, "hajimi", ["dafeiyu"], CARD)
        with patch.object(self.engine, "is_character_sleeping", return_value=False), \
                patch.object(pc.play_feedback, "_emit") as emotion, \
                patch.object(pc, "_pick_idx", side_effect=AssertionError("不应另开新局")):
            for turn, cid in enumerate(["dafeiyu", "hajimi"] * 2, 1):
                emotion.assert_not_called()
                result = pc.run_now(self.engine, cid, "tavern")
                self.assertEqual(result["session"]["round_count"], turn)
            self.assertFalse(pc.run_now(self.engine, "dafeiyu", "tavern")["acted"])
        state = self.snapshot()
        session, = state["sessions"]
        self.assertEqual(session["status"], "finished")
        self.assertEqual(session["receipt"]["rounds"], 4)
        self.assertEqual(state["daily_counts"], {"hajimi": 1, "dafeiyu": 1})
        emotion.assert_called_once_with(self.engine, "tavern", session["session_id"],
                                        {"hajimi": "group", "dafeiyu": "group"})

    def test_owner_private_tool_accepts_roommate_original(self):
        from tests.test_owner_observer_v2 import load_plugin

        plugin = object.__new__(load_plugin())
        plugin.config = {"character_id": "hajimi", "owner_user_ids": ["test-owner"]}
        plugin.gateway = self.client
        event = Mock()
        event.is_private_chat.return_value = True
        event.is_admin.return_value = False
        event.get_sender_id.return_value = "test-owner"
        reply = asyncio.run(plugin.city_life_tavern_author(event, "create", name="旧车站", invite_targets="dafeiyu"))
        self.assertIn("发出邀请", reply)
        plugin.config["character_id"] = "dafeiyu"

        def tool(action, key=""):
            return asyncio.run(plugin.city_life_tavern_invite(event, action, key))

        invite = self.snapshot("dafeiyu")["invites"][0]
        key = invite["invite_id"]
        invalid = tavern.create_invite(self.db, "unknown", ["dafeiyu"], CARD)["invite_id"]
        listing = tool("list")
        self.assertIn("哈基米", listing)
        self.assertIn(key, listing)
        self.assertNotIn(invalid, listing)
        self.assertIn("未找到", tool("accept", invalid))
        plugin.gateway = EngineGateway(engine=self.engine)
        self.assertIn("已接受哈基米", tool("accept", key))
        self.assertNotIn(key, tool("list"))
        self.assertIn("未找到", tool("accept", key))
        session, = self.snapshot()["sessions"]
        self.assertEqual(session["participants"], ["hajimi", "dafeiyu"])
        self.assertEqual(session["card_id"], invite["card_id"])
        for cid in session["participants"]:
            result = self.post("run_pet_turn", session_id=session["session_id"], cid=cid)
        self.assertEqual(result["session"]["round_count"], 2)
        self.db.save_profile(CharacterProfile(character_id="dafeiyu", display_name="澜", persona_summary="安静"))
        reverse = tavern.create_invite(self.db, "dafeiyu", ["hajimi"], CARD)
        plugin.config["character_id"] = "hajimi"
        self.assertIn("澜", tool("list"))
        self.assertIn("婉拒澜", tool("decline", reverse["invite_id"]))

    def test_cards_settings_and_cover(self):
        initial = self.snapshot()
        self.assertTrue(initial["ok"])
        self.assertEqual(len(initial["cards"]), 5)
        key = self.post("create_card", card={"name": "雨夜"})["card"]["card_id"]
        self.assertEqual(self.post("update_card", card_id=key, name="晴")["card"]["name"], "晴")
        self.assertTrue(self.post("delete_card", card_id=key)["deleted"])
        self.assertEqual(self.post("import_json", raw_json='{"name":"a"}')["card"]["name"], "a")
        raw = png()
        card = self.post("import_png", png_b64=base64.b64encode(raw).decode(), filename="../bad.png")["card"]
        with urlopen(self.url + "/tavern/avatar/" + card["avatar_file"], timeout=3) as response:
            self.assertEqual(response.headers["Content-Type"], "image/png")
            self.assertEqual(response.read(), raw)
        self.post("update_settings", daily_limit=7, max_rounds=4, default_play_mode="mask")
        self.assertEqual(self.snapshot()["settings"]["daily_limit"], 7)

    def test_reject_invalid_inputs_and_foreign_origin(self):
        (self.engine.data_dir / "tavern_cards").mkdir(exist_ok=True)
        (self.engine.data_dir / "bad.png").write_bytes(png())
        for name in ("../bad.png", "%2e%2e%2fbad.png", "a.png/b.png", "bad.txt"):
            with self.assertRaises(HTTPError) as err:
                self.client._http_get("/tavern/avatar/" + name)
            self.assertEqual(err.exception.code, 404)
        with self.assertRaises(HTTPError) as err:
            self.post("import_png", png_b64="!!")
        self.assertEqual(err.exception.code, 400)
        req = Request(self.url + "/tavern", b'{"action":"update_settings","daily_limit":0}',
                      headers={"Origin": "https://example.org", "Content-Type": "application/json"})
        with self.assertRaises(HTTPError) as err:
            urlopen(req, timeout=3)
        self.assertEqual(err.exception.code, 403)
        self.assertEqual(self.snapshot()["settings"]["daily_limit"], 2)

    def test_tavern_rejects_foreign_host_or_origin(self):
        evil = "evil.example:8765"
        body = b'{"action":"update_settings","daily_limit":0}'
        for path, data in (("/tavern", body), ("/tavern", None), ("/tavern/avatar/missing.png", None)):
            for headers in ({"Host": evil}, {"Host": evil, "Origin": "http://" + evil},
                            {"Host": evil, "Origin": "null"}, {"Origin": "https://example.org"}):
                with self.subTest(path=path, post=data is not None, headers=headers):
                    req = Request(self.url + path, data, headers=headers)
                    with self.assertRaises(HTTPError) as err:
                        urlopen(req, timeout=3)
                    self.assertEqual(err.exception.code, 403)
                    self.assertIsNone(err.exception.headers.get("Access-Control-Allow-Origin"))
        self.assertEqual(self.snapshot()["settings"]["daily_limit"], 2)

    def test_matching_local_headers_cannot_bypass_client_check(self):
        accept = self.httpd.get_request

        def remote_client():
            sock, (_, port) = accept()
            return sock, ("192.0.2.1", port)

        req = Request(self.url + "/tavern", b'{"action":"update_settings","daily_limit":0}',
                      headers={"Origin": self.url, "Content-Type": "application/json"})
        with patch.object(self.httpd, "get_request", remote_client):
            for origin in (self.url, "null"):
                req.add_header("Origin", origin)
                with self.assertRaises(HTTPError) as err:
                    urlopen(req, timeout=3)
                self.assertEqual(err.exception.code, 403)
        self.assertEqual(self.snapshot()["settings"]["daily_limit"], 2)

    def test_tavern_allows_loopback_cross_port(self):
        origin = "http://127.0.0.1:6185"
        for host in ("localhost:8765", "127.0.0.1:8765", "[::1]:8765", "::1"):
            req = Request(self.url + "/tavern", headers={"Host": host, "Origin": origin})
            with self.subTest(host=host), urlopen(req, timeout=3) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Access-Control-Allow-Origin"], origin)

    def sandbox_request(self, method, path="/tavern", data=None, **headers):
        req = Request(self.url + path, data, {"Origin": "null", **headers}, method=method)
        with urlopen(req, timeout=3) as response:
            self.assertEqual(response.status, 204 if method == "OPTIONS" else 200)
            self.assertEqual(response.headers["Access-Control-Allow-Origin"], "*")
            self.assertEqual(response.headers["Cross-Origin-Resource-Policy"], "cross-origin")
            return response.headers, response.read()

    def test_sandbox_snapshot(self):
        self.sandbox_request("GET")

    def test_sandbox_post(self):
        self.sandbox_request("POST", data=b'{"action":"update_settings","daily_limit":7}',
                             **{"Content-Type": "application/json"})
        self.assertEqual(self.snapshot()["settings"]["daily_limit"], 7)

    def test_sandbox_preflight(self):
        headers, _ = self.sandbox_request("OPTIONS", **{
            "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})
        self.assertIn("POST", headers["Access-Control-Allow-Methods"])
        self.assertIn("Content-Type", headers["Access-Control-Allow-Headers"])

    def test_sandbox_avatar(self):
        raw = png()
        card = self.post("import_png", png_b64=base64.b64encode(raw).decode(), filename="card.png")["card"]
        headers, body = self.sandbox_request("GET", "/tavern/avatar/" + card["avatar_file"])
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertEqual(body, raw)

    def test_sandbox_cannot_observe_owner(self):
        req = Request(self.url + "/owner_state/observe", b"{}", headers={"Origin": "null"})
        with self.assertRaises(HTTPError) as err:
            urlopen(req, timeout=3)
        self.assertEqual(err.exception.code, 403)
        self.assertIsNone(err.exception.headers.get("Access-Control-Allow-Origin"))

    def test_multiplayer_turns_and_model_fallback(self):
        sid = self.post("create_session", card_id=CARD, participants=["owner", "a", "b"])["session"]["session_id"]
        self.assertFalse(self.snapshot("c")["sessions"])
        self.post("append_turn", session_id=sid, speaker_id="owner", text="晚上好")
        self.post("run_pet_turn", session_id=sid, character_id="a")
        self.engine.leisure_ai_ids = {"b"}
        self.engine.cloud_models = Mock()
        self.engine.cloud_models.sync.side_effect = [TimeoutError(), "来杯柠檬水"]
        self.post("run_pet_turn", session_id=sid, cid="b")
        result = self.post("run_pet_turn", session_id=sid, cid="b")["session"]
        self.assertEqual(result["messages"][-2]["text"], "来杯柠檬水")
        self.assertLessEqual(self.engine.cloud_models.sync.call_args.kwargs["timeout"], 15)
        receipt = self.post("finish_session", session_id=sid)["session"]["receipt"]
        self.assertEqual(receipt["rounds"], 4)
        self.assertEqual(receipt["participants"], ["owner", "a", "b"])
        self.assertTrue(receipt["summary"])
        self.assertEqual(self.snapshot("a")["sessions"][0]["receipt"], receipt)
        self.post("delete_session", session_id=sid)
        self.assertFalse(self.snapshot()["sessions"])

    def test_invites_both_directions(self):
        local = EngineGateway(engine=self.engine)
        for sender, target in (("owner", "a"), ("a", "owner")):
            invite = self.post("create_invite", from_id=sender, to_ids=[target], card_id=CARD)["invite"]
            rows = local.tavern_action(dict(action="list_invites", character_id=target))["invites"]
            self.assertEqual(rows[0], invite)
            result = self.post("respond_invite", invite_id=invite["invite_id"], responder_id=target, accept=True)
            self.assertEqual(result["session"]["participants"], [sender, target])
            self.assertEqual(result["invite"]["session_id"], result["session"]["session_id"])

    def test_private_chat_tool_guards_and_partial_group_acceptance(self):
        from tests.test_owner_observer_v2 import load_plugin

        plugin = object.__new__(load_plugin())
        plugin.config = {"character_id": "a"}
        plugin.gateway = self.client
        event = Mock()

        def tool(action, invite_id=""):
            return asyncio.run(plugin.city_life_tavern_invite(event, action, invite_id))

        for private, admin in ((True, False), (False, True)):
            event.is_private_chat.return_value = private
            event.is_admin.return_value = admin
            self.assertIn("管理员私聊", tool("invite"))
        self.assertEqual(self.snapshot()["invites"], [])
        event.is_private_chat.return_value = event.is_admin.return_value = True
        reply = tool("invite")
        self.assertIn("已向主人", reply)
        sent = self.snapshot("owner")["invites"][0]
        self.assertEqual((sent["from_id"], sent["to_ids"]), ("a", ["owner"]))
        self.assertIn(sent["invite_id"], reply)
        key = self.post("create_invite", from_id="owner", to_ids=["a", "b"], card_id=CARD)["invite"]["invite_id"]
        self.post("respond_invite", invite_id=key, responder_id="b", accept=True)
        self.assertIn(key, tool("list"))
        self.assertIn("已接受", tool("accept", key))
        self.assertEqual(self.snapshot()["sessions"][0]["participants"], ["owner", "b", "a"])
        plugin.gateway = EngineGateway(engine=self.engine)
        key = self.post("create_invite", from_id="owner", to_ids=["a"], card_id=CARD)["invite"]["invite_id"]
        self.assertIn("已婉拒", tool("decline", key))
        self.assertNotIn(key, tool("list"))

    def test_reenable_auto_allows_exactly_one_solo_session(self):
        stamp = tavern._now()
        with patch.object(pc, "_pick_idx", return_value=0):
            self.post("update_settings", daily_limit=1, tavern_auto=False)
            self.assertFalse(pc._act_tavern(self.engine, "feiyu", stamp)["acted"])
            self.post("update_settings", tavern_auto=True)
            settings = self.snapshot()["settings"]
            self.assertTrue(settings["tavern_auto"])
            self.assertEqual(settings["daily_limit"], 1)
            self.assertTrue(pc._act_tavern(self.engine, "feiyu", stamp)["acted"])
            self.assertFalse(pc._act_tavern(self.engine, "feiyu", stamp)["acted"])
        self.assertEqual(self.snapshot()["daily_counts"], {"feiyu": 1})

    def test_pc_daily_limit_and_switch(self):
        self.db.set_setting("digital:v1:a", {"enabled": True})
        stamp = tavern._now()
        with patch.object(pc, "_pick_idx", return_value=0), patch.object(self.engine, "is_character_sleeping", return_value=False):
            self.post("update_settings", daily_limit=0)
            self.assertFalse(pc._act_tavern(self.engine, "a", stamp)["acted"])
            self.post("update_settings", daily_limit=3)
            for _ in range(3):
                result = pc.run_now(self.engine, "a", "tavern", now_iso=stamp)
                self.assertEqual(result["session"]["receipt"]["rounds"], 2)
            self.assertFalse(pc._act_tavern(self.engine, "a", stamp)["acted"])
            self.assertFalse(pc.run_now(self.engine, "a", "tavern", now_iso=stamp)["acted"])
            self.post("update_settings", daily_limit=10, tavern_auto=False)
            self.assertFalse(pc._act_tavern(self.engine, "a", stamp)["acted"])
        self.assertEqual(self.snapshot()["daily_counts"], {"a": 3})

    def test_pc_invite_once_and_group_quota(self):
        stamp = tavern._now()
        self.db.save_profile(CharacterProfile(character_id="b", display_name="B", persona_summary="安静"))
        self.db.set_setting("digital:v1:b", {"enabled": True, "online": True})
        with patch.object(pc, "_pick_idx", side_effect=lambda seed, n: n - 1), patch.object(
                self.engine, "is_character_sleeping", return_value=False):
            first = pc._act_tavern(self.engine, "a", stamp)
            self.assertEqual(first["invite"]["to_ids"], ["owner"])
            second = pc._act_tavern(self.engine, "a", stamp)
            self.assertEqual(second["session"]["receipt"]["participants"], ["a", "b"])
            self.assertEqual(self.snapshot()["daily_counts"], {"a": 1, "b": 1})
            self.assertEqual(len(self.snapshot()["invites"]), 1)
