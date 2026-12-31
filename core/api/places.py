"""Business handlers for v2. Framing, authorization and JSON belong to the gateway."""
import base64
import binascii
import re
from http.client import HTTPException
from urllib.parse import parse_qs

from ..place_service import MAX_PHOTO_BYTES


def voice(handler, server, data, reply):
    from .. import voice_hub, voice_stt

    path = handler.parsed.path
    try:
        if "/audio/" in path:
            raw, mime = voice_hub.read_audio(server.engine, path.rsplit("/", 1)[1])
            handler.cache_control = "no-store"
            return handler.send_bytes(raw, mime)
        service = voice_stt if "/stt/" in path else voice_hub
        result = (dict(service.get_state(server.engine), server_id=server.server_id)
                  if path.endswith("/state") else service.handle_action(server.engine, data))
    except voice_hub.VoiceError as exc:
        return reply(400, error=str(exc))
    except FileNotFoundError:
        return reply(404, error="语音文件不存在")
    except (ValueError, TypeError, KeyError, AttributeError):
        return reply(400, error="语音参数无效")
    except Exception:
        return reply(503, error="语音服务暂不可用")
    return reply(200, result)


def real_game(handler, server, data, reply):
    try:
        from .. import real_game

        path = handler.parsed.path
        if path.endswith("/state"):
            result = dict(real_game.get_state(server.engine), server_id=server.server_id)
        elif not isinstance(data, dict):
            raise ValueError("请求内容须为 JSON 对象")
        elif path.endswith("/buckshot/decide"):
            result = real_game.handle_buckshot_decide(server.engine, data)
        elif path.endswith("/buckshot/event"):
            result = real_game.handle_buckshot_event(server.engine, data)
        else:
            result = real_game.handle_action(server.engine, data)
    except ValueError as exc:
        return reply(400, error=str(exc))
    except Exception:
        return reply(503, error="真实游戏服务暂不可用")
    return reply(200, result)


def wallpaper(handler, server, data, reply):
    from .. import phone_wallpaper as wallpaper

    engine, method = server.engine, handler.command
    subdir = {"phone": "wallpapers", "pc": "pc_wallpapers", "tv": "tv_wallpapers"}[
        handler.parsed.path.split("/")[3]
    ]
    try:
        if method == "GET":
            query = parse_qs(handler.parsed.query, keep_blank_values=True,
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
            if handler.parsed.query:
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
        handler.send_bytes(image, mime)


def tv(handler, server, fields, reply):
    from .. import tv_hub

    engine = server.engine
    reading = handler.command == "GET"
    query = handler.parsed.query
    try:
        if reading:
            fields = parse_qs(query, strict_parsing=True, errors="strict", max_num_fields=1)
            cid = fields["character_id"][0]
        else:
            if query:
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


def open_reader(handler, server, data, reply):
    from .. import open_reader as reader

    engine, path = server.engine, handler.parsed.path
    try:
        if path == "/api/v2/open-read/edge-share":
            return reply(200, reader.edge_share(engine, handler.headers["X-CityLife-Pair-Token"], data))
        if path == "/api/v2/open-read/edge-extension.zip":
            query = parse_qs(handler.parsed.query, max_num_fields=1)
            cid = query.get("character_id", ["hajimi"])[0]
            blob = reader.build_edge_extension_zip(server.port, reader.pair_token(engine), cid)
            handler.send_response(200)
            handler.send_header("Content-Type", "application/zip")
            handler.send_header("Content-Disposition", 'attachment; filename="citylife-edge.zip"')
            handler.send_header("Content-Length", str(len(blob)))
            handler.end_headers()
            return handler.wfile.write(blob)
        if path == "/api/v2/open-read/state":
            query = parse_qs(handler.parsed.query, max_num_fields=1)
            return reply(200, reader.state(engine, query.get("character_id", [None])[0]))
        return reply(200, reader.action(engine, data))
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


def creator(handler, server, data, reply):
    from .. import creator_studio

    try:
        if handler.command == "POST":
            return reply(200, creator_studio.action(server.engine, data))
        return _creator_get(handler, server, reply)
    except creator_studio.ExportError as exc:
        reply(429 if "繁忙" in str(exc) else 413, error=str(exc))
    except (KeyError, ValueError, TypeError, RecursionError):
        reply(400, error="工坊请求或素材无效")


def _creator_get(handler, server, reply):
    from .. import creator_studio

    route = handler.parsed.path.rsplit("/", 1)[1]
    query = parse_qs(handler.parsed.query, keep_blank_values=True, max_num_fields=3)
    if any(len(v) != 1 for v in query.values()):
        raise ValueError()
    cid = query["character_id"][0]
    if route == "state":
        return reply(200, creator_studio.state(server.engine, cid))
    pid = query["project_id"][0]
    if route == "asset":
        asset = creator_studio.safe_asset_path(server.engine, cid, pid, query["file"][0])
        return _creator_asset(handler, asset)
    if not handler.authorize_export(cid, pid, query):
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


def api_center(handler, server, data, reply):
    from .. import api_center

    if handler.command == "GET":
        return reply(200, api_center.state(server.engine))
    try:
        reply(200, api_center.action(server.engine, data))
    except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
        reply(400, error="API 配置无效，请检查地址、选项与字段格式")


def draw(handler, server, data, reply):
    from .. import draw_studio

    if handler.command == "GET":
        query = parse_qs(handler.parsed.query, keep_blank_values=True, max_num_fields=1)
        reply(200, draw_studio.state(server.engine, query.get("character_id", [None])[0]))
    else:
        reply(200, draw_studio.action(server.engine, data))


def presence(handler, server, data, reply):
    from .. import app_presence, idle_couse_lab

    path = handler.parsed.path
    if path.startswith("/api/v2/presence/couse/"):
        try:
            if path.endswith("/decide") and handler.command == "POST":
                token = handler.headers.get("X-Couse-Session-Token", "")
                reply(200, idle_couse_lab.decide(server.engine, token, data))
            elif path.endswith("/complete") and handler.command == "POST":
                token = handler.headers.get("X-Couse-Session-Token", "")
                reply(200, idle_couse_lab.complete(server.engine, token, data))
            elif handler.command == "POST":
                reply(200, idle_couse_lab.action(server.engine, data, server=server))
            else:
                reply(200, idle_couse_lab.state(server.engine))
        except PermissionError:
            reply(403, error="无效的借电脑会话令牌")
        except (ValueError, RuntimeError, TimeoutError) as exc:
            reply(400, error=str(exc) or "借电脑请求参数无效")
        return
    if handler.command == "POST":
        reply(200, app_presence.action(server.engine, data))
    elif path.endswith("/state"):
        reply(200, app_presence.state(server.engine, listening=server.listening))
    else:
        reply(200, app_presence.probe_once(server.engine))


def stickers(handler, server, data, reply):
    from .. import stickers

    path, method = handler.parsed.path, handler.command
    args = data
    if method == "GET":
        query = parse_qs(handler.parsed.query, max_num_fields=4)
        if any(len(v)!=1 for v in query.values()):
            raise ValueError()
        args = {k:v[0] for k,v in query.items()}
    cid = stickers._cid(args["character_id"])
    if not server.engine.storage.load_profile(cid):
        raise ValueError()
    if path == "/api/v2/stickers/image" and method=="GET":
        file,mime = stickers.get_sticker_file(server.engine,cid,args["id"])
        body = file.read_bytes()
        handler.send_bytes(body, mime)
    elif path == "/api/v2/stickers/state" and method=="GET":
        reply(200,stickers.state(server.engine,cid,args.get("category",""),
                                 args.get("q",""),args.get("source","")))
    elif path == "/api/v2/stickers/action" and method=="POST":
        reply(200,stickers.action(server.engine,cid,args))
    else:
        reply(404,error="Unknown sticker route")


def health(handler, server, data, reply):
    reply(200, server.diagnose())


def market_image(handler, server, data, reply):
    query = parse_qs(handler.parsed.query, keep_blank_values=True,
                     strict_parsing=True, errors='strict', max_num_fields=2)
    if (set(query) != {'character_id', 'file'}
            or any(len(values) != 1 for values in query.values())):
        reply(400, error='Invalid image request')
        return
    cid, filename = query['character_id'][0], query['file'][0]
    if not isinstance(cid, str) or not server.engine.storage.load_profile(cid):
        reply(400, error='Invalid character')
        return
    from .. import life_catalog, takeout_market
    with server.engine.storage._connect() as db:
        allowed = takeout_market.image_allowed(db, cid, filename)
    if not allowed:
        reply(404, error='Image not found')
        return
    try:
        stored = life_catalog.get_product_image(server.engine.data_dir, cid, filename)
    except (ValueError, OSError):
        reply(400, error='Invalid image file')
        return
    if stored is None:
        reply(404, error='Image not found')
        return
    raw_img, mime = stored
    handler.send_bytes(raw_img, mime)


def music_audio(handler, server, data, reply):
    from ..song_engine import AUDIO_TYPES, MAX_AUDIO_BYTES, safe_song_audio_path
    query = parse_qs(handler.parsed.query, keep_blank_values=True,
                     strict_parsing=True, errors='strict')
    if (set(query) != {'character_id', 'file'}
            or any(len(values) != 1 for values in query.values())):
        reply(400, error='Invalid audio request')
        return
    cid, filename = query['character_id'][0], query['file'][0]
    if not isinstance(cid, str) or not server.engine.storage.load_profile(cid):
        reply(400, error='Invalid character')
        return
    from .. import music_room
    try:
        target = safe_song_audio_path(server.engine.data_dir, cid, filename)
    except (ValueError, OSError, RuntimeError):
        reply(400, error='Invalid audio file')
        return
    with server.engine.storage._connect() as db:
        sessions = music_room.view(db, cid)['sessions']
    allowed = any(
        item.get('is_real_singing') is True and item.get('audio_file') == filename
        for item in sessions
    )
    if not allowed or not target.is_file():
        reply(404, error='Audio not found')
        return
    try:
        if not 0 < target.stat().st_size <= MAX_AUDIO_BYTES:
            raise ValueError
        with target.open('rb') as stream:
            raw_audio = stream.read(MAX_AUDIO_BYTES + 1)
        if not 0 < len(raw_audio) <= MAX_AUDIO_BYTES:
            raise ValueError
    except (OSError, ValueError):
        reply(404, error='Audio unavailable')
        return
    handler.send_bytes(raw_audio, AUDIO_TYPES[target.suffix.lower()])


def starpost_status(handler, server, data, reply):
    from .. import starpost_status
    if not isinstance(data,dict) or set(data)!={"character_id"}:
        raise ValueError
    cid=data["character_id"]
    if not isinstance(cid,str) or not server.engine.storage.load_profile(cid):
        raise ValueError
    reply(200,dict(character_id=cid,bridge=starpost_status.health(cid),
                   **starpost_status.snapshot(server.engine,cid)))


def phone(handler, server, data, reply):
    from .phone import handle

    path, method = handler.parsed.path, handler.command
    try:
        sec = "pc_autonomy" if path == "/api/v2/pc/autonomy" else path.rsplit("/", 1)[1]
        result = handle(server.engine, sec, method, handler.path, data,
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


def materials(handler, server, data, reply):
    from ..materials import browse
    reply(200, browse(server.engine, data))


def trip_desk(handler, server, data, reply):
    from ..trip_desk import browse
    from ..models import now_in_tz

    if set(data) != {"character_id"}:
        raise ValueError
    reply(200, browse(server.engine, data["character_id"], now_in_tz(server.engine.tz_name)))


def album(handler, server, data, reply):
    from ..album import browse
    reply(200, browse(server.engine, data))


def digital(handler, server, data, reply):
    from ..digital import device
    from ..shelf import ACTIONS
    from .. import film_book
    from .. import letters, materials, column_ai, pc_scheduler, invites, pocket_life
    from ..models import now_in_tz
    try:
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


def phase2(handler, server, data, reply):
    parts = handler.parsed.path.strip("/").split("/")[2:]
    status, result = server.phase2.route(handler.command, parts, handler.path, data)
    reply(status, result) if status < 400 else reply(status, error=result)


def phase3(handler, server, data, reply):
    parts = handler.parsed.path.strip("/").split("/")[2:]
    status, result = server.phase3.route(handler.command, parts, data)
    reply(status, result) if status < 400 else reply(status, error=result)


def places(handler, server, data, reply):
    method = handler.command
    parts = handler.parsed.path.strip("/").split("/")
    service = server.places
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
            return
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
            return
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
                return
            result = service.add_photo(place_id, data)
            status = 201
        elif len(parts) == 6 and method == 'DELETE':
            service.delete_photo(place_id, parts[5])
        elif len(parts) == 6 and method == 'GET':
            target = service.get_photo_file(place_id, parts[5])
            raw = target.read_bytes()
            handler.send_bytes(raw, {'.jpg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp'}[target.suffix])
            return
        else:
            reply(405, error='Method not allowed')
            return
    else:
        reply(404, error='Unknown v2 route')
        return
    reply(status, result)
