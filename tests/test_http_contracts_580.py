"""Freeze the 5.8 wire contracts against an isolated, real loopback server."""
import asyncio
import io
import json
import urllib.request
import zipfile
from datetime import timedelta
from http.client import HTTPConnection
from urllib.error import HTTPError

import pytest

from core import open_reader
from core.client import EngineGateway
from core.engine import CityLifeEngine
from core.models import DailyPlan, PlanBlock, now_in_tz
from core.server import CityLifeHTTPServer


SANDBOX = {"Origin": "null", "Sec-Fetch-Site": "cross-site"}
SERVER_ID = "X-CityLife-Server-Id"
PAIR_TOKEN = "X-CityLife-Pair-Token"


@pytest.fixture
def server(tmp_path):
    engine = CityLifeEngine(tmp_path / "data", backup_dir=tmp_path / "backup", enable_desktop_toast=False)
    engine.get_or_create_profile("hajimi")
    http = CityLifeHTTPServer(engine, port=0)
    http.start()
    try:
        yield http
    finally:
        http.stop()


def request(server, path, *, headers=None, payload=None, status=200, method=None):
    conn = HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        raw = json.dumps(payload).encode() if payload is not None else None
        conn.request(method or ("POST" if raw else "GET"), path, raw,
                     {"Content-Type": "application/json", **(headers or {})})
        response = conn.getresponse()
        body = response.read()
        assert response.status == status, (path, response.status)
        if status == 204 or path.endswith(".zip?character_id=hajimi"):
            return response.headers, body
        assert response.headers.get_content_type() == "application/json"
        data = json.loads(body)
        assert data["ok"] is (status < 400)
        if path.startswith("/api/v2/"):
            assert {"data", "error", "request_id"} <= data.keys()
            assert data["request_id"]
            if status >= 400:
                assert data["error"] and data["data"] is None
            else:
                assert data["error"] is None
                data = data["data"]
        return response.headers, data
    finally:
        conn.close()


@pytest.fixture
def gateway(server, monkeypatch):
    # Observe the real requests, including rejected writes, without faking responses.
    calls = []
    urlopen = urllib.request.urlopen

    def record(req, **kwargs):
        identity = req.get_header(SERVER_ID.capitalize())
        try:
            response = urlopen(req, **kwargs)
        except HTTPError as exc:
            calls.append((req.method, req.selector, identity, exc.code, req.data))
            raise
        calls.append((req.method, req.selector, identity, response.status, req.data))
        return response

    monkeypatch.setattr(urllib.request, "urlopen", record)
    return EngineGateway(remote_url=f"http://127.0.0.1:{server.port}"), calls


def test_emotion_memory_state(server):
    _, state = request(server, "/state?character_id=hajimi")
    assert state["character_id"] == "hajimi"
    assert {"display_name", "weather", "active_block", "next_block", "context_note",
            "plan", "blocks", "memories", "is_sleeping", "owner_status"} <= state.keys()
    assert {"condition", "severity", "temp_c", "has_rain"} <= state["weather"].keys()
    assert {"location", "relation", "mood"} <= state["memories"].keys()
    assert isinstance(state["context_note"], str) and state["context_note"]
    assert isinstance(state["is_sleeping"], bool)
    assert state["active_block"] is None and state["plan"] is None and state["blocks"] == []


def test_remote_gateway_and_today_plan(server, gateway, monkeypatch):
    gw, calls = gateway
    engine = server.engine
    noon = now_in_tz(engine.tz_name).replace(hour=12, minute=0, second=0, microsecond=0)
    monkeypatch.setattr("core.engine.now_in_tz", lambda tz: noon)
    day = noon.date().isoformat()
    home = engine.ensure_default_city_map().get_poi("home")
    block = PlanBlock("today", (noon - timedelta(minutes=15)).isoformat(),
                      (noon + timedelta(minutes=45)).isoformat(), home.poi_id, home.name, True, "看书")
    engine.storage.save_plan(DailyPlan("hajimi", day, "晴", [block]))
    state = asyncio.run(gw.get_state("hajimi"))
    assert state["ok"] and state["character_id"] == "hajimi"
    assert state["plan"]["date"] == day
    assert state["plan"]["blocks"][0]["block_id"] == state["active_block"]["block_id"] == "today"
    assert {"start_at", "end_at", "activity", "poi_id", "poi_name", "status"} <= state["blocks"][0].keys()

    adjusted = asyncio.run(gw.adjust_schedule("hajimi", home.name, "写日记"))
    assert adjusted["ok"] and adjusted["message"]
    assert "warnings" in adjusted["detail"]
    assert adjusted["detail"]["plan"]["blocks"][0]["activity"] == "写日记"
    memory = asyncio.run(gw.record_memory("hajimi", "mood", "mood_spike", "完成第一篇日记"))
    assert memory["ok"] and isinstance(memory["message"], str)
    tea = asyncio.run(gw.get_tea_house_status("group"))
    assert tea["ok"] and tea["status"]["group_id"] == "group"
    assert {"date", "today_count", "max_daily", "cooldown_remaining_minutes", "posts"} <= tea["status"].keys()
    assert [(method, path, code) for method, path, _, code, _ in calls] == [
        ("GET", "/state?character_id=hajimi", 200),
        ("POST", "/schedule/adjust", 200),
        ("POST", "/memory/record", 200),
        ("GET", "/tea_house/status?group_id=group", 200),
    ]
    assert json.loads(calls[1][-1]) == dict(character_id="hajimi", poi_name=home.name, new_activity="写日记")
    assert json.loads(calls[2][-1]) == dict(character_id="hajimi", category="mood", event_type="mood_spike",
                                            summary="完成第一篇日记", poi_id="", dedup_key="")
    _, updated = request(server, "/state?character_id=hajimi")
    assert updated["memories"]["mood"][0]["summary"] == "完成第一篇日记"


def test_remote_sticker_identity_retry(server, gateway):
    gw, calls = gateway
    path = "/api/v2/stickers/action"
    payload = dict(action="update_settings", character_id="hajimi", settings={"real_qq_send_mode": "both"})
    _, health = request(server, "/api/v2/health/diagnose")
    assert health["server_id"] == server.server_id and health["port"] == server.port
    assert {"engine_mode", "degraded", "weather", "map", "comfyui"} <= health.keys()
    request(server, path, payload=payload, status=409)
    gw._cached_server_id = "old-server"
    result = gw._v2_post(path, payload)
    assert result["ok"] and result["data"]["success"]
    album = gw.sticker_state("hajimi")
    assert album["settings"]["real_qq_send_mode"] == "both"
    assert album["items"] == [] and album["total"] == 0 and album["categories"]
    assert [call[:4] for call in calls] == [
        ("POST", path, "old-server", 409),
        ("GET", "/api/v2/health/diagnose", None, 200),
        ("POST", path, server.server_id, 200),
        ("GET", "/api/v2/stickers/state?character_id=hajimi", None, 200),
    ]
    assert calls[0][-1] == calls[2][-1]
    assert json.loads(calls[2][-1]) == payload
    assert gw._cached_server_id == server.server_id


def test_edge_zip_and_pairing(server, monkeypatch):
    headers, raw = request(server, "/api/v2/open-read/edge-extension.zip?character_id=hajimi", headers=SANDBOX)
    assert headers.get_content_type() == "application/zip"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "Access-Control-Allow-Origin" not in headers
    token = open_reader.pair_token(server.engine)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert set(manifest["permissions"]) == {"activeTab", "scripting"}
        assert manifest["host_permissions"] == ["http://127.0.0.1/*"]
        script = archive.read("popup.js")
        assert token.encode() in script and b"hajimi" in script

    monkeypatch.setattr(open_reader, "_resolve", lambda url: None)
    path = "/api/v2/open-read/edge-share"
    origin = {"Origin": "chrome-extension://" + "a" * 32}
    payload = dict(character_id="hajimi", url="https://news.example.org/story", excerpt="Stars")
    preflight, _ = request(server, path, headers=origin, method="OPTIONS", status=204)
    assert PAIR_TOKEN in preflight["Access-Control-Allow-Headers"]
    request(server, path, headers=origin, payload=payload, status=403)
    request(server, path, headers={**origin, PAIR_TOKEN: "invalid"}, payload=payload, status=403)
    request(server, path, headers={**SANDBOX, PAIR_TOKEN: token}, payload=payload, status=403)
    headers, item = request(server, path, headers={**origin, PAIR_TOKEN: token}, payload=payload)
    assert headers["Access-Control-Allow-Origin"] == origin["Origin"]
    assert item["id"] and item["source"] == "edge" and item["text"] == payload["excerpt"]
    assert item["url"] == payload["url"]


@pytest.mark.parametrize("route,fields", [
    ("home/hub", {"owner", "light", "members", "public_zones", "bedrooms"}),
    ("presence/state", {"config", "registry", "available", "status", "current", "pets"}),
    ("draw/state", {"config", "backends", "job", "usage", "presets", "works"}),
    ("creator/state", {"config", "projects", "usage", "video_config", "video_providers"}),
])
def test_sandbox_webui(server, route, fields):
    path = "/api/v2/" + route + "?character_id=hajimi"
    headers = {**SANDBOX, SERVER_ID: server.server_id}
    response, data = request(server, path, headers=headers)
    assert response["Access-Control-Allow-Origin"] in ("*", "null")
    assert SERVER_ID in response["Access-Control-Allow-Headers"]
    assert fields <= data.keys()
    request(server, path, headers={**headers, "Origin": "https://example.org"}, status=403)
    if route != "home/hub":
        request(server, path, headers=SANDBOX, status=409)


def test_v1_settings_economy_and_plan_routes(server):
    _, body = request(server, "/settings")
    settings = body["settings"]
    assert {"enable_ai_autonomy", "enable_owner_observation", "companion_profiles", "model_family"} <= settings.keys()
    assert not {"amap_web_key", "cloud_image_api_key", "amap_js_security_code"} & settings.keys()
    assert settings["tool_mount_mode"] == "slim"
    _, saved = request(server, "/settings", payload={"patch": {"tool_mount_mode": "all"}})
    assert saved["settings"]["tool_mount_mode"] == "all"
    request(server, "/settings", payload={"tool_mount_mode": "invalid"}, status=400)
    _, state = request(server, "/state?character_id=hajimi")
    assert state["tool_context"]["tool_mount_mode"] == "all"
    _, wallet = request(server, "/economy?character_id=hajimi")
    assert {"wallet", "ledger_entries", "gifts", "economy", "loan", "career"} <= wallet.keys()
    assert {"balance", "daily_allowance", "transactions", "gifts"} <= wallet["economy"].keys()
    assert wallet["economy"]["balance"] == wallet["wallet"]["balance"]
    _, page = request(server, "/economy?character_id=hajimi&limit=12")
    assert {"latest_id", "next_before", "transactions"} <= page["economy"].keys()
    # 5.7 WebUI reads today's plan from /state. There is no /plan/today handler.
    _, missing = request(server, "/plan/today?character_id=hajimi", status=404)
    assert missing["ok"] is False and missing["error"]
