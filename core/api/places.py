"""Private v2 place routes, kept separate from legacy handlers."""
import base64
import binascii
import json
import sqlite3
from urllib.parse import urlparse
from uuid import uuid4

from ..place_service import MAX_PHOTO_BYTES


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
        if length < 0 or length > 14 * 1024 * 1024:
            reply(413, error='Request exceeds upload limit')
            return True
        if length:
            handler.connection.settimeout(20)
        raw = handler.rfile.read(length)
        if len(raw) != length:
            raise ValueError('Incomplete request')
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
        if (host not in {f'127.0.0.1:{server.port}', f'localhost:{server.port}'}
                or handler.headers.get_all('Host') != [host]
                or not origin_ok
                or not sec_ok):
            reply(403, error='Private API requires local loopback origin')
            return True
        if method in ('POST', 'PATCH', 'DELETE') and handler.headers.get_all('X-CityLife-Server-Id') != [server.server_id]:
            reply(409, error='Server identity mismatch')
            return True
        if path == '/api/v2/health/diagnose' and method == 'GET':
            reply(200, server.diagnose())
            return True
        if path == "/api/v2/digital" and method == "POST":
            from ..digital import device
            from ..shelf import ACTIONS
            from .. import film_book
            from .. import pc_games, invites
            from ..models import now_in_tz
            try:
                data = json.loads(raw)
                if not isinstance(data, dict) or data.get("action") not in ("read","enable","disable","stop","online","offline","topic","forget","interests","reflect_on","reflect_off","video_once","video_review","video_auto","video_auto_review","video_link","video_auto_link","video_cancel",*ACTIONS,*film_book.ACTIONS,*pc_games.ACTIONS, *invites.ACTIONS):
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
