"""Single-submit video adapters for the creator worker."""
import base64
import http.client
import ipaddress
import json
import re
import secrets
import shutil
import socket
import time
from copy import deepcopy
from pathlib import Path
from urllib.parse import quote, urlencode, urljoin, urlsplit

from . import comic_studio
from .models import now_in_tz

PREFIX = "video_backends:v1:"
CFG = PREFIX + "cfg"
MAX_CLIP = 40 * 1024 * 1024
MB = 1024 * 1024
DEFAULTS = dict(
    enabled=False, default_provider="ffmpeg_only", allow_autonomous_video=False,
    daily_limit=5, max_shot_duration_sec=6, send_keyframe_image=True,
    providers=dict(
        openai_compat=dict(api_base="", api_key="", model="sora-2"),
        jimeng=dict(api_base="https://ark.cn-beijing.volces.com/api/v3", api_key="",
                    model="doubao-seedance-1-0-pro-250528"),
        veo=dict(api_base="https://generativelanguage.googleapis.com/v1beta", api_key="",
                 model="veo-2.0-generate-001"),
        custom_http=dict(submit_url="", poll_url_template="", api_key="", auth_header="Authorization",
                         model="", allow_local_webhook=False),
        comfy_i2v=dict(workflow_name="", positive_node_id="", image_node_id="", seed_node_id="", min_free_mb=8000),
    ))


def config(engine):
    return engine.storage.get_setting(CFG, deepcopy(DEFAULTS))


URL_FIELDS = ("api_base", "submit_url", "poll_url_template")


def _masked_url(value):
    base, sep, query = value.partition("?")
    if not sep:
        return value
    return base + "?" + "&".join(
        part.partition("=")[0] + "=***" if "=" in part else "***"
        for part in query.split("&")
    )


def _public(cfg):
    result = deepcopy(cfg)
    for p in result["providers"].values():
        for field in URL_FIELDS:
            if field in p:
                p[field] = _masked_url(p[field])
        if "api_key" in p:
            p["has_api_key"] = bool(p.pop("api_key"))
    return result


def public_config(engine):
    return _public(config(engine))


def _merge(dst, patch):
    if not isinstance(patch, dict):
        raise ValueError("视频配置无效")
    origin_changed = False
    for k, v in patch.items():
        if k in ("clear_api_key", "has_api_key") and "api_key" in dst and type(v) is bool:
            continue
        if k not in dst or type(v) is not type(dst[k]):
            raise ValueError("视频配置字段或类型无效")
        if isinstance(v, dict):
            _merge(dst[k], v)
        elif isinstance(v, str):
            if len(v) > 4096 or not v.isprintable():
                raise ValueError("视频配置文本无效")
            if k in URL_FIELDS and "***" in v.partition("?")[2]:
                if v.strip().partition("?")[0] != dst[k].partition("?")[0]:
                    raise ValueError("地址已修改，请重新填写查询参数")
                continue
            if k in URL_FIELDS and _origin(urlsplit(dst[k])) != _origin(urlsplit(v.strip())):
                origin_changed = True
            if k != "api_key" or v.strip():
                dst[k] = v.strip()
        else:
            dst[k] = v
    if patch.get("clear_api_key") is True or (origin_changed and not patch.get("api_key", "").strip()):
        dst["api_key"] = ""


def merge_config(engine, cfg, patch):
    _merge(cfg, patch)
    providers = cfg["providers"]
    if (cfg["default_provider"] not in ("ffmpeg_only", *providers)
            or not 0 <= cfg["daily_limit"] <= 100 or not 3 <= cfg["max_shot_duration_sec"] <= 15
            or not 0 <= providers["comfy_i2v"]["min_free_mb"] <= 1048576):
        raise ValueError("视频引擎或额度无效")
    for p in providers.values():
        for field in URL_FIELDS:
            if p.get(field):
                _target(p[field], p.get("allow_local_webhook", False), resolve=False)
    header = providers["custom_http"]["auth_header"]
    if (not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,79}", header)
            or header.lower() in ("host", "content-length", "transfer-encoding", "connection", "cookie",
                                  "proxy-authorization", "content-type", "upgrade", "expect")):
        raise ValueError("认证头无效")
    name = providers["comfy_i2v"]["workflow_name"]
    if name:
        _workflow_path(engine, name)
    return cfg


def update_config(engine, patch):
    with engine.storage._connect(immediate=True) as db:
        row = db.execute("SELECT value FROM meta WHERE key=?", (CFG,)).fetchone()
        cfg = json.loads(row[0]) if row else deepcopy(DEFAULTS)
        merge_config(engine, cfg, patch)
        db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (CFG, json.dumps(cfg)))
    return _public(cfg)


def usage(engine):
    day = str(now_in_tz(engine.tz_name).date())
    return dict(day=day, count=engine.storage.get_setting(PREFIX + "usage:" + day, 0))


def _reserve(engine, cfg):
    with engine.storage._connect(immediate=True) as db:
        if engine._shutdown_event.is_set():
            raise ValueError("视频任务已停止")
        row = db.execute("SELECT value FROM meta WHERE key=?", (CFG,)).fetchone()
        if not row or json.loads(row[0]) != cfg:
            raise ValueError("视频设置已变更，请重新确认")
        key = PREFIX + "usage:" + str(now_in_tz(engine.tz_name).date())
        row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        count = int(row[0]) if row else 0
        if cfg["daily_limit"] and count >= cfg["daily_limit"]:
            raise ValueError("今日视频额度已用完")
        db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, str(count + 1)))


def _workflow_path(engine, name):
    if (not isinstance(name, str) or not re.fullmatch(r"[\w-]{1,90}\.json", name, re.I)
            or Path(name).is_reserved()):
        raise ValueError("工作流文件名无效")
    path = Path(engine.data_dir).resolve() / "creator_studio" / "_workflows" / name
    if path.resolve() != path or path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
        raise ValueError("工作流路径无效")
    return path


def _workflow(raw):
    if len(raw) > MB:
        raise ValueError("工作流超过 1MB")

    def unique(items):
        if len(dict(items)) != len(items):
            raise ValueError("工作流字段重复")
        return dict(items)

    try:
        obj = json.loads(raw, object_pairs_hook=unique)
        json.dumps(obj, allow_nan=False)
    except (ValueError, RecursionError):
        raise ValueError("工作流 JSON 无效") from None
    if not isinstance(obj, dict) or not obj or any(
            not k or not isinstance(n, dict) or not isinstance(n.get("inputs"), dict)
            or not isinstance(n.get("class_type"), str) or not n["class_type"] for k, n in obj.items()):
        raise ValueError("请上传 ComfyUI API 格式工作流")
    return obj


def upload_i2v_workflow(engine, filename, workflow_json):
    from .creator_studio import _write
    path = _workflow_path(engine, filename)
    if not isinstance(workflow_json, str):
        raise ValueError("工作流须为 JSON 文本")
    raw = workflow_json.encode()
    _workflow(raw)
    _write(path.parent, filename, raw)
    return dict(filename=filename)


def providers(engine):
    cfg = config(engine)
    folder = _workflow_path(engine, "probe.json").parent
    names = []
    for path in folder.glob("*.json"):
        try:
            if _workflow_path(engine, path.name).is_file() and path.stat().st_size <= MB:
                names.append(path.name)
        except (OSError, ValueError):
            continue
    result = [dict(id="ffmpeg_only", ready=bool(shutil.which("ffmpeg")), cloud=False, i2v=False)]
    for name, p in cfg["providers"].items():
        local = name == "comfy_i2v"
        if local:
            ready = p["workflow_name"] in names and all(p[k] for k in ("positive_node_id", "image_node_id", "seed_node_id"))
        elif name == "custom_http":
            ready = bool(p["submit_url"])
        else:
            ready = all(p.values())
        result.append(dict(id=name, ready=ready, cloud=not local, i2v=True, t2v=not local,
                           workflows=sorted(names) if local else []))
    return result


def clip_ext(raw):
    if not isinstance(raw, bytes) or not 12 <= len(raw) <= MAX_CLIP:
        raise ValueError("视频大小无效")
    if (raw[4:8] == b"ftyp" and 12 <= int.from_bytes(raw[:4], "big") <= len(raw)
            and raw[8:12] in (b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"avc1", b"mp41", b"mp42", b"M4V ", b"dash")):
        return ".mp4"
    if raw.startswith(b"\x1aE\xdf\xa3") and b"webm" in raw[:4096]:
        return ".webm"
    raise ValueError("无效 MP4/WebM")


def _target(url, local=False, *, resolve=True):
    if not isinstance(url, str) or len(url) > 16384 or re.search(r"[\s\\#\x00-\x1f]", url):
        raise ValueError("视频 URL 无效")
    u = urlsplit(url)
    host = u.hostname
    loop = local and host in ("localhost", "127.0.0.1")
    if (not host or u.username is not None or "%" in host or not host.isascii() or u.port == 0
            or u.scheme != "https" and not (loop and u.scheme == "http")):
        raise ValueError("视频接口须使用 HTTPS")
    if loop:
        return u, "127.0.0.1"
    if host.rstrip(".") == "localhost":
        raise ValueError("禁止访问本机")
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        if not resolve:
            return u, None
        addresses = [ipaddress.ip_address(a[4][0]) for a in socket.getaddrinfo(host, u.port or 443, type=socket.SOCK_STREAM)]
    for ip in addresses:
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local
                or ip.is_private or getattr(ip, "ipv4_mapped", None) or getattr(ip, "sixtofour", None)):
            raise ValueError("禁止访问非公网地址")
    return u, str(addresses[0])


def _origin(u):
    return u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80)


def _read(response, limit, deadline):
    length = response.getheader("Content-Length")
    if length and not 0 <= int(length) <= limit:
        raise ValueError("视频响应过大")
    raw = bytearray()
    while True:
        part = response.read1(min(65536, limit + 1 - len(raw)))
        if time.monotonic() > deadline:
            raise TimeoutError
        if not part:
            break
        raw.extend(part)
        if len(raw) > limit:
            raise ValueError("视频响应过大")
    if length and len(raw) != int(length):
        raise ValueError("视频响应中断")
    return bytes(raw)


class _Client:
    def __init__(self, engine, cfg, endpoint, headers, http_fn, local=False):
        self.engine, self.cfg = engine, cfg
        self.headers, self.http_fn = headers, http_fn
        self.origin = _origin(_target(endpoint, local, resolve=False)[0])
        self.local = local and self.origin[1] in ("127.0.0.1", "localhost")
        self.deadline = time.monotonic() + 480

    def request(self, url, *, payload=None, multipart=None, download=False, sync=False):
        method = "POST" if payload is not None else "GET"
        for _ in range(6):
            if self.engine._shutdown_event.is_set():
                raise ValueError("视频任务已停止")
            u, ip = _target(url, self.local)
            same = _origin(u) == self.origin
            if not same and ip == "127.0.0.1":
                raise ValueError("本地接口不可跨端口跳转")
            headers = dict(self.headers) if same else {}
            body = None
            if multipart:
                body, headers["Content-Type"] = multipart
            elif payload is not None:
                body = json.dumps(payload, allow_nan=False).encode()
                headers["Content-Type"] = "application/json"
            timeout = min(60, self.deadline - time.monotonic())
            if timeout <= 0:
                raise TimeoutError
            if method == "POST":
                _reserve(self.engine, self.cfg)
            if self.http_fn:
                result = self.http_fn(method, url, headers=headers, json=payload, body=body, timeout=timeout)
                if isinstance(result, (bytes, dict)):
                    return result
                response, conn = result, None
            else:
                cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
                conn = cls(u.hostname, u.port, timeout=timeout)
                # Pin the checked IP while preserving TLS hostname verification and Host.
                conn._create_connection = lambda addr, *args: socket.create_connection((ip, addr[1]), *args)
                try:
                    conn.request(method, u.path + ("?" + u.query if u.query else "") or "/", body, headers)
                    response = conn.getresponse()
                except Exception:
                    conn.close()
                    raise
            try:
                if method == "GET" and response.status in (301, 302, 303, 307, 308):
                    location = response.getheader("Location")
                    if not location:
                        raise ValueError("视频跳转无效")
                    url = urljoin(url, location)
                    continue
                if not 200 <= response.status < 300:
                    raise ValueError("视频服务请求失败")
                raw = _read(response, MAX_CLIP if download or sync else 4 * MB, self.deadline)
                if download or sync and not raw.lstrip().startswith(b"{"):
                    return raw
                return json.loads(raw)
            finally:
                response.close()
                if conn:
                    conn.close()
        raise ValueError("视频跳转过多")

    def poll(self, url):
        for i in range(60):
            if i:
                if self.engine._shutdown_event.wait(min(8, max(0, self.deadline - time.monotonic()))):
                    raise ValueError("视频任务已停止")
            yield self.request(url)
        raise TimeoutError("视频任务轮询超时")


def _multipart(fields, image):
    boundary = secrets.token_hex(20)
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
             for k, v in fields.items()]
    if image:
        parts.extend([f'--{boundary}\r\nContent-Disposition: form-data; name="input_reference"; '
                      'filename="frame.png"\r\nContent-Type: image/png\r\n\r\n'.encode(), image, b"\r\n"])
    return b"".join(parts) + f"--{boundary}--\r\n".encode(), "multipart/form-data; boundary=" + boundary


def _result(obj):
    if isinstance(obj, bytes):
        return obj
    if obj.get("error") or str(obj.get("status", "")).lower() in (
            "failed", "error", "cancelled", "canceled", "expired"):
        raise ValueError("视频任务失败")
    for item in (obj, obj.get("output"), obj.get("content"), obj.get("data")):
        if isinstance(item, list) and item:
            item = item[0]
        if isinstance(item, dict):
            url = item.get("video_url") or item.get("url")
            if url:
                return url
    response = obj.get("response", {})
    for group, field in ((response.get("generateVideoResponse", {}), "generatedSamples"),
                         (response, "generatedVideos"), (response, "videos")):
        if group.get(field):
            entry = group[field][0]
            return entry.get("video", entry)["uri"]


def _cloud(engine, cfg, provider, prompt, image_path, ratio, seconds, http_fn):
    p = cfg["providers"][provider]
    base = p.get("api_base", "").rstrip("/")
    from .model_routes import secret
    key, model = secret(p["api_key"]), p["model"]
    header = p.get("auth_header", "Authorization")
    if provider == "veo":
        header = "x-goog-api-key"
    headers = {header: ("Bearer " if header.lower() == "authorization" else "") + key} if key else {}
    client = _Client(engine, cfg, base or p.get("submit_url"), headers, http_fn, p.get("allow_local_webhook", False))
    image = None
    if image_path and cfg["send_keyframe_image"]:
        with Path(image_path).open("rb") as f:
            image = f.read(16 * MB + 1)
        if len(image) > 16 * MB or not image.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("首帧须为 PNG")
    if image and provider == "openai_compat":
        import io
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(image)) as source:
            if source.width * source.height > 24_000_000:
                raise ValueError("首帧过大")
            output = io.BytesIO()
            ImageOps.fit(source.convert("RGB"), (720, 1280) if ratio == "9:16" else (1280, 720)).save(output, "PNG")
            image = output.getvalue()
    encoded = base64.b64encode(image).decode() if image else ""
    data_url = "data:image/png;base64," + encoded
    multipart = None
    if provider == "openai_compat":
        url = base + ("/v1" if not urlsplit(base).path else "") + "/videos"
        if model.startswith("sora-"):
            seconds = max((x for x in (4, 8, 12) if x <= seconds), default=0)
            if not seconds:
                raise ValueError("该模型至少需要 4 秒")
        payload = dict(model=model, prompt=prompt, seconds=str(seconds),
                       size="720x1280" if ratio == "9:16" else "1280x720")
        multipart = _multipart(payload, image)
    elif provider == "jimeng":
        url = base + "/contents/generations/tasks"
        content = [dict(type="text", text=prompt)]
        if image:
            content.append(dict(type="image_url", image_url=dict(url=data_url), role="first_frame"))
        payload = dict(model=model, content=content, duration=seconds, ratio=ratio)
    elif provider == "veo":
        url = base + "/models/" + quote(model, safe="") + ":predictLongRunning"
        instance = dict(prompt=prompt)
        if image:
            instance["image"] = dict(bytesBase64Encoded=encoded, mimeType="image/png")
        payload = dict(instances=[instance], parameters=dict(aspectRatio=ratio, durationSeconds=seconds))
    else:
        url = p["submit_url"]
        payload = dict(model=model, prompt=prompt, ratio=ratio, duration_sec=seconds)
        if image:
            payload["image"] = data_url
    obj = client.request(url, payload=payload, multipart=multipart, sync=provider == "custom_http")
    result = _result(obj)
    if not result:
        task = obj.get("id") or obj.get("task_id") or obj.get("name")
        if not task or obj.get("done"):
            raise ValueError("视频任务缺少标识或结果")
        task = str(task)
        if any(x in ("", ".", "..") for x in task.split("/")):
            raise ValueError("视频任务标识无效")
        if provider == "veo":
            poll = base + "/" + quote(task, safe="/")
        elif provider == "custom_http":
            poll = p["poll_url_template"].replace("{id}", quote(task, safe="")).replace("{task_id}", quote(task, safe=""))
        else:
            poll = url + "/" + quote(task, safe="")
        for state in client.poll(poll):
            result = _result(state)
            if result:
                break
            if provider == "openai_compat" and state.get("status") in ("completed", "succeeded"):
                result = poll + "/content"
                break
            if state.get("done"):
                raise ValueError("任务没有返回视频")
    return result if isinstance(result, bytes) else client.request(result, download=True)



def _comfy(engine, cfg, prompt, image_path, http_fn):
    from .comfy_bridge import _ollama_keepalive
    try:
        from ..comfy_renderer.vram_guard import GlobalVramLock, check_vram_available
    except ImportError:
        from comfy_renderer.vram_guard import GlobalVramLock, check_vram_available

    p = cfg["providers"]["comfy_i2v"]
    if not image_path or not Path(image_path).is_file():
        raise ValueError("本地 I2V 需要首帧")
    with _workflow_path(engine, p["workflow_name"]).open("rb") as f:
        graph = _workflow(f.read(MB + 1))
    positive, image, seed = (graph[p[k]]["inputs"] for k in ("positive_node_id", "image_node_id", "seed_node_id"))
    seed_key = "noise_seed" if "noise_seed" in seed else "seed"
    if "text" not in positive or "image" not in image or seed_key not in seed:
        raise ValueError("工作流节点不匹配")
    positive["text"] = prompt
    seed[seed_key] = secrets.randbits(52)
    gpu = engine.comfy
    base = gpu.comfy_url.rstrip("/")
    if _target(base, True)[1] != "127.0.0.1":
        raise ValueError("仅允许本地 ComfyUI")
    gpu.cache_dir.mkdir(parents=True, exist_ok=True)
    with gpu._render_lock, GlobalVramLock(gpu.cache_dir / "city_life_vram.lock"):
        comfy, spawned = comic_studio._open_local_comfy(engine, vram_locked=True)
        try:
            if not check_vram_available(min_free_mb=p["min_free_mb"], query_fn=gpu.query_fn)[0]:
                raise ValueError("显存不足")
            image["image"] = comic_studio._upload_comfy_image(base, Path(image_path))
            client = _Client(engine, cfg, base, {}, http_fn, local=True)
            task = client.request(base + "/prompt", payload={"prompt": graph})["prompt_id"]
            if not re.fullmatch(r"[\w-]+", task):
                raise ValueError("ComfyUI 任务无效")
            for history in client.poll(base + "/history/" + task):
                if task not in history:
                    continue
                item = history[task]
                if item.get("status", {}).get("status_str") == "error":
                    raise ValueError("ComfyUI 出片失败")
                for output in item.get("outputs", {}).values():
                    for field in ("videos", "gifs", "images"):
                        for entry in output.get(field, []):
                            name = entry.get("filename", "")
                            folder = entry.get("subfolder", "")
                            if (re.fullmatch(r"[\w .-]+\.(?:mp4|webm)", name, re.I)
                                    and re.fullmatch(r"[\w /-]*", folder) and not folder.startswith("/")):
                                query = urlencode(dict(filename=name, subfolder=folder, type="output"))
                                return client.request(base + "/view?" + query, download=True)
                if item.get("status", {}).get("completed"):
                    raise ValueError("工作流未输出视频")
        finally:
            if spawned:
                try:
                    comfy.stop()
                finally:
                    _ollama_keepalive(gpu.ollama_url, gpu.ollama_evict_models, "30m")


def select_provider(cfg, provider=None, autonomous=False):
    name = cfg["default_provider"] if provider is None else provider
    if not cfg["enabled"] or autonomous and not cfg["allow_autonomous_video"]:
        raise ValueError("AI 视频未授权")
    if not isinstance(name, str) or name not in cfg["providers"]:
        raise ValueError("请指定 AI 视频渠道")
    p = cfg["providers"][name]
    if name not in ("custom_http", "comfy_i2v") and not all(p.values()):
        raise ValueError("请先配置视频服务")
    if name == "custom_http" and not p["submit_url"]:
        raise ValueError("请先配置视频地址")
    return name


def generate_clip(engine, *, provider, prompt, image_path=None, ratio="9:16", duration_sec=5,
                  autonomous=False, http_fn=None) -> tuple[bytes, str]:
    cfg = config(engine)
    provider = select_provider(cfg, provider, autonomous)
    if ratio not in ("9:16", "16:9") or type(duration_sec) is not int or duration_sec < 1 or not prompt:
        raise ValueError("视频参数无效")
    seconds = min(duration_sec, cfg["max_shot_duration_sec"])
    try:
        if provider == "comfy_i2v":
            raw = _comfy(engine, cfg, prompt, image_path, http_fn)
        else:
            raw = _cloud(engine, cfg, provider, prompt, image_path, ratio, seconds, http_fn)
        return raw, clip_ext(raw)
    except TimeoutError:
        raise TimeoutError("视频任务超时，请先核对任务，未自动重投") from None
    except Exception:
        # Third-party exceptions may contain signed URLs, headers or response bodies.
        raise ValueError("生成失败，请检查视频设置、额度及任务状态") from None

