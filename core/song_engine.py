"""Lightweight adapter for explicitly configured local ACE-Step and Applio."""
import json
import math
import re
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit, parse_qs
from urllib.request import Request, HTTPRedirectHandler, ProxyHandler, build_opener

try:
    from ..comfy_renderer.vram_guard import GlobalVramLock, query_nvidia_vram
except ImportError:
    from comfy_renderer.vram_guard import GlobalVramLock, query_nvidia_vram

MAX_AUDIO_BYTES = 50 * 1024 * 1024
AUDIO_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav",
               ".flac": "audio/flac", ".ogg": "audio/ogg"}


@dataclass
class SongEngineConfig:
    acestep_url: str = ""
    acestep_model: str = "acestep-v15-turbo"
    timeout_sec: float = 240.0
    poll_interval_sec: float = 0.5
    min_free_vram_mb: int = 4500
    vram_lock_path: str | None = None
    applio_python: str = ""
    applio_dir: str = ""
    voice_models: dict | None = None


def parse_voice_models(raw):
    try:
        models = json.loads(raw or "{}")
    except (TypeError, ValueError, RecursionError):
        return {}
    return models if isinstance(models, dict) else {}


def validate_loopback_url(url):
    """Return a canonical loopback HTTP base URL, rejecting ambiguous inputs."""
    if not isinstance(url, str) or not re.fullmatch(
            r"http://(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?/?", url, re.I | re.ASCII):
        raise ValueError("Invalid local service URL")
    parts = urlsplit(url)
    port = parts.port
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Invalid service port")
    # Pin localhost to a literal loopback address, bypass system DNS and proxies.
    host = "[::1]" if parts.hostname == "::1" else "127.0.0.1"
    return "http://" + host + (f":{port}" if port is not None else "")


def _segment(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[\w .-]{1,180}", value)
            or value in (".", "..") or value.endswith((".", " "))
            or value.split(".")[0].rstrip().upper() in
            {"CON", "PRN", "AUX", "NUL", "CLOCK$", "CONIN$", "CONOUT$", *(f"COM{i}" for i in "0123456789¹²³"),
             *(f"LPT{i}" for i in "0123456789¹²³")}):
        raise ValueError("Invalid path segment")


def safe_song_audio_path(data_dir, cid, filename) -> Path:
    _segment(cid)
    _segment(filename)
    if Path(filename).suffix.lower() not in AUDIO_TYPES:
        raise ValueError("Unsupported audio suffix")
    base = Path(data_dir).resolve()
    target = base / "audio" / "songs" / cid / filename
    for node in (target, *target.parents):
        if node == base:
            break
        if node.is_symlink() or (hasattr(node, "is_junction") and node.is_junction()):
            raise ValueError("Audio path contains a link")
    if target.exists() and target.stat().st_nlink != 1:
        raise ValueError("Audio file must not be shared")
    resolved = target.resolve()
    if (not resolved.is_relative_to(base / "audio" / "songs" / cid)
            or not resolved.is_relative_to(base)):
        raise ValueError("Audio path escapes character sandbox")
    return resolved


def remove_song_files(data_dir, cid, filenames):
    """Only unlink validated filenames previously owned by this character."""
    for name in filenames:
        try:
            path = safe_song_audio_path(data_dir, cid, name)
            path.unlink(missing_ok=True)
            path.parent.rmdir()  # Only if empty.
        except (ValueError, OSError, RuntimeError):
            continue


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise ValueError("Local song service redirects are forbidden")


class _Cancelled(Exception):
    pass


def _unwrap(payload):
    if not isinstance(payload, dict):
        raise ValueError("Invalid service response")
    if payload.get("code", 200) != 200:
        raise ValueError("Song service rejected request")
    return payload.get("data", payload)


def _audio_reference(result):
    if isinstance(result, str):
        result = json.loads(result)
    if isinstance(result, list):
        if not result:
            raise ValueError("Missing song result")
        result = result[0]
    if not isinstance(result, dict):
        raise ValueError("Invalid song result")
    for key in ("file", "audio_path", "audio_url", "path", "url"):
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            return value
    raise ValueError("Missing audio reference")


def render_song(song, voice_model="", *, data_dir, cid, config, cancel_event=None,
                http_opener=None, subprocess_runner=None, lock_factory=None,
                vram_query_fn=None) -> dict:
    """Render through local services. Only a completed nonempty file is success."""
    created = []
    keep = None
    lock = None
    acquired = False
    deadline = None

    def check():
        if cancel_event is not None and cancel_event.is_set():
            raise _Cancelled()
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("Song render timed out")

    def remaining():
        check()
        return max(0.001, deadline - time.monotonic())

    try:
        check()
        if not config.acestep_url:
            return {"status": "provider_unconfigured"}
        base = validate_loopback_url(config.acestep_url)
        if (not math.isfinite(config.timeout_sec) or config.timeout_sec <= 0
                or not math.isfinite(config.poll_interval_sec) or config.poll_interval_sec <= 0):
            raise ValueError("Invalid render timing")
        deadline = time.monotonic() + config.timeout_sec
        # Validate before touching the filesystem or acquiring the shared lock.
        stage1 = safe_song_audio_path(data_dir, cid, uuid.uuid4().hex + ".wav")
        lock = (lock_factory or GlobalVramLock)(path=config.vram_lock_path, timeout_sec=0)
        try:
            lock.acquire()
            acquired = True
        except TimeoutError:
            return {"status": "vram_busy"}
        check()
        memory = None
        if vram_query_fn is not None:
            memory = vram_query_fn()
        else:
            try:
                memory = query_nvidia_vram()
            except RuntimeError:
                memory = None
        if memory is not None:
            if isinstance(memory, (list, tuple)):
                memory = memory[0]
            free_mb = getattr(memory, "free_mb", memory)
            utilization = getattr(memory, "utilization", 0)
            if free_mb < config.min_free_vram_mb or (isinstance(utilization, (int, float)) and utilization >= 75):
                return {"status": "vram_busy"}

        opener = http_opener or build_opener(ProxyHandler({}), _NoRedirect())
        open_request = getattr(opener, "open", opener)

        def request(path, payload=None, limit=1024 * 1024):
            check()
            body = None if payload is None else json.dumps(payload, allow_nan=False).encode("utf-8")
            req = Request(base + path, data=body,
                          headers={"Content-Type": "application/json"} if body is not None else {})
            with open_request(req, timeout=remaining()) as response:
                if getattr(response, "status", 200) != 200:
                    raise ValueError("Unexpected HTTP status")
                geturl = getattr(response, "geturl", None)
                if geturl and geturl() != req.full_url:
                    raise ValueError("Unexpected redirect")
                headers = getattr(response, "headers", {})
                length = headers.get("Content-Length")
                if length is not None and not 0 < int(length) <= limit:
                    raise ValueError("Invalid response length")
                if payload is None and headers.get("Content-Type", "").lower().startswith(("text/", "application/json")):
                    raise ValueError("Expected audio")
                read = getattr(response, "read1", response.read)
                chunks, size = [], 0
                while True:
                    check()
                    chunk = read(min(65536, limit + 1 - size))
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > limit:
                        raise ValueError("Song service response too large")
                    chunks.append(chunk)
            check()
            if length is not None and size != int(length):
                raise ValueError("Truncated song service response")
            content = b"".join(chunks)
            return content if payload is None else json.loads(content)

        lyrics = "\n".join(song["lines"])
        language = song.get("vocal_language") or ("zh" if re.search(r"[\u4e00-\u9fff]", lyrics) else "en")
        sung_lines = [line for line in song["lines"] if not (line.startswith("[") and line.endswith("]"))]
        raw_duration = song.get("audio_duration")
        duration = (float(raw_duration) if type(raw_duration) in (int, float) and 10 <= raw_duration <= 300
                    else float(max(30, min(120, len(sung_lines) * 5 + 15))))
        task = _unwrap(request("/release_task", {
            "prompt": (song.get("style") or "").strip() or song.get("title", ""),
            "lyrics": lyrics,
            "model": config.acestep_model, "vocal_language": language,
            "audio_duration": duration,
            "thinking": True, "inference_steps": 8, "batch_size": 1, "audio_format": "mp3",
        }))
        task_id = task.get("task_id") if isinstance(task, dict) else None
        if not isinstance(task_id, str) or not task_id:
            raise ValueError("Missing task id")
        while True:
            check()
            results = _unwrap(request("/query_result", {"task_id_list": json.dumps([task_id])}))
            if not isinstance(results, list) or not results or not isinstance(results[0], dict):
                raise ValueError("Invalid task status")
            result = results[0]
            if result.get("task_id", task_id) != task_id:
                raise ValueError("Mismatched song task")
            if type(result.get("status")) is not int or result["status"] not in (0, 1):
                raise ValueError("Song render failed")
            if result.get("status") == 1:
                reference = _audio_reference(result.get("result"))
                break
            interval = min(config.poll_interval_sec, remaining())
            if cancel_event is not None:
                cancel_event.wait(interval)
            else:
                time.sleep(interval)

        if "://" in reference or reference.startswith(("//", "/v1/audio?")):
            parsed = urlsplit(reference)
            origin = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
            if (origin and validate_loopback_url(origin) != base) or parsed.fragment:
                raise ValueError("Audio URL escapes local service")
            if parsed.path == "/v1/audio":
                paths = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, errors="strict")
                if set(paths) != {"path"} or len(paths["path"]) != 1:
                    raise ValueError("Invalid audio URL")
                reference = paths["path"][0]
            else:
                reference = parsed.path
        if (not reference or "://" in reference or reference.startswith(("//", "\\\\"))
                or ".." in reference.replace("\\", "/").split("/") or "\x00" in reference):
            raise ValueError("Invalid service audio path")
        extension = Path(reference).suffix.lower()
        if extension not in AUDIO_TYPES:
            raise ValueError("Unsupported generated audio format")
        stage1 = safe_song_audio_path(data_dir, cid, stage1.stem + extension)
        audio = request("/v1/audio?" + urlencode({"path": reference}), limit=MAX_AUDIO_BYTES)
        if not audio:
            raise ValueError("Empty audio")
        stage1.parent.mkdir(parents=True, exist_ok=True)
        temp = stage1.with_name(stage1.name + ".part")
        with temp.open("xb") as stream:
            created.append(temp)
            stream.write(audio)
        check()
        temp.replace(stage1)
        created.append(stage1)
        final = stage1
        model_name = config.acestep_model
        applied_voice = ""
        voice = (config.voice_models or {}).get(voice_model)
        if voice_model and voice is not None:
            if not isinstance(voice, dict):
                raise ValueError("Invalid voice configuration")
            python = Path(config.applio_python)
            core = Path(config.applio_dir) / "core.py"
            pth = Path(voice.get("pth_path", ""))
            if (not config.applio_python or not config.applio_dir
                    or not python.is_file() or not core.is_file()
                    or not pth.is_file() or pth.suffix.lower() != ".pth"):
                raise ValueError("Voice conversion is unconfigured")
            stage2 = safe_song_audio_path(data_dir, cid, uuid.uuid4().hex + ".wav")
            created.append(stage2)
            args = [str(python.resolve()), str(core.resolve()), "infer", "--pth-path", str(pth.resolve()),
                    "--index-path", str(voice.get("index_path", "")), "--input-path", str(stage1),
                    "--output-path", str(stage2), "--export-format", "WAV"]
            check()
            if subprocess_runner is not None:
                subprocess_runner(args, cwd=str(core.parent.resolve()), timeout=remaining(),
                                  check=True, shell=False)
            else:
                # Poll the child so cancellation terminates conversion and releases VRAM.
                proc = subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                        cwd=str(core.parent.resolve()), shell=False,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    while proc.poll() is None:
                        check()
                        try:
                            proc.wait(timeout=min(0.1, remaining()))
                        except subprocess.TimeoutExpired:
                            pass
                    if proc.returncode:
                        raise ValueError("Applio conversion failed")
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
            check()
            safe_song_audio_path(data_dir, cid, stage2.name)
            if not stage2.is_file() or not 0 < stage2.stat().st_size <= MAX_AUDIO_BYTES:
                raise ValueError("Invalid converted audio")
            final, model_name, applied_voice = stage2, config.acestep_model + "+applio", voice_model
        check()
        keep = final
        return {"status": "rendered", "audio_path": str(final), "audio_file": final.name,
                "model_name": model_name, "voice_model": applied_voice}
    except _Cancelled:
        return {"status": "cancelled"}
    except (TimeoutError, subprocess.TimeoutExpired):
        return {"status": "timeout"}
    except Exception:
        return {"status": "failed"}
    finally:
        for path in created:
            if path != keep:
                try:
                    # Recheck parents before cleanup if the converter changed them.
                    safe_song_audio_path(data_dir, cid, stage1.name)
                    path.unlink(missing_ok=True)
                except (ValueError, OSError, RuntimeError):
                    pass
        if acquired:
            lock.release()


def make_provider(data_dir, cid, config, **deps):
    def provider(song, voice_model=""):
        return render_song(song, voice_model, data_dir=data_dir, cid=cid, config=config, **deps)
    return provider
