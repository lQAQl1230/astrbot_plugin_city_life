"""Private v2 place routes, kept separate from legacy handlers."""
import base64
import binascii
import json
import re
from http.client import HTTPException
import sqlite3
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from ..place_service import MAX_PHOTO_BYTES


def _wallpaper(handler, engine, method, raw, reply, *, subdir="wallpapers"):
    from .. import phone_wallpaper as wallpaper

    if method not in ("GET", "POST"):
        reply(405, error="Method not allowed")
        return
    try:
        if method == "GET":
            query = parse_qs(urlparse(handler.path).query, keep_blank_values=True,
                             strict_parsing=True, errors="strict", max_num_fields=2)
            if set(query) not in ({"character_id"}, {"character_id", "meta"}, {"character_id", "v"}):
                raise ValueError
            if len(query["character_id"]) != 1 or query.get("meta", ["1"]) != ["1"]:
                raise ValueError
            if "v" in query and (len(query["v"]) != 1 or not query["v"][0].isascii()
                                 or not query["v"][0].isdecimal()):
                raise ValueError
            cid = query["character_id"][0]
        else:
            from .phone import _unique_fields
            if urlparse(handler.path).query:
                raise ValueError
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
            if not isinstance(data, dict):
                raise ValueError
            cid = data.get("character_id")
        if not isinstance(cid, str) or not engine.storage.load_profile(cid):
            raise ValueError
        if method == "POST":
            fields = {"character_id", "action"}
            action = data["action"]
            if action == "set" and set(data) == fields | {"base64"}:
                encoded = data["base64"]
                if not isinstance(encoded, str) or len(encoded) > wallpaper.MAX_WALLPAPER_BYTES // 3 * 4:
                    raise ValueError
                image = base64.b64decode(encoded, validate=True)
                if base64.b64encode(image).decode("ascii") != encoded:
                    raise ValueError
                wallpaper.save_wallpaper(engine.data_dir, cid, image, subdir=subdir)
            elif action == "reset" and set(data) == fields:
                wallpaper.delete_wallpaper(engine.data_dir, cid, subdir=subdir)
            else:
                raise ValueError
            reply(200, {"has_wallpaper": action == "set"})
            return
        stored = wallpaper.get_wallpaper(engine.data_dir, cid, subdir=subdir)
    except (ValueError, KeyError, OSError, RecursionError):
        reply(400, error="Invalid or unavailable wallpaper")
        return
    if "meta" in query:
        reply(200, {"has_wallpaper": stored is not None})
    elif stored is None:
        reply(404, error="Wallpaper not found")
    else:
        image, mime = stored
        handler.send_response(200)
        handler.send_header("Content-Type", mime)
        handler.send_header("Content-Length", str(len(image)))
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(image)


def _tv(handler, engine, method, path, raw, reply):
    from .. import tv_hub
    from .phone import _unique_fields

    reading = path == "/api/v2/tv/state"
    if method != ("GET" if reading else "POST"):
        reply(405, error="Method not allowed")
        return
    query = urlparse(handler.path).query
    try:
        if reading:
            fields = parse_qs(query, strict_parsing=True, errors="strict", max_num_fields=1)
            cid = fields["character_id"][0]
        else:
            if query or len(raw) > 512 * 1024:
                raise ValueError
            fields = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
            if not isinstance(fields, dict):
                raise ValueError
            cid = fields.get("character_id")
        if not isinstance(cid, str) or not cid:
            raise ValueError
    except (KeyError, ValueError, RecursionError):
        reply(400, error="电视请求格式有误")
        return
    try:
        result = tv_hub.snapshot(engine, cid) if reading else tv_hub.action(engine, cid, fields)
    except tv_hub.TVError as exc:
        reply(400, error=str(exc))
    except (ValueError, TypeError, RecursionError, OverflowError):
        reply(400, error="电视参数有误")
    else:
        reply(200, result)


def _open_reader(handler, server, path, raw, reply):
    from .. import open_reader as reader
    from .phone import _unique_fields

    method = handler.command
    hosts = {f"{name}:{server.port}" for name in ("localhost", "127.0.0.1", "[::1]")}
    host = handler.headers.get("Host")
    origins = handler.headers.get_all("Origin", [])
    if (handler.client_address[0] not in ("127.0.0.1", "::1") or host not in hosts
            or handler.headers.get_all("Host") != [host] or len(origins) > 1):
        return reply(403, error="Loopback only")
    origin = origins[0] if origins else ""
    engine = server.engine

    def payload():
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
        if not isinstance(data, dict):
            raise ValueError()
        return data

    try:
        if path == "/api/v2/open-read/edge-share":
            if origins and not re.fullmatch(
                    r"(?:(?:chrome-extension|extension)://[a-zA-Z0-9_-]+|"
                    r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?)", origin):
                return reply(403, error="Invalid origin")
            handler.reader_origin = origin
            if method == "OPTIONS":
                handler.send_response(204)
                handler.send_header("Content-Length", "0")
                return handler.end_headers()
            if method == "POST":
                tokens = handler.headers.get_all("X-CityLife-Pair-Token", [])
                if len(tokens) != 1:
                    return reply(403, error="Pairing required")
                return reply(200, reader.edge_share(engine, tokens[0], payload()))
            return reply(405, error="Invalid reader request")
        if origin not in ("", "null") and not re.fullmatch(
                r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", origin):
            return reply(403, error="Invalid origin")
        elif method == "GET" and path == "/api/v2/open-read/edge-extension.zip":
            query = parse_qs(urlparse(handler.path).query, max_num_fields=1)
            cid = query.get("character_id", ["hajimi"])[0]
            blob = reader.build_edge_extension_zip(server.port, reader.pair_token(engine), cid)
            handler.send_response(200)
            handler.send_header("Content-Type", "application/zip")
            handler.send_header("Content-Disposition", 'attachment; filename="citylife-edge.zip"')
            handler.send_header("Content-Length", str(len(blob)))
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.end_headers()
            return handler.wfile.write(blob)
        handler.reader_origin = origin
        if method == "OPTIONS":
            handler.send_response(204)
            handler.send_header("Content-Length", "0")
            return handler.end_headers()
        if handler.headers.get_all("X-CityLife-Server-Id") != [server.server_id]:
            return reply(409, error="Server identity mismatch")
        if method == "GET" and path == "/api/v2/open-read/state":
            query = parse_qs(urlparse(handler.path).query, max_num_fields=1)
            return reply(200, reader.state(engine, query.get("character_id", [None])[0]))
        elif method == "POST" and path == "/api/v2/open-read/action":
            return reply(200, reader.action(engine, payload()))
        return reply(405, error="Invalid reader request")
    except PermissionError:
        return reply(403, error="Invalid pairing")
    except reader.FetchTimeout as exc:
        return reply(504, error=str(exc))
    except (OSError, HTTPException):
        return reply(502, error="Reading service unavailable")
    except (ValueError, TypeError, RecursionError):
        return reply(400, error="Invalid reader request or limit reached")


def _creator_asset(handler, asset):
    mime = {".png": "image/png", ".mp4": "video/mp4", ".webm": "video/webm",
            ".txt": "text/plain; charset=utf-8"}[asset.suffix]
    with asset.open("rb") as stream:
        size = stream.seek(0, 2)
        start, end = 0, size - 1
        ranges = handler.headers.get_all("Range", [])
        if ranges:
            match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", ranges[0], re.ASCII)
            if match and len(ranges) == 1:
                left, right = match.groups()
                if left:
                    start = int(left)
                    if right:
                        end = min(end, int(right))
                else:
                    start = max(0, size - int(right or 0))
            else:
                start = size
            if start > end:
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{size}")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
        handler.send_response(206 if ranges else 200)
        if ranges:
            handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Content-Type", mime)
        handler.send_header("X-Content-Type-Options", "nosniff")
        remaining = end - start + 1
        handler.send_header("Content-Length", str(remaining))
        handler.end_headers()
        stream.seek(start)
        while remaining:
            chunk = stream.read(min(remaining, 65536))
            if not chunk:
                break
            handler.wfile.write(chunk)
            remaining -= len(chunk)


def _creator(handler, server, path, length, reply):
    from .. import creator_studio
    from .phone import _unique_fields

    route = path.rsplit("/", 1)[1]
    if path != "/api/v2/creator/" + route or handler.client_address[0] not in ("127.0.0.1", "::1"):
        return reply(403, error="Loopback only")
    if route in ("state", "action") and handler.headers.get_all("X-CityLife-Server-Id") != [server.server_id]:
        return reply(409, error="Server identity mismatch")
    if handler.command == "POST" and route == "action":
        raw = handler.rfile.read(length)
        if len(raw) != length:
            raise ValueError()
        data = json.loads(raw, object_pairs_hook=_unique_fields)
        if not isinstance(data, dict):
            raise ValueError()
        # JSON escaping may expand a 1 MiB workflow up to sixfold.
        limit = 7 * 1024 * 1024 if data.get("action") == "upload_i2v_workflow" else 65536
        if length > limit and data.get("action") != "attach_clip":
            return reply(413, error="Request exceeds upload limit")
        return reply(200, creator_studio.action(server.engine, data))
    if handler.command != "GET" or route not in ("state", "asset", "export.zip"):
        return reply(405, error="Invalid creator request")
    query = parse_qs(urlparse(handler.path).query, keep_blank_values=True, max_num_fields=3)
    if any(len(v) != 1 for v in query.values()):
        raise ValueError()
    cid = query["character_id"][0]
    if route == "state":
        return reply(200, creator_studio.state(server.engine, cid))
    pid = query["project_id"][0]
    if route == "asset":
        asset = creator_studio.safe_asset_path(server.engine, cid, pid, query["file"][0])
        return _creator_asset(handler, asset)
    if "ticket" in query or (not handler.headers.get_all("Origin") and
                             handler.headers.get("Sec-Fetch-Site") == "cross-site"):
        if not creator_studio.consume_ticket(server.engine, cid, pid, query.get("ticket", [""])[0]):
            return reply(403, error="下载票据无效或已过期")
    with creator_studio.export_archive(server.engine, cid, pid) as archive:
        handler.send_response(200)
        handler.send_header("Content-Type", "application/zip")
        handler.send_header("Content-Disposition", f'attachment; filename="{pid}.zip"')
        handler.send_header("Content-Length", str(archive.stat().st_size))
        handler.end_headers()
        with archive.open("rb") as stream:
            while chunk := stream.read(65536):
                handler.wfile.write(chunk)


def dispatch(handler, server):
    path = urlparse(handler.path).path
    if not path.startswith('/api/v2/'):
        return False
    request_id = uuid4().hex
    def reply(status, data=None, error=None):
        handler._send_json(status, dict(ok=error is None, data=data, error=error, request_id=request_id))
    method = handler.command
    try:
        # Consume bounded bodies before rejecting a write. Windows can reset
        # the connection on close if unread request bytes remain.
        if handler.headers.get('Transfer-Encoding') or len(handler.headers.get_all('Content-Length', [])) > 1:
            raise ValueError('Invalid request framing')
        length = int(handler.headers.get('Content-Length', '0'))
        limit = 16384 if path.startswith("/api/v2/draw/") else 14 * 1024 * 1024
        creator = path.startswith("/api/v2/creator/")
        if creator:
            limit = 56 * 1024 * 1024 if method == "POST" and path == "/api/v2/creator/action" else 0
        if path.startswith("/api/v2/open-read/"):
            limit = 65536 if path == "/api/v2/open-read/edge-share" else 32768
        if length < 0 or length > limit:
            reply(413, error='Request exceeds upload limit')
            return True
        if length:
            handler.connection.settimeout(20)
        raw = b"" if creator else handler.rfile.read(length)
        if not creator and len(raw) != length:
            raise ValueError('Incomplete request')
        if path.startswith("/api/v2/open-read/"):
            _open_reader(handler, server, path, raw, reply)
            return True
        host = handler.headers.get('Host', '')
        origins = handler.headers.get_all('Origin', [])
        origin_ok = not origins
        if len(origins) == 1:
            if origins[0] == 'null':
                # AstrBot WebUI plugin_page renders views inside a sandboxed/srcdoc iframe (Origin: null).
                origin_ok = True
            else:
                parsed_origin = urlparse(origins[0])
                origin_ok = (
                    parsed_origin.scheme in ('http', 'https')
                    and parsed_origin.hostname in ('127.0.0.1', 'localhost', '::1')
                )
        sec_fetch = handler.headers.get('Sec-Fetch-Site', 'none')
        sec_ok = sec_fetch in ('none', 'same-origin', 'same-site') or (sec_fetch == 'cross-site' and bool(origins) and origin_ok)
        if method == "GET" and path == "/api/v2/creator/export.zip" and not origins and sec_fetch == "cross-site":
            sec_ok = True  # _creator requires a single-use project ticket before packing.
        if (host not in {f'127.0.0.1:{server.port}', f'localhost:{server.port}', f'[::1]:{server.port}'}
                or handler.headers.get_all('Host') != [host]
                or not origin_ok
                or not sec_ok):
            reply(403, error='Private API requires local loopback origin')
            return True
        if method in ('POST', 'PATCH', 'DELETE') and handler.headers.get_all('X-CityLife-Server-Id') != [server.server_id]:
            reply(409, error='Server identity mismatch')
            return True
        if creator:
            from .. import creator_studio
            try:
                _creator(handler, server, path, length, reply)
            except creator_studio.ExportError as exc:
                reply(429 if "繁忙" in str(exc) else 413, error=str(exc))
            except (KeyError, ValueError, TypeError, RecursionError):
                reply(400, error="工坊请求或素材无效")
            return True
        if path.startswith("/api/v2/draw/"):
            from .. import draw_studio
            from .phone import _unique_fields
            if handler.client_address[0] not in ("127.0.0.1", "::1"):
                reply(403, error="Loopback only")
            elif handler.headers.get_all("X-CityLife-Server-Id") != [server.server_id]:
                reply(409, error="Server identity mismatch")
            elif method == "GET" and path == "/api/v2/draw/state":
                query = parse_qs(urlparse(handler.path).query, keep_blank_values=True, max_num_fields=1)
                reply(200, draw_studio.state(server.engine, query.get("character_id", [None])[0]))
            elif method == "POST" and path == "/api/v2/draw/action" and len(raw) <= 16384:
                data = json.loads(raw, object_pairs_hook=_unique_fields)
                if not isinstance(data, dict):
                    raise ValueError()
                reply(200, draw_studio.action(server.engine, data))
            else:
                reply(405, error="Invalid draw request")
            return True
        if path.startswith('/api/v2/presence/'):
            from .. import app_presence
            from .phone import _unique_fields
            if handler.client_address[0] not in ("127.0.0.1","::1"):
                reply(403,error="Loopback only")
            elif handler.headers.get_all("X-CityLife-Server-Id") != [server.server_id]:
                reply(409,error="Server identity mismatch")
            elif method=="GET" and path in ("/api/v2/presence/state","/api/v2/presence/probe"):
                if path.endswith("/state"):
                    reply(200,app_presence.state(server.engine,listening=server.listening))
                else:
                    reply(200,app_presence.probe_once(server.engine))
            elif method=="POST" and path=="/api/v2/presence/action" and len(raw)<=8192:
                data=json.loads(raw,object_pairs_hook=_unique_fields)
                if not isinstance(data,dict):
                    raise ValueError()
                reply(200,app_presence.action(server.engine,data))
            else:
                reply(405,error="Invalid presence request")
            return True
        if path.startswith('/api/v2/stickers/'):
            from .. import stickers
            if method == "GET":
                query = parse_qs(urlparse(handler.path).query, max_num_fields=4)
                if any(len(v)!=1 for v in query.values()):
                    raise ValueError()
                args = {k:v[0] for k,v in query.items()}
            elif method == "POST" and path.endswith("/action"):
                args = json.loads(raw)
            else:
                reply(405,error="Method not allowed")
                return True
            if not isinstance(args,dict):
                raise ValueError()
            cid = stickers._cid(args["character_id"])
            if not server.engine.storage.load_profile(cid):
                raise ValueError()
            if path == "/api/v2/stickers/image" and method=="GET":
                file,mime = stickers.get_sticker_file(server.engine,cid,args["id"])
                body = file.read_bytes()
                handler.send_response(200)
                handler.send_header("Content-Type",mime)
                handler.send_header("Content-Length",str(len(body)))
                handler.send_header("X-Content-Type-Options","nosniff")
                handler.send_header("Cache-Control","private, max-age=3600")
                handler.end_headers()
                handler.wfile.write(body)
            elif path == "/api/v2/stickers/state" and method=="GET":
                reply(200,stickers.state(server.engine,cid,args.get("category",""),
                                         args.get("q",""),args.get("source","")))
            elif path == "/api/v2/stickers/action" and method=="POST":
                reply(200,stickers.action(server.engine,cid,args))
            else:
                reply(404,error="Unknown sticker route")
            return True
        if path == '/api/v2/health/diagnose' and method == 'GET':
            reply(200, server.diagnose())
            return True
        if path == '/api/v2/phone/wallpaper':
            _wallpaper(handler, server.engine, method, raw, reply)
            return True
        if path == '/api/v2/pc/wallpaper':
            _wallpaper(handler, server.engine, method, raw, reply, subdir="pc_wallpapers")
            return True
        if path == '/api/v2/tv/wallpaper':
            _wallpaper(handler, server.engine, method, raw, reply, subdir="tv_wallpapers")
            return True
        if path in ('/api/v2/tv/state', '/api/v2/tv/action'):
            _tv(handler, server.engine, method, path, raw, reply)
            return True
        if path == '/api/v2/phone/market/image':
            if method != 'GET':
                reply(405, error='Method not allowed')
                return True
            query = parse_qs(urlparse(handler.path).query, keep_blank_values=True,
                             strict_parsing=True, errors='strict', max_num_fields=2)
            if (set(query) != {'character_id', 'file'}
                    or any(len(values) != 1 for values in query.values())):
                reply(400, error='Invalid image request')
                return True
            cid, filename = query['character_id'][0], query['file'][0]
            if not isinstance(cid, str) or not server.engine.storage.load_profile(cid):
                reply(400, error='Invalid character')
                return True
            from .. import life_catalog, takeout_market
            with server.engine.storage._connect() as db:
                allowed = takeout_market.image_allowed(db, cid, filename)
            if not allowed:
                reply(404, error='Image not found')
                return True
            try:
                stored = life_catalog.get_product_image(server.engine.data_dir, cid, filename)
            except (ValueError, OSError):
                reply(400, error='Invalid image file')
                return True
            if stored is None:
                reply(404, error='Image not found')
                return True
            raw_img, mime = stored
            handler.send_response(200)
            handler.send_header('Content-Type', mime)
            handler.send_header('Content-Length', str(len(raw_img)))
            handler.send_header('X-Content-Type-Options', 'nosniff')
            handler.send_header('Cache-Control', 'no-store')
            handler.end_headers()
            handler.wfile.write(raw_img)
            return True
        if path == '/api/v2/phone/music/audio':
            from ..song_engine import AUDIO_TYPES, MAX_AUDIO_BYTES, safe_song_audio_path, validate_loopback_url
            if origins:
                scheme, _, authority = origins[0].partition('://')
                try:
                    if scheme not in ('http', 'https') or '/' in authority:
                        raise ValueError
                    validate_loopback_url('http://' + authority)
                except ValueError:
                    reply(403, error='Local audio origin required')
                    return True
            if method != 'GET':
                reply(405, error='Method not allowed')
                return True
            query = parse_qs(urlparse(handler.path).query, keep_blank_values=True,
                             strict_parsing=True, errors='strict')
            if (set(query) != {'character_id', 'file'}
                    or any(len(values) != 1 for values in query.values())):
                reply(400, error='Invalid audio request')
                return True
            cid, filename = query['character_id'][0], query['file'][0]
            if not isinstance(cid, str) or not server.engine.storage.load_profile(cid):
                reply(400, error='Invalid character')
                return True
            from .. import music_room
            try:
                target = safe_song_audio_path(server.engine.data_dir, cid, filename)
            except (ValueError, OSError, RuntimeError):
                reply(400, error='Invalid audio file')
                return True
            with server.engine.storage._connect() as db:
                sessions = music_room.view(db, cid)['sessions']
            allowed = any(
                item.get('is_real_singing') is True and item.get('audio_file') == filename
                for item in sessions
            )
            if not allowed or not target.is_file():
                reply(404, error='Audio not found')
                return True
            try:
                if not 0 < target.stat().st_size <= MAX_AUDIO_BYTES:
                    raise ValueError
                with target.open('rb') as stream:
                    raw_audio = stream.read(MAX_AUDIO_BYTES + 1)
                if not 0 < len(raw_audio) <= MAX_AUDIO_BYTES:
                    raise ValueError
            except (OSError, ValueError):
                reply(404, error='Audio unavailable')
                return True
            handler.send_response(200)
            handler.send_header('Content-Type', AUDIO_TYPES[target.suffix.lower()])
            handler.send_header('Content-Length', str(len(raw_audio)))
            handler.send_header('X-Content-Type-Options', 'nosniff')
            handler.send_header('Cache-Control', 'no-store')
            handler.end_headers()
            handler.wfile.write(raw_audio)
            return True
        if path == "/api/v2/starpost-status" and method=="POST":
            from .. import starpost_status
            data=json.loads(raw)
            if not isinstance(data,dict) or set(data)!={"character_id"}:
                raise ValueError
            cid=data["character_id"]
            if not isinstance(cid,str) or not server.engine.storage.load_profile(cid):
                raise ValueError
            reply(200,dict(character_id=cid,bridge=starpost_status.health(cid),
                           **starpost_status.snapshot(server.engine,cid)))
            return True
        if path in ("/api/v2/phone/novel", "/api/v2/phone/memo", "/api/v2/phone/commute", "/api/v2/phone/music", "/api/v2/phone/douyin", "/api/v2/phone/autonomy", "/api/v2/phone/takeout", "/api/v2/phone/market", "/api/v2/pc/store", "/api/v2/pc/lobby", "/api/v2/pc/stocks", "/api/v2/pc/autonomy"):
            from .phone import handle
            if method not in ("GET", "POST") or (path.endswith("/commute") and method != "GET"):
                reply(405, error="Method not allowed")
                return True
            try:
                sec = "pc_autonomy" if path == "/api/v2/pc/autonomy" else path.rsplit("/", 1)[1]
                result = handle(server.engine, sec, method, handler.path, raw,
                                stop_event=server.bili_stop)
            except (ValueError, KeyError, TypeError, RecursionError, OverflowError, binascii.Error) as exc:
                if path.endswith("/douyin"):
                    reply(400, error="请核对角色、标准抖音链接与观看记录，遇登录或验证码请停止")
                elif path.endswith("/autonomy"):
                    reply(400, error="请核对角色、自主行为类型及开关布尔值")
                elif path.endswith("/takeout"):
                    reply(400, error=str(exc) if isinstance(exc, ValueError) and str(exc) else "请核对店铺、白名单菜品与本地可用余额")
                elif path.endswith("/market"):
                    reply(400, error=str(exc) if isinstance(exc, ValueError) and str(exc) else "请核对商品名称、品类、参考价与本地可用余额")
                elif path.endswith("/store"):
                    reply(400, error=str(exc) if isinstance(exc, ValueError) and str(exc) else "请核对游戏 ID、游戏包格式与本地可用闲钱")
                elif path.endswith("/lobby"):
                    reply(400, error=str(exc) if isinstance(exc, ValueError) and str(exc) else "请核对联机游戏、室友选择与借玩许可")
                elif path.endswith("/stocks"):
                    reply(400, error=str(exc) if isinstance(exc, ValueError) and str(exc) else "请核对模拟证券标的、金额、行情时效与风控限额")
                else:
                    reply(400, error="请核对角色、请求字段、章节进度和摘抄原文")
            else:
                reply(200, result)
            return True
        if path == "/api/v2/materials" and method == "POST":
            from ..materials import browse
            reply(200,browse(server.engine,json.loads(raw)))
            return True
        if path == "/api/v2/trip-desk" and method == "POST":
            from ..trip_desk import browse
            from ..models import now_in_tz
            data=json.loads(raw)
            if not isinstance(data,dict) or set(data)!={"character_id"}:
                raise ValueError
            reply(200,browse(server.engine,data["character_id"],now_in_tz(server.engine.tz_name)))
            return True
        if path == "/api/v2/album" and method == "POST":
            from ..album import browse
            reply(200, browse(server.engine, json.loads(raw)))
            return True
        if path == "/api/v2/digital" and method == "POST":
            from ..digital import device
            from ..shelf import ACTIONS
            from .. import film_book
            from .. import letters, materials, column_ai, pc_scheduler, invites, pocket_life
            from ..models import now_in_tz
            try:
                data = json.loads(raw)
                if not isinstance(data, dict) or data.get("action") not in ("read","enable","disable","stop","online","offline","topic","forget","interests","reflect_on","reflect_off","video_once","video_review","video_auto","video_auto_review","video_link","video_auto_link","video_cancel",*ACTIONS,*film_book.ACTIONS,"work_mode",*letters.ACTIONS,*materials.ACTIONS,*column_ai.ACTIONS,*pc_scheduler.ACTIONS, *invites.ACTIONS,*pocket_life.ACTIONS):
                    raise ValueError
                version = data.get("version")
                if data["action"] != "read" and type(version) is not int:
                    raise ValueError
                result = device(server.engine, data.get("character_id"), now_in_tz(server.engine.tz_name), data["action"], version, topic=data.get("topic"), local_media=data.get("local_media",False),cloud_frame=data.get("cloud_frame",False),combined=data.get("combined",False), model_scope=data.get("model_scope"))
                reply(200, result)
            except ValueError:
                reply(400, error="角色或设备状态已变化，请刷新后重试")
            except Exception:
                reply(503, error="数字生活暂不可用")
            return True
        parts = path.strip('/').split('/')
        if parts[2:3] in (['map'], ['onboarding'], ['owner']) or parts[2:] == ['today', 'photo'] or parts[4:5] == ['capture-streetview']:
            status, result = server.phase3.route(method, parts[2:], raw)
            reply(status, result) if status < 400 else reply(status, error=result)
            return True
        if parts[2:3] != ['places'] or parts[4:5] in (['timeline'], ['scene-prompt']):
            status, result = server.phase2.route(method, parts[2:], handler.path, raw)
            reply(status, result) if status < 400 else reply(status, error=result)
            return True
        if len(parts) < 3 or parts[:3] != ['api', 'v2', 'places']:
            reply(404, error='Unknown v2 route')
            return True
        service = server.places
        data = None
        if method in ('POST', 'PATCH'):
            if handler.headers.get_content_type() == 'application/json':
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError('Expected JSON object')
            elif len(parts) == 5 and parts[4] == 'photos':
                data = raw
            else:
                raise ValueError('Expected application/json')
        result = None
        status = 200
        if len(parts) == 3:
            if method == 'GET':
                result = service.list_places()
            elif method == 'POST':
                result = service.create_place(data)
                status = 201
            else:
                reply(405, error='Method not allowed')
                return True
        elif len(parts) == 4:
            place_id = parts[3]
            if method == 'GET':
                result = service.get_place(place_id)
            elif method == 'PATCH':
                result = service.update_place(place_id, data)
            elif method == 'DELETE':
                service.delete_place(place_id)
            else:
                reply(405, error='Method not allowed')
                return True
        elif len(parts) in (5, 6) and parts[4] == 'photos':
            place_id = parts[3]
            if len(parts) == 5 and method == 'GET':
                result = service.list_photos(place_id)
            elif len(parts) == 5 and method == 'POST':
                if isinstance(data, dict):
                    encoded = data.get('base64', data.get('data', ''))
                    if not isinstance(encoded, str):
                        raise ValueError('Expected base64 string')
                    data = base64.b64decode(encoded, validate=True)
                if len(data) > MAX_PHOTO_BYTES:
                    reply(413, error='Photo exceeds 10 MB')
                    return True
                result = service.add_photo(place_id, data)
                status = 201
            elif len(parts) == 6 and method == 'DELETE':
                service.delete_photo(place_id, parts[5])
            elif len(parts) == 6 and method == 'GET':
                target = service.get_photo_file(place_id, parts[5])
                raw = target.read_bytes()
                handler.send_response(200)
                handler.send_header('Content-Type', {'.jpg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp'}[target.suffix])
                handler.send_header('Content-Length', str(len(raw)))
                handler.send_header('X-Content-Type-Options', 'nosniff')
                handler.end_headers()
                handler.wfile.write(raw)
                return True
            else:
                reply(405, error='Method not allowed')
                return True
        else:
            reply(404, error='Unknown v2 route')
            return True
        reply(status, result)
    except KeyError:
        reply(404, error='Place or photo not found')
    except sqlite3.IntegrityError:
        reply(409, error='Place association already exists')
    except (ValueError, TypeError, OverflowError, sqlite3.ProgrammingError, binascii.Error):
        reply(400, error='Invalid place or photo request')
    except Exception:
        reply(500, error='Place operation failed')
    return True
