"""6.0 gateway regression tests against an isolated, real HTTP listener."""
import json
from collections import Counter
from http.client import HTTPConnection
from unittest.mock import Mock

import pytest

from core import bili_mode, bookstores, local_books, post_friends, qq_inbox
from core.api.routes import ROUTES
from tests.test_http_contracts_580 import SANDBOX, SERVER_ID, request, server
from tests.test_tavern import png


PANEL_POSTS = [
    ("bookstores", 8192),
    ("local-books", 5700000),
    ("post-friends", 512),
    ("bili-mode", 512),
    ("phone/music/live", 8192),
    ("real-qq", 512),
]


def exchange(server, path, body=None, *, headers=(), status=200, declared=None):
    """Use putheader to exercise duplicate headers and oversized declarations."""
    conn = HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        conn.putrequest("GET" if body is None else "POST", path)
        for key, value in headers:
            conn.putheader(key, value)
        if body is not None:
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(body) if declared is None else declared))
        conn.endheaders(body)
        response = conn.getresponse()
        payload = json.loads(response.read())
        assert response.status == status, (path, payload)
        assert response.headers.get_all("X-Content-Type-Options") == ["nosniff"]
        assert response.headers.get_all("Cache-Control") == ["no-store"]
        if path.startswith("/api/v2/") and status >= 400:
            assert set(payload) == {"ok", "data", "error", "request_id"}
            assert payload["ok"] is False and payload["data"] is None
            assert payload["error"] and payload["request_id"]
            assert payload["request_id"] == response.headers["X-Request-Id"]
        return response.headers, payload
    finally:
        conn.close()


@pytest.mark.parametrize("path", ["/state", "/api/v2/health/diagnose", "/api/v2/home/hub"])
def test_loopback_and_browser_boundary(server, path, monkeypatch):
    for headers in [
        [("Host", f"localhost:{server.port}")],
        [("Origin", "http://localhost.invalid")],
        [("Origin", "https://other.invalid@localhost")],
        [("Origin", "http://localhost:65536")],
        [("Origin", "null"), ("Origin", "null")],
        [("Sec-Fetch-Site", "cross-site")],
        [("Sec-Fetch-Site", "none"), ("Sec-Fetch-Site", "same-origin")],
    ]:
        response, _ = exchange(server, path, headers=headers, status=403)
        assert "Access-Control-Allow-Origin" not in response
    request(server, path, headers={"Host": "foreign.invalid"}, status=403)
    accept = server._httpd.get_request

    def remote():
        sock, (_, port) = accept()
        return sock, ("192.0.2.1", port)

    monkeypatch.setattr(server._httpd, "get_request", remote)
    request(server, path, headers=SANDBOX, status=403)


@pytest.mark.parametrize("route,limit", PANEL_POSTS)
def test_six_panel_posts_share_gateway(server, route, limit):
    path = "/api/v2/" + route
    local = [("Origin", f"http://127.0.0.1:{server.port}")]
    headers = local + [(SERVER_ID, server.server_id)]
    ids = set()
    for status, extra, body, size in [
        (403, [("Origin", "https://other.invalid")], b"{}", None),
        (403, headers + [("Host", "foreign.invalid")], b"{}", None),
        (409, local, b"{}", None),
        (409, headers + [(SERVER_ID, server.server_id)], b"{}", None),
        (413, headers, b"", limit + 1),
        (400, headers, b'{"x":{"k":1,"k":2}}', None),
        (400, headers + [("Content-Length", "2")], b"{}", None),
        (400, headers + [("Transfer-Encoding", "chunked")], b"", None),
    ]:
        _, error = exchange(server, path, body, headers=extra, declared=size, status=status)
        ids.add(error["request_id"])
    assert len(ids) == 8
    if route in ("post-friends", "bili-mode"):
        request(server, path, headers={**SANDBOX, SERVER_ID: server.server_id}, payload={}, status=403)


def test_panel_success_keeps_wire_shapes(server, monkeypatch):
    # Substitute the external sources, leaving the HTTP handler and dispatch intact.
    monkeypatch.setattr(server.engine, "starpost_directory", str(server.engine.data_dir), raising=False)
    for route, module, name, result in [
        ("bookstores", bookstores, "lookup", {"saved": []}),
        ("local-books", local_books, "library", {"books": []}),
        ("post-friends", post_friends, "sync", {"friends": []}),
        ("bili-mode", bili_mode, "change", {"enabled": False}),
        ("real-qq", qq_inbox, "snapshot", {"rows": []}),
        ("phone/music/live", server.live_music, "poll", {"source": "offline"}),
    ]:
        source = Mock(return_value=result)
        monkeypatch.setattr(module, name, source)
        headers = {**SANDBOX, SERVER_ID: server.server_id}
        if route in ("post-friends", "bili-mode"):
            headers = {"Origin": f"http://127.0.0.1:{server.port}", SERVER_ID: server.server_id}
        data = {"cid": "hajimi", "op": "list"}
        expected = result
        if route == "phone/music/live":
            data = {"mode": "observe"}
            expected = {"ok": True, "data": result}
        _, payload = exchange(server, "/api/v2/" + route, json.dumps(data).encode(), headers=headers.items())
        assert payload == expected
        source.assert_called_once()


@pytest.mark.parametrize("path", [
    "/settings", "/api/v2/stickers/action", "/api/v2/wishes", "/api/v2/places",
    "/api/v2/map/reverse-geocode", "/api/v2/phone/novel", "/api/v2/creator/action",
])
def test_reject_duplicate_keys_and_oversized_uploads(server, path):
    headers = [(SERVER_ID, server.server_id)]
    exchange(server, path, b'{"patch":{"tool_mount_mode":"slim","tool_mount_mode":"all"}}',
             headers=headers, status=400)
    exchange(server, path, b"", headers=headers, declared=60 * 1024 * 1024, status=413)
    assert server.engine.get_panel_settings()["tool_mount_mode"] == "slim"


def test_legacy_adapter_preserves_body_status_and_calls_once(server, monkeypatch):
    state = server.engine.get_structured_widget_state("hajimi")
    get_state = Mock(return_value=state)
    monkeypatch.setattr(server.engine, "get_structured_widget_state", get_state)
    headers, body = request(server, "/state?character_id=hajimi")
    assert body == json.loads(json.dumps(state))
    get_state.assert_called_once_with("hajimi")
    assert headers["Deprecation"] == "true"
    assert headers["X-CityLife-Route-Domain"] == "state"
    for path, domain in [("/settings", "settings"), ("/map", "plans"), ("/economy", "economy"),
                         ("/comics", "media"), ("/tea_house/status", "social")]:
        headers, _ = request(server, path)
        assert headers["Deprecation"] == "true"
        assert headers["X-CityLife-Route-Domain"] == domain
    headers, saved = request(server, "/settings", payload={"patch": {"tool_mount_mode": "all"}})
    assert saved == {"ok": True, "settings": server.engine.get_panel_settings()}
    assert headers["Deprecation"] == "true"
    headers, error = request(server, "/economy?limit=0", status=400)
    assert error == {"ok": False, "error": "分页需指定 1 到 100 条"}
    assert headers["X-CityLife-Route-Domain"] == "economy"


def test_diagnose_counts_live_method_templates(server):
    headers, health = request(server, "/api/v2/health/diagnose")
    assert "Deprecation" not in headers
    assert health["gateway_version"] == "6.0"
    counts = health["route_domains"]
    assert set(counts) == {"state", "settings", "plans", "economy", "media", "social", "creator"}
    assert counts == Counter(route.domain for route in ROUTES.values())
    for route in ROUTES.values():
        endpoint = route.endpoint
        if isinstance(endpoint, str):
            endpoint = getattr(server._httpd.RequestHandlerClass, endpoint)
        assert callable(endpoint)


def test_sandbox_legacy_images_and_static_panel(server):
    headers = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "image"}
    request(server, "/state", headers=headers, status=403)
    request(server, "/api/v2/creator/asset", headers=headers, status=403)
    request(server, "/media", headers=headers, status=404)
    conn = HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        conn.request("GET", "/panel")
        response = conn.getresponse()
        assert response.status == 200 and "Deprecation" not in response.headers
        assert response.headers.get_content_type() == "text/html"
        assert response.read()
    finally:
        conn.close()


def test_place_template_and_binary_photo(server):
    headers = {**SANDBOX, SERVER_ID: server.server_id}
    _, place = request(server, "/api/v2/places", headers=headers, payload={"name": "room"}, status=201)
    path = "/api/v2/places/" + place["id"]
    _, updated = request(server, path, headers=headers, payload={"name": "new"}, method="PATCH")
    assert updated["name"] == "new"
    conn = HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        conn.request("POST", path + "/photos", png(), {**headers, "Content-Type": "image/png"})
        response = conn.getresponse()
        photo = json.loads(response.read())
        assert response.status == 201, photo
        photo_path = path + "/photos/" + photo["data"]["id"]
        conn.request("GET", photo_path, headers=SANDBOX)
        response = conn.getresponse()
        assert response.status == 200 and response.headers.get_content_type() == "image/png"
        assert response.headers.get_all("X-Content-Type-Options") == ["nosniff"]
        assert response.read().startswith(b"\x89PNG")
    finally:
        conn.close()
    request(server, photo_path, method="DELETE", headers=headers)
    request(server, path, method="DELETE", headers=headers)
    request(server, path, status=404)
