"""5.8 API center contracts, using temporary cities and loopback HTTP."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from core import api_center as center, comic_studio, draw_studio, video_backends
from core.engine import CityLifeEngine
from core.model_routes import Routes, TEXT_ROLES, VISION_ROLES
from tests.test_http_contracts_580 import SANDBOX, SERVER_ID, request, server


BOOT = "character_id display_name engine_mode host_shared_server shared_server_port shared_engine_url".split()
ADVANCED = """real_qq_mode starpost_directory local_trio enable_social social_board_path enable_daily_life
enable_health enable_ai_autonomy persona_summary emotion_engine_url joint_character_ids city_name center_lat
center_lon map_width_km tea_house_group_session alert_session tea_house_max_daily tea_house_cooldown_minutes
max_daily_replans max_reject_rounds enable_proactive_tea_house backup_dir enable_desktop_toast
auto_adapt_rain_to_indoor owner_user_ids enable_owner_observation""".split()
MIGRATED = """city_script_route city_script_provider_id web_read_route web_read_provider_id
video_review_route video_review_provider_id watch_chat_route watch_chat_provider_id
video_vision_route video_vision_provider_id map_vision_route map_vision_provider_id
cloud_text_base cloud_text_model cloud_text_key cloud_vision_base cloud_vision_model cloud_vision_key
watch_model_enabled video_review_character_id leisure_provider_id leisure_ai_ids
render_window_start render_window_end allow_auto_render_on_missing amap_web_key amap_js_key
amap_js_security_code baidu_ak home_radius_m blur_public_coords allow_cloud_ref_photo
send_dual_real_place_photo onboarding_done model_family acestep_url acestep_model applio_python
applio_dir song_voice_models_json comfy_url comfy_python_exe comfy_main_py comfy_extra_args
ollama_url ollama_evict_models""".split()


def simulate_loader(schema, data):
    # Top-level AstrBot load: remove undeclared fields, fill missing defaults.
    loaded = json.loads(json.dumps(data))
    for key in list(loaded):
        if key not in schema:
            del loaded[key]
    for key, item in schema.items():
        loaded.setdefault(key, item["default"])
    return loaded


def test_upgrade_schema_and_legacy_load():
    schema = json.loads((Path(__file__).parents[1] / "_conf_schema.json").read_text("utf-8"))
    assert len(schema) == 79
    assert [k for k, v in schema.items() if not v.get("invisible") and not v.get("collapsed")] == BOOT
    assert {k for k, v in schema.items() if v.get("collapsed") is True} == set(ADVANCED)
    assert {k for k, v in schema.items() if v.get("invisible") is True} == set(MIGRATED)
    assert (len(BOOT), len(ADVANCED), len(MIGRATED)) == (6, 27, 46)
    old = {k: schema[k]["default"] for k in BOOT + ADVANCED + MIGRATED}
    old.update(host_shared_server=False, enable_social=False, cloud_text_key="legacy-test-value",
               cloud_vision_key="env:OLD_VISION", amap_web_key="old-map", baidu_ak="sample-ak",
               blur_public_coords=False, send_dual_real_place_photo=False, render_window_start="03:15",
               comfy_python_exe="tools/python.exe", applio_dir="music/录音室", comfy_extra_args=["--lowvram"],
               owner_user_ids=["owner-test"], home_radius_m=812, ollama_evict_models=[])
    assert simulate_loader(schema, dict(old, removed_example=True)) == old


@pytest.fixture
def engine(tmp_path):
    obj = CityLifeEngine(tmp_path / "city", backup_dir=tmp_path / "backup", enable_desktop_toast=False)
    obj.config = {}
    return obj


def save(engine, **patch):
    return center.action(engine, dict(action="save", patch=patch))


def test_priority_false_empty_env_and_reset(engine, monkeypatch):
    engine.config.update(blur_public_coords=False, cloud_text_key="env:OLD_TEXT", cloud_text_model="legacy",
                         render_window_end="05:12", amap_web_key="", comfy_extra_args=["--lowvram"])
    engine.update_panel_settings(dict(image_window_end="06:33"))
    before = center.state(engine)
    assert before["inherited_count"] == 4
    assert before["config"]["render_window_end"] == "06:33"
    assert before["config"]["blur_public_coords"] is False
    assert before["config"]["home_radius_m"] == 500
    assert before["has_key"]["cloud_text_key"]
    assert "OLD_TEXT" not in str(before)
    changed = save(engine, cloud_text_model="", comfy_extra_args=[], blur_public_coords=True,
                   allow_cloud_ref_photo=False, cloud_text_key="")
    assert changed["inherited_count"] == 1
    assert changed["config"]["cloud_text_model"] == ""
    assert engine.comfy.extra_args == []
    with engine.storage._connect() as db:
        assert center.resolve(engine, db)[0]["cloud_text_key"] == "env:OLD_TEXT"
    save(engine, clear_keys=["cloud_text_key"], amap_web_key="env:MAP_TEST")
    monkeypatch.setenv("MAP_TEST", "map-private")
    assert not center.state(engine)["has_key"]["cloud_text_key"]
    assert engine._private_panel_settings()["amap_web_key"] == "map-private"
    assert "map-private" not in str(engine.get_panel_settings())
    reset = center.action(engine, {"action": "reset_overrides"})
    assert reset["inherited_count"] == 4 and engine.comfy.extra_args == ["--lowvram"]
    assert not engine.get_panel_settings()["blur_public_coords"]


def test_hot_model_routes_and_single_image(engine, monkeypatch):
    provider = SimpleNamespace(meta=lambda: SimpleNamespace(id="active"),
                               provider_config={"api_base": "https://provider.example/v1"},
                               get_model=lambda: "primary")
    ctx = SimpleNamespace(get_using_provider=lambda: provider, get_provider_by_id=lambda pid: provider)
    routes = engine.cloud_models = Routes(ctx, engine.config.get, None)
    center.refresh(engine)
    zero = center.state(engine)
    assert zero["preset"] == "zero_config"
    assert set(zero["groups"]) == {"text", "vision", "image", "video", "map"}
    assert zero["groups"]["text"]["status"] == "green"
    assert zero["groups"]["image"]["status"] == "gray"
    assert zero["groups"]["map"]["status"] == "yellow"
    assert zero["config"]["video_backends"]["default_provider"] == "ffmpeg_only"
    for role in TEXT_ROLES + VISION_ROLES:
        assert routes.pick(role)[0] == "active"
    monkeypatch.setenv("CENTER_DEMO", "sample-private")
    single = center.action(engine, dict(action="apply_preset", preset="single_key", patch=dict(
        single_base="https://one.example/v1", single_key="env:CENTER_DEMO", single_text_model="alpha",
        single_image_model="paint", enable_comfy_render=True)))
    assert "CENTER_DEMO" not in str(single) and "sample-private" not in str(single)
    assert routes.pick("video_vision")[2:] == ("alpha", "sample-private")
    assert engine.video_ask and engine.video_pid
    assert single["groups"]["image"]["status"] == "green"
    assert comic_studio._resolve_cloud_cfg(engine, engine.get_panel_settings())["model"] == "paint"
    save(engine, single_vision_model="beta")
    assert routes.pick("map_vision")[2] == "beta"
    expert = save(engine, preset="expert", video_review_route="off", video_vision_route="off",
                  map_vision_route="off", leisure_route="custom", cloud_text_key="sample-2",
                  cloud_text_base="https://two.example/v1", cloud_text_model="detail")
    assert routes.pick("leisure")[2] == "detail"
    assert routes.pick("video_review") is None and engine.video_ask is None
    assert expert["groups"]["vision"]["status"] == "gray"
    save(engine, preset="zero_config")
    assert routes.pick("video_review")[0] == "active"
    save(engine, preset="expert")
    assert routes.pick("video_review") is None


@pytest.mark.parametrize("base,key", center.BASES.items())
def test_origin_and_url_secrets(engine, base, key):
    url = "https://one.example/v1?token=private-query"
    s = save(engine, **{base: url, key: "private-credential"})
    assert "private-" not in json.dumps(s) and key not in s["config"]
    assert "private-" not in str(engine.get_panel_settings())
    assert s["has_key"][key] and "***" in s["config"][base]
    save(engine, **{base: s["config"][base], key: ""})
    assert engine.storage.get_setting(center.CFG)[base] == url
    assert save(engine, **{base: "https://one.example:443/v2"})["has_key"][key]
    assert not save(engine, **{base: "https://two.example/v1", key: ""})["has_key"][key]
    assert save(engine, **{base: "https://two.example:8443/v1", key: "new"})["has_key"][key]
    assert not save(engine, **{base: "https://two.example/v2"})["has_key"][key]


def test_atomic_shared_updates_and_reload(engine):
    cfg = dict(providers=dict(veo=dict(api_base="https://one.example/v1?key=private-query",
                                        api_key="private-value")))
    s = save(engine, video_backends=cfg, draw_studio=dict(auto_backend="cloud"), comfy_url="http://localhost:8189",
             ollama_evict_models=[], acestep_url="http://localhost:8001", tool_mount_mode="all")
    assert "private-" not in str(s)
    assert draw_studio.config(engine)["auto_backend"] == "cloud"
    assert engine.comfy.comfy_url == "http://127.0.0.1:8189"
    assert engine.song_engine_config.acestep_url == "http://127.0.0.1:8001"
    assert engine.get_panel_settings()["tool_mount_mode"] == "all"
    cfg["providers"]["veo"] = dict(api_base="https://two.example/v1", api_key="")
    with pytest.raises(ValueError):
        save(engine, video_backends=cfg, tool_mount_mode="invalid", draw_studio=dict(auto_backend="auto"))
    assert draw_studio.config(engine)["auto_backend"] == "cloud"
    assert video_backends.config(engine)["providers"]["veo"]["api_key"] == "private-value"
    assert not save(engine, video_backends=cfg)["config"]["video_backends"]["providers"]["veo"]["has_key"]
    fresh = CityLifeEngine(engine.data_dir, enable_desktop_toast=False)
    center.refresh(fresh)
    assert fresh.get_panel_settings()["tool_mount_mode"] == "all"
    assert fresh.comfy.ollama_evict_models == []
    fresh.update_panel_settings({"tool_mount_mode": "slim"})
    assert center.state(fresh)["tool_mount_mode"] == "slim"


def test_group_rejects_overrides_and_save_does_not_probe_custom_ports(engine, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected network probe")
    monkeypatch.setattr(center.socket, "create_connection", forbidden)
    with pytest.raises(ValueError):
        center.action(engine, dict(action="test_group", group="text", url="http://127.0.0.1:55"))
    with pytest.raises(ValueError):
        save(engine, comfy_url="http://192.168.1.1")
    save(engine, enable_comfy_render=True, comfy_url="http://127.0.0.1:55")
    def refused(*args, **kwargs):
        raise ConnectionRefusedError
    monkeypatch.setattr(center.socket, "create_connection", refused)
    s = center.action(engine, dict(action="test_group", group="image"))
    assert s["groups"]["image"]["status"] == "yellow"
    assert "端口未监听" in s["checks"]["comfy_url"]["message"]
    monkeypatch.setattr(center.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("10.1.2.3", 443))])
    assert "公网 HTTPS" in center._probe_detail("https://test.example/v1")["message"]


def test_sandbox_http_contract(server):
    path = "/api/v2/api-center/"
    headers = {**SANDBOX, SERVER_ID: server.server_id}
    request(server, path + "state", headers=SANDBOX, status=409)
    request(server, path + "action", headers=SANDBOX, payload=dict(action="save"), status=409)
    request(server, path + "state", headers={**headers, "Origin": "https://other.example"}, status=403)
    response, before = request(server, path + "state", headers=headers)
    assert response["Access-Control-Allow-Origin"] == "*"
    assert [len(before["tools"][k]) for k in ("resident", "dynamic")] == [5, 10]
    _, result = request(server, path + "action", headers=headers, payload=dict(action="save", patch=dict(
        tool_mount_mode="all", amap_web_key="private-map", cloud_text_key="private-text")))
    assert "private-" not in str(result)
    assert [len(result["tools"][k]) for k in ("resident", "dynamic")] == [15, 0]
    assert request(server, path + "state", headers=headers)[1]["tool_mount_mode"] == "all"
    assert request(server, "/settings")[1]["settings"]["tool_mount_mode"] == "all"
    _, err = request(server, path + "action", headers=headers, status=400,
                     payload=dict(action="save", patch=dict(single_base="private-invalid")))
    assert "private-invalid" not in str(err)
    _, result = request(server, path + "action", headers=headers, payload=dict(action="reset_overrides"))
    assert result["tool_mount_mode"] == "slim"


def test_no_center_credentials_in_legacy_browser_config(server, monkeypatch):
    engine = server.engine
    monkeypatch.setenv("MAP_ENV_TEST", "private-environment")
    engine.config = dict(amap_js_security_code="private-inherited", amap_js_key="private-legacy")
    save(engine, amap_js_key="private-js", baidu_ak="env:MAP_ENV_TEST")
    _, result = request(server, "/api/v2/map/client-config", headers=SANDBOX)
    assert result["has_amap_js"] and result["has_baidu_ak"]
    assert "private-" not in json.dumps(result)
    assert engine._private_panel_settings()["baidu_ak"] == "private-environment"


def test_cross_form_changes_cannot_mix_origins(engine):
    engine.update_panel_settings(dict(cloud_image_api_base="https://old.example", cloud_image_api_key="old"))
    save(engine, cloud_image_api_base="https://new.example?sig=private-token", cloud_image_api_key="new")
    public = engine.get_panel_settings()
    assert "private-token" not in str(public)
    engine.update_panel_settings(dict(cloud_image_api_base=public["cloud_image_api_base"], cloud_image_api_key="changed"))
    center.action(engine, {"action": "reset_overrides"})
    private = engine._private_panel_settings()
    assert private["cloud_image_api_base"] == "https://new.example?sig=private-token"
    assert private["cloud_image_api_key"] == "changed"
    engine.update_panel_settings({"cloud_image_api_base": "https://next.example/v1"})
    assert not center.state(engine)["has_key"]["cloud_image_api_key"]
    engine.config["cloud_text_base"] = "https://old.example"
    save(engine, cloud_text_key="bound")
    engine.config["cloud_text_base"] = "https://new.example"
    assert not center.state(engine)["has_key"]["cloud_text_key"]


def test_zero_config_detects_local_without_activating_cloud(engine, monkeypatch):
    monkeypatch.setattr(center, "_probe_detail", lambda url, **kw: center._detail("error", "离线"))
    result = save(engine, enable_comfy_render=True)
    assert result["groups"]["image"]["status"] == "yellow"
    assert engine.comfy.offline_until > 0
    assert not draw_studio.backends(engine)["cloud_enabled"]
    monkeypatch.setattr(center, "_probe_detail", lambda url, **kw: center._detail("ok", "在线"))
    result = center.action(engine, dict(action="test_group", group="image"))
    assert result["groups"]["image"]["status"] == "green"
    assert not engine.comfy.offline_until


def probe(engine, target, **kwargs):
    result = center.action(engine, dict(action="test_target", target=target, **kwargs))
    assert result["checks"] == {target: result["detail"]}
    detail = result["detail"]
    assert set(detail) == {"ok", "status", "message", "latency_ms", "http_status"}
    assert isinstance(detail["latency_ms"], int) and detail["latency_ms"] >= 0
    return detail


def test_probe_unconfigured_and_invalid_requests(engine, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected network probe")
    monkeypatch.setattr(center.socket, "create_connection", forbidden)
    for target in ("single_base", "acestep_url", "video:openai_compat", "map:amap_js"):
        assert probe(engine, target, url="")["status"] == "unconfigured"
    for data in (dict(target="invalid"), dict(target="cloud_text_base", api_key="private-draft"),
                 dict(target="comfy_url", url=[]), dict(target="map:baidu", path="/test")):
        with pytest.raises(ValueError):
            center.action(engine, dict(action="test_target", **data))
    for target in (*center.LOCAL, "video:comfy_i2v"):
        for url in ("http://192.168.1.2", "http://127.0.0.2", "http://localhost@external.example",
                    "http://localhost:8188/other", "http://[::ffff:127.0.0.1]"):
            assert "环回" in probe(engine, target, url=url)["message"]
    for url in ("http://public.example/v1", "https://localhost", "https://[::1]", "https://127.1",
                "https://10.0.0.1", "https://[fe80::1]", "https://169.254.169.254/latest",
                "https://100.100.100.200", "https://168.63.129.16", "https://[::ffff:10.0.0.1]",
                "https://private-user@public.example/v1"):
        assert "公网 HTTPS" in probe(engine, "video:custom_http", url=url)["message"]
    answers = [(0, 0, 0, "", (ip, 443)) for ip in ("8.8.8.8", "192.168.1.2")]
    monkeypatch.setattr(center.socket, "getaddrinfo", lambda *a, **kw: answers)
    assert "公网 HTTPS" in probe(engine, "single_base", url="https://mixed.example/v1")["message"]


def test_inline_loopback_paths_and_http_contract(server):
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            self.send_response(404 if self.path == "/health" else 200)
            self.end_headers()

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as service:
        thread = Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://localhost:{service.server_port}"
            for target in ("comfy_url", "ollama_url", "acestep_url", "video:comfy_i2v"):
                _, result = request(server, "/api/v2/api-center/action",
                                    headers={**SANDBOX, SERVER_ID: server.server_id},
                                    payload=dict(action="test_target", target=target, url=url))
                detail = result["checks"][target]
                assert detail["ok"] and detail["status"] == "ok"
                assert detail["http_status"] == (404 if target == "acestep_url" else 200)
                assert f'{detail["latency_ms"]}ms' in detail["message"]
                assert url not in str(result)
        finally:
            service.shutdown()
            thread.join()
    assert paths == ["/system_stats", "/api/tags", "/health", "/system_stats"]
    assert center.state(server.engine)["config"]["acestep_url"] == ""


@pytest.mark.parametrize("code,reason", [(401, "密钥"), (403, "权限"), (404, "/v1"), (503, "服务异常"),
                                         (302, "跳转"), (405, "不支持"), (429, "频繁")])
def test_probe_http_diagnosis(engine, monkeypatch, code, reason):
    monkeypatch.setattr(center, "_http_status", lambda *a: code)
    result = probe(engine, "cloud_vision_base", url="https://one.example?key=private-draft")
    assert not result["ok"] and result["http_status"] == code and reason in result["message"]
    assert result["status"] == ("warn" if code in (302, 405, 429) else "error")
    assert str(code) in result["message"] and "private-" not in str(result)


@pytest.mark.parametrize("exc,reason", [(TimeoutError, "超时"), (center.socket.gaierror, "域名无法解析"),
                                        (center.ssl.SSLError, "TLS"), (ConnectionRefusedError, "端口")])
def test_probe_network_diagnosis(engine, monkeypatch, exc, reason):
    def fail(*args):
        raise exc("private-message")
    monkeypatch.setattr(center, "_http_status", fail)
    result = probe(engine, "single_base", url="https://one.example/v1")
    assert result["http_status"] is None and reason in result["message"]
    assert not result["ok"] and "private-" not in str(result)


def test_probe_deadline_includes_dns(engine, monkeypatch):
    release = Event()

    def slow(*args, **kwargs):
        release.wait(1)
        return [(0, 0, 0, "", ("8.8.8.8", 443))]
    monkeypatch.setattr(center.socket, "getaddrinfo", slow)
    monkeypatch.setattr(center, "PROBE_TIMEOUT", 0.1)
    try:
        result = probe(engine, "single_base", url="https://slow.example/v1")
        assert "超时" in result["message"]
    finally:
        release.set()


def test_probe_pinning_auth_and_no_generation(engine, monkeypatch):
    from unittest.mock import MagicMock

    url = "https://one.example/v1/chat/completions?token=private-query"
    public = save(engine, single_base=url, single_key="private-stored")
    before = engine.storage.get_setting(center.CFG)
    conn = MagicMock()
    conn.getresponse.return_value.__enter__.return_value.status = 200
    tls = MagicMock(return_value=conn)
    connect = MagicMock()
    monkeypatch.setattr(center.http.client, "HTTPSConnection", tls)
    monkeypatch.setattr(center.socket, "create_connection", connect)
    monkeypatch.setattr(center.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("8.8.8.8", 443))])
    for override in ("", "***", public["config"]["single_base"]):
        assert probe(engine, "single_base", url=override)["ok"]
        assert tls.call_args.args[0] == "one.example"
        conn._create_connection(("one.example", 443))
        assert connect.call_args.args[0] == ("8.8.8.8", 443)
        assert conn.request.call_args.args == ("GET", "/v1/models")
        assert conn.request.call_args.kwargs["headers"]["Authorization"] == "Bearer private-stored"
    for host in ("one.example", "other.example"):
        result = probe(engine, "single_base", url=f"https://{host}/other?key=private-draft")
        assert "Authorization" not in conn.request.call_args.kwargs["headers"]
        assert "private-" not in str(result) + str(conn.request.call_args)
    assert probe(engine, "video:custom_http", url="https://one.example/generate?key=private-draft")["ok"]
    assert conn.request.call_args.args == ("HEAD", "/generate")
    assert engine.storage.get_setting(center.CFG) == before


def test_group_all_links_isolated_and_masked(engine, monkeypatch):
    save(engine, **{k: "https://one.example/v1?key=private-query" for k in center.BASES},
         **{k: "private-key" for k in center.KEYS}, preset="single_key", single_image_model="paint",
         acestep_url="http://localhost:8001", video_backends=dict(providers=dict(
             openai_compat=dict(api_base="https://one.example/v1", api_key="private-video"),
             custom_http=dict(submit_url="https://video.example/submit?sig=private-submit"))))
    calls = []

    def respond(url, local, path, auth, deadline):
        calls.append((url, local, path))
        return 200

    monkeypatch.setattr(center, "_http_status", respond)
    response = center.action(engine, dict(action="test_group", group="all"))
    expected = {*center.BASES, *center.LOCAL, "map:amap_web", "map:amap_js", "map:baidu",
                "video:openai_compat", "video:jimeng", "video:veo", "video:custom_http", "video:comfy_i2v"}
    assert set(response["checks"]) == expected
    assert all(r["ok"] for r in response["checks"].values())
    assert "private-" not in json.dumps(response)
    assert len(calls) == len(expected) - 1
    assert sorted(p for _, local, p in calls if local) == ["/api/tags", "/health", "/system_stats"]
    assert set(center.action(engine, dict(action="test_group", group="vision"))["checks"]) == {
        "single_base", "cloud_vision_base"}
    calls.clear()
    for target in center.MAP_TARGETS:
        assert probe(engine, target, url="https://other.example")["ok"]
    assert {url for url, _, _ in calls} == {
        "https://webapi.amap.com", "https://restapi.amap.com", "https://api.map.baidu.com"}

