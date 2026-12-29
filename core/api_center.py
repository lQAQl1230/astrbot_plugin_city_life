"""Shared API preferences and read-only, credential-safe connection checks."""
from concurrent.futures import ThreadPoolExecutor, wait
from copy import deepcopy
import http.client
import json
from pathlib import Path
import re
import socket
import ssl
import time
from threading import RLock
from urllib.parse import urlsplit

from . import draw_studio, video_backends as video
from .model_routes import TEXT_ROLES, VISION_ROLES, endpoint, secret
from .song_engine import parse_voice_models, validate_loopback_url
from .tool_policy import ALL_TOOLS, CORE_TOOLS, DYNAMIC_TOOLS

CFG = "api_center:v1:config"
SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "_conf_schema.json").read_text("utf-8"))
LEGACY = {k: v["default"] for k, v in SCHEMA.items() if v.get("invisible")}
DEFAULTS = dict(LEGACY, preset="zero_config", leisure_route="auto", tool_mount_mode="slim",
                single_base="", single_key="", single_text_model="", single_vision_model="",
                single_image_model="", enable_comfy_render=False, image_backend="comfy",
                cloud_image_api_base="", cloud_image_api_key="", cloud_image_model="gpt-image-1",
                cloud_image_size="1024x1024", cloud_image_use_ref=False)
ALIASES = dict(render_window_start="image_window_start", render_window_end="image_window_end",
               allow_auto_render_on_missing="auto_fill_images")
PANEL = {k: ALIASES.get(k, k) for k in (
    *ALIASES, "amap_web_key", "amap_js_key", "amap_js_security_code", "baidu_ak",
    "home_radius_m", "blur_public_coords", "allow_cloud_ref_photo", "send_dual_real_place_photo",
    "onboarding_done", "model_family", "enable_comfy_render", "image_backend", "cloud_image_api_base",
    "cloud_image_api_key", "cloud_image_model", "cloud_image_size", "cloud_image_use_ref", "tool_mount_mode")}
BASES = dict(single_base="single_key", cloud_text_base="cloud_text_key",
             cloud_vision_base="cloud_vision_key", cloud_image_api_base="cloud_image_api_key")
KEYS = {*BASES.values(), "amap_web_key", "amap_js_key", "amap_js_security_code", "baidu_ak"}
LOCAL = {"comfy_url": 8188, "ollama_url": 11434, "acestep_url": 8001}
DRAW = {"auto_backend", "auto_enabled", "auto_allow_cloud", *draw_studio.LIMITS}
CHOICES = dict(preset=("zero_config", "single_key", "expert"), tool_mount_mode=("slim", "all"),
               image_backend=("comfy", "cloud"), model_family=("anima", "sdxl"),
               cloud_image_size=("1024x1024", "1024x1536", "1536x1024"))
CHOICES.update({r + "_route": ("auto", "custom", "off") for r in TEXT_ROLES + VISION_ROLES})
GROUPS = ("text", "vision", "image", "video", "map")
HEALTH_PATHS = {"comfy_url": "/system_stats", "ollama_url": "/api/tags", "acestep_url": "/health"}
MAP_TARGETS = {
    "map:amap_web": ("amap_web_key", "restapi.amap.com"),
    "map:amap_js": ("amap_js_key", "webapi.amap.com"),
    "map:baidu": ("baidu_ak", "api.map.baidu.com"),
}
VIDEO_TARGETS = {f"video:{name}": name for name in video.DEFAULTS["providers"]}
POLL_TARGET = "video:custom_http_poll"
PROBE_TIMEOUT = 3
_probes = ThreadPoolExecutor(max_workers=16, thread_name_prefix="city-api-check")
_lock = RLock()


def _read(db, key, default=None):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else ({} if default is None else default)


def _legacy(engine):
    source = getattr(engine, "api_legacy", getattr(engine, "config", {})) or {}
    return {k: source[k] for k in LEGACY if k in source and source[k] is not None}


def _layers(engine, db):
    old = _legacy(engine)
    panel = _read(db, "panel_settings")
    saved = {k: panel[name] for k, name in PANEL.items() if name in panel}
    saved.update(_read(db, CFG))
    values = {**old, **saved}
    # When an inherited base changes outside the center, a saved key must not follow it.
    for base, origin in saved.get("_origins", {}).items():
        if list(video._origin(urlsplit(values.get(base, "")))) != origin:
            values[BASES[base]] = ""
    if "allow_auto_render_on_missing" in old:
        values.setdefault("enable_comfy_render", old["allow_auto_render_on_missing"])
    return panel, old, saved, values


def resolve(engine, db):
    _, old, saved, merged = _layers(engine, db)
    values = {**DEFAULTS, **merged}
    # Preserve opt-outs and explicit routing on upgrade, including a disabled role.
    if "preset" not in saved and any(values[k] != DEFAULTS[k] for k in DEFAULTS
                                      if k.endswith(("_route", "_provider_id"))):
        values["preset"] = "expert"
    inherited = sum(k not in saved and v not in ("", [], None) for k, v in old.items())
    return values, inherited


def panel_settings(engine, db, *, runtime=False):
    """Overlay shared fields without copying legacy defaults into SQLite on boot."""
    panel, _, _, saved = _layers(engine, db)
    panel.update({name: saved[k] for k, name in PANEL.items() if k in saved})
    if saved.get("preset") == "single_key" and saved.get("single_image_model"):
        panel["single_image_active"] = True
    if runtime and panel.get("single_image_active"):
        panel.update(cloud_image_api_base=saved.get("single_base", ""),
                     cloud_image_api_key=saved.get("single_key", ""),
                     cloud_image_model=saved["single_image_model"])
    for key in KEYS & panel.keys():
        panel[key] = secret(panel[key])
    return panel


def release_panel_fields(db, patch):
    """The legacy settings form and onboarding may take ownership of individual fields."""
    saved = _read(db, CFG)
    removed = [k for k, name in PANEL.items() if name in patch and k in saved]
    if removed:
        for k in removed:
            del saved[k]
        if "cloud_image_api_key" in removed:
            saved.get("_origins", {}).pop("cloud_image_api_base", None)
        db.execute("UPDATE meta SET value=? WHERE key=?", (json.dumps(saved), CFG))


def masked(value):
    try:
        u = urlsplit(value)
        if u.username is not None or u.fragment or "\\" in value:
            return ""
        return video._masked_url(value)
    except ValueError:
        return ""


def _validate(key, value):
    if key not in DEFAULTS or type(value) is not type(DEFAULTS[key]):
        raise ValueError("字段或类型无效")
    if isinstance(value, str):
        value = value.strip()
        if len(value) > 16384 or not (value.isprintable() or key == "song_voice_models_json"):
            raise ValueError("文本格式无效")
    if key in CHOICES and value not in CHOICES[key]:
        raise ValueError("选项无效")
    if key in LOCAL and value:
        value = validate_loopback_url(value)
    if key in BASES and value:
        endpoint(value)
    if key in ("render_window_start", "render_window_end") and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("时间格式无效")
    if key == "home_radius_m" and value <= 0:
        raise ValueError("半径无效")
    if isinstance(value, list) and (len(value) > 128 or not all(isinstance(x, str) and x.isprintable() for x in value)):
        raise ValueError("列表格式无效")
    if key == "song_voice_models_json" and value and not isinstance(json.loads(value), dict):
        raise ValueError("音色映射无效")
    return value


def _merge(saved, current, patch):
    clear = patch.pop("clear_keys", [])
    if not isinstance(clear, list) or not set(clear) <= KEYS:
        raise ValueError("清除项无效")
    clean = {}
    for key, value in patch.items():
        if key in BASES and isinstance(value, str) and "***" in value.partition("?")[2]:
            if value != masked(current[key]):
                raise ValueError("请重新填写查询参数")
            continue
        value = _validate(key, value)
        if key not in KEYS or value:
            clean[key] = value
    for base, key in BASES.items():
        if base in clean and video._origin(urlsplit(current[base])) != video._origin(urlsplit(clean[base])):
            clean.setdefault(key, "")
        if key in clean:
            saved.setdefault("_origins", {})[base] = video._origin(urlsplit(clean.get(base, current[base])))
    saved.update(clean)
    saved.update(dict.fromkeys(clear, ""))


def refresh(engine):
    with engine.storage._connect() as db:
        cfg, _ = resolve(engine, db)
    routes = getattr(engine, "cloud_models", None)
    if routes is not None:
        routes.center = cfg
        engine.video_ask = routes.reviewer()
        engine.video_pid = routes.identity("video_review") if engine.video_ask else ""
    engine.video_owner = cfg["video_review_character_id"].strip()
    engine.leisure_ai_ids = {x.strip() for x in cfg["leisure_ai_ids"].split(",") if x.strip()}
    engine.api_preset = cfg["preset"]
    bridge = engine.comfy
    if bridge.comfy_url != cfg["comfy_url"].rstrip("/"):
        engine.comfy_detected = None
    bridge.comfy_url = cfg["comfy_url"].rstrip("/")
    bridge.python_exe, bridge.main_py = cfg["comfy_python_exe"], cfg["comfy_main_py"]
    bridge.extra_args = list(cfg["comfy_extra_args"])
    bridge.ollama_url = cfg["ollama_url"].rstrip("/")
    bridge.ollama_evict_models = list(cfg["ollama_evict_models"])
    bridge.offline_until = 0
    if cfg["preset"] == "zero_config" and cfg["enable_comfy_render"] and cfg["image_backend"] == "comfy":
        _detect_comfy(engine, cfg)
    try:
        engine.configure_song_engine(cfg["acestep_url"], cfg["acestep_model"], cfg["applio_python"],
                                     cfg["applio_dir"], parse_voice_models(cfg["song_voice_models_json"]))
    except ValueError:
        engine.configure_song_engine()
    callback = getattr(engine, "watch_mode_changed", None)
    if callback:
        callback(cfg["watch_model_enabled"])


def _save(engine, patch, reset):
    with _lock:
        with engine.storage._connect(immediate=True) as db:
            saved = {} if reset else _read(db, CFG)
            if not reset:
                cfg, _ = resolve(engine, db)
                if "draw_studio" in patch:
                    draw = patch.pop("draw_studio")
                    if not isinstance(draw, dict) or set(draw) - DRAW:
                        raise ValueError("画室设置无效")
                    name = draw_studio.PREFIX + "cfg"
                    engine.storage.set_setting(name, {**_read(db, name), **draw_studio.validate_config(engine, draw)},
                                               transaction=db)
                if "video_backends" in patch:
                    vc = _read(db, video.CFG, deepcopy(video.DEFAULTS))
                    video.merge_config(engine, vc, patch.pop("video_backends"))
                    engine.storage.set_setting(video.CFG, vc, transaction=db)
                _merge(saved, cfg, patch)
            engine.storage.set_setting(CFG, saved, transaction=db)
        refresh(engine)


def _detail(status, message, latency_ms=0, http_status=None):
    return dict(ok=status == "ok", status=status, latency_ms=latency_ms,
                http_status=http_status, message=message)


def _http_status(url, local, hint, auth, deadline):
    """Only fixed health checks, model listings or HEAD. Never follow redirects or read bodies."""
    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError
        return seconds

    headers = {"Connection": "close"}
    if local:
        u = urlsplit(validate_loopback_url(url))
        method, path = "GET", hint or "/"
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=remaining())
    else:
        endpoint(url)
        # Check every DNS answer, then pin the connection without changing TLS SNI or Host.
        u, ip = video._target(url)
        if ip == "168.63.129.16":
            raise ValueError("禁止访问云平台内部地址")
        method, path = "HEAD", u.path or "/"
        if hint == "/models":
            method = "GET"
            path = re.sub(r"/(?:chat/completions|images/(?:generations|edits)|models)$", "", path.rstrip("/"))
            path += "/models"
            if auth:
                headers["Authorization"] = auth
        conn = http.client.HTTPSConnection(u.hostname, u.port, timeout=remaining())
        conn._create_connection = lambda addr, *args: socket.create_connection((ip, addr[1]), remaining())
    try:
        conn.connect()
        conn.sock.settimeout(remaining())
        conn.request(method, path, headers=headers)
        conn.sock.settimeout(remaining())
        with conn.getresponse() as response:
            return response.status
    finally:
        conn.close()


def _probe_detail(url, *, loopback_only=False, path_hint="", auth_header=None):
    if not url:
        return _detail("unconfigured", "未配置地址")
    if auth_header and (not auth_header.isascii() or not auth_header.isprintable()):
        return _detail("error", "密钥格式无效，请检查是否含有特殊字符")
    start = time.monotonic()
    try:
        code = _http_status(url, loopback_only, path_hint, auth_header, start + PROBE_TIMEOUT)
    except socket.gaierror:
        message = "域名无法解析，请检查拼写"
    except TimeoutError:
        message = "连接超时 (>3s)"
    except ssl.SSLError:
        message = "TLS 握手失败，请检查证书"
    except ConnectionRefusedError:
        message = "端口未监听或服务未启动"
    except (ValueError, IndexError):
        message = "仅允许探测本机环回 HTTP 地址" if loopback_only else "仅允许探测公网 HTTPS 地址"
    except (OSError, http.client.HTTPException):
        message = "连接失败，请检查网络和服务地址"
    else:
        ms = round((time.monotonic() - start) * 1000)
        if loopback_only and path_hint == "/health":
            return _detail("ok", f"服务在线 · {ms}ms (HTTP {code})", ms, code)
        if path_hint == "map" and code < 500 and code != 429:
            return _detail("ok", f"官网可达 · {ms}ms，未验证密钥", ms, code)
        if 200 <= code < 300:
            return _detail("ok", f"连通正常 · {ms}ms", ms, code)
        if code in (401, 403) and path_hint == "video":
            return _detail("warn", f"服务可达，需认证 (HTTP {code}，未发送密钥)", ms, code)
        if code in (401, 403):
            message = f"认证失败 (HTTP {code}，请检查密钥或权限)"
        elif code == 404:
            message = "地址不存在 (HTTP 404)" + ("，请检查是否缺少 /v1" if path_hint == "/models" else "")
        elif code >= 500:
            message = f"对端服务异常 (HTTP {code})"
        elif 300 <= code < 400 or code in (405, 429):
            reason = "未跟随跳转" if code < 400 else "不支持检测方法" if code == 405 else "请求过于频繁"
            return _detail("warn", f"服务可达，{reason} (HTTP {code})", ms, code)
        else:
            message = f"请求失败 (HTTP {code})"
        return _detail("error", message, ms, code)
    return _detail("error", message, round((time.monotonic() - start) * 1000))


def _group_targets(cfg, providers):
    groups = dict(text=["single_base", "cloud_text_base"], vision=["cloud_vision_base"],
                  image=["cloud_image_api_base", *HEALTH_PATHS], video=list(VIDEO_TARGETS),
                  map=list(MAP_TARGETS))
    if cfg["preset"] == "single_key":
        groups["vision"].append("single_base")
        if cfg["single_image_model"]:
            groups["image"].append("single_base")
    if providers["custom_http"]["poll_url_template"]:
        groups["video"].append(POLL_TARGET)
    return groups


def _check_target(cfg, providers, target, override):
    if target in MAP_TARGETS:
        key, domain = MAP_TARGETS[target]
        if not secret(cfg[key]):
            return _detail("unconfigured", "未配置地图密钥")
        return _probe_detail("https://" + domain, path_hint="map")
    if target in HEALTH_PATHS:
        return _probe_detail(override or cfg[target], loopback_only=True, path_hint=HEALTH_PATHS[target])
    if target == POLL_TARGET:
        return _probe_detail(override or providers["custom_http"]["poll_url_template"], path_hint="video")
    if target in VIDEO_TARGETS:
        p = providers[VIDEO_TARGETS[target]]
        base = p.get("api_base") or p.get("submit_url", "")
        if target != "video:openai_compat":
            return _probe_detail(override or base, path_hint="video")
        key = p["api_key"]
    else:
        base, key = cfg[target], cfg[BASES[target]]
    # Even a new path on the same host may be controlled by a different tenant.
    token = secret(key) if not override or override == base else ""
    return _probe_detail(override or base, path_hint="/models",
                         auth_header="Bearer " + token if token else None)


def _checks(cfg, providers, targets, override=""):
    # The outer deadline also bounds blocking resolver calls and slow HTTP headers.
    deadline = time.monotonic() + PROBE_TIMEOUT
    jobs = {}
    for target in targets:
        key = "comfy_url" if target == "video:comfy_i2v" else target
        if key not in jobs:
            jobs[key] = _probes.submit(_check_target, cfg, providers, key, override)
        jobs[target] = jobs[key]
    done, pending = wait(jobs.values(), timeout=max(0, deadline - time.monotonic()))
    for job in pending:
        job.cancel()
    return {t: jobs[t].result() if jobs[t] in done else _detail("error", "连接超时 (>3s)", 3000)
            for t in targets}


def _local_ready(engine, cfg):
    url = cfg["comfy_url"]
    try:
        safe = validate_loopback_url(url)
        if (urlsplit(safe).port != LOCAL["comfy_url"] and
                url != _legacy(engine).get("comfy_url")):
            return None
    except ValueError:
        return None
    return _checks(cfg, {}, ["comfy_url"])["comfy_url"]["ok"]


def _detect_comfy(engine, cfg, checks=None):
    ready = _local_ready(engine, cfg) if checks is None else checks["comfy_url"]["ok"]
    bridge = engine.comfy
    if bridge.comfy_url == cfg["comfy_url"].rstrip("/"):
        engine.comfy_detected = ready
        offline = (cfg["preset"] == "zero_config" and ready is False and
                   not (bridge.python_exe and bridge.main_py))
        bridge.offline_until = time.monotonic() + 30 if offline else 0
    return ready


def _models(engine, cfg, roles, check):
    preset = cfg["preset"]
    family = "cloud_vision" if roles == VISION_ROLES else "cloud_text"
    if preset == "single_key":
        model = (cfg["single_vision_model"] if family == "cloud_vision" else "") or cfg["single_text_model"]
        ready = bool(cfg["single_base"] and secret(cfg["single_key"]) and cfg["single_text_model"])
        if check and ready:
            ready = check("single_base")
        return ("green" if ready else "yellow", model or "待填写单 Key 模型")
    routes = getattr(engine, "cloud_models", None)
    count = ready = 0
    for role in roles:
        actual = role
        if role == "leisure" and cfg["leisure_route"] == "auto" and not cfg["leisure_provider_id"]:
            actual = "city_script"
        mode = cfg[actual + "_route"] if preset == "expert" else "auto"
        if mode == "off":
            continue
        count += 1
        if mode == "custom":
            base = cfg[family + "_base"]
            if base and cfg[family + "_model"] and secret(cfg[family + "_key"]) and (not check or check(family + "_base")):
                ready += 1
        elif routes and routes.identity(role):
            ready += 1
    if not count:
        return "gray", "已关闭"
    label = "AstrBot 主力模型" if preset == "zero_config" else "专家分流"
    return ("green" if ready == count else "yellow", f"{label} · {ready}/{count} 就绪")


def state(engine, test=None):
    with engine.storage._connect() as db:
        cfg, inherited = resolve(engine, db)
    public = {k: masked(cfg[k]) if k in BASES or k in LOCAL else cfg[k]
              for k in DEFAULTS.keys() - KEYS}
    raw_video = video.config(engine)
    vc = video._public(raw_video)
    for p in vc["providers"].values():
        if "has_api_key" in p:
            p["has_key"] = p.pop("has_api_key")
    dc = draw_studio.config(engine)
    public.update(draw_studio={k: dc[k] for k in DRAW}, video_backends=vc)
    targets = _group_targets(cfg, raw_video["providers"])
    checks = {}
    if test:
        ids = list(dict.fromkeys(t for group in targets.values() for t in group)) if test == "all" else targets[test]
        checks = _checks(cfg, raw_video["providers"], ids)

    def check(target):
        return checks[target]["ok"]

    def testing(name):
        return test in ("all", name)

    groups = {}
    for name, roles in (("text", TEXT_ROLES), ("vision", VISION_ROLES)):
        status, summary = _models(engine, cfg, roles, check if testing(name) else None)
        groups[name] = dict(status=status, summary=summary)

    single_image = cfg["preset"] == "single_key" and bool(cfg["single_image_model"])
    cloud = single_image or cfg["image_backend"] == "cloud"
    if not cfg["enable_comfy_render"]:
        status, summary = "gray", "未启用 · 纯文字生活"
    elif cloud:
        base = "single_base" if single_image else "cloud_image_api_base"
        key = cfg["single_key" if single_image else "cloud_image_api_key"]
        model = cfg["single_image_model" if single_image else "cloud_image_model"]
        ready = cfg[base] and model and secret(key) and (not testing("image") or check(base))
        status, summary = ("green" if ready else "yellow"), "云端 · " + (model or "待配置")
    else:
        ready = _detect_comfy(engine, cfg, checks) if testing("image") else getattr(engine, "comfy_detected", None)
        status = "green" if ready else "yellow"
        summary = "ComfyUI" + ("" if ready else " · 未检测到，保留文字生活" if ready is False else " · 待检测")
    groups["image"] = dict(status=status, summary=summary)
    name = vc["default_provider"]
    if not vc["enabled"] and name != "ffmpeg_only":
        status = "gray"
    else:
        ready = next((item["ready"] for item in video.providers(engine) if item["id"] == name), False)
        if testing("video") and ready and name in vc["providers"]:
            ready = check("video:" + name)
        status = "green" if ready else "yellow"
    summary = "FFmpeg 本地合成" if name == "ffmpeg_only" else name
    if status == "yellow" and cfg["preset"] == "zero_config" and name != "ffmpeg_only":
        summary += " · 降级为 FFmpeg"
    groups["video"] = dict(status=status, summary=summary)
    maps = [title for key, title in (("amap_web_key", "高德 Web"), ("amap_js_key", "高德 JS"),
                                      ("baidu_ak", "百度")) if secret(cfg[key])]
    status = "green" if maps else "yellow"
    if testing("map") and maps:
        if not all(check(t) for t, (key, _) in MAP_TARGETS.items() if secret(cfg[key])):
            status = "yellow"
    groups["map"] = dict(status=status, summary=" / ".join(maps) or "OpenStreetMap · 免 Key")
    slim = cfg["tool_mount_mode"] == "slim"
    result = dict(config=public, preset=cfg["preset"], inherited_count=inherited, groups=groups,
                  group_targets=targets,
                  has_key={k: bool(cfg[k]) for k in KEYS}, tool_mount_mode=cfg["tool_mount_mode"],
                  tools=dict(resident=sorted(CORE_TOOLS if slim else ALL_TOOLS),
                             dynamic=sorted(DYNAMIC_TOOLS) if slim else []))
    if test:
        result["checks"] = checks
    return result


def action(engine, data):
    if not isinstance(data, dict):
        raise ValueError("无效请求")
    op = data.get("action")
    if op == "test_target":
        target = data.get("target")
        url = data.get("url", "")
        if (set(data) - {"action", "target", "url"} or not isinstance(url, str)
                or not isinstance(target, str) or target not in (
                    *BASES, *HEALTH_PATHS, *VIDEO_TARGETS, POLL_TARGET, *MAP_TARGETS)):
            raise ValueError("检测对象无效")
        url = url.strip()
        if "***" in url or "•••" in url:
            url = ""
        with engine.storage._connect() as db:
            cfg, _ = resolve(engine, db)
            providers = _read(db, video.CFG, video.DEFAULTS)["providers"]
        checks = _checks(cfg, providers, [target], url)
        return dict(target=target, detail=checks[target], checks=checks)
    if op == "test_group":
        group = data.get("group", "all")
        if set(data) - {"action", "group"} or group not in (*GROUPS, "all"):
            raise ValueError("检测对象无效")
        return state(engine, group)
    if op not in ("save", "apply_preset", "reset_overrides"):
        raise ValueError("操作无效")
    patch = data.get("patch", {})
    if not isinstance(patch, dict) or set(data) - {"action", "patch", "preset"}:
        raise ValueError("无效配置")
    patch = dict(patch)
    if "preset" in data:
        patch["preset"] = data["preset"]
    if op == "apply_preset" and "preset" not in patch:
        raise ValueError("缺少预设")
    _save(engine, patch, op == "reset_overrides")
    return state(engine)

