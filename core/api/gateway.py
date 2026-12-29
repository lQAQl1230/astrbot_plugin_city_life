"""Single loopback HTTP boundary for legacy, WebUI, Edge and remote engines."""
import json
import re
import sqlite3
from http.server import BaseHTTPRequestHandler
from uuid import uuid4
from urllib.parse import urlparse

from .routes import DEFAULT_LIMIT, MIB, ROUTE_DOMAINS, resolve

_HOST = re.compile(r"::1|(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?", re.I | re.ASCII)
_ORIGIN = re.compile(r"https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?", re.I | re.ASCII)
_EXTENSION = re.compile(r"(?:chrome-extension|extension)://[a-zA-Z0-9_-]+")
_SERVER_ID = "X-CityLife-Server-Id"
_PAIR_TOKEN = "X-CityLife-Pair-Token"


def gateway_info():
    return {"gateway_version": "6.0", "route_domains": ROUTE_DOMAINS.copy()}


def _valid(pattern, value):
    match = pattern.fullmatch(value)
    return match is not None and int(match[1] or 0) <= 65535


def _single(headers, name, default=""):
    # Standalone panel adapters may receive a plain mapping.
    if hasattr(headers, "get_all") and len(headers.get_all(name, [])) > 1:
        return None
    return headers.get(name, default)


def _allowed(handler, server, access, *, v2):
    headers = handler.headers
    host = _single(headers, "Host")
    origin = _single(headers, "Origin")
    site = _single(headers, "Sec-Fetch-Site", "same-origin")
    if (handler.client_address[0] not in ("127.0.0.1", "::1") or not host
            or not _valid(_HOST, host) or origin is None):
        return False
    if v2 and host.lower() not in (f"127.0.0.1:{server.port}", f"localhost:{server.port}", f"[::1]:{server.port}"):
        return False
    if site not in ("none", "same-origin", "same-site", "cross-site"):
        return False
    if access == "same-origin":
        return origin == "http://" + host and site == "same-origin"
    if site == "cross-site" and not origin and access not in ("export", "extension", "static"):
        # Legacy <img> loads in the iframe omit Origin. Never apply this
        # exception to JSON reads, creator assets or write requests.
        return (access == "image" and handler.command == "GET"
                and _single(headers, "Sec-Fetch-Dest") == "image"
                and _single(headers, "Sec-Fetch-Mode") == "no-cors")
    if access == "pair":
        return not origin or _valid(_ORIGIN, origin) or bool(_EXTENSION.fullmatch(origin))
    if origin == "null":
        return access != "local"
    if not origin:
        return access != "panel"
    return _valid(_ORIGIN, origin)


def panel_permitted(handler, server, path, *, same_origin=False):
    """Share the HTTP policy with direct music calls and sensitive reading operations."""
    route = resolve("POST", path)
    access = "same-origin" if same_origin else route.access
    if not _allowed(handler, server, access, v2=True):
        return False
    if _single(handler.headers, _SERVER_ID) != server.server_id:
        return False
    if same_origin:
        return True
    length = _single(handler.headers, "Content-Length")
    return bool(length and re.fullmatch("[0-9]{1,16}", length) and 0 < int(length) <= route.limit)


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return fields


class GatewayHandler(BaseHTTPRequestHandler):
    """Subclasses supply the engine host (app) and the in-process v1 adapter."""

    route = None
    parsed = None
    allowed = False
    v2 = False
    access = "default"
    cache_control = "no-store"

    def _send_json(self, code, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_bytes(raw, "application/json; charset=utf-8", code=code)

    def send_bytes(self, raw, mime, *, code=200):
        if code == 200 and self.parsed and self.parsed.path == "/media":
            self.cache_control = "public, max-age=300"
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def reply(self, status, data=None, error=None):
        if self.v2:
            payload = dict(ok=error is None, data=data, error=error, request_id=self.request_id)
        else:
            payload = dict(ok=False, error=error)
            if self.parsed.path == "/owner_state/observe" and status == 403:
                payload["updated"] = False
        self._send_json(status, payload)

    def end_headers(self):
        # The base class can also send protocol errors before routing starts.
        if self.parsed is not None:
            path = self.parsed.path
            if self.route and not self.v2:
                self.send_header("Deprecation", "true")
                self.send_header("X-CityLife-Route-Domain", self.route.domain)
            if self.v2:
                self.send_header("X-Request-Id", self.request_id)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", self.cache_control)
            self.send_header("Vary", "Origin")
            if self.allowed and self.access != "extension":
                self._cors(path)
        super().end_headers()

    def _cors(self, path):
        origin = self.headers.get("Origin", "")
        methods, headers = "GET, POST, OPTIONS", "Content-Type"
        reader = path.startswith("/api/v2/open-read/")
        if self.access == "pair":
            methods, headers = "POST, OPTIONS", "Content-Type, " + _PAIR_TOKEN
        elif self.v2:
            headers += ", " + _SERVER_ID
            if not reader:
                methods = "GET, POST, PATCH, DELETE, OPTIONS"
            if path == "/api/v2/creator/asset":
                headers += ", Range"
                self.send_header("Access-Control-Expose-Headers", "Content-Range, Accept-Ranges")
        elif path == "/owner_state/observe":
            methods = "POST, OPTIONS"
        elif path not in ("/trpg", "/tavern") and not path.startswith("/tavern/"):
            origin = "*"
        if not reader and path != "/owner_state/observe":
            self.send_header("Cross-Origin-Resource-Policy", "cross-origin")
        if origin:
            self.send_header("Access-Control-Allow-Origin", "*" if origin == "null" and not reader else origin)
        self.send_header("Access-Control-Allow-Methods", methods)
        self.send_header("Access-Control-Allow-Headers", headers)

    def authorize_export(self, cid, pid, query):
        # A browser navigation from the iframe may omit Origin. Never pack
        # such a download until a project-bound ticket has been consumed.
        from .. import creator_studio

        if "ticket" in query or (not self.headers.get("Origin") and self.headers.get("Sec-Fetch-Site") == "cross-site"):
            return creator_studio.consume_ticket(self.app.engine, cid, pid, query.get("ticket", [""])[0])
        return True

    def _reject(self, status, error):
        self.close_connection = True
        self.reply(status, error=error)
        # A close with unread POST data can reset the socket on Windows.
        # Never allocate or wait for the full length of an untrusted upload.
        try:
            self.connection.settimeout(0.2)
            remaining = min(self.length, 65536)
            while remaining:
                chunk = self.rfile.read1(remaining)
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass

    def _read_body(self):
        if self.length:
            self.connection.settimeout(20)
        raw = self.rfile.read(self.length)
        if len(raw) != self.length:
            raise ValueError("Incomplete request")
        if self.command in ("POST", "PATCH") and self.route and self.route.body != "auto":
            if self.headers.get_content_type() != "application/json":
                if self.route.body == "photo":
                    return raw
                raise ValueError("Expected application/json")
            if not raw:
                raise ValueError("Empty request")
        if not raw:
            if self.access in ("panel", "same-origin"):
                raise ValueError("Empty request")
            return {}
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
        if not isinstance(data, dict):
            raise ValueError("请求内容须为 JSON 对象")
        return data

    def _dispatch(self):
        self.request_id = uuid4().hex
        self.length = 0
        try:
            self.parsed = urlparse(self.path)
        except ValueError:
            return self._send_json(400, {"ok": False, "error": "Invalid request path"})
        path = self.parsed.path
        self.v2 = path.startswith("/api/v2/")
        method = self.command
        if method == "OPTIONS":
            method = self.headers.get("Access-Control-Request-Method", "GET")
        self.route = resolve(method, path)
        if self.command == "OPTIONS" and not self.route:
            self.route = resolve("POST", path)
        self.access = self.route.access if self.route else "default"
        if not self.v2 and not self.route and method == "GET":
            self.access = "static"

        length = _single(self.headers, "Content-Length", "0")
        if "Transfer-Encoding" in self.headers or not length or not re.fullmatch("[0-9]{1,16}", length):
            return self._reject(400, "Invalid request framing")
        self.length = int(length)
        self.allowed = _allowed(self, self.app, self.access, v2=self.v2)
        if not self.allowed:
            return self._reject(403, "Private API requires local loopback origin" if self.v2 else "forbidden")
        if self.length > (self.route.limit if self.route else DEFAULT_LIMIT):
            return self._reject(413, "Request exceeds upload limit" if self.v2 else "请求过大")
        if self.command == "OPTIONS":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.v2:
            if self.access == "pair":
                if not _single(self.headers, _PAIR_TOKEN):
                    return self._reject(403, "Pairing required")
            elif method != "GET" or self.access == "private":
                if _single(self.headers, _SERVER_ID) != self.app.server_id:
                    return self._reject(409, "Server identity mismatch")
            if not self.route:
                if any(resolve(verb, path) for verb in ("GET", "POST", "PATCH", "DELETE")):
                    return self._reject(405, "Method not allowed")
                return self._reject(404, "Unknown v2 route")
        try:
            data = self._read_body()
        except (ValueError, RecursionError, OSError) as exc:
            return self.reply(400, error="Invalid JSON request" if self.v2 else str(exc))
        if not self.v2:
            return self.legacy(self.route.endpoint if self.route else None, self.parsed, data)
        if path == "/api/v2/creator/action":
            # Escaped workflow JSON may expand sixfold. Clips use the full route limit.
            limit = 7 * MIB if data.get("action") == "upload_i2v_workflow" else 65536
            if self.length > limit and data.get("action") != "attach_clip":
                return self.reply(413, error="Request exceeds upload limit")
        try:
            self.route.endpoint(self, self.app, data, self.reply)
        except KeyError:
            self.reply(404, error="Resource not found")
        except sqlite3.IntegrityError:
            self.reply(409, error="Resource conflict")
        except (ValueError, TypeError, OverflowError, RecursionError, sqlite3.ProgrammingError):
            self.reply(400, error="Invalid request")
        except Exception:
            self.reply(500, error="Request failed")

    do_GET = do_POST = do_PATCH = do_DELETE = do_OPTIONS = _dispatch
