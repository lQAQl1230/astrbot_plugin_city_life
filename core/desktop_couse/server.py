"""Independent loopback HTTP IPC with CSPRNG bearer token (isolated from city_life 6.0 server_id)."""

from __future__ import annotations

import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import threading
from typing import Any
from urllib.parse import urlparse

from .config import TOKEN_FILE
from .state import BrokerCoordinator


def load_or_create_token(path: Path = TOKEN_FILE) -> str:
    """Create a fresh CSPRNG secret stored only in the local lab directory with user-only ACL."""
    token = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token, encoding="utf-8")
    if os.name == "nt":
        user = os.environ.get("USERNAME", "")
        if user:
            try:
                subprocess.run(
                    ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(R,W)"],
                    capture_output=True,
                    timeout=3,
                )
            except Exception:
                pass
    return token


class BrokerHTTPServer:
    """Minimal authenticated loopback-only control server."""

    def __init__(
        self,
        coordinator: BrokerCoordinator,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        token: str | None = None,
        max_concurrent: int = 16,
    ):
        if host not in {"127.0.0.1", "localhost"}:
            raise ValueError("Broker IPC must bind to loopback only")
        self.coordinator = coordinator
        self.host = host
        self.token = token or secrets.token_urlsafe(32)
        self._sem = threading.BoundedSemaphore(max(1, int(max_concurrent)))
        self._httpd = ThreadingHTTPServer((host, port), self._make_handler())
        self.port = int(self._httpd.server_address[1])

    def _make_handler(self):
        broker = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 5.0

            def log_message(self, _format: str, *_args: Any) -> None:
                return

            def _reply(self, code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def _check_auth(self) -> tuple[bool, int, str]:
                host = self.headers.get("Host", "")
                expected_hosts = {f"127.0.0.1:{broker.port}", f"localhost:{broker.port}"}
                if host not in expected_hosts:
                    return False, 403, "invalid_host"
                origin = self.headers.get("Origin", "")
                if origin:
                    parsed = urlparse(origin)
                    if parsed.hostname not in {"127.0.0.1", "localhost"}:
                        return False, 403, "invalid_origin"
                auth = self.headers.get("Authorization", "")
                if not auth.startswith("Bearer "):
                    return False, 401, "missing_token"
                supplied = auth[7:]
                if not hmac.compare_digest(supplied, broker.token):
                    return False, 401, "invalid_token"
                return True, 200, "ok"

            def do_GET(self) -> None:
                ok, code, reason = self._check_auth()
                if not ok:
                    self._reply(code, {"ok": False, "error": reason})
                    return
                path = urlparse(self.path).path
                if path == "/broker/status":
                    self._reply(200, {"ok": True, **broker.coordinator.snapshot()})
                    return
                self._reply(404, {"ok": False, "error": "not_found"})

            def do_POST(self) -> None:
                if not broker._sem.acquire(blocking=False):
                    self._reply(503, {"ok": False, "error": "server_busy"})
                    return
                try:
                    ok, code, reason = self._check_auth()
                    if not ok:
                        self._reply(code, {"ok": False, "error": reason})
                        return
                    if self.headers.get("Transfer-Encoding"):
                        self._reply(400, {"ok": False, "error": "transfer_encoding_not_supported"})
                        return
                    raw_len = self.headers.get("Content-Length", "0")
                    try:
                        length = int(raw_len)
                    except (TypeError, ValueError):
                        self._reply(400, {"ok": False, "error": "invalid_content_length"})
                        return
                    if length < 0 or length > 64 * 1024:
                        self._reply(413, {"ok": False, "error": "payload_too_large"})
                        return
                    raw = self.rfile.read(length) if length else b"{}"
                    try:
                        data = json.loads(raw.decode("utf-8"))
                        if not isinstance(data, dict):
                            raise ValueError("JSON object expected")
                    except Exception:
                        self._reply(400, {"ok": False, "error": "invalid_json"})
                        return

                    path = urlparse(self.path).path
                    if path == "/broker/revoke":
                        reason_text = str(data.get("reason") or "ipc_revoke")[:64]
                        new_epoch = broker.coordinator.revoke(reason_text, handback=True)
                        self._reply(200, {"ok": True, "epoch": new_epoch, **broker.coordinator.snapshot()})
                        return
                    if path == "/broker/finish":
                        report = broker.coordinator.finish(str(data.get("reason") or "ipc_finish")[:64])
                        self._reply(200, {"ok": True, "report": report, **broker.coordinator.snapshot()})
                        return
                    self._reply(404, {"ok": False, "error": "not_found"})
                finally:
                    broker._sem.release()

        return _Handler

    def serve_forever(self) -> None:
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
