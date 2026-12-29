"""Single-worker drawing studio. Only the worker enters the shared renderer lock."""
from contextlib import nullcontext
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from queue import PriorityQueue
from urllib.parse import urlencode
from uuid import uuid4

from . import app_presence, comic_studio, comfy_bridge, digital, digital_echo, phone_wallpaper, stickers
from .image_backends import CloudOpenAIImageBackend, ImageGenRequest
from .models import now_in_tz

try:
    from ..comfy_renderer.workflow_runner import GlobalVramLock, atomic_json, read_manifest
except ImportError:
    from comfy_renderer.workflow_runner import GlobalVramLock, atomic_json, read_manifest

PREFIX = "draw_studio:v1:"
DEFAULTS = dict(
    auto_enabled=False, auto_daily_limit=2, cloud_daily_limit=4,
    auto_backend="auto", auto_allow_cloud=False, auto_cooldown_min=120,
    daily_style_mode="default", daily_style_lora="", daily_style_pool=[],
    daily_style_strength_model=0.45, daily_style_strength_clip=0.45,
    daily_char_strength_model=None, daily_char_strength_clip=None,
)
LIMITS = dict(auto_daily_limit=(0, 50), cloud_daily_limit=(0, 100), auto_cooldown_min=(10, 720))
DAILY_STYLE_MODES = ("default", "rotate", "fixed")
STYLES = dict(anime="日系插画", watercolor="水彩手绘", cyber="赛博霓虹",
              chibi="Q版贴纸", cinematic="电影氛围")
TAGS = dict(anime="anime illustration", watercolor="hand painted watercolor",
            cyber="cyberpunk, neon lights", chibi="chibi sticker", cinematic="cinematic lighting")
RATIOS = {"1:1": (1024, 1024), "9:16": (768, 1344), "16:9": (1344, 768), "21:9": (1536, 640)}
DEVICES = dict(phone="wallpapers", pc="pc_wallpapers", tv="tv_wallpapers")
BACKENDS = ("auto", "comfy", "cloud")
BUILTIN_NAMES = dict(hajimi="哈基米", dafeiyu="大肥鱼", gpt="GPT", mang="芒")
_LORA_EXTS = {".safetensors", ".pt", ".ckpt"}
_UTILITY_RE = re.compile(
    r"(?i)(?:^|[/\\_\-.，。])(?:krea2?|sd1\.5|i2v|wan2|minimax|controlnet|depth[-_]?control|"
    r"turbo|加速|工具|高清放大|高清美化|美学提升|线条处理器|细节处理器|ref[-_]?adapter|"
    r"masterpiece|aesthetic[-_]?boost|style[-_]?reference|dpo[-_]?lora|distill|vbvr)"
)
_CHAR_RE = re.compile(r"(?i)(?:^|[/\\])(?:角色|characters?)[_.\-。、，/\\]|(?:^|[/\\_\-.])char(?:acter)?[_.\-]")
_SDXL_RE = re.compile(r"(?i)(?:^ill[_.\-]|sdxl)")
_ANIMA_RE = re.compile(r"(?i)anima")
_gate = threading.Lock()


def _role(engine, cid):
    if not engine.storage.load_profile(stickers._cid(cid)):
        raise ValueError("未知角色")
    return cid


def _read(db, key, default):
    row = db.execute("SELECT value FROM meta WHERE key=?", (PREFIX + key,)).fetchone()
    return json.loads(row[0]) if row else default


def config(engine):
    return {**DEFAULTS, **engine.storage.get_setting(PREFIX + "cfg", {})}


def validate_config(engine, patch):
    if not isinstance(patch, dict) or set(patch) - DEFAULTS.keys():
        raise ValueError("未知画室设置")
    clean = {}
    catalog = None
    for key, value in patch.items():
        if key in LIMITS:
            low, high = LIMITS[key]
            if type(value) is not int or not low <= value <= high:
                raise ValueError("设置超出范围")
            clean[key] = value
        elif key == "auto_backend":
            if value not in BACKENDS:
                raise ValueError("未知引擎")
            clean[key] = value
        elif key == "daily_style_mode":
            if value not in DAILY_STYLE_MODES:
                raise ValueError("未知每日画风模式")
            clean[key] = value
        elif key == "daily_style_lora":
            if not isinstance(value, str) or len(value) > 260:
                raise ValueError("无效画风 LoRA")
            if value:
                catalog = catalog or discover_comfy_loras(engine)
                if value not in catalog["allowed_loras"]:
                    raise ValueError("画风 LoRA 不在当前已安装清单中")
            clean[key] = value
        elif key == "daily_style_pool":
            if not isinstance(value, list) or len(value) > 30 or any(not isinstance(x, str) for x in value):
                raise ValueError("无效画风轮换池")
            if value:
                catalog = catalog or discover_comfy_loras(engine)
                if any(x not in catalog["allowed_loras"] for x in value):
                    raise ValueError("画风轮换池含未安装的 LoRA")
            clean[key] = list(dict.fromkeys(value))
        elif key in ("daily_style_strength_model", "daily_style_strength_clip"):
            clean[key] = _validate_strength(value, 0.45)
        elif key in ("daily_char_strength_model", "daily_char_strength_clip"):
            clean[key] = None if value in (None, "") else _validate_strength(value, 0.85)
        elif type(value) is not bool:
            raise ValueError("开关格式错误")
        else:
            clean[key] = value
    return clean


def update_config(engine, patch):
    clean = validate_config(engine, patch)
    with engine.storage._connect(immediate=True) as db:
        cfg = {**DEFAULTS, **_read(db, "cfg", {}), **clean}
        engine.storage.set_setting(PREFIX + "cfg", cfg, transaction=db)
    return cfg


def resolve_daily_lora_override(engine, character_id: str, model_family: str, seed_hint: str = "") -> dict | None:
    cfg = config(engine)
    mode = cfg.get("daily_style_mode", "default")
    cm = cfg.get("daily_char_strength_model")
    cc = cfg.get("daily_char_strength_clip")
    if mode == "default" and cm is None and cc is None:
        return None
    out = dict(
        style_lora="",
        style_strength_model=float(cfg.get("daily_style_strength_model", 0.45)),
        style_strength_clip=float(cfg.get("daily_style_strength_clip", 0.45)),
        char_strength_model=cm,
        char_strength_clip=cc,
    )
    if mode in ("fixed", "rotate"):
        catalog = discover_comfy_loras(engine)
        if catalog["model_family"] == model_family:
            if mode == "fixed":
                chosen = str(cfg.get("daily_style_lora") or "")
                if chosen in catalog["allowed_loras"]:
                    out["style_lora"] = chosen
            else:
                pool = [x for x in (cfg.get("daily_style_pool") or []) if x in catalog["allowed_loras"]]
                if not pool:
                    pool = [x["lora"] for x in catalog["style_loras"]]
                if pool:
                    digest = hashlib.sha256(f"{character_id}:{seed_hint}".encode("utf-8")).digest()
                    out["style_lora"] = pool[int.from_bytes(digest[:4], "big") % len(pool)]
    if not out["style_lora"] and cm is None and cc is None:
        return None
    return out


def backends(engine):
    settings = engine.get_panel_settings()
    cloud = comic_studio._resolve_cloud_cfg(engine, settings)
    local = bool(engine.comfy.comfy_url)
    remote = bool(cloud["api_base"] and cloud["api_key"])
    enabled = settings.get("enable_comfy_render", False)
    return dict(comfy_configured=local, cloud_configured=remote,
                comfy_enabled=local and enabled, cloud_enabled=remote and enabled)


def _pretty_lora_name(raw: str) -> str:
    stem = Path(raw.replace("\\", "/")).stem
    stem = re.sub(r"(?i)^(?:style|ill|角色)[_.\-。、，\s]+", "", stem)
    stem = re.sub(r"(?i)[_.\-。、，\s]*(?:anima|sdxl)(?:[-_]?v?\d+(?:\.\d+)*)?$", "", stem)
    stem = re.sub(r"[_。、，]+", " · ", stem).strip(" ·_-")
    return (stem or Path(raw).stem)[:48]


def _classify_lora(raw: str, builtin_chars: set[str], builtin_styles: set[str]) -> tuple[str, str]:
    norm = raw.replace("\\", "/")
    if raw in builtin_chars:
        return "character", "anima"
    if raw in builtin_styles:
        return "style", "anima"
    if _UTILITY_RE.search(norm):
        return "ignore", "other"
    if _SDXL_RE.search(norm):
        family = "sdxl"
    elif _ANIMA_RE.search(norm):
        family = "anima"
    else:
        family = "generic"
    role = "character" if _CHAR_RE.search(norm) else "style"
    return role, family


def _scan_dir_loras(folder: Path) -> list[str]:
    out: list[str] = []
    try:
        if not folder.is_dir():
            return out
        sep = "\\" if os.name == "nt" else "/"
        for item in folder.rglob("*"):
            try:
                if item.is_file() and item.suffix.lower() in _LORA_EXTS:
                    rel = item.relative_to(folder).as_posix()
                    out.append(rel.replace("/", sep) if "/" in rel else rel)
            except OSError:
                continue
    except OSError:
        return []
    return out


def _scan_extra_model_paths(comfy_root: Path) -> list[str]:
    found: list[str] = []
    try:
        import yaml
    except ImportError:
        yaml = None
    for name in ("extra_model_paths.yaml", "extra_model_paths.yml"):
        cfg_file = comfy_root / name
        if not cfg_file.is_file():
            continue
        try:
            text = cfg_file.read_text(encoding="utf-8-sig", errors="ignore")
            parsed = yaml.safe_load(text) if yaml else None
        except Exception:
            parsed = None
        if not isinstance(parsed, dict):
            continue
        for section in parsed.values():
            if not isinstance(section, dict):
                continue
            base_raw = str(section.get("base_path") or "").strip()
            loras_raw = section.get("loras")
            if not loras_raw:
                continue
            base = Path(base_raw) if base_raw else comfy_root
            for line in str(loras_raw).splitlines():
                rel = line.strip()
                if not rel:
                    continue
                target = Path(rel) if Path(rel).is_absolute() else base / rel
                found.extend(_scan_dir_loras(target))
    return found


def _probe_live_loras(comfy_url: str) -> list[str]:
    url = str(comfy_url or "").strip().rstrip("/")
    if not url.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]")):
        return []
    try:
        req = urllib.request.Request(f"{url}/object_info/LoraLoader", method="GET")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=1.2) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
        choices = payload.get("LoraLoader", {}).get("input", {}).get("required", {}).get("lora_name", [])
        if isinstance(choices, list) and choices and isinstance(choices[0], list):
            return [str(x) for x in choices[0] if isinstance(x, str) and x.strip()]
    except Exception:
        return []
    return []


def discover_comfy_loras(engine, *, force: bool = False) -> dict:
    family = "sdxl" if str(engine.get_panel_settings().get("model_family", "anima")).lower() == "sdxl" else "anima"
    now_mono = time.monotonic()
    cached = getattr(engine, "_draw_lora_cache", None)
    if not force and cached and cached.get("family") == family and now_mono - cached.get("at", 0) < 60:
        return cached["data"]

    raw_loras: list[str] = []
    source = "builtin"
    live = _probe_live_loras(getattr(engine.comfy, "comfy_url", ""))
    if live:
        raw_loras.extend(live)
        source = "live"
    else:
        main_py = str(getattr(engine.comfy, "main_py", "") or "").strip()
        if main_py:
            root = Path(main_py).parent
            disk = _scan_dir_loras(root / "models" / "loras") + _scan_extra_model_paths(root)
            if disk:
                raw_loras.extend(disk)
                source = "disk"

    builtin_chars = {p["lora_name"] for p in comfy_bridge.CHARACTER_VISUAL_PRESETS.values() if p.get("lora_name")}
    builtin_styles = {p["style_lora"] for p in comfy_bridge.CHARACTER_VISUAL_PRESETS.values() if p.get("style_lora")}
    seen: set[str] = set()
    ordered: list[str] = []
    for item in [*raw_loras, *(sorted(builtin_styles | builtin_chars) if family == "anima" else [])]:
        if item not in seen:
            seen.add(item)
            ordered.append(item)

    style_loras: list[dict] = []
    char_loras: list[dict] = []
    allowed_set: set[str] = set()
    for raw in ordered:
        role, lfam = _classify_lora(raw, builtin_chars, builtin_styles)
        if role == "ignore":
            continue
        if lfam not in (family, "generic"):
            continue
        allowed_set.add(raw)
        entry = dict(
            id="lora:" + raw,
            lora=raw,
            label=_pretty_lora_name(raw),
            kind="comfy_lora",
            family=lfam,
        )
        if role == "character":
            char_loras.append(entry)
        else:
            style_loras.append(entry)

    style_loras.sort(key=lambda x: (x["family"] != family, x["label"]))
    char_loras.sort(key=lambda x: (x["family"] != family, x["label"]))

    style_presets = [
        dict(id="default", label="角色默认画风（ComfyUI）", kind="default"),
        dict(id="none", label="原模型直出（不叠画风 LoRA）", kind="none"),
        *style_loras,
        *(dict(id=k, label=v, kind="prompt") for k, v in STYLES.items()),
    ]
    character_presets = [
        dict(id="default", label="当前角色预设（外观 + LoRA）", kind="default"),
        dict(id="none", label="不加人物（纯风景 / 静物）", kind="none"),
        *(dict(id="builtin:" + k, label=_character_label("builtin:" + k, engine), kind="builtin", cid=k)
          for k in comfy_bridge.CHARACTER_VISUAL_PRESETS),
        *char_loras,
    ]
    result = dict(
        model_family=family,
        source=source,
        style_presets=style_presets,
        character_presets=character_presets,
        style_loras=style_loras,
        char_loras=char_loras,
        allowed_loras=allowed_set,
        counts=dict(style=len(style_loras), character=len(char_loras), total=len(style_loras) + len(char_loras)),
    )
    engine._draw_lora_cache = dict(at=now_mono, family=family, data=result)
    return result


def _options(engine, backend, pet):
    if backend not in BACKENDS:
        raise ValueError("未知引擎")
    flags = backends(engine)
    allow = not pet or config(engine)["auto_allow_cloud"]
    return [b for b in ("comfy", "cloud") if backend in ("auto", b)
            and flags[b + "_enabled"] and (b != "cloud" or allow)]


def _reserve(engine, cid, now, *, cloud=False, pet=False, force=False):
    key = "usage:" + now.date().isoformat()
    with engine.storage._connect(immediate=True) as db:
        if engine._shutdown_event.is_set():
            return "disabled"
        cfg = {**DEFAULTS, **_read(db, "cfg", {})}
        usage = _read(db, key, {})
        if cloud:
            if pet and (not cfg["auto_allow_cloud"] or not force and not cfg["auto_enabled"]):
                return "cloud_disabled"
            limit = cfg["cloud_daily_limit"]
            if limit and usage.get("cloud", 0) >= limit:
                return "cloud_limit"
            usage["cloud"] = usage.get("cloud", 0) + 1
        else:
            if not force and not cfg["auto_enabled"]:
                return "disabled"
            count = usage.setdefault("auto", {}).get(cid, 0)
            limit = cfg["auto_daily_limit"]
            last_key = "last:" + cid
            if not force and limit and count >= limit:
                return "daily_limit"
            if not force and now.timestamp() - _read(db, last_key, 0) < cfg["auto_cooldown_min"] * 60:
                return "cooldown"
            usage["auto"][cid] = count + 1
            engine.storage.set_setting(PREFIX + last_key, now.timestamp(), transaction=db)
        engine.storage.set_setting(PREFIX + key, usage, transaction=db)


def inspire(engine, cid, now=None):
    _role(engine, cid)
    now = now or now_in_tz(engine.tz_name)
    plan, block, upcoming = engine.get_current_block(cid, now)
    block = block or upcoming
    place = getattr(block, "poi_name", "") or "卧室"
    mood = getattr(block, "mood", "") or "平静"
    activity = getattr(block, "activity", "") or "发呆"
    weather = engine.storage.load_weather(str(now.date()))
    sky = weather.summary_text(now.hour) if weather else getattr(plan, "weather_summary", "")
    outfit, _ = engine.get_comfy_outfit_for_block(cid, {"start_at": now.isoformat()})
    live = app_presence.presence_owner_live(engine, now) or {}
    app = {"photoshop": "Photoshop", "krita": "Krita", "jianying": "剪映"}.get(live.get("app_id"))
    style = {"Photoshop": "cyber", "Krita": "watercolor", "剪映": "cinematic"}.get(app, "anime")
    catalog = discover_comfy_loras(engine)
    if not app and catalog["style_loras"]:
        seed = hashlib.sha256(f"{cid}:{now.date()}:{now.hour}:{len(engine.storage.get_setting(PREFIX + 'works:' + cid, []))}".encode("utf-8")).digest()
        picked = catalog["style_loras"][int.from_bytes(seed[:4], "big") % len(catalog["style_loras"])]
        style = picked["id"]
    with engine.storage._connect() as db:
        ledger = digital_echo.read(db, cid)
    kinds = {r["kind"] for r in ledger.get("rows", [])} if ledger.get("day") == str(now.date()) else set()
    details = [f"我在{place}{activity}，心情{mood}", sky, outfit,
               "把刚读过的故事画成书页" if "reading" in kinds else "",
               "让刚听过的旋律化成色彩" if "listening" in kinds else "",
               f"和正在用{app}创作的主人一起画画" if app else ""]
    return dict(title=f"{place}的{mood}时刻"[:80], prompt="，".join(filter(None, details))[:1500],
                mood=mood[:40], style=style, character_preset="default",
                style_strength=0.45, character_strength=0.85, ratio="16:9" if app else "1:1")


def _style_label(style: str) -> str:
    if style == "default":
        return "角色默认画风"
    if style == "none":
        return "原模型直出"
    if style.startswith("lora:"):
        return _pretty_lora_name(style[5:])
    return STYLES.get(style, style)


def _character_label(character_preset: str, engine=None) -> str:
    if character_preset == "default":
        return "当前角色预设"
    if character_preset == "none":
        return "无人物"
    if character_preset.startswith("builtin:"):
        cid = character_preset[8:]
        load = getattr(getattr(engine, "storage", None), "load_profile", None)
        name = getattr(load(cid), "display_name", "") if load else ""
        return name or BUILTIN_NAMES.get(cid, cid)
    if character_preset.startswith("lora:"):
        return _pretty_lora_name(character_preset[5:])
    return character_preset


def _prompt(engine, task, now, cloud):
    cid = task["cid"]
    style = task["style"]
    char_preset = task.get("character_preset", "default")
    style_tag = ""
    if style in TAGS:
        style_tag = TAGS[style]
    elif style.startswith("lora:") and cloud:
        style_tag = _pretty_lora_name(style[5:]) + " art style"
    parts = [task["prompt"], style_tag, task["mood"], task["ratio"]]

    use_char = char_preset != "none" and (char_preset != "default" or task["include_character"])
    if use_char:
        preset = comfy_bridge.CHARACTER_VISUAL_PRESETS
        family = engine.get_panel_settings()["model_family"]
        if char_preset.startswith("builtin:"):
            target_cid = char_preset[8:]
            base = preset.get(target_cid, preset["hajimi"])["sdxl_prompt" if family == "sdxl" else "base_prompt"]
            if cloud:
                base = comic_studio.CLOUD_CHARACTER_APPEARANCE.get(target_cid, base)
            outfit, _ = engine.comfy._resolve_outfit(target_cid, {"start_at": now.isoformat()})
            parts = [base, outfit, *parts]
        elif char_preset.startswith("lora:"):
            if cloud:
                parts = [_pretty_lora_name(char_preset[5:]), *parts]
        else:
            base = preset.get(cid, preset["hajimi"])["sdxl_prompt" if family == "sdxl" else "base_prompt"]
            if cloud:
                base = comic_studio.CLOUD_CHARACTER_APPEARANCE.get(cid, base)
            outfit, _ = engine.comfy._resolve_outfit(cid, {"start_at": now.isoformat()})
            parts = [base, outfit, *parts]
    return ", ".join(filter(None, parts))


def _apply_lora_overrides(graph: dict, task: dict, family: str) -> None:
    char_preset = task.get("character_preset", "default")
    style = task["style"]
    char_m = task.get("character_strength_model")
    char_c = task.get("character_strength_clip")
    if char_m is None:
        char_m = float(task.get("character_strength", 0.85))
    if char_c is None:
        char_c = float(task.get("character_strength", char_m))
    style_m = task.get("style_strength_model")
    style_c = task.get("style_strength_clip")
    if style_m is None:
        style_m = float(task.get("style_strength", 0.45))
    if style_c is None:
        style_c = float(task.get("style_strength", style_m))
    explicit_char = task.get("explicit_char_strength", False)
    explicit_style = task.get("explicit_style_strength", False)

    node90 = graph.get("90") if isinstance(graph.get("90"), dict) and graph["90"].get("class_type") == "LoraLoader" else None
    node95 = graph.get("95") if isinstance(graph.get("95"), dict) and graph["95"].get("class_type") == "LoraLoader" else None

    if node90 is not None:
        inputs90 = node90["inputs"]
        if char_preset == "none" or (char_preset == "default" and not task["include_character"]):
            inputs90.update(strength_model=0, strength_clip=0)
        elif char_preset.startswith("builtin:"):
            p = comfy_bridge.CHARACTER_VISUAL_PRESETS.get(char_preset[8:])
            if p and family == "anima":
                inputs90.update(
                    lora_name=p["lora_name"],
                    strength_model=char_m if explicit_char else p["lora_strength_model"],
                    strength_clip=char_c if explicit_char else p["lora_strength_clip"],
                )
        elif char_preset.startswith("lora:"):
            inputs90.update(lora_name=char_preset[5:], strength_model=char_m, strength_clip=char_c)
        elif explicit_char:
            inputs90.update(strength_model=char_m, strength_clip=char_c)

    if node95 is not None:
        inputs95 = node95["inputs"]
        if style == "none" or style in STYLES:
            inputs95.update(strength_model=0, strength_clip=0)
        elif style.startswith("lora:"):
            inputs95.update(lora_name=style[5:], strength_model=style_m, strength_clip=style_c)
        elif explicit_style:
            inputs95.update(strength_model=style_m, strength_clip=style_c)
    elif style.startswith("lora:") and node90 is not None:
        # SDXL workflow only ships node 90; load style directly or chain node 95 after 90.
        if node90["inputs"].get("strength_model", 0) == 0 and node90["inputs"].get("strength_clip", 0) == 0:
            node90["inputs"].update(lora_name=style[5:], strength_model=style_m, strength_clip=style_c)
        else:
            for k, node in list(graph.items()):
                if k == "90" or not isinstance(node, dict):
                    continue
                for ik, iv in list((node.get("inputs") or {}).items()):
                    if isinstance(iv, list) and len(iv) == 2 and str(iv[0]) == "90" and iv[1] in (0, 1):
                        node["inputs"][ik] = ["95", iv[1]]
            graph["95"] = {
                "class_type": "LoraLoader",
                "inputs": {
                    "lora_name": style[5:],
                    "strength_model": style_m,
                    "strength_clip": style_c,
                    "model": ["90", 0],
                    "clip": ["90", 1],
                },
            }

    # Optional advanced sampler overrides (steps / cfg / seed)
    steps = task.get("steps")
    cfg_val = task.get("cfg")
    seed_val = task.get("seed")
    for node in graph.values():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        inputs = node.get("inputs") or {}
        if "KSampler" in ct:
            if steps is not None and "steps" in inputs:
                inputs["steps"] = steps
            if cfg_val is not None and "cfg" in inputs:
                inputs["cfg"] = cfg_val
            if seed_val is not None and seed_val >= 0 and "seed" in inputs:
                inputs["seed"] = seed_val


def _local(engine, task, now):
    bridge = engine.comfy
    family = "sdxl" if str(engine.get_panel_settings()["model_family"]).lower() == "sdxl" else "anima"
    comfy, spawned = comic_studio._open_local_comfy(engine)
    try:
        wf = bridge._prepare_temp_workflow(task["cid"], family)
        try:
            graph = json.loads(wf.read_text("utf8"))
            for node in graph.values():
                inputs = node["inputs"]
                if "width" in inputs and "height" in inputs:
                    inputs["width"], inputs["height"] = RATIOS[task["ratio"]]
            _apply_lora_overrides(graph, task, family)
            wf.write_text(json.dumps(graph, ensure_ascii=False), "utf8")
            with tempfile.TemporaryDirectory(dir=bridge.cache_dir) as tmp:
                runner = comfy_bridge.WorkflowRunner(
                    comfy, wf, positive_node_id="67", negative_node_id="71", seed_node_id="70",
                    cache_dir=Path(tmp), lock_path=bridge.cache_dir / "city_life_vram.lock",
                    min_free_mb=bridge.min_free_mb, vram_timeout_sec=0,
                    query_fn=bridge.query_fn, model_family=family)
                neg_parts = [comfy_bridge.DEFAULT_NEGATIVE_PROMPT, task.get("negative_extra", "")]
                rows = runner.render(date_str=str(now.date()), character_id=task["cid"],
                                     block_id="draw:" + task["job_id"], poi_id="", view_mode="third_person",
                                     mood=bridge._normalise_mood(task["mood"]),
                                     start_at=now.replace(tzinfo=None).isoformat(),
                                     positive=_prompt(engine, task, now, False),
                                     negative=", ".join(p for p in neg_parts if p),
                                     seed=task["seed"] if task.get("seed") is not None and task["seed"] >= 0 else None)
                return Path(rows[0]["image_path"]).read_bytes()
        finally:
            wf.unlink(missing_ok=True)
    finally:
        if spawned:
            try:
                comfy.stop()
            finally:
                comfy_bridge._ollama_keepalive(bridge.ollama_url, bridge.ollama_evict_models, "30m")


def _cloud(engine, task, now):
    cfg = comic_studio._resolve_cloud_cfg(engine, engine.get_panel_settings())
    denied = None

    def charge():
        nonlocal denied
        denied = _reserve(engine, task["cid"], now_in_tz(engine.tz_name), cloud=True,
                          pet=task["by_pet"], force=task["force"])
        if denied:
            raise ValueError(denied)

    client = CloudOpenAIImageBackend(cfg["api_base"], cfg["api_key"], model=cfg["model"],
                                    http_fn=engine.comfy.cloud_http_fn, before_post=charge)
    size = {"1:1": "1024x1024", "9:16": "1024x1536"}.get(task["ratio"], "1536x1024")
    result = client.generate(ImageGenRequest(task["cid"], str(now.date()), "draw", task["job_id"],
                                             _prompt(engine, task, now, True), size=size, use_reference=False))
    if not result.ok:
        raise RuntimeError(denied or result.error_code)
    return result.image_bytes


def _png(raw, ratio):
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(raw)) as source:
        if source.width * source.height > 24_000_000:
            raise ValueError("图片过大")
        image = ImageOps.fit(source.convert("RGBA"), RATIOS[ratio], method=Image.Resampling.LANCZOS)
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()


def _folder(engine, day, cid):
    folder = Path(engine.data_dir).resolve() / "daily_cache" / day / cid
    for path in (folder.parent.parent, folder.parent, folder, folder / "manifest.json", folder / ".manifest.lock"):
        if path.resolve() != path or path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("禁止路径重定向")
    return folder


def _publish(engine, task, backend, png):
    now = now_in_tz(engine.tz_name)
    day, cid, art_id = str(now.date()), task["cid"], task["job_id"]
    filename = f"draw_{art_id}.png"
    folder = _folder(engine, day, cid)
    folder.mkdir(parents=True, exist_ok=True)
    row = dict(block_id="draw:" + art_id, poi_id="", mood=task["mood"], start_at=now.isoformat(),
               image_path=filename, valid=True, source="draw_studio", title=task["title"])
    work = {k: task[k] for k in ("cid", "title", "prompt", "style", "ratio", "by_pet", "mood", "character_preset")}
    work.update(id=art_id, file=filename, day=day, backend=backend, created_at=now.isoformat(),
                style_label=_style_label(task["style"]),
                character_label=_character_label(task.get("character_preset", "default"), engine),
                url="/media?" + urlencode(dict(date=day, character_id=cid, file=filename)))
    key = "works:" + cid
    with GlobalVramLock(folder / ".manifest.lock"):
        rows = read_manifest(folder)
        path = folder / filename
        with path.open("xb") as stream:
            stream.write(png)
        try:
            with engine.storage._connect(immediate=True) as db:
                if engine._shutdown_event.is_set():
                    raise RuntimeError("disabled")
                works = [work, *_read(db, key, [])][:60]
                engine.storage.set_setting(PREFIX + key, works, transaction=db)
                atomic_json(folder / "manifest.json", rows + [row])
        except Exception:
            path.unlink(missing_ok=True)
            raise
    return work


def _media(engine, cid, art_id):
    _role(engine, cid)
    if not isinstance(art_id, str) or not re.fullmatch("[0-9a-f]{32}", art_id):
        raise ValueError("无效作品")
    for work in engine.storage.get_setting(PREFIX + "works:" + cid, []):
        if work["id"] == art_id and work["cid"] == cid and work["file"] == f"draw_{art_id}.png":
            path = comfy_bridge.safe_media_path(engine.data_dir, work["day"], cid, work["file"])
            if path and path == _folder(engine, work["day"], cid) / work["file"]:
                return path
    raise ValueError("找不到作品")


def set_wallpaper(engine, cid, art_id, target_device):
    if target_device not in DEVICES:
        raise ValueError("未知设备")
    path = _media(engine, cid, art_id)
    phone_wallpaper.save_wallpaper(engine.data_dir, cid, path.read_bytes(), subdir=DEVICES[target_device])
    return dict(saved=True)


def add_sticker(engine, cid, art_id, category="", caption=""):
    path = _media(engine, cid, art_id)
    return stickers.upload_sticker(engine, cid, path.read_bytes(), category=category, caption=caption)


def delete_work(engine, cid, art_id):
    path = _media(engine, cid, art_id)
    folder = path.parent
    key = "works:" + cid
    with GlobalVramLock(folder / ".manifest.lock"), engine.storage._connect(immediate=True) as db:
        rows = read_manifest(folder)
        for row in rows:
            if row.get("block_id") == "draw:" + art_id and row.get("image_path") == path.name:
                row["valid"] = False
        works = [w for w in _read(db, key, []) if w["id"] != art_id]
        engine.storage.set_setting(PREFIX + key, works, transaction=db)
        atomic_json(folder / "manifest.json", rows)
        path.unlink()
    return dict(deleted=True)


def _run(engine, task):
    now = now_in_tz(engine.tz_name)
    pet = task["by_pet"]
    if pet and not task["force"] and not config(engine)["auto_enabled"]:
        raise RuntimeError("disabled")
    options = _options(engine, task["backend"], pet)
    for backend in options:
        if engine._shutdown_event.is_set():
            raise RuntimeError("disabled")
        try:
            render = _local if backend == "comfy" else _cloud
            with engine.comfy._render_lock if backend == "comfy" else nullcontext():
                if engine._shutdown_event.is_set():
                    raise RuntimeError("disabled")
                raw = render(engine, task, now)
            png = _png(raw, task["ratio"])
        except Exception:
            if backend == "comfy" and "cloud" in options:
                continue
            raise
        if engine._shutdown_event.is_set():
            raise RuntimeError("disabled")
        return _publish(engine, task, backend, png)
    raise RuntimeError("backend_unavailable")


def shutdown(engine, timeout=3.0):
    engine._shutdown_event.set()
    worker = getattr(getattr(engine, "_draw_jobs", None), "worker", None)
    if worker and worker is not threading.current_thread() and worker.is_alive():
        worker.join(timeout)


class _Jobs:
    def __init__(self):
        self.queue = PriorityQueue(maxsize=8)
        self.sequence = 0
        self.running = None
        self.last = {}

    def work(self, engine):
        while True:
            with _gate:
                if engine._shutdown_event.is_set() or self.queue.empty():
                    self.running = None
                    return
                _, _, task = self.queue.get_nowait()
                self.running = task
            try:
                work = _run(engine, task)
                result = dict(status="done", work_id=work["id"], backend=work["backend"])
                digital_echo.emit(engine, task["cid"], "drawing", work["id"])
            except Exception as exc:
                safe = ("disabled", "cloud_limit", "cloud_disabled", "request_error", "backend_unavailable")
                result = dict(status="failed", error=str(exc) if str(exc) in safe else "render_failed")
            with _gate:
                self.last[task["cid"]] = dict(job_id=task["job_id"], **result)
                self.queue.task_done()

    def snapshot(self, cid):
        pending = [item[2] for item in sorted(self.queue.queue) if item[2]["cid"] == cid]
        if self.running and self.running["cid"] == cid:
            job = dict(job_id=self.running["job_id"], status="running")
        elif pending:
            job = dict(job_id=pending[0]["job_id"], status="queued")
        else:
            job = self.last.get(cid, dict(status="idle"))
        return dict(**job, queued=[t["job_id"] for t in pending])


def _validate_preset(value: str, *, allowed_loras: set[str], allow_styles: bool = False, allow_builtins: bool = False) -> str:
    if not isinstance(value, str) or not value or len(value) > 260:
        raise ValueError("画稿预设无效")
    if value in ("default", "none"):
        return value
    if allow_styles and value in STYLES:
        return value
    if allow_builtins and value.startswith("builtin:") and value[8:] in comfy_bridge.CHARACTER_VISUAL_PRESETS:
        return value
    if value.startswith("lora:") and value[5:] in allowed_loras:
        return value
    raise ValueError("画稿预设无效")


def _validate_strength(value, default: float) -> float:
    if value is None:
        return default
    if type(value) not in (int, float) or not 0.0 <= float(value) <= 1.5:
        raise ValueError("强度超出范围")
    return round(float(value), 2)


def start_job(engine, cid, *, prompt, title="画室作品", mood="平静", style="anime", ratio="1:1",
              backend="comfy", include_character=False, character_preset="default",
              style_strength=0.45, character_strength=0.85,
              style_strength_model=None, style_strength_clip=None,
              character_strength_model=None, character_strength_clip=None,
              steps=None, cfg=None, seed=None, negative_extra="",
              by_pet=False, force=False, now=None):
    if engine._shutdown_event.is_set():
        raise ValueError("画室已关闭")
    _role(engine, cid)
    for value, limit in ((prompt, 2000), (title, 80), (mood, 40)):
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError("画稿字段无效")
    if not isinstance(negative_extra, str) or len(negative_extra) > 500:
        raise ValueError("负面提示词无效")
    catalog = discover_comfy_loras(engine)
    style = _validate_preset(style, allowed_loras=catalog["allowed_loras"], allow_styles=True)
    character_preset = _validate_preset(character_preset, allowed_loras=catalog["allowed_loras"], allow_builtins=True)
    style_strength = _validate_strength(style_strength, 0.45)
    character_strength = _validate_strength(character_strength, 0.85)
    explicit_style = style_strength_model is not None or style_strength_clip is not None
    explicit_char = character_strength_model is not None or character_strength_clip is not None
    sm = _validate_strength(style_strength_model, style_strength)
    sc = _validate_strength(style_strength_clip, sm)
    cm = _validate_strength(character_strength_model, character_strength)
    cc = _validate_strength(character_strength_clip, cm)
    if steps is not None:
        if type(steps) is not int or not 1 <= steps <= 60:
            raise ValueError("步数超出范围")
    if cfg is not None:
        if type(cfg) not in (int, float) or not 1.0 <= float(cfg) <= 15.0:
            raise ValueError("CFG 超出范围")
        cfg = round(float(cfg), 2)
    if seed is not None:
        if type(seed) is not int or not -1 <= seed <= 2147483647:
            raise ValueError("种子超出范围")
    if ratio not in RATIOS or type(include_character) is not bool:
        raise ValueError("画稿预设无效")
    if not _options(engine, backend, by_pet):
        return dict(status="skipped", reason="backend_unavailable")
    task = dict(cid=cid, prompt=prompt, title=title, mood=mood, style=style, ratio=ratio,
                backend=backend, include_character=include_character, character_preset=character_preset,
                style_strength=style_strength, character_strength=character_strength,
                style_strength_model=sm, style_strength_clip=sc,
                character_strength_model=cm, character_strength_clip=cc,
                explicit_style_strength=explicit_style, explicit_char_strength=explicit_char,
                steps=steps, cfg=cfg, seed=seed, negative_extra=negative_extra.strip(),
                by_pet=by_pet, force=force, job_id=uuid4().hex)
    with _gate:
        if engine._shutdown_event.is_set():
            raise ValueError("画室已关闭")
        if not hasattr(engine, "_draw_jobs"):
            engine._draw_jobs = _Jobs()
        jobs = engine._draw_jobs
        if jobs.queue.full():
            return dict(status="skipped", reason="queue_full")
        if by_pet:
            reason = _reserve(engine, cid, now or now_in_tz(engine.tz_name), pet=True, force=force)
            if reason:
                return dict(status="skipped", reason=reason)
        jobs.sequence += 1
        jobs.queue.put_nowait((int(by_pet), jobs.sequence, task))
        if jobs.running is None and jobs.queue.qsize() == 1:
            jobs.worker = threading.Thread(target=jobs.work, args=(engine,), name="city-draw", daemon=True)
            jobs.worker.start()
    return dict(job_id=task["job_id"], status="queued")


def pet_decide_once(engine, cid, *, now=None, force=False, backend_override=None):
    _role(engine, cid)
    now = now or now_in_tz(engine.tz_name)
    cfg = config(engine)
    if not force:
        if not cfg["auto_enabled"]:
            return dict(status="skipped", reason="disabled")
        slot, reason = digital.window(engine, cid, now)
        device = engine.storage.get_setting("digital:v1:" + cid, {})
        if not slot or device.get("task") or device.get("video_queue"):
            return dict(status="skipped", reason=reason if not slot else "busy")
    backend = cfg["auto_backend"] if backend_override is None else backend_override
    return start_job(engine, cid, **inspire(engine, cid, now), by_pet=True, include_character=True,
                     backend=backend, force=force, now=now)


def poll_autonomy(engine, stopped):
    while not stopped.wait(60):
        try:
            if config(engine)["auto_enabled"]:
                for profile in engine.storage.list_profiles():
                    if stopped.is_set() or engine._shutdown_event.is_set():
                        return
                    pet_decide_once(engine, profile.character_id)
        except Exception:
            continue


def state(engine, cid, *, refresh_loras: bool = False):
    _role(engine, cid)
    now = now_in_tz(engine.tz_name)
    usage = engine.storage.get_setting(PREFIX + "usage:" + str(now.date()), {})
    catalog = discover_comfy_loras(engine, force=refresh_loras)
    with _gate:
        jobs = getattr(engine, "_draw_jobs", None)
        job = jobs.snapshot(cid) if jobs else dict(status="idle", queued=[])
    presets = dict(
        styles=STYLES,
        ratios=RATIOS,
        model_family=catalog["model_family"],
        lora_source=catalog["source"],
        lora_counts=catalog["counts"],
        style_presets=catalog["style_presets"],
        character_presets=catalog["character_presets"],
    )
    return dict(config=config(engine), backends=backends(engine), job=job,
                usage=dict(auto=usage.get("auto", {}).get(cid, 0), cloud=usage.get("cloud", 0)),
                presets=presets, inspiration=inspire(engine, cid, now),
                works=engine.storage.get_setting(PREFIX + "works:" + cid, []))


def action(engine, data):
    op = data.get("action")
    if op == "update_config":
        return update_config(engine, data.get("config", data.get("settings")))
    cid = _role(engine, data.get("character_id"))
    if op == "refresh_loras":
        return state(engine, cid, refresh_loras=True)
    if op == "generate":
        fields = ("prompt", "title", "mood", "style", "ratio", "backend", "include_character",
                  "character_preset", "style_strength", "character_strength",
                  "style_strength_model", "style_strength_clip",
                  "character_strength_model", "character_strength_clip",
                  "steps", "cfg", "seed", "negative_extra")
        return start_job(engine, cid, **{k: data[k] for k in fields if k in data})
    if op == "pet_decide":
        return pet_decide_once(engine, cid, force=True, backend_override=data.get("backend"))
    art_id = data.get("id", data.get("art_id", data.get("work_id")))
    if op == "set_wallpaper":
        return set_wallpaper(engine, cid, art_id, data.get("target_device"))
    if op == "add_sticker":
        return add_sticker(engine, cid, art_id, data.get("category", ""), data.get("caption", data.get("note", "")))
    if op == "delete_work":
        return delete_work(engine, cid, art_id)
    raise ValueError("未知画室操作")
