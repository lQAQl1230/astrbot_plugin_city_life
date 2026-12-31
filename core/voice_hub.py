"""Shared phone, chat and game speech. The bridge owns local switches exclusively."""
import asyncio
import functools
import http.client
import importlib.util
import io
import ipaddress
import json
import os
import re
import socket
import subprocess
import threading
import time
import uuid
import wave
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from . import video_backends as video

MARKER = re.compile(r"[（(【]\s*用语音\s*[）)】]")
KEY = "voice_hub:v1"
ROLES = dict(dafeiyu="大肥鱼", hajimi="哈基米", gpt="龙娘GPT", mang="芒")
SCENES = dict(real_chat=True, real_qq=True, virtual_qq=True, real_game=True, phone_talk=True, daily_greeting=False)
EMOTIONS = ("neutral", "happy", "shy", "surprised", "angry", "sad", "sleepy")
BACKENDS = ("local_8097", "gptsovits_v2", "openai_tts", "edge_tts")
EDGE = dict(zip(ROLES, ("Xiaoyi", "Xiaoxiao", "Yunxi", "Xiaoshuang")))
LOCAL = "http://127.0.0.1:8097"
MAX_BYTES = 16 * 1024 * 1024
_state_lock = threading.RLock()
_queue = threading.Lock()


class VoiceError(ValueError):
    """Only static, safe messages may cross the gateway."""


@functools.lru_cache(maxsize=4)
def _load_bridge(path):
    spec = importlib.util.spec_from_file_location("city_voice_state", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _bridge():
    path = Path(os.getenv("CITYLIFE_VOICE_STATE_PATH") or
                Path.home() / "Documents/deepseek-harness/default-workspace/pet_bridge/voice_state.py")
    return _load_bridge(path) if path.is_file() else None


def _cid(cid):
    if cid == "feiyu":
        return "dafeiyu"
    if cid not in ROLES:
        raise VoiceError("未知角色")
    return cid


def _speaker(cid):
    return "feiyu" if cid == "dafeiyu" else cid


def _legacy():
    return (Path(__file__).resolve().parents[2] / "voice_switch").is_dir()


def legacy_detected():
    return _legacy()


def tool_context(engine):
    cfg = engine.storage.get_setting(KEY, {}) or {}
    return dict(voice_tools_enabled=bool(cfg.get("allow_pet_autonomy") and _can_chat(cfg)
                                       and _switches(cfg)[1] != "locked"),
                takeover_legacy_voice_switch=bool(cfg.get("takeover_legacy_voice_switch")))


def _load(engine):
    cfg = engine.storage.get_setting(KEY, None)
    if cfg is None:
        cfg = dict(backend="local_8097" if _bridge() else "edge_tts",
                   auto_fallback_edge=False, allow_pet_autonomy=False, takeover_legacy_voice_switch=False,
                   gptsovits_v2=dict(base_url="http://127.0.0.1:9880/tts"),
                   openai_tts=dict(base_url="https://api.openai.com/v1", model="tts-1", api_key=""),
                   bots={c: dict(emotion="neutral", speed=1.0, scenes=SCENES.copy(), voice="alloy",
                                 ref_audio_path="", prompt_text="", prompt_lang="zh", text_lang="zh",
                                 edge_voice=f"zh-CN-{EDGE[c]}Neural") for c in ROLES}, history=[])
    for bot in cfg["bots"].values():
        bot["scenes"].setdefault("phone_talk", True)
    return cfg


def _switches(cfg):
    bridge = _bridge() if cfg["backend"] == "local_8097" else None
    if bridge:
        enabled = {c: bool(bridge.is_bot_enabled(_speaker(c))) for c in ROLES}
        locked = bridge.is_master_locked()
        mode = "locked" if locked else "all_on" if all(enabled.values()) else "standby"
    else:
        mode = cfg.get("master", "locked")
        enabled = {c: cfg["bots"][c].get("enabled", False) for c in ROLES}
    return bridge, mode, enabled


def _can_chat(cfg):
    return cfg["takeover_legacy_voice_switch"] or not _legacy()


def tools_enabled(engine):
    return tool_context(engine)["voice_tools_enabled"]


def get_state(engine):
    with _state_lock:
        cfg = _load(engine)
        bridge, mode, enabled = _switches(cfg)
        key = cfg["openai_tts"].pop("api_key", "")
        cfg["openai_tts"].update(api_key_set=bool(key), api_key_mask="••••••" if key else "")
        cfg.update(master=mode, bridge_active=bool(bridge), legacy_voice_switch_detected=_legacy(),
                   draw_mode=bool(bridge and bridge.is_draw_mode()))
        for cid, bot in cfg["bots"].items():
            bot.update(enabled=enabled[cid], scenes_customized=bot["scenes"] != SCENES)
        return cfg


def _endpoint(url, public=False, resolve=False):
    try:
        if not isinstance(url, str) or len(url) > 2048 or re.search(r"[\s\\?#\x00-\x1f]", url):
            raise ValueError
        if public:
            u, ip = video._target(url, resolve=resolve)
            if ip == "168.63.129.16":
                raise ValueError
            return u, ip
        u = urlsplit(url)
        if (u.scheme not in ("http", "https") or not u.hostname or not u.hostname.isascii()
                or u.username is not None or "%" in u.hostname or u.port == 0):
            raise ValueError
        if u.hostname == "localhost":
            return u, "127.0.0.1"
        try:
            ips = [ipaddress.ip_address(u.hostname)]
        except ValueError:
            if not resolve:
                return u, None
            ips = [ipaddress.ip_address(a[4][0]) for a in socket.getaddrinfo(
                u.hostname, u.port or 80, type=socket.SOCK_STREAM)]
        for ip in ips:
            # The EC2 metadata address is inside the otherwise allowed ULA range.
            if ip == ipaddress.ip_address("fd00:ec2::254"):
                raise ValueError
            if not (ip.is_loopback or any(ip in ipaddress.ip_network(net) for net in
                    ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))):
                raise ValueError
        return u, str(ips[0])
    except (ValueError, IndexError, OSError, UnicodeError):
        raise VoiceError("接口地址无效，OpenAI 需公网 HTTPS，GPT-SoVITS 需本机或局域网地址") from None


def _request(url, payload=None, *, public=False, key="", timeout=90, content_type="application/json"):
    u, ip = _endpoint(url, public, True)
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = cls(u.hostname, u.port, timeout=timeout)
    conn._create_connection = lambda addr, *args: socket.create_connection((ip, addr[1]), timeout)
    headers = {"Content-Type": content_type}
    if key:
        headers["Authorization"] = "Bearer " + key
    try:
        deadline = time.monotonic() + timeout
        body = payload if isinstance(payload, bytes) else (json.dumps(payload).encode() if payload is not None else None)
        conn.request("POST" if body else "GET", u.path or "/", body, headers)
        with conn.getresponse() as response:
            if response.status != 200:
                raise VoiceError("接口拒绝请求，请检查配置")
            return video._read(response, MAX_BYTES, deadline)
    finally:
        conn.close()


def _health():
    try:
        info = json.loads(_request(LOCAL + "/health", timeout=1))
        return bool(info.get("warmed") or info.get("loaded") or info.get("ok"))
    except Exception:
        return False


def probe_runtime(engine):
    bridge = _switches(_load(engine))[0]
    result = dict(gpu_available=False, local_online=_health(), draw_mode=bool(bridge and bridge.is_draw_mode()),
                  legacy_voice_switch_detected=_legacy(), edge_available=importlib.util.find_spec("edge_tts") is not None)
    try:
        raw = subprocess.check_output(["nvidia-smi", "--query-gpu=memory.free,memory.total,utilization.gpu",
                                       "--format=csv,noheader,nounits"], text=True, timeout=3,
                                      stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        free, total, util = map(int, raw.splitlines()[0].split(","))
        if 0 <= free <= total and total and 0 <= util <= 100:
            result.update(gpu_available=True, free_mib=free, total_mib=total, gpu_util=util)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        pass
    return result


def _guard(bridge):
    if bridge.is_draw_mode():
        raise VoiceError("画图模式正在使用显卡")
    if not bridge.check_vram_for_tts()[0]:
        raise VoiceError("显存不足或显卡忙，暂缓启动语音")


def _local(bridge, payload):
    if bridge:
        _guard(bridge)
        if hasattr(bridge, "touch_qq_hold"):
            bridge.touch_qq_hold(120)
        if not _health():
            bridge.ensure_server_started()
            deadline = time.monotonic() + 28
            while not _health():
                if bridge.is_master_locked() or bridge.is_draw_mode() or time.monotonic() >= deadline:
                    raise VoiceError("本机语音预热中断或超时")
                time.sleep(.6)
        _guard(bridge)
        if bridge.is_master_locked():
            raise VoiceError("全局静音锁已开启")
    data = json.loads(_request(LOCAL + "/say", payload))
    path = Path(data.get("wav") or "")
    if not data.get("ok") or path.suffix.lower() != ".wav" or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise VoiceError("8097 未返回有效音频")
    return path.read_bytes()


async def _edge(text, bot):
    try:
        import edge_tts
    except ImportError:
        raise VoiceError("未安装 edge-tts，请安装语音依赖") from None
    rate = round((bot["speed"] - 1) * 100)
    stream = edge_tts.Communicate(text, bot["edge_voice"], rate=f"{rate:+d}%")
    buf = bytearray()
    async for part in stream.stream():
        if part["type"] == "audio":
            buf.extend(part["data"])
            if len(buf) > MAX_BYTES:
                raise VoiceError("音频过大")
    return bytes(buf)


def _render(cfg, backend, cid, text, emotion):
    bot = cfg["bots"][cid]
    if backend == "local_8097":
        payload = dict(text=text, speaker=_speaker(cid), emotion=emotion)
        if bot["speed"] != 1:
            payload["speed"] = bot["speed"]
        return _local(_bridge(), payload)
    if backend == "gptsovits_v2":
        url = cfg[backend]["base_url"].rstrip("/")
        if not urlsplit(url).path:
            url += "/tts"
        args = {k: bot[k] for k in ("ref_audio_path", "prompt_text", "prompt_lang", "text_lang")}
        return _request(url, dict(args, text=text, speed_factor=bot["speed"], media_type="wav", streaming_mode=False))
    if backend == "openai_tts":
        opts = cfg[backend]
        url = opts["base_url"].rstrip("/")
        if not urlsplit(url).path:
            url += "/v1"
        if not url.endswith("/audio/speech"):
            url += "/audio/speech"
        return _request(url, dict(input=text, voice=bot["voice"], model=opts["model"],
                                  speed=bot["speed"], response_format="mp3"), public=True, key=opts["api_key"])
    return asyncio.run(asyncio.wait_for(_edge(text, bot), 45))


def _audio_info(raw):
    if not 0 < len(raw) <= MAX_BYTES:
        raise VoiceError("音频为空或过大")
    if raw.startswith(b"RIFF") and raw[8:12] == b"WAVE":
        with wave.open(io.BytesIO(raw)) as wav:
            return "audio/wav", wav.getnframes() / wav.getframerate()
    if raw.startswith(b"ID3") or (raw[0] == 255 and len(raw) > 1 and raw[1] & 224 == 224):
        from mutagen.mp3 import MP3
        return "audio/mpeg", MP3(io.BytesIO(raw)).info.length
    raise VoiceError("后端未返回 WAV 或 MP3")


def _path(engine, clip_id, mime):
    if not isinstance(clip_id, str) or not re.fullmatch("[a-f0-9]{16,32}", clip_id):
        raise VoiceError("无效语音编号")
    folder = Path(engine.data_dir) / "voice_cache"
    file = folder / (clip_id + (".wav" if mime == "audio/wav" else ".mp3"))
    if folder.is_symlink() or file.is_symlink():
        raise VoiceError("无效缓存路径")
    return file


def _clip(engine, clip_id):
    _path(engine, clip_id, "")
    for clip in _load(engine)["history"]:
        if clip["id"] == clip_id:
            return _path(engine, clip_id, clip["mime"]), clip["mime"]
    raise FileNotFoundError


def read_audio(engine, clip_id):
    with _state_lock:
        path, mime = _clip(engine, clip_id)
        return path.read_bytes(), mime


def _remove(engine, clips):
    for clip in clips:
        _path(engine, clip["id"], clip["mime"]).unlink(missing_ok=True)


def delete_clip(engine, clip_id):
    with _state_lock:
        _path(engine, clip_id, "")
        cfg = _load(engine)
        _remove(engine, [c for c in cfg["history"] if c["id"] == clip_id])
        cfg["history"] = [c for c in cfg["history"] if c["id"] != clip_id]
        engine.storage.set_setting(KEY, cfg)


def clear_history(engine):
    with _state_lock:
        cfg = _load(engine)
        _remove(engine, cfg["history"])
        cfg["history"] = []
        engine.storage.set_setting(KEY, cfg)


def _permit(cfg, cid, source):
    bridge, mode, enabled = _switches(cfg)
    if mode == "locked":
        raise VoiceError("全局静音锁已开启")
    if source == "preview":
        return
    if source not in SCENES or not cfg["bots"][cid]["scenes"][source]:
        raise VoiceError("场景未开启")
    if source in ("real_chat", "real_qq") and not _can_chat(cfg):
        raise VoiceError("旧语音插件正在接管")
    if not enabled[cid]:
        # The bridge masks mic flags during drawing. Never interpret a muted mic as consent.
        raise VoiceError("画图让位中" if bridge and bridge.is_draw_mode() else "角色未开麦")


# One desktop output per process. All queue transitions use _state_lock,
# but synchronous playback must never hold it.
_play_queue = deque(maxlen=3)
_play_worker = None
_playing = None
_mci_alias = "cityvoice" + uuid.uuid4().hex


def _mci(command):
    import ctypes
    return ctypes.windll.winmm.mciSendStringW(command, None, 0, None)


def _play_file(path, mime):
    if os.name != "nt" or os.getenv("CITYLIFE_DISABLE_LOCAL_AUDIO") == "1":
        return
    if mime == "audio/wav":
        import winsound
        if _playing is not None and getattr(_playing[0], "_real_game_shutdown", False):
            return
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_NODEFAULT)
    elif mime == "audio/mpeg":
        with _state_lock:
            if _playing is not None and getattr(_playing[0], "_real_game_shutdown", False):
                return
            if _mci(f'open "{path}" type mpegvideo alias {_mci_alias}'):
                return
        try:
            _mci(f"play {_mci_alias} wait")
        finally:
            _mci(f"close {_mci_alias}")


def _interrupt_playback(mime):
    if os.name != "nt":
        return
    if mime == "audio/wav":
        import winsound
        # SND_PURGE is unsupported on modern Windows. A NULL sound stops playback.
        winsound.PlaySound(None, 0)
    elif mime == "audio/mpeg":
        _mci(f"close {_mci_alias}")


def _drain_playback():
    global _playing, _play_worker
    while True:
        with _state_lock:
            _playing = None
            if not _play_queue:
                _play_worker = None
                return
            engine, cid, scene, path, mime = _play_queue.popleft()
            if getattr(engine, "_real_game_shutdown", False):
                continue
            if scene == "real_game" and not getattr(engine, "_real_game_state", {}).get("voice_enabled", True):
                continue
            try:
                _permit(_speech_config(engine, scene), cid, scene)
            except Exception:
                continue
            _playing = (engine, mime)
        try:
            if path.is_file() and not getattr(engine, "_real_game_shutdown", False):
                _play_file(path, mime)
        except (OSError, RuntimeError, ImportError, AttributeError):
            # A removed clip or unavailable output device must not stall the queue.
            pass


def _enqueue_playback(engine, cid, scene, clip):
    global _play_worker
    with _state_lock:
        if getattr(engine, "_real_game_shutdown", False) or os.getenv("CITYLIFE_DISABLE_LOCAL_AUDIO") == "1":
            return
        mime = clip["mime"]
        _play_queue.append((engine, cid, scene, _path(engine, clip["id"], mime), mime))
        if _play_worker is None:
            worker = threading.Thread(target=_drain_playback, name="city-voice", daemon=True)
            worker.start()
            _play_worker = worker


def stop_game_speech(engine):
    # Drain active storage sections without waiting for queued or remote synthesis.
    with _state_lock:
        engine._real_game_shutdown = True
        stop_local_playback(engine)


def stop_local_playback(engine=None):
    with _state_lock:
        pending = [job for job in _play_queue if engine is not None and job[0] is not engine]
        _play_queue.clear()
        _play_queue.extend(pending)
        if _playing is not None and (engine is None or _playing[0] is engine):
            try:
                _interrupt_playback(_playing[1])
            except (OSError, RuntimeError, ImportError, AttributeError):
                pass


def _speech_config(engine, source):
    with _state_lock:
        if source == "real_game" and getattr(engine, "_real_game_shutdown", False):
            raise VoiceError("游戏语音已停止")
        return _load(engine)


def synthesize(engine, cid, text, *, emotion="neutral", source="preview", backend_override=None):
    cid = _cid(cid)
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 500 or emotion not in EMOTIONS:
        raise VoiceError("请填写 1–500 字台词并选择有效情绪")
    if not _queue.acquire(timeout=35):
        raise VoiceError("语音排队超时")
    try:
        cfg = _speech_config(engine, source)
        _permit(cfg, cid, source)
        backend = backend_override or cfg["backend"]
        if backend not in BACKENDS:
            raise VoiceError("未知后端")
        reason = ""
        while True:
            try:
                raw = _render(cfg, backend, cid, text, emotion)
                mime, duration = _audio_info(raw)
                break
            except Exception as exc:
                error = str(exc) if isinstance(exc, VoiceError) else "语音后端不可用，请检查连接和参数"
                if backend == "edge_tts" or not cfg["auto_fallback_edge"]:
                    raise VoiceError(error) from None
                current = _speech_config(engine, source)
                _permit(current, cid, source)
                if not current["auto_fallback_edge"] or current["backend"] != cfg["backend"]:
                    raise VoiceError("语音配置已变更") from None
                reason, backend = error, "edge_tts"
        clip = dict(ok=True, id=uuid.uuid4().hex, cid=cid, speaker_name=ROLES[cid], text=text,
                    emotion=emotion, source=source, duration_sec=round(duration, 2), mime=mime,
                    backend_used=backend, fell_back=bool(reason), fallback_reason=reason, ts=int(time.time()))
        with _state_lock:
            current = _speech_config(engine, source)
            _permit(current, cid, source)
            if current["backend"] != cfg["backend"]:
                raise VoiceError("语音后端已切换")
            path = _path(engine, clip["id"], mime)
            path.parent.mkdir(parents=True, exist_ok=True)
            history = [clip] + current["history"]
            current["history"] = history[:50]
            try:
                path.write_bytes(raw)
                engine.storage.set_setting(KEY, current)
            except Exception:
                path.unlink(missing_ok=True)
                raise
            _remove(engine, history[50:])
        return clip
    finally:
        _queue.release()


def speak_for_scene(engine, cid, text, *, emotion="neutral", scene="real_game", play_local=False):
    if scene not in SCENES:
        raise VoiceError("未知场景")
    cid = _cid(cid)
    bot = _speech_config(engine, scene)["bots"][cid]
    if emotion == "neutral" or emotion not in EMOTIONS:
        emotion = bot["emotion"]
    clip = synthesize(engine, cid, text, emotion=emotion, source=scene)
    if play_local:
        _enqueue_playback(engine, cid, scene, clip)
    return clip


def _bool(value):
    if type(value) is not bool:
        raise VoiceError("开关值无效")
    return value


def _string(value):
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\x00-\x1f]", value):
        raise VoiceError("参数格式无效")
    return value.strip()


def _save_config(cfg, data):
    backend = data.get("backend", cfg["backend"])
    if backend not in BACKENDS:
        raise VoiceError("未知后端")
    if backend != cfg["backend"]:
        # Migrate the effective switches once. Never write bridge-owned flags to SQLite.
        _, mode, enabled = _switches(cfg)
        cfg["backend"] = backend
        if backend == "local_8097" and _bridge():
            cfg.pop("master", None)
            for bot in cfg["bots"].values():
                bot.pop("enabled", None)
        else:
            cfg["master"] = mode
            for cid in ROLES:
                cfg["bots"][cid]["enabled"] = enabled[cid]
    for k in ("auto_fallback_edge", "allow_pet_autonomy", "takeover_legacy_voice_switch"):
        if k in data:
            cfg[k] = _bool(data[k])
    for name in ("gptsovits_v2", "openai_tts"):
        params = data.get(name, data if backend == name else {})
        opts = cfg[name]
        if "base_url" in params:
            url = _string(params["base_url"])
            new = _endpoint(url, name == "openai_tts")[0]
            if name == "openai_tts" and video._origin(new) != video._origin(urlsplit(opts["base_url"])):
                opts["api_key"] = ""
            opts["base_url"] = url
        if name == "openai_tts":
            if "model" in params:
                opts["model"] = _string(params["model"])
            if params.get("clear_api_key"):
                opts["api_key"] = ""
            elif params.get("api_key"):
                opts["api_key"] = _string(params["api_key"])


def _change(cfg, action, data):
    if action == "save_config":
        return _save_config(cfg, data.get("config", data))
    if action == "switch_edge_fallback":
        return _save_config(cfg, {"backend": "edge_tts"})
    bridge, mode, enabled = _switches(cfg)
    if action == "set_master":
        value = data.get("master", data.get("mode"))
        methods = {"locked": "master_disable", "standby": "master_allow_only", "all_on": "master_enable"}
        if value not in methods:
            raise VoiceError("未知总控模式")
        if bridge:
            if value == "all_on":
                _guard(bridge)
            getattr(bridge, methods[value])()
            if value == "standby" and all(enabled.values()):
                for c in ROLES:
                    bridge.set_bot_voice(_speaker(c), False)
        else:
            cfg["master"] = value
            for bot in cfg["bots"].values():
                bot["enabled"] = value == "all_on"
        return
    cid = _cid(data.get("cid"))
    bot = cfg["bots"][cid]
    if action == "reset_scenes":
        bot["scenes"] = SCENES.copy()
    elif action == "set_scene":
        if data.get("scene") not in SCENES:
            raise VoiceError("未知场景")
        bot["scenes"][data["scene"]] = _bool(data.get("enabled"))
    elif action in ("set_bot", "pet_control"):
        if action == "pet_control":
            if not cfg["allow_pet_autonomy"] or not _can_chat(cfg) or mode == "locked":
                raise VoiceError("自主语音未开放")
            data = {"enabled": data.get("enabled")}
        if "emotion" in data:
            if data["emotion"] not in EMOTIONS:
                raise VoiceError("未知情绪")
            bot["emotion"] = data["emotion"]
        if "speed" in data:
            speed = data["speed"]
            if type(speed) not in (float, int) or not .7 <= speed <= 1.4:
                raise VoiceError("语速范围为 0.7–1.4")
            bot["speed"] = speed
        for k in ("ref_audio_path", "prompt_text", "prompt_lang", "text_lang", "voice", "edge_voice"):
            if k in data:
                bot[k] = _string(data[k])
        if "enabled" in data:
            on = _bool(data["enabled"])
            if on and mode == "locked":
                raise VoiceError("请先解除静音锁")
            if bridge:
                if on:
                    _guard(bridge)
                if not bridge.set_bot_voice(_speaker(cid), on)[0]:
                    raise VoiceError("角色开麦失败，请检查显存和模型")
            else:
                bot["enabled"] = on
                enabled[cid] = on
                if mode != "locked":
                    cfg["master"] = "all_on" if all(enabled.values()) else "standby"
    else:
        raise VoiceError("未知语音操作")


def handle_action(engine, data):
    if not isinstance(data, dict):
        raise VoiceError("需要 JSON 对象")
    action = data.get("action")
    if action == "probe":
        return probe_runtime(engine)
    if action == "test_backend":
        # Never report fallback success as connectivity to the selected provider.
        cid = _cid(data.get("cid", "hajimi"))
        if not _queue.acquire(timeout=35):
            raise VoiceError("语音排队超时")
        try:
            cfg = _load(engine)
            _permit(cfg, cid, "preview")
            _audio_info(_render(cfg, cfg["backend"], cid, "你好", "neutral"))
            return dict(backend_used=cfg["backend"])
        except VoiceError:
            raise
        except Exception:
            raise VoiceError("连通检测失败，请检查配置") from None
        finally:
            _queue.release()
    if action == "preview":
        cid = _cid(data.get("cid"))
        return synthesize(engine, cid, data.get("text"), emotion=data.get("emotion", _load(engine)["bots"][cid]["emotion"]))
    if action in ("chat", "pet_speak"):
        if action == "pet_speak" and not tools_enabled(engine):
            raise VoiceError("自主语音未开放")
        if data.get("scene") not in ("real_chat", "real_qq"):
            raise VoiceError("未知聊天场景")
        return speak_for_scene(engine, data.get("cid"), data.get("text"), scene=data["scene"])
    with _state_lock:
        if action == "delete_clip":
            delete_clip(engine, data.get("id", data.get("clip_id")))
        elif action == "clear_history":
            clear_history(engine)
        else:
            cfg = _load(engine)
            _change(cfg, action, data)
            engine.storage.set_setting(KEY, cfg)
        return get_state(engine)

