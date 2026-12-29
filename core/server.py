"""Lightweight local HTTP server so multiple AstrBot instances & Coopanion share one engine."""

from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import re
import threading
from uuid import uuid4
from .place_service import PlaceService
from .api.places import dispatch
from .api.phase2 import Phase2
from .api.phase3 import Phase3
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse, unquote

from . import play_feedback, tavern, trpg
from .comfy_bridge import safe_media_path
from .engine import CityLifeEngine
from .owner_observer import OwnerObserverService, observation_fields
from .plan_jobs import PlanJobs
from .models import CityMap, now_in_tz


def _local_observation_request(address: str, origins: list[str], *, allow_null: bool = False) -> bool:
    if address not in ("127.0.0.1", "::1", "localhost"):
        return False
    if not origins or (allow_null and origins == ["null"]):
        return True
    if len(origins) != 1:
        return False
    match = re.fullmatch(r"https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?",
                         origins[0], re.IGNORECASE | re.ASCII)
    return match is not None and int(match[1] or 0) <= 65535

try:
    from astrbot.api import logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
    logger = _NullLogger()


def _leisure_llm(engine, cid):
    routes = getattr(engine, "cloud_models", None)
    if not routes or cid not in getattr(engine, "leisure_ai_ids", ()):
        return None

    def reply(system, prompt):
        return routes.sync("leisure", prompt, lambda: cid not in engine.leisure_ai_ids,
                           system=system, tokens=160, timeout=12)
    return reply


def _table_result(engine, app, action, result):
    """Run the same post-commit feedback for HTTP and embedded actions."""
    try:
        session = result.get("session") or {}
        if app == "trpg":
            if action == "advance_chapter" or session.get("status") == "finished":
                play_feedback.emit_trpg_event(engine, session, chapter_archived=action == "advance_chapter")
        elif action == "create_pet_card":
            card = result["card"]
            play_feedback.emit_tavern_card(engine, card["author_id"], card["card_id"])
        elif session.get("status") == "finished":
            play_feedback.emit_tavern_session(engine, session)
    except Exception:
        pass  # Feedback cannot invalidate a committed game.
    return result


def trpg_action(engine, data, **kwargs):
    result = _trpg_action(engine, data, **kwargs)
    return _table_result(engine, "trpg", data["action"], result)


def _trpg_action(engine, data, *, local_request=False, panel_fetch=False):
    """Only forward game inputs. Dice, revisions and model routes stay server-side."""
    db = engine.storage
    action = data["action"]
    cid = data.get("character_id", "")
    fields = {k: v for k, v in data.items() if k not in ("action", "character_id")}

    def options(*names):
        return {k: fields[k] for k in names if k in fields}

    if action == "update_settings":
        settings = fields.get("settings", fields)
        if not isinstance(settings, dict):
            raise ValueError("跑团设置须为对象")
        return dict(settings=trpg.update_settings(db, settings))
    if action == "create_module":
        return dict(module=trpg.create_module(db, fields.get("module", fields)))
    if action == "import_module_json":
        return dict(module=trpg.import_module_json(db, data["raw_json"]))
    if action == "export_module_json":
        return dict(raw_json=trpg.export_module_json(db, data["module_id"]))
    if action == "list_pet_modules":
        return dict(modules=[dict(name=m["name"], module_id=m["module_id"])
                             for m in trpg.list_modules(db) if m["source"] == "pet" and m["author_id"] == cid])
    if action == "author_pet_module":
        if not isinstance(cid, str) or not cid or cid == "owner" or fields.pop("author_id", cid) != cid:
            raise ValueError("桌宠与作者不一致")
        mid = fields.pop("module_id", "")
        payload = fields.get("module", fields.get("payload", fields))
        if (not isinstance(payload, dict) or not payload or
                (payload is not fields and len(fields) != 1) or
                payload.keys() - {"name", "tagline", "hook", "opening", "tags", "acts", "clues",
                                  "ruleset", "recommended_mode"}):
            raise ValueError("无效的原创模组字段")
        return dict(module=trpg.author_pet_module(db, cid, payload, module_id=mid))
    if action == "delete_module":
        if "author_id" in data or (cid not in ("", "owner") and not (local_request and panel_fetch)):
            raise ValueError("仅限主人管理模组")
        return dict(deleted=trpg.delete_module(db, data["module_id"]))
    if action == "create_session":
        return dict(session=trpg.create_session(db, data["module_id"], data["participants"],
                    **options("campaign_mode", "kp_mode", "kp_id", "max_rounds", "sheets", "ruleset", "autonomous")))
    if action == "set_campaign_controls":
        return dict(session=trpg.set_campaign_controls(db, data["session_id"], **options("paused", "autonomous")))
    if action == "player_action":
        return dict(session=trpg.player_action(db, data["session_id"], data["player_id"], data["text"],
                                               **options("skill")))
    if action == "kp_narrate":
        if type(data.get("advance_act", False)) is not bool:
            raise ValueError("推进幕次须为布尔值")
        return dict(session=trpg.kp_narrate(db, data["session_id"], **options(
            "text", "kp_id", "player_id", "skill", "dc_or_mod", "clue_id", "advance_act")))
    if action == "run_pet_turn":
        pet = data.get("cid") or data.get("player_id") or cid
        return dict(session=trpg.run_pet_turn(db, data["session_id"], pet, llm_fn=_leisure_llm(engine, pet)))
    if action == "advance_chapter":
        return dict(session=trpg.advance_chapter(db, data["session_id"], **options("title", "summary", "rest")))
    if action == "finish_session":
        return dict(session=trpg.finish_session(db, data["session_id"]))
    if action == "delete_session":
        return dict(deleted=trpg.delete_session(db, data["session_id"]))
    if action == "create_invite":
        return dict(invite=trpg.create_invite(db, data["from_id"], data["to_ids"], data["module_id"],
                                               **options("campaign_mode", "message", "kp_mode", "kp_id")))
    if action == "list_invites":
        return dict(invites=trpg.list_invites(db, cid))
    if action == "respond_invite":
        return trpg.respond_invite(db, data["invite_id"], data["responder_id"], data["accept"])
    raise ValueError("未知跑团操作")


def tavern_action(engine, data, **kwargs):
    result = _tavern_action(engine, data, **kwargs)
    return _table_result(engine, "tavern", data["action"], result)


def _tavern_action(engine, data, *, local_request=False, panel_fetch=False):
    """Shared by HTTP and the embedded chat gateway."""
    db = engine.storage
    action = data["action"]
    cid = data.get("character_id", "")
    if action in ("create_pet_card", "update_pet_card", "list_pet_cards"):
        if action == "list_pet_cards" and "character_id" not in data:
            cid = data.get("author_id")
        if not isinstance(cid, str) or not cid.strip() or cid == "owner":
            raise ValueError("缺少有效的桌宠身份")
        if "author_id" in data and cid != data["author_id"]:
            raise ValueError("桌宠与作者不一致")
        # Tavern validates the profile or built-in pet ID on every operation.
        if action == "list_pet_cards":
            return dict(cards=[dict(name=c["name"], card_id=c["card_id"])
                               for c in tavern.list_pet_cards(db, cid)])
        keys = {"action", "author_id", "character_id"}
        if action == "update_pet_card":
            keys.add("card_id")
        if "card" in data and data.keys() - keys - {"card"}:
            raise ValueError("未知的酒馆卡参数")
        card = data.get("card", {k: v for k, v in data.items() if k not in keys})
        if action == "create_pet_card":
            return dict(card=tavern.create_pet_card(db, cid, card))
        return dict(card=tavern.update_pet_card(db, cid, data["card_id"], card))
    if action in ("update_card", "delete_card"):
        # The panel includes its selected pet as viewing context, even on delete.
        if not local_request or "author_id" in data or (cid not in ("", "owner") and not panel_fetch):
            raise ValueError("仅限主人面板管理角色卡")
        target = tavern._find(tavern.list_cards(db), "card_id", data["card_id"])
        if target["source"] == "builtin" or (action == "update_card" and target["source"] == "pet"):
            raise ValueError("内置卡不可删改，原创卡仅可由作者修订")
    if action in ("create_card", "update_card"):
        card = data.get("card", data)
        if not isinstance(card, dict):
            raise ValueError("角色卡须为对象")
        if action == "create_card":
            return dict(card=tavern.create_card(db, card))
        return dict(card=tavern.update_card(db, data["card_id"], card))
    if action == "delete_card":
        return dict(deleted=tavern.delete_card(db, data["card_id"]))
    if action == "import_json":
        if not isinstance(data["raw_json"], str):
            raise ValueError("请提供 JSON 文本")
        return dict(card=tavern.import_card_json(db, data["raw_json"]))
    if action == "import_png":
        raw = base64.b64decode(data["png_b64"], validate=True)
        return dict(card=tavern.import_card_png(db, engine.data_dir, raw, data.get("filename", "")))
    if action == "update_settings":
        settings = data.get("settings", {k: v for k, v in data.items() if k not in ("action", "character_id")})
        if not isinstance(settings, dict):
            raise ValueError("酒馆设置须为对象")
        return dict(settings=tavern.update_settings(db, settings))
    if action == "create_session":
        masks = data.get("masks") or {}
        if not isinstance(masks, dict) or any(not isinstance(v, dict) for v in masks.values()):
            raise ValueError("马甲设置无效")
        return dict(session=tavern.create_session(db, data["card_id"], data["participants"],
                                                 data.get("play_mode"), masks, data.get("host_id")))
    if action == "append_turn":
        return dict(session=tavern.append_turn(db, data["session_id"], data["speaker_id"],
                                              data["text"], data.get("speaker_name", "")))
    if action == "run_pet_turn":
        pet = data.get("cid") or cid
        return dict(session=tavern.run_pet_turn(db, data["session_id"], pet, llm_fn=_leisure_llm(engine, pet)))
    if action == "finish_session":
        return dict(session=tavern.finish_session(db, data["session_id"]))
    if action == "delete_session":
        return dict(deleted=tavern.delete_session(db, data["session_id"]))
    if action == "create_invite":
        return dict(invite=tavern.create_invite(db, data["from_id"], data["to_ids"], data["card_id"],
                                                data.get("play_mode"), data.get("message", "")))
    if action == "list_invites":
        return dict(invites=tavern.list_invites(db, cid, pending_only=data.get("pending_only") is True))
    if action == "respond_invite":
        return tavern.respond_invite(db, data["invite_id"], data["responder_id"], data["accept"])
    raise ValueError("未知酒馆操作")


class CityLifeHTTPServer:
    """Thread-backed local HTTP JSON bridge bound strictly to 127.0.0.1."""

    def __init__(
        self, engine: CityLifeEngine, host: str = "127.0.0.1", port: int = 8765,
        *, career_llm_fn=None, fetcher=None, vision_fn=None,
    ) -> None:
        self.bili_stop=threading.Event()
        from .music_live import LiveMusic
        self.live_music = LiveMusic()
        from .listening import Listening
        self.listening = Listening(engine)
        self.jobs = PlanJobs()
        self.engine = engine
        self.server_id = uuid4().hex
        self.requested_port = port
        self.places = PlaceService(engine.storage, engine.data_dir)
        if vision_fn is not None:
            engine.scenes.vision_fn = vision_fn
        self.phase2 = Phase2(engine)
        self.phase3 = Phase3(engine, self.places, fetcher)
        self.host = host
        self.port = port
        self.career_llm_fn = career_llm_fn
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._loop = asyncio.new_event_loop()
        self._loop_thread: threading.Thread | None = None

    def diagnose(self):
        engine = self.engine
        settings = engine.get_panel_settings()
        board = str(getattr(engine, 'social_board_path', '') or '')
        return {
            'server_id': self.server_id, 'engine_mode': getattr(engine, 'runtime_mode', 'embedded'),
            'port': self.port, 'requested_port': self.requested_port,
            'degraded': bool(getattr(engine, 'runtime_degraded', False)),
            'degradation_reason': getattr(engine, 'runtime_degradation_reason', ''),
            'comfyui': {'enabled': bool(settings.get('enable_comfy_render')), 'connectivity': 'not_probed',
                        'suggestion': 'Enable rendering and verify ComfyUI service'},
            'weather': {'cached': engine.storage.load_weather(now_in_tz(engine.tz_name).date().isoformat()) is not None,
                        'connectivity': 'not_probed', 'suggestion': 'Refresh weather when cache is missing'},
            'map': {'available': engine.storage.load_city_map() is not None, 'suggestion': 'Import a city map if unavailable'},
            'social_board': {'configured': bool(board), 'exists': bool(board and Path(board).is_file()),
                             'suggestion': 'Use the same explicit local board path for all companions'},
        }

    def start(self) -> None:
        if self._httpd is not None:
            return
        self._loop_thread = threading.Thread(
            target=self._loop.run_forever, name="city-life-async-loop", daemon=True
        )
        self._loop_thread.start()

        server = self
        engine = self.engine
        loop = self._loop
        career_llm_fn = self.career_llm_fn

        def _economy_payload(cid: str, limit=None, before=None) -> dict[str, Any]:
            raw = (engine.storage.get_economy(cid) if limit is None else
                   engine.storage.wallet_snapshot(cid, limit=limit, before=before))
            wallet = raw["wallet"]
            economy = {
                "balance": float(wallet["balance"]),
                "daily_allowance": float(wallet["allowance_daily"]),
                "transactions": [
                    {
                        "amount": float(entry["amount"]),
                        "note": entry.get("note") or entry.get("kind") or "收支",
                        "at": entry.get("created_at", ""),
                        "income_source": entry.get("income_source", ""),
                    }
                    for entry in raw["ledger_entries"]
                ],
                "gifts": [
                    {
                        "gift_id": g["gift_id"],
                        "name": g["name"],
                        "delivered": g.get("status") == "delivered",
                        "status": g.get("status", "held"),
                        "price": float(g.get("price", 0)),
                        "bought_poi_id": g.get("bought_poi_id", ""),
                    }
                    for g in raw["gifts"]
                ],
            }
            if limit is not None:
                economy.update(next_before=raw["next_before"], latest_id=raw["latest_id"])
                return {"ok": True, "economy": economy}
            career_state = engine.get_career_panel_state(cid, wallet=wallet)
            return {
                "ok": True,
                **raw,
                "economy": economy,
                "loan": career_state["loan"],
                "career": career_state["career"],
            }

        def _transports_payload(cid, modes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
            raw_modes = [m.to_dict() for m in engine.get_transport_modes()] if modes is None else modes
            ui_modes = [
                {
                    "id": m["mode_id"],
                    "mode_id": m["mode_id"],
                    "name": m["name"],
                    "speed_kmh": m["speed_kmh"],
                    "max_walk_km": m["max_distance_km"],
                    "max_distance_km": m["max_distance_km"],
                    "cost": m["base_cost"],
                    "base_cost": m["base_cost"],
                    "cost_per_km": m.get("cost_per_km", 0),
                    "wait_minutes": m.get("wait_minutes", 0),
                    "enabled": bool(m.get("enabled", True)),
                    "rain_available": bool(m.get("rain_allowed", True)),
                    "rain_allowed": bool(m.get("rain_allowed", True)),
                    "preferred_station": m.get("preferred_station", ""),
                }
                for m in raw_modes
            ]
            return {"ok": True, "transport_modes": raw_modes, "transports": ui_modes,
                    "unlocked_transports": [m.to_dict() for m in engine.character_modes(cid, unlocked_only=True)]}

        def _normalise_schedule_payload(payload: dict[str, Any]) -> dict[str, Any]:
            raw = dict(payload.get("owner_schedule", payload))
            status_map = {"work": "busy", "free": "free", "rest": "sleep"}
            today_key = now_in_tz(engine.tz_name).strftime("%Y-%m-%d")

            def _conv_slot(slot: dict[str, Any], override_day: str = "") -> dict[str, Any]:
                if "start_hhmm" in slot and "end_hhmm" in slot:
                    end_val = "00:00" if slot["end_hhmm"] == "24:00" else slot["end_hhmm"]
                    return {**slot, "end_hhmm": end_val}
                end_raw = str(slot.get("end", "24:00"))
                state_raw = str(slot.get("status", "free"))
                return {
                    "start_hhmm": str(slot.get("start", "00:00")),
                    "end_hhmm": "00:00" if end_raw == "24:00" else end_raw,
                    "state": status_map.get(state_raw, state_raw),
                    "poi_id": str(slot.get("poi_id", "")),
                    "note": str(slot.get("note", "")),
                    "override_date": override_day or str(slot.get("override_date", "")),
                }

            result: dict[str, Any] = {
                "city_name": str(raw.get("city_name", "")),
                "weekday": [_conv_slot(s) for s in (raw.get("weekday") or [])],
                "weekend": [_conv_slot(s) for s in (raw.get("weekend") or [])],
                "overrides": {
                    day: [_conv_slot(s, day) for s in slots]
                    for day, slots in (raw.get("overrides") or {}).items()
                },
            }
            if "today" in raw:
                today_slots = [_conv_slot(s, today_key) for s in (raw.get("today") or [])]
                if today_slots:
                    result["overrides"][today_key] = today_slots
                else:
                    result["overrides"].pop(today_key, None)
            if "override_date" in raw:
                result["override_date"] = raw["override_date"]
            return result

        class Handler(BaseHTTPRequestHandler):
            def end_headers(self) -> None:
                path = urlparse(self.path).path
                is_table_app = path in ("/tavern", "/trpg") or path.startswith("/tavern/")
                if path.startswith("/api/v2/open-read/"):
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Vary", "Origin")
                    if path == "/api/v2/open-read/edge-share" and getattr(self, "reader_origin", ""):
                        self.send_header("Access-Control-Allow-Origin", self.reader_origin)
                        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
                        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-CityLife-Pair-Token")
                    elif path in ("/api/v2/open-read/state", "/api/v2/open-read/action") and getattr(self, "reader_origin", ""):
                        self.send_header("Access-Control-Allow-Origin", self.reader_origin)
                        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-CityLife-Server-Id")
                elif path == "/owner_state/observe" or is_table_app:
                    origins = self.headers.get_all("Origin", [])
                    allowed = self._allow_table_app() if is_table_app else _local_observation_request(self.client_address[0], origins)
                    if allowed and is_table_app:
                        self.send_header("Cross-Origin-Resource-Policy", "cross-origin")
                    if allowed and origins:
                        self.send_header("Access-Control-Allow-Origin", "*" if origins[0] == "null" else origins[0])
                        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS" if is_table_app else "POST, OPTIONS")
                        self.send_header("Access-Control-Allow-Headers", "Content-Type")
                    self.send_header("Vary", "Origin")
                    self.send_header("Cache-Control", "no-store")
                elif not path.startswith("/api/v2/"):
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type")
                else:
                    origin = str(self.headers.get("Origin") or "").strip()
                    if origin == "null":
                        self.send_header("Access-Control-Allow-Origin", "*")
                        self.send_header("Vary", "Origin")
                    else:
                        parsed_origin = urlparse(origin)
                        if parsed_origin.scheme in ("http", "https") and parsed_origin.hostname in ("127.0.0.1", "localhost", "::1"):
                            self.send_header("Access-Control-Allow-Origin", origin)
                            self.send_header("Vary", "Origin")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Cross-Origin-Resource-Policy", "cross-origin")
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
                    allowed_headers = "Content-Type, X-CityLife-Server-Id"
                    if path == "/api/v2/creator/asset":
                        allowed_headers += ", Range"
                        self.send_header("Access-Control-Expose-Headers", "Content-Range, Accept-Ranges")
                    self.send_header("Access-Control-Allow-Headers", allowed_headers)
                super().end_headers()

            def do_OPTIONS(self) -> None:  # noqa: N802
                if urlparse(self.path).path.startswith("/api/v2/open-read/"):
                    dispatch(self, server)
                    return
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _media(self, qs: dict[str, list[str]]) -> None:
                date_val = (qs.get("date") or [""])[0]
                cid = (qs.get("character_id") or [""])[0]
                filename = (qs.get("file") or [""])[0]
                try:
                    target = safe_media_path(engine.data_dir, date_val, cid, filename)
                except ValueError:
                    target = None
                if target is None or not target.is_file():
                    self._send_json(404, {"ok": False, "error": "配图不存在"})
                    return
                raw = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "image/png")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "public, max-age=300")
                self.end_headers()
                self.wfile.write(raw)

            def _panel(self, path: str) -> None:
                root = (Path(__file__).resolve().parents[1] / "views" / "city_life_panel").resolve()
                relative = unquote(path, encoding="utf-8", errors="strict").removeprefix("/panel").lstrip("/") or "index.html"
                target = (root / relative).resolve()
                if not target.is_relative_to(root) or not target.is_file():
                    self._send_json(404, {"ok": False, "error": "页面文件不存在"})
                    return
                raw = target.read_bytes()
                if path in {"/", "/panel"}:
                    raw = raw.replace(b"<head>", b'<head><base href="/panel/">', 1)
                self.send_response(200)
                content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                if content_type.startswith("text/") or content_type == "application/javascript":
                    content_type += "; charset=utf-8"
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _run(self, coroutine: Any) -> Any:
                return asyncio.run_coroutine_threadsafe(coroutine, loop).result(timeout=600)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                if self.path in ("/api/v2/phone/music/live","/api/v2/bookstores"):
                    self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _discard_small_body(self):
                # Closing a socket with an unread POST can lose the 403 on Windows.
                self.close_connection = True
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if 0 < size <= 4096:
                        self.connection.settimeout(0.5)
                        self.rfile.read(size)
                except (OSError, ValueError):
                    pass

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0:
                    return {}
                raw = self.rfile.read(length).decode("utf-8")
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError("请求内容须为 JSON 对象")
                return data

            def _allow_table_app(self) -> bool:
                # AstrBot's sandboxed iframe sends a single opaque Origin.
                origins = self.headers.get_all("Origin", [])
                if not _local_observation_request(self.client_address[0], origins, allow_null=True):
                    return False
                hosts = self.headers.get_all("Host", [])
                if len(hosts) != 1:
                    return False
                match = re.fullmatch(r"::1|(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?",
                                     hosts[0], re.IGNORECASE | re.ASCII)
                return match is not None and int(match[1] or 0) <= 65535

            def do_GET(self) -> None:  # noqa: N802
                if dispatch(self, server):
                    return
                parsed = urlparse(self.path)
                try:
                    if parsed.path in ("/tavern", "/trpg") or parsed.path.startswith("/tavern/avatar/"):
                        if not self._allow_table_app():
                            return self._send_json(403, {"ok": False, "error": "forbidden"})
                    qs = parse_qs(parsed.query, encoding="utf-8", errors="strict",
                                  keep_blank_values=parsed.path == "/economy")
                    if parsed.path in {"/", "/panel"} or parsed.path.startswith("/panel/"):
                        self._panel(parsed.path)
                    elif parsed.path in ("/tavern", "/trpg"):
                        cid = qs.get("character_id", [""])[0]
                        app = trpg if parsed.path == "/trpg" else tavern
                        self._send_json(200, dict(ok=True, **app.snapshot(engine.storage, cid)))
                    elif parsed.path.startswith("/tavern/avatar/"):
                        name = parsed.path[len("/tavern/avatar/"):]
                        folder = Path(engine.data_dir).resolve() / "tavern_cards"
                        file = folder / name
                        if (parsed.params or not re.fullmatch(r"[0-9a-f]{32}\.png", name)
                                or file.resolve() != file or not file.is_file()):
                            return self._send_json(404, {"ok": False, "error": "封面不存在"})
                        raw = file.read_bytes()
                        self.send_response(200)
                        self.send_header("Content-Type", "image/png")
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                    elif parsed.path == "/plan/status":
                        job = server.jobs.get((qs.get("id") or [""])[0])
                        if job is None:
                            self._send_json(404, {"error": "任务已过期，请刷新查看已保存的剧本"})
                        else:
                            self._send_json(200, job)
                    elif parsed.path == "/settings":
                        self._send_json(200, {"ok": True, "settings": engine.get_panel_settings()})
                    elif parsed.path == "/owner_schedule":
                        from .city_calendar import festival_panel
                        self._send_json(200, {
                            "ok": True,
                            "today_date": now_in_tz(engine.tz_name).strftime("%Y-%m-%d"),
                            "owner_schedule": engine.get_owner_schedule().to_dict(),
                            "festivals": festival_panel(engine.storage),
                        })
                    elif parsed.path == "/career":
                        cid = (qs.get("character_id") or ["hajimi"])[0]
                        self._send_json(200, {"ok": True, **engine.get_career_panel_state(cid)})
                    elif parsed.path == "/travel/resolve":
                        query = (qs.get("query") or qs.get("q") or qs.get("destination_name") or [""])[0]
                        destination = engine.resolve_destination(query)
                        self._send_json(200, {"ok": True, "destination": destination})
                    elif parsed.path == "/economy":
                        cid = (qs.get("character_id") or ["hajimi"])[0] or "hajimi"
                        if any(len(qs.get(k, [])) > 1 for k in ("limit","before","character_id")):
                            raise ValueError("钱包参数不可重复")
                        limit = int(qs["limit"][0]) if "limit" in qs else None
                        before = int(qs["before"][0]) if "before" in qs else None
                        if (limit is not None and not 1 <= limit <= 100) or (before is not None and limit is None):
                            raise ValueError("分页需指定 1 到 100 条")
                        self._send_json(200, _economy_payload(cid,limit,before))
                    elif parsed.path == "/transports":
                        self._send_json(200, _transports_payload((qs.get("character_id") or ["hajimi"])[0]))
                    elif parsed.path == "/healthz":
                        self._send_json(200, {"ok": True, "service": "city_life_engine"})
                    elif parsed.path == "/week/summary":
                        cid = (qs.get("character_id") or ["hajimi"])[0]
                        start = (qs.get("week_start") or [""])[0]
                        self._send_json(200, {"ok": True, "summary": engine.week_summary(cid, start or None)})
                    elif parsed.path == "/state":
                        cid = (qs.get("character_id") or ["hajimi"])[0]
                        self._send_json(200, engine.get_structured_widget_state(cid))
                    elif parsed.path == "/map":
                        cmap = engine.ensure_default_city_map()
                        self._send_json(200, {"ok": True, "city_map": cmap.to_dict()})
                    elif parsed.path == "/tea_house/status":
                        gid = (qs.get("group_id") or [""])[0]
                        self._send_json(200, {"ok": True, "status": engine.tea_house.status(gid)})
                    elif parsed.path == "/media":
                        self._media(qs)
                    elif parsed.path == "/comics":
                        from .comic_studio import list_candidate_events, list_comics, list_shared_comics
                        from .image_quota import resolve_quota_limit
                        cid = (qs.get("character_id") or ["hajimi"])[0]
                        settings = engine.get_panel_settings()
                        self._send_json(200, {
                            "ok": True,
                            "candidates": list_candidate_events(engine, cid),
                            "comics": list_comics(engine, cid),
                            "shared_feed": list_shared_comics(engine, limit=12),
                            "weekly_limit": resolve_quota_limit(settings, cid, "comic"),
                        })
                    elif parsed.path == "/starpost/board":
                        from .starpost_board import list_board
                        tag = (qs.get("mood_tag") or [""])[0]
                        pinned_only = (qs.get("pinned") or ["0"])[0] in ("1", "true")
                        self._send_json(200, {"ok": True, **list_board(engine, mood_tag=tag, pinned_only=pinned_only)})
                    elif parsed.path == "/comics/image":
                        from .comic_studio import safe_comic_image_path
                        cid = (qs.get("character_id") or [""])[0]
                        cmid = (qs.get("comic_id") or [""])[0]
                        fname = (qs.get("file") or [""])[0]
                        target = safe_comic_image_path(engine, cid, cmid, fname)
                        if target is None:
                            self._send_json(404, {"ok": False, "error": "漫画图片不存在"})
                            return
                        raw = target.read_bytes()
                        self.send_response(200)
                        self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "image/png")
                        self.send_header("Content-Length", str(len(raw)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(raw)
                    else:
                        self._panel(parsed.path)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                except Exception:
                    logger.error("CityLife REST 读取失败，请检查服务状态")
                    self._send_json(500, {"ok": False, "error": "读取失败，请检查服务状态"})

            def do_PATCH(self):
                if not dispatch(self, server):
                    self.send_error(405)

            def do_DELETE(self):
                if not dispatch(self, server):
                    self.send_error(405)

            def do_POST(self) -> None:  # noqa: N802
                if self.path=="/api/v2/bookstores":
                    from .bookstores import handle
                    return handle(self,server)
                if self.path=="/api/v2/local-books":
                    from .local_books import handle
                    return handle(self,server)
                if self.path=="/api/v2/post-friends":
                    from .post_friends import handle
                    return handle(self,server)
                if self.path=="/api/v2/bili-mode":
                    from .bili_mode import handle
                    return handle(self,server)
                if self.path == "/api/v2/phone/music/live":
                    from .music_live import handle
                    return handle(self, server)
                if self.path=="/api/v2/real-qq":
                    from .qq_inbox import handle
                    return handle(self,server)
                if dispatch(self, server):
                    return
                parsed = urlparse(self.path)
                try:
                    if parsed.path in ("/tavern", "/trpg"):
                        if not self._allow_table_app():
                            self._send_json(403, {"ok": False, "error": "forbidden"})
                            # Closing with unread POST data can reset the socket on Windows.
                            self.close_connection = True
                            try:
                                size = int(self.headers.get("Content-Length", "0"))
                                if 0 < size <= 65536:
                                    self.connection.settimeout(0.2)
                                    self.rfile.read1(size)
                            except (ValueError, OSError):
                                pass
                            return
                        if int(self.headers.get("Content-Length", "0")) > 7 * 1024 * 1024:
                            return self._send_json(413, {"ok": False, "error": "请求过大"})
                        panel_fetch = (bool(self.headers.get("Origin"))
                                       and self.headers.get("Sec-Fetch-Mode") in ("cors", "same-origin")
                                       and self.headers.get("Sec-Fetch-Dest") == "empty")
                        handler = trpg_action if parsed.path == "/trpg" else tavern_action
                        data = self._read_json()
                        result = handler(engine, data, local_request=True, panel_fetch=panel_fetch)
                        return self._send_json(200, dict(ok=True, **result))
                    if parsed.path == "/owner_state/observe":
                        if not _local_observation_request(self.client_address[0], self.headers.get_all("Origin", [])):
                            self._discard_small_body()
                            self._send_json(403, {"ok": False, "updated": False, "error": "forbidden"})
                            return
                        if not engine.get_panel_settings()["enable_owner_observation"]:
                            self._discard_small_body()
                            self._send_json(403, {"ok": False, "updated": False,
                                                  "error": "owner_observation_disabled"})
                            return
                        fields = observation_fields(self._read_json())
                        result = fields and OwnerObserverService(engine.storage).update_owner_state(**fields, source="chat")
                        self._send_json(200, {"ok": True, "updated": bool(result)})
                        return
                    data = self._read_json()
                    life_paths = {
                        "/bank/borrow": "borrow_bank", "/bank/repay": "repay_bank",
                        "/career/apply": "apply_job", "/career/gig": "part_time_gig",
                        "/career/dream": f"{data.get('action')}_dream",
                        "/travel/start": "start_travel",
                    }
                    if parsed.path == "/career/autonomy_tick":
                        cid = str(data["character_id"])
                        result = self._run(
                            engine.run_autonomous_life_tick(cid, llm_fn=career_llm_fn)
                        )
                        self._send_json(200, {"ok": True, "result": result, **engine.get_career_panel_state(cid)})
                    elif data.get("autonomous") is True and parsed.path in life_paths:
                        cid = str(data["character_id"])
                        result = engine.execute_life_action(
                            cid, life_paths[parsed.path], data, autonomous=True,
                        )
                        self._send_json(200, {"ok": True, **result, **engine.get_career_panel_state(cid)})
                    elif parsed.path == "/career/job":
                        cid = str(data["character_id"])
                        engine.set_long_term_job(cid, str(data["job_id"]))
                        payload = {"ok": True, **engine.get_career_panel_state(cid)}
                        self._send_json(200, payload)
                    elif parsed.path == "/career/apply":
                        cid = str(data["character_id"])
                        legacy_first = ("custom" in data and "custom_job" not in data
                                        and engine.storage.load_career_state(cid) is None)
                        result = engine.apply_for_long_term_job(
                            cid, data.get("job_id"), custom_job=data.get("custom_job", data.get("custom")),
                        )
                        panel = engine.get_career_panel_state(cid)
                        if legacy_first and not result["passed"]:
                            # 旧 custom 协议首次面试失败时展示旧起点，不回写真实职业。
                            career = panel["career"]
                            job = career["jobs"]["office"]
                            career.update(job_id="office", job_name=job["name"],
                                          job={"job_id": "office", **job})
                        self._send_json(200, {"ok": True, **result, **panel})
                    elif parsed.path == "/career/gig":
                        cid = str(data["character_id"])
                        gig = engine.run_part_time_gig(
                            cid, data.get("job_id"), custom_job=data.get("custom_job", data.get("custom")),
                        )
                        payload = {"ok": True, "gig": gig, **engine.get_career_panel_state(cid)}
                        self._send_json(200, payload)
                    elif parsed.path == "/career/settle_week":
                        cid = str(data["character_id"])
                        settled = engine.settle_week_now(cid, manual=True)
                        payload = {"ok": True, "settled": settled, **engine.get_career_panel_state(cid)}
                        self._send_json(200, payload)
                    elif parsed.path == "/career/dream":
                        cid = str(data["character_id"])
                        action = data.get("action")
                        extra = {}
                        if action == "switch":
                            engine.switch_dream_track(cid, str(data["track_id"]))
                        elif action == "custom" or "custom" in data:
                            custom = data.get("custom", data)
                            if not isinstance(custom, dict):
                                raise ValueError("自定义梦想须为 JSON 对象")
                            engine.set_custom_dream(cid, custom["name"], float(custom["weekly_rate"]))
                        elif action == "practice":
                            engine.practice_dream(cid, float(data.get("hours", 2.0)))
                        elif action == "attempt":
                            extra["attempt"] = engine.attempt_dream_breakthrough(
                                cid, float(data.get("stake", 100.0))
                            )
                        else:
                            raise ValueError("未知梦想操作")
                        payload = {"ok": True, **extra, **engine.get_career_panel_state(cid)}
                        self._send_json(200, payload)
                    elif parsed.path == "/career/imagine":
                        suggestion = self._run(engine.imagine_career_suggestion(
                            str(data["character_id"]), str(data["kind"]),
                            str(data.get("idea") or ""), llm_fn=career_llm_fn,
                        ))
                        self._send_json(200, {"ok": True, "suggestion": suggestion})
                    elif parsed.path in {"/bank/borrow", "/bank/repay"}:
                        cid = str(data["character_id"])
                        amount = float(data["amount"])
                        operation_key = str(data.get("operation_key", ""))
                        if parsed.path == "/bank/borrow":
                            engine.borrow_bank(cid, amount, operation_key=operation_key)
                        elif not engine.repay_bank(cid, amount, operation_key=operation_key):
                            raise ValueError("当前现金余额不足以偿还这笔银行贷款")
                        payload = {"ok": True, **engine.get_career_panel_state(cid)}
                        self._send_json(200, payload)
                    elif parsed.path == "/travel/start":
                        cid = str(data["character_id"])
                        trip = engine.start_travel(
                            cid,
                            str(data.get("destination_id") or ""),
                            str(data["mode"]),
                            companions=data.get("companions"),
                            visit_days=int(data.get("visit_days", 2)),
                            allow_debt=bool(data.get("allow_debt", False)),
                            destination_name=str(data.get("destination_name") or ""),
                            destination_data=data.get("destination_data"),
                            scene_hint_en=str(data.get("scene_hint_en") or ""),
                        )
                        payload = {"ok": True, "trip": trip, **engine.get_career_panel_state(cid)}
                        self._send_json(200, payload)
                    elif parsed.path == "/v240/place/sync-to-map":
                        place_id = str(data.get("place_id") or "").strip()
                        if place_id:
                            place = server.places.get_place(place_id)
                        elif isinstance(data.get("place"), dict):
                            place = dict(data["place"])
                        else:
                            raise ValueError("请提供有效的 place_id 或 place 对象")
                        poi = engine.sync_realworld_place_to_map(place)
                        self._send_json(200, {"ok": True, "poi": poi})
                    elif parsed.path == "/v240/home/furniture":
                        from .home_lifestyle import FURNITURE_CATALOG, list_home_furniture, place_furniture, toggle_furniture
                        action = str(data.get("action") or "place").strip()
                        if action not in {"place", "toggle"}:
                            raise ValueError("不支持的家具操作 action")
                        zone_id = str(data.get("zone_id") or "living_room").strip()
                        item_id = str(data.get("item_id") or "").strip()
                        if not item_id:
                            raise ValueError("缺少家具 item_id")
                        owner_id = str(data.get("owner_id") or "").strip()
                        raw_placed = data.get("placed", True)
                        if isinstance(raw_placed, str):
                            placed_val = raw_placed.strip().lower() in {"1", "true", "yes"}
                        else:
                            placed_val = bool(raw_placed)
                        member_ids = [c["character_id"] for c in engine.list_characters()]
                        with engine.storage._connect(immediate=True) as conn:
                            if action == "toggle":
                                toggle_furniture(conn, zone_id, item_id, placed_val)
                            else:
                                place_furniture(conn, item_id, zone_id, owner_id=owner_id, acquired_by=str(data.get("acquired_by") or "owner"))
                            flat_furn = list_home_furniture(conn, member_ids)
                            grouped_furn = {}
                            for row in flat_furn:
                                grouped_furn.setdefault(str(row.get("zone_id") or "living_room"), []).append(row)
                        self._send_json(200, {"ok": True, "furniture": {"zones": grouped_furn, "items": flat_furn, "catalog": FURNITURE_CATALOG}})
                    elif parsed.path == "/v240/wardrobe/ootd":
                        from .wardrobe import list_wardrobe, set_manual_ootd
                        cid = str(data.get("character_id") or "").strip()
                        outfit_id = str(data.get("outfit_id") or "").strip()
                        if not cid or not outfit_id:
                            raise ValueError("缺少 character_id 或 outfit_id")
                        day_str = str(data.get("date") or engine._career_now(None).strftime("%Y-%m-%d"))
                        accessories = data.get("accessories")
                        with engine.storage._connect(immediate=True) as conn:
                            ootd = set_manual_ootd(conn, cid, day_str, outfit_id, accessories=accessories)
                            wardrobe = list_wardrobe(conn, cid, day_str)
                        try:
                            engine.comfy.invalidate_after(cid, day_str, f"{day_str}T00:00:00")
                        except Exception:
                            pass
                        self._send_json(200, {"ok": True, "ootd": ootd, "wardrobe": wardrobe})
                    elif parsed.path == "/v240/wardrobe/acquire":
                        from .wardrobe import acquire_wardrobe_item, list_wardrobe
                        cid = str(data.get("character_id") or "").strip()
                        item_id = str(data.get("item_id") or "").strip()
                        item_kind = str(data.get("item_kind") or "outfit").strip()
                        if not cid or not item_id or item_kind not in {"outfit", "accessory"}:
                            raise ValueError("缺少有效 character_id、item_id 或 item_kind")
                        day_str = str(data.get("date") or engine._career_now(None).strftime("%Y-%m-%d"))
                        custom_data = data.get("custom_data") if isinstance(data.get("custom_data"), dict) else None
                        with engine.storage._connect(immediate=True) as conn:
                            item = acquire_wardrobe_item(conn, cid, item_id, item_kind=item_kind, custom_data=custom_data)
                            wardrobe = list_wardrobe(conn, cid, day_str)
                        self._send_json(200, {"ok": True, "item": item, "wardrobe": wardrobe})
                    elif parsed.path == "/settings":
                        settings = engine.update_panel_settings(data.get("patch", data))
                        self._send_json(200, {"ok": True, "settings": settings})
                    elif parsed.path == "/festivals":
                        from .city_calendar import festival_settings, festival_panel
                        if not isinstance(data,dict) or not {"events","enabled","builtins"} <= data.keys():
                            raise ValueError("缺少节日设置")
                        engine.storage.set_setting("festival_calendar", festival_settings(data))
                        self._send_json(200, {"ok": True, "festivals": festival_panel(engine.storage)})
                    elif parsed.path == "/owner_schedule":
                        schedule = engine.save_owner_schedule(_normalise_schedule_payload(data))
                        self._send_json(200, {
                            "ok": True,
                            "today_date": now_in_tz(engine.tz_name).strftime("%Y-%m-%d"),
                            "owner_schedule": schedule.to_dict(),
                        })
                    elif parsed.path == "/economy":
                        cid = str(data.get("character_id", "hajimi"))
                        if data.get("action") == "buy_gift":
                            gift = engine.buy_gift(cid, str(data["poi_id"]), str(data["name"]), str(data.get("note", "")), str(data.get("operation_key", "")))
                            self._send_json(200, {**_economy_payload(cid,12 if data.get("compact") is True else None), "gift": gift})
                        else:
                            patch = dict(data)
                            if "daily_allowance" in patch and "allowance_daily" not in patch:
                                patch["allowance_daily"] = patch["daily_allowance"]
                            engine.update_economy(cid, patch, return_history=False)
                            self._send_json(200, _economy_payload(cid,12 if data.get("compact") is True else None))
                    elif parsed.path == "/gifts/deliver":
                        cid = str(data.get("character_id", "hajimi"))
                        gift = engine.deliver_gift(cid, str(data["gift_id"]))
                        self._send_json(200, {**_economy_payload(cid,12 if data.get("compact") is True else None), "gift": gift})
                    elif parsed.path == "/transports":
                        if "transports" in data and "modes" not in data:
                            existing = {m.mode_id: m.to_dict() for m in engine.get_transport_modes()}
                            converted = []
                            for row in data["transports"] or []:
                                if not isinstance(row, dict):
                                    raise ValueError("交通方式格式无效")
                                mode_id = str(row.get("mode_id") or row.get("id") or "").strip()
                                prev = existing.get(mode_id, {})
                                converted.append({
                                    "mode_id": mode_id,
                                    "name": str(row.get("name", prev.get("name", ""))).strip(),
                                    "speed_kmh": row.get("speed_kmh", prev.get("speed_kmh", 5)),
                                    "max_distance_km": row.get("max_distance_km", row.get("max_walk_km", prev.get("max_distance_km", 1.5))),
                                    "base_cost": row.get("base_cost", row.get("cost", prev.get("base_cost", 0))),
                                    "cost_per_km": row.get("cost_per_km", prev.get("cost_per_km", 0)),
                                    "wait_minutes": row.get("wait_minutes", prev.get("wait_minutes", 0)),
                                    "rain_allowed": bool(row.get("rain_allowed", row.get("rain_available", prev.get("rain_allowed", True)))),
                                    "enabled": bool(row.get("enabled", prev.get("enabled", True))),
                                    "preferred_station": str(row.get("preferred_station", prev.get("preferred_station", ""))),
                                })
                            modes = engine.save_transport_modes({"modes": converted})
                        else:
                            modes = engine.save_transport_modes(data)
                        self._send_json(200, _transports_payload(data.get("character_id", "hajimi"), modes))
                    elif parsed.path == "/map/auto_import":
                        cmap = self._run(engine.auto_import_map_by_address(
                            str(data.get("address_or_city", data.get("address", ""))),
                            data.get("radius_km", 4.0), data.get("amap_web_key")))
                        self._send_json(200, {"ok": True, "city_map": cmap.to_dict()})
                    elif parsed.path == "/map/poi":
                        poi = engine.upsert_poi(data.get("poi", data), set_home=bool(data.get("set_home", False)))
                        self._send_json(200, {"ok": True, "poi": poi.to_dict(),
                                             "city_map": engine.ensure_default_city_map().to_dict()})
                    elif parsed.path == "/map/poi/delete":
                        deleted = engine.delete_poi(str(data["poi_id"]))
                        self._send_json(200, {"ok": True, "deleted": deleted,
                                             "city_map": engine.ensure_default_city_map().to_dict()})
                    elif parsed.path == "/week/summary":
                        cid = str(data.get("character_id") or "hajimi")
                        start = data.get("week_start")
                        summary = engine.week_summary(
                            cid, str(start) if start else None
                        )
                        self._send_json(200, {"ok": True, "summary": summary})
                    elif parsed.path in {"/plan/generate", "/plan/start"}:
                        ids = data.get("character_ids", [data.get("character_id", "hajimi")])
                        if not isinstance(ids, list) or not ids or not all(isinstance(cid, str) and cid.strip() for cid in ids):
                            raise ValueError("请提供角色 ID 列表")
                        with_images = data.get("with_images")
                        if with_images is not None:
                            with_images = bool(with_images)
                        ids = list(dict.fromkeys(ids))
                        date = data.get("date") or now_in_tz(engine.tz_name).date().isoformat()
                        review = bool(data.get("review_only"))
                        retry = bool(data.get("retry")) or review
                        if retry and len(ids) != 1:
                            raise ValueError("请指定一位伙伴重试")

                        async def generate(report):
                            result = await engine.plan_for_date(
                                ids, target_date=date, llm_fn=career_llm_fn,
                                prepare_images=with_images, progress=report,
                                run_autonomy=False if retry else None, review_only=review,
                            )
                            return result

                        if parsed.path == "/plan/start":
                            async def summary(report):
                                result = await generate(report)
                                return {"date": date, "saved": list(result["plans"]),
                                        "preserved_until": result.get("preserved_until",{}),
                                        "issues": result["issues"], "requested": ids,
                                        "stamps": {cid:p.get("generated_at","") for cid,p in result["plans"].items()},
                                        "images": result["rendered_images"],
                                        "image_failed": bool(result.get("image_error"))}
                            self._send_json(202, server.jobs.start(loop, summary))
                        else:
                            result = self._run(generate(lambda cid, stage: None))
                            self._send_json(200, {"ok": True, **result})
                    elif parsed.path == "/plan/unexpected_event":
                        result = self._run(engine.trigger_unexpected_event(
                            str(data["character_id"]), llm_fn=career_llm_fn,
                            force=data.get("force") is True,
                        ))
                        self._send_json(200, {"ok": True, **result})
                    elif parsed.path == "/plan/reject":
                        ok, message, plan = self._run(engine.reject_tomorrow_plan(
                            str(data.get("character_id", "hajimi")), str(data.get("feedback", "")),
                            target_date=data.get("date")))
                        self._send_json(200, {"ok": ok, "message": message, "plan": plan.to_dict() if plan else None})
                    elif parsed.path == "/backup":
                        self._send_json(200, {"ok": True, "backup_path": str(engine.run_backup())})
                    elif parsed.path == "/tea_house/claim":
                        allowed, reason, info = engine.tea_house.acquire_post_slot(
                            group_id=str(data.get("group_id", "")),
                            character_id=str(data.get("character_id", "")),
                            slot_key=str(data.get("slot_key", "")),
                            content=str(data.get("content", "")),
                        )
                        self._send_json(
                            200, {"ok": True, "allowed": allowed, "reason": reason, "info": info}
                        )
                    elif parsed.path == "/tea_house/release":
                        released = engine.tea_house.release_post_slot(
                            str(data.get("group_id", "")), str(data.get("slot_key", ""))
                        )
                        self._send_json(200, {"ok": released, "released": released})
                    elif parsed.path == "/schedule/adjust":
                        ok, msg, detail = engine.adjust_today_from_chat(
                            character_id=str(data["character_id"]),
                            poi_name=str(data["poi_name"]),
                            new_activity=str(data.get("new_activity", "")),
                        )
                        self._send_json(200, {"ok": ok, "message": msg, "detail": detail})
                    elif parsed.path == "/memory/record":
                        ok, info = engine.memory.record_long_term_memory(
                            character_id=str(data["character_id"]),
                            category=str(data.get("category", "location")),
                            event_type=str(data.get("event_type", "")),
                            summary=str(data.get("summary", "")),
                            poi_id=str(data.get("poi_id", "")),
                            dedup_key=str(data.get("dedup_key", "")),
                        )
                        self._send_json(200, {"ok": ok, "message": info})
                    elif parsed.path == "/map/save":
                        cmap = CityMap.from_dict(data["city_map"])
                        saved = engine.save_city_map(cmap, owner_edit=True)
                        self._send_json(200, {"ok": True, "city_map": saved.to_dict()})
                    elif parsed.path == "/meetup/precheck":
                        res = engine.run_pre_meetup_checks()
                        self._send_json(200, {"ok": True, "results": res})
                    elif parsed.path == "/weather/refresh":
                        fut = asyncio.run_coroutine_threadsafe(
                            engine.refresh_weather(
                                target_date=data.get("date"),
                                calibrate=bool(data.get("calibrate", False)),
                            ),
                            loop,
                        )
                        snap = fut.result(timeout=20)
                        self._send_json(200, {"ok": True, "weather": snap.to_dict()})
                    elif parsed.path == "/comics":
                        from .comic_studio import (
                            compose_comic_image, create_draft_with_llm, delete_comic, get_comic,
                            redraw_panel, render_comic, share_comic, update_draft,
                        )
                        cid = str(data.get("character_id") or "hajimi")
                        action = str(data.get("action") or "").strip()
                        if action == "draft":
                            comic = self._run(create_draft_with_llm(
                                engine, cid,
                                event_id=str(data.get("event_id") or ""),
                                title=str(data.get("title") or ""),
                                summary=str(data.get("summary") or ""),
                                layout=str(data.get("layout") or "2x2"),
                                mode=str(data.get("mode") or "four_panel"),
                                backend=str(data.get("backend") or ""),
                                comic_style=str(data.get("comic_style") or "cel"),
                                bubble_mode=str(data.get("bubble_mode") or "outside"),
                                llm_fn=career_llm_fn,
                            ))
                            self._send_json(200, {"ok": True, "comic": comic})
                        elif action == "update":
                            comic = update_draft(engine, cid, str(data["comic_id"]), dict(data.get("patch") or data))
                            self._send_json(200, {"ok": True, "comic": comic})
                        elif action == "render":
                            res = render_comic(engine, cid, str(data["comic_id"]), resume=bool(data.get("resume", True)))
                            self._send_json(200, res)
                        elif action == "redraw_panel":
                            res = redraw_panel(engine, cid, str(data["comic_id"]), int(data["panel_index"]))
                            self._send_json(200, res)
                        elif action == "compose":
                            compose_comic_image(engine, cid, str(data["comic_id"]))
                            self._send_json(200, {"ok": True, "comic": get_comic(engine, cid, str(data["comic_id"]))})
                        elif action == "share":
                            res = share_comic(
                                engine, cid, str(data["comic_id"]),
                                target=str(data.get("target") or "city_feed"),
                                note=str(data.get("note") or ""),
                            )
                            self._send_json(200, res)
                        elif action == "delete":
                            deleted = delete_comic(engine, cid, str(data["comic_id"]))
                            self._send_json(200, {"ok": True, "deleted": deleted})
                        else:
                            raise ValueError("不支持的漫画操作 action")
                    elif parsed.path == "/starpost/board":
                        from .starpost_board import (
                            add_owner_followup, create_post, delete_post, invite_listener_reply,
                            list_board, save_post_to_memory, toggle_pin, unseal_capsule,
                        )
                        action = str(data.get("action") or "").strip()
                        if action == "post":
                            post = create_post(
                                engine,
                                content=str(data.get("content") or ""),
                                mood_tag=str(data.get("mood_tag") or "碎碎念"),
                                lamp_mode=bool(data.get("lamp_mode", False)),
                                allow_idle_check=bool(data.get("allow_idle_check", True)),
                                unlock_date=str(data.get("unlock_date") or ""),
                                unlock_listener=str(data.get("unlock_listener") or ""),
                                comic_ref=data.get("comic_ref") if isinstance(data.get("comic_ref"), dict) else None,
                            )
                            self._send_json(200, {"ok": True, "post": post, **list_board(engine)})
                        elif action == "invite_reply":
                            post = self._run(invite_listener_reply(
                                engine, str(data["post_id"]), str(data["character_id"]), llm_fn=career_llm_fn,
                            ))
                            self._send_json(200, {"ok": True, "post": post, **list_board(engine)})
                        elif action == "owner_reply":
                            post = add_owner_followup(engine, str(data["post_id"]), str(data.get("text") or ""))
                            self._send_json(200, {"ok": True, "post": post, **list_board(engine)})
                        elif action == "pin":
                            post = toggle_pin(engine, str(data["post_id"]))
                            self._send_json(200, {"ok": True, "post": post, **list_board(engine)})
                        elif action == "unseal":
                            post = unseal_capsule(engine, str(data["post_id"]))
                            self._send_json(200, {"ok": True, "post": post, **list_board(engine)})
                        elif action == "save_memory":
                            post = save_post_to_memory(engine, str(data["post_id"]), str(data["character_id"]))
                            self._send_json(200, {"ok": True, "post": post, **list_board(engine)})
                        elif action == "delete":
                            deleted = delete_post(engine, str(data["post_id"]))
                            self._send_json(200, {"ok": True, "deleted": deleted, **list_board(engine)})
                        else:
                            raise ValueError("不支持的星邮留言板操作 action")
                    elif parsed.path == "/media/ensure":
                        cid = str(data.get("character_id", "hajimi"))
                        date_val = str(data.get("date") or now_in_tz(engine.tz_name).strftime("%Y-%m-%d"))
                        blk = data.get("block") or {}
                        weather_desc = str(data.get("weather_summary") or "")
                        allow_render = bool(data.get("allow_render", True))
                        mood_ctx = engine._fetch_emotion_mood_hint(cid)
                        render = engine.comfy.ensure_block_image_result(
                            cid,
                            date_val,
                            blk,
                            weather_desc,
                            settings=engine.get_panel_settings(),
                            now_dt=now_in_tz(engine.tz_name),
                            allow_render=allow_render,
                            mood_context=mood_ctx,
                        )
                        path = render["path"]
                        rel_url = ""
                        if path and path.is_relative_to((engine.data_dir / "daily_cache" / date_val).resolve()):
                            rel_url = f"/media?date={date_val}&character_id={cid}&file={path.name}"
                        self._send_json(200, {
                            "ok": True,
                            "image_url": rel_url,
                            "render_status": render["render_status"], "reason": render["reason"],
                            "local_path": str(path) if path else "",
                        })
                    else:
                        self._send_json(404, {"ok": False, "error": "not found"})
                except (ValueError, KeyError, TypeError) as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                except Exception:
                    logger.error("CityLife REST 操作失败，请检查网络或服务状态")
                    self._send_json(500, {"ok": False, "error": "操作失败，请检查网络或服务状态后重试"})

        try:
            self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        except OSError:
            self.stop()
            raise
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="city-life-http", daemon=True
        )
        self._thread.start()
        from .app_presence import poll
        self._presence_stop = threading.Event()
        self._presence_thread = threading.Thread(target=poll, args=(self.engine,self._presence_stop),
                                                 name="city-presence", daemon=True)
        self._presence_thread.start()
        from .draw_studio import poll_autonomy
        self._draw_thread = threading.Thread(target=poll_autonomy, args=(self.engine, self._presence_stop),
                                             name="city-draw-poll", daemon=True)
        self._draw_thread.start()
        from . import open_reader
        self._reader_thread = threading.Thread(target=open_reader.poll_autonomy,
                                               args=(self.engine, self._presence_stop),
                                               name="city-reader-poll", daemon=True)
        self._reader_thread.start()
        from . import creator_studio
        self._creator_thread = threading.Thread(target=creator_studio.poll_autonomy,
                                                args=(self.engine, self._presence_stop),
                                                name="city-creator-poll", daemon=True)
        self._creator_thread.start()

    def stop(self) -> None:
        if hasattr(self, "_presence_stop"):
            self._presence_stop.set()
            self._presence_thread.join(timeout=2)
            self._draw_thread.join(timeout=2)
            self._reader_thread.join(timeout=2)
            self._creator_thread.join(timeout=2)
        self.live_music.clear()
        self.listening.clear()
        self.bili_stop.set()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2)
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._loop_thread is not None:
            self._loop_thread.join(timeout=2)
        if not self._loop.is_running() and not self._loop.is_closed():
            self._loop.close()


def main() -> None:
    """Allow running the core City Life HTTP service standalone for Coopanion / multi-instance."""
    import argparse
    import time

    parser = argparse.ArgumentParser(description="City Life standalone core engine server")
    parser.add_argument("--data-dir", default="./city_life_data")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    eng = CityLifeEngine(data_dir=args.data_dir)
    srv = CityLifeHTTPServer(eng, host=args.host, port=args.port)
    srv.start()
    print(f"City Life Engine listening on http://{args.host}:{args.port}")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()


if __name__ == "__main__":
    main()
