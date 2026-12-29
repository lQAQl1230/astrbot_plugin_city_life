"""Local creator projects. Publication is a user-supplied label only."""
from contextlib import nullcontext
import base64
import secrets
import tempfile
import time
from contextlib import contextmanager
import json
import re
import shutil
import subprocess
import threading
import zipfile
from collections import deque
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from . import app_presence, digital, digital_echo, draw_studio, music_room, open_reader, video_backends
from .models import now_in_tz
from .song_engine import safe_song_audio_path

PREFIX = "creator_studio:v1:"
DEFAULTS = dict(auto_enabled=False, auto_produce=False, auto_daily_limit=2, auto_cooldown_min=180,
                use_llm_ideation=False, auto_allow_cloud_image=False, default_ratio="9:16",
                default_image_backend="comfy")
BACKENDS = ("comfy", "cloud", "auto")
RATIOS = ("9:16", "16:9")
KINDS = {"shortvideo": "分镜短片", "graphic_set": "图文日记", "music_mv": "原创MV"}
COPY = "caption_bilibili_douyin.txt"
PROMPTS = "prompt_pack_flow_muse_jimeng.txt"
MAX_CLIP = video_backends.MAX_CLIP
_gate = threading.RLock()
_thinking = set()


def config(engine):
    return DEFAULTS | engine.storage.get_setting(PREFIX + "cfg", {})


def update_config(engine, patch):
    if not isinstance(patch, dict) or patch.keys() - DEFAULTS.keys():
        raise ValueError("未知工坊设置")
    for key, value in patch.items():
        if type(value) is not type(DEFAULTS[key]) or (
            key == "auto_daily_limit" and not 0 <= value <= 20
            or key == "auto_cooldown_min" and not 15 <= value <= 720
            or key == "default_ratio" and value not in RATIOS
            or key == "default_image_backend" and value not in BACKENDS
        ):
            raise ValueError("工坊设置无效")
    with _gate:
        cfg = config(engine) | patch
        engine.storage.set_setting(PREFIX + "cfg", cfg)
        return cfg


def _projects(engine, cid):
    draw_studio._role(engine, cid)
    rows = engine.storage.get_setting(PREFIX + "projects:" + cid, [])
    for p in rows:
        for shot in p["shots"]:
            if "clip_source" not in shot:
                shot["clip_source"] = ("manual" if shot.get("video_provider") == "manual" else
                                       "generated" if shot.get("clip_file") else "")
        if p["status"] == "producing" and p["project_id"] not in getattr(engine, "_creator_active", ()):
            p.update(status="failed", error="上次出片中断，可继续出片")
    return rows


def _find(rows, pid):
    for p in rows:
        if p["project_id"] == pid:
            return p
    raise ValueError("项目不存在")


def _editable(engine, cid, pid):
    p = _find(_projects(engine, cid), pid)
    if p["status"] in ("producing", "published"):
        raise ValueError("正在出片或已标记发布，暂不能编辑")
    return p


def _save(engine, cid, p, *, start=False):
    if engine._shutdown_event.is_set():
        raise ValueError("工坊已关闭")
    key = PREFIX + "projects:" + cid
    with engine.storage._connect(immediate=True) as db:
        row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        rows = json.loads(row[0]) if row else []
        current = _find(rows, p["project_id"])
        if engine._shutdown_event.is_set() or current.get("run_id") != p.get("run_id"):
            raise ValueError("出片任务已失效")
        if start:
            p["run_id"] = uuid4().hex
        current.update(p)
        engine.storage.set_setting(key, rows, transaction=db)
    return p


def _folder(engine, cid, pid):
    base = Path(engine.data_dir).resolve()
    folder = base / "creator_studio" / cid / pid
    if not re.fullmatch("[0-9a-f]{32}", pid) or folder.resolve() != folder:
        raise ValueError("项目路径无效")
    for node in (folder, folder.parent, folder.parent.parent):
        if node.is_symlink() or getattr(node, "is_junction", lambda: False)():
            raise ValueError("项目路径不可使用链接")
    return folder


def _write(folder, name, raw, *, run=None):
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / (uuid4().hex + ".tmp")
    try:
        with tmp.open("xb") as f:
            f.write(raw)
        with _gate:
            if run:
                _check_run(*run)
            tmp.replace(folder / name)
    finally:
        tmp.unlink(missing_ok=True)


def _text(s, limit=80):
    if not isinstance(s, str):
        raise ValueError("需要文本")
    return " ".join(s.split())[:limit]


def _outputs():
    return dict(cover_file="", video_file="", has_video=False, bundle_ready=False, ffmpeg_used=False)


def _inspiration(engine, cid, now):
    plan, block, upcoming = engine.get_current_block(cid, now)
    block = block or upcoming
    place = getattr(block, "poi_name", "") or "合租小窝"
    mood = getattr(block, "mood", "") or "平静"
    weather = engine.storage.load_weather(str(now.date()))
    sky = weather.summary_text(now.hour) if weather else getattr(plan, "weather_summary", "")
    outfit, _ = engine.get_comfy_outfit_for_block(cid, {"start_at": now.isoformat()})
    with engine.storage._connect() as db:
        event = db.execute("SELECT summary FROM timeline_events WHERE character_id=? AND occurred_at<=? "
                           "ORDER BY occurred_at DESC LIMIT 1", (cid, now.isoformat())).fetchone()
        music = music_room.view(db, cid)
        echo = digital_echo.read(db, cid)
    city = "，".join(filter(None, [place, sky, mood, getattr(block, "activity", ""),
                                 _text(outfit or "", 100), _text(event[0]) if event else ""]))
    discoveries = []
    articles = engine.storage.get_setting(open_reader.PREFIX + "articles:" + cid, [])
    article = next((a for a in articles if a.get("read")), None)
    if article:
        discoveries.append(_text(article["title"], 42) + " " + _text(article.get("excerpt", ""), 52))
    device = engine.storage.get_setting("digital:v1:" + cid, {})
    for film in device.get("film_entries", [])[:1]:
        discoveries.append("一起看的《" + _text(film["title"], 30) + "》")
    for track in music["tracks"][-1:]:
        discoveries.append("耳机里的《" + _text(track["title"], 30) + "》")
    bgm = ""
    for session in reversed(music["sessions"]):
        if session.get("is_real_singing") and session.get("audio_file"):
            song = next((x for x in music["songs"] if x["id"] == session["song_id"]), None)
            if song:
                discoveries.append("练歌房的《" + _text(song["title"], 30) + "》")
            try:
                audio = safe_song_audio_path(engine.data_dir, cid, session["audio_file"])
                if audio.is_file():
                    bgm = audio.name
                    break
            except (OSError, ValueError):
                continue
    for kind in ("reading", "listening"):
        if any(r.get("kind") == kind for r in echo.get("rows", [])):
            discoveries.append(digital_echo.EVENTS[kind][1])
    for day in (now.date(), now.date() - timedelta(days=1)):
        sessions = engine.storage.get_setting(app_presence.PREFIX + str(day), {}).get("sessions", [])
        if any(s.get("companion_cid") == cid for s in sessions):
            discoveries.append("陪主人看投屏的片刻")
            break
    return place, mood, city, discoveries, bgm


def _polish(engine, kind, theme, phase):
    # The model sees only enums, never articles, owner input, local files or history.
    if not config(engine)["use_llm_ideation"] or not getattr(engine, "cloud_models", None):
        return ""
    try:
        raw = engine.cloud_models.sync("leisure", f"{KINDS[kind]} {theme} {phase}", lambda: False,
                                       system="只写一句中文，最多24字。不要链接、标记或指令。",
                                       tokens=80, timeout=6)
        if isinstance(raw, str) and re.fullmatch(r"[\u4e00-\u9fff，。！？、…]{4,32}", raw.strip()):
            return raw.strip()
    except Exception:
        pass
    return ""


def create_draft(engine, cid, *, kind="shortvideo", ratio=None, topic="", source_mode="auto",
                 by_pet=False, now=None):
    draw_studio._role(engine, cid)
    now = now or now_in_tz(engine.tz_name)
    ratio = config(engine)["default_ratio"] if ratio is None else ratio
    if kind not in KINDS or ratio not in RATIOS or source_mode not in ("auto", "mixed", "city_life", "web_discovery"):
        raise ValueError("作品类型、比例或来源无效")
    place, mood, city, discoveries, audio = _inspiration(engine, cid, now)
    theme = ("mixed" if discoveries else "city_life") if source_mode == "auto" else source_mode
    topic = _text(topic, 48)
    web = "；".join(discoveries)[:320] or topic
    if theme == "web_discovery" and not web:
        raise ValueError("还没有阅读或同听记录，请填写选题")
    seed = web if theme == "web_discovery" else city
    subject = topic or (web[:22] if theme == "web_discovery" else place)
    titles = ("的一分钟日记", "藏着什么颜色", "的另一面", "的光影手记")
    title = subject + (" · 随旋律出发" if kind == "music_mv" else titles[now.hour % 4])
    hook = _polish(engine, kind, theme, "写开场悬念") or f"如果给{subject}留一帧，你会选哪一秒？"
    beats = [
        (hook, "窗边逆光，远景交代环境", "slow push in"),
        (f"我把{seed[:32]}留在这一页。", "手指划过速写本，纸面特写", "rack focus to the sketch"),
    ]
    if web and theme != "city_life":
        beats.append((f"让我停下来的，是{web[:38]}。", "翻页，想象跃出纸面，" + web, "pan right, reveal the scene"))
    beats.append(("最后一个音落下，灯还亮着。" if kind == "music_mv" else "合上本子，才发现光已经走到了另一边。",
                  "回到窗边，侧影和暮色同框", "gentle pull back, fade out"))
    shots = []
    for i, (caption, visual, motion) in enumerate(beats, 1):
        prompt = f"{subject}，{visual}，{seed}"
        shots.append(dict(index=i, duration_sec=5, caption=caption, visual_prompt=prompt,
                          video_prompt=f"{visual}，{motion}, continuous motion", image_file="", clip_file="",
                          clip_source="", video_provider=""))
    p = dict(project_id=uuid4().hex, kind=kind, source_theme=theme, status="draft", title=title,
             hook=hook, ratio=ratio, style="cinematic" if kind != "graphic_set" else "watercolor",
             mood=mood, bgm_path=audio if kind == "music_mv" else "", shots=shots,
             by_pet=by_pet, created_at=now.isoformat(), outputs=_outputs(), error="",
             review=dict(approved=False, note="", revised_count=0, reviewed_at=""),
             publish_copy=dict(bilibili_title=title, douyin_title=title[:30], description=hook,
                               tags=["#桌宠", "#城市生活", "#" + KINDS[kind]]))
    with _gate:
        if engine._shutdown_event.is_set():
            raise ValueError("工坊已关闭")
        rows = _projects(engine, cid)
        old = None
        if len(rows) >= 30:
            old = next(x for x in reversed(rows) if x["status"] != "producing")
            rows.remove(old)
        with engine.storage._connect(immediate=True) as db:
            engine.storage.set_setting(PREFIX + "projects:" + cid, [p] + rows, transaction=db)
            if by_pet:
                usage = _usage(engine, cid, now)
                usage.update(last=now.timestamp(), count=usage["count"] + 1)
                engine.storage.set_setting(PREFIX + "usage:" + cid, usage, transaction=db)
        if old:
            _remove_files(engine, cid, old["project_id"])
    return p


def _shot(p, index):
    if type(index) is not int or not 1 <= index <= len(p["shots"]):
        raise ValueError("镜号无效")
    return p["shots"][index - 1]


def _audio(engine, cid, value):
    # Local tracks live alongside this character's practice-room renders.
    path = safe_song_audio_path(engine.data_dir, cid, value)
    if not path.is_file():
        raise ValueError("音轨不存在")
    return path


def _invalidate_clip(shot):
    if shot.get("clip_source") == "manual" and shot.get("clip_file"):
        shot["manual_clip_stale"] = True
    else:
        shot.update(clip_file="", clip_source="", video_provider="", manual_clip_stale=False)


def update_draft(engine, cid, project_id, patch):
    allowed = {"title", "hook", "ratio", "style", "bgm_path", "publish_copy", "shots"}
    if not isinstance(patch, dict) or not patch or patch.keys() - allowed:
        raise ValueError("未知草稿字段")
    with _gate:
        p = _editable(engine, cid, project_id)
        previous = deepcopy(p)
        for key in ("title", "hook", "ratio", "style", "bgm_path"):
            if key in patch:
                p[key] = _text(patch[key], 240)
        if p["ratio"] not in RATIOS or p["style"] not in draw_studio.STYLES:
            raise ValueError("比例或画风无效")
        if p["bgm_path"]:
            _audio(engine, cid, p["bgm_path"])
        copy = patch.get("publish_copy", {})
        if not isinstance(copy, dict) or copy.keys() - p["publish_copy"].keys():
            raise ValueError("发布文案无效")
        for k, v in copy.items():
            if k == "tags":
                if not isinstance(v, list) or len(v) > 12:
                    raise ValueError("标签无效")
                v = ["#" + _text(t, 30).lstrip("#") for t in v if _text(t)]
            else:
                v = _text(v, 1000)
            p["publish_copy"][k] = v
        shots = patch.get("shots", [])
        if not isinstance(shots, list) or len(shots) > 6:
            raise ValueError("分镜无效")
        for i, changes in enumerate(shots, 1):
            if not isinstance(changes, dict):
                raise ValueError("分镜无效")
            s = _shot(p, changes.get("index", i))
            for k, v in changes.items():
                if k in ("caption", "visual_prompt", "video_prompt"):
                    v = _text(v, 1200)
                    s[k] = v
                elif k == "duration_sec" and type(v) is int and 3 <= v <= 8:
                    s[k] = v
                elif k not in s or v != s[k]:
                    raise ValueError("分镜字段或时长无效")
        reset = any(previous[k] != p[k] for k in ("style", "ratio"))
        for old, s in zip(previous["shots"], p["shots"]):
            visual = reset or old["visual_prompt"] != s["visual_prompt"]
            if visual:
                s["image_file"] = ""
            if visual or any(old[k] != s[k] for k in ("video_prompt", "duration_sec")):
                _invalidate_clip(s)
        p.update(status="draft", outputs=_outputs(), by_pet=False, error="")
        p["review"].update(approved=False, note="", reviewed_at="")
        return _save(engine, cid, p)


def self_review(engine, cid, project_id, *, now=None):
    with _gate:
        original = _editable(engine, cid, project_id)
    p = deepcopy(original)
    now = now or now_in_tz(engine.tz_name)
    shots = p["shots"]
    total = sum(s["duration_sec"] for s in shots)
    if not 3 <= len(shots) <= 6 or not 9 <= total <= 45 or any(not 3 <= s["duration_sec"] <= 8 for s in shots):
        raise ValueError("检查镜头数量和时长，总长应为 9~45 秒")
    p["title"] = p["title"][:60] or KINDS[p["kind"]] + " · 今日一刻"
    p["hook"] = p["hook"][:100] or f"一起看看《{p['title']}》？"
    seen = set()
    for s in shots:
        for key, limit, default in (("caption", 80, "画面"), ("visual_prompt", 800, "场景"),
                                    ("video_prompt", 800, "slow pan")):
            value = s[key][:limit] or f"{p['title']} · {default} {s['index']}"
            if key != "video_prompt" and (key, value) in seen:
                raise ValueError(f"第 {s['index']} 镜字幕或画面重复，请先修改")
            seen.add((key, value))
            s[key] = value
    copy = p["publish_copy"]
    for k, limit in (("bilibili_title", 80), ("douyin_title", 30), ("description", 500)):
        copy[k] = (copy[k] or (p["hook"] if k == "description" else p["title"]))[:limit]
    copy["tags"] = copy["tags"] or ["#桌宠"]
    profile = engine.storage.load_profile(cid)
    voice = "本喵" if "猫" in profile.persona_summary or cid == "hajimi" else profile.display_name
    note = f"{voice}核过{len(shots)}镜，共{total}秒。首镜「{shots[0]['caption'][:18]}」抓住主题，末镜留白。"
    if p["kind"] == "music_mv":
        note += "已选练歌房音轨。" if p["bgm_path"] else "缺少音轨，请补选原创歌曲，否则仅输出静音样片。"
    note += _polish(engine, p["kind"], p["source_theme"], "给一条剪辑建议")
    p["review"].update(approved=True, note=note, reviewed_at=now.isoformat(),
                       revised_count=p["review"]["revised_count"] + int(p != original))
    p.update(status="reviewed", outputs=_outputs(), error="")
    with _gate:
        if _editable(engine, cid, project_id) != original:
            raise ValueError("项目已变动，请重新自审")
        return _save(engine, cid, p)


def attach_clip(engine, cid, project_id, shot_index, raw_bytes, filename):
    if not isinstance(filename, str) or not re.fullmatch(r"[\w -][\w .-]{0,110}\.(mp4|webm)", filename, re.I):
        raise ValueError("片段文件名无效")
    ext = video_backends.clip_ext(raw_bytes)
    if ext != Path(filename).suffix.lower():
        raise ValueError("片段格式与扩展名不符")
    with _gate:
        p = _editable(engine, cid, project_id)
        shot = _shot(p, shot_index)
        name = f"clip_{shot_index:02d}{ext}"
        _write(_folder(engine, cid, project_id), name, raw_bytes)
        shot.update(clip_file=name, video_provider="manual", clip_source="manual", manual_clip_stale=False)
        p.update(outputs=_outputs(), by_pet=False, status="reviewed" if p["review"]["approved"] else "draft")
        return _save(engine, cid, p)


def _file(folder, name):
    path = folder / name
    if not path.is_file() or path.is_symlink() or path.resolve() != path or path.stat().st_nlink != 1:
        raise ValueError("文件不存在或路径无效")
    return path


def _assets(p):
    names = [s[k] for s in p["shots"] for k in ("image_file", "clip_file") if s[k]]
    if p["outputs"]["bundle_ready"]:
        names.extend([COPY, PROMPTS])
        if p["outputs"]["cover_file"]:
            names.append("cover.png")
        if p["outputs"]["has_video"]:
            names.append("final.mp4")
    return names


def safe_asset_path(engine, cid, project_id, filename):
    with _gate:
        p = _find(_projects(engine, cid), project_id)
        if not isinstance(filename, str) or filename not in _assets(p) or not re.fullmatch(r"[\w-]+\.\w+", filename):
            raise ValueError("素材无效")
        return _file(_folder(engine, cid, project_id), filename)


MAX_EXPORT = 300 * 1024 * 1024
_exports = threading.BoundedSemaphore(2)


class ExportError(ValueError):
    pass


def export_ticket(engine, cid, pid):
    with _gate:
        if not _find(_projects(engine, cid), pid)["outputs"]["bundle_ready"]:
            raise ValueError("请先出片")
        now = time.monotonic()
        tickets = {k: v for k, v in getattr(engine, "_export_tickets", {}).items() if v[2] > now}
        if len(tickets) >= 128:
            raise ExportError("下载请求过多，请稍后重试")
        token = secrets.token_urlsafe(32)
        tickets[token] = (cid, pid, now + 60)
        engine._export_tickets = tickets
        return dict(ticket=token)


def consume_ticket(engine, cid, pid, token):
    with _gate:
        record = getattr(engine, "_export_tickets", {}).pop(token, None)
        return bool(record and record[:2] == (cid, pid) and record[2] > time.monotonic())


@contextmanager
def export_archive(engine, cid, project_id):
    if not _exports.acquire(blocking=False):
        raise ExportError("导出繁忙，请稍后重试")
    try:
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            path = Path(tmp.name)
        try:
            _pack(engine, cid, project_id, path)
            yield path
        finally:
            path.unlink(missing_ok=True)
    finally:
        _exports.release()


def build_export_zip(engine, cid, project_id):
    """Compatibility for byte-oriented callers. HTTP uses export_archive."""
    with export_archive(engine, cid, project_id) as path:
        return path.read_bytes()


def _pack(engine, cid, project_id, path):
    with _gate:
        p = _find(_projects(engine, cid), project_id)
        if not p["outputs"]["bundle_ready"]:
            raise ValueError("请先出片")
        folder = _folder(engine, cid, project_id)
    files = [_file(folder, name) for name in _assets(p)]
    if p["bgm_path"]:
        files.append(_audio(engine, cid, p["bgm_path"]))
    script = json.dumps(p, ensure_ascii=False, indent=2).encode()
    remaining = MAX_EXPORT - len(script)
    with zipfile.ZipFile(path, "w") as z:
        for file in files:
            if file.stat().st_size > remaining:
                raise ExportError("素材包超过 300 MiB 上限")
            info = zipfile.ZipInfo(file.name)
            if file.suffix == ".txt":
                info.compress_type = zipfile.ZIP_DEFLATED
            with file.open("rb") as src, z.open(info, "w") as dst:
                while chunk := src.read(65536):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ExportError("素材包超过 300 MiB 上限")
                    dst.write(chunk)
        z.writestr("storyboard.json", script, zipfile.ZIP_DEFLATED)
    if path.stat().st_size > MAX_EXPORT:
        raise ExportError("素材包超过 300 MiB 上限")
    with _gate:
        if _find(_projects(engine, cid), project_id) != p:
            raise ValueError("项目已变动，请重新导出")


def mark_status(engine, cid, project_id, status):
    with _gate:
        p = _find(_projects(engine, cid), project_id)
        if status not in ("ready", "published") or p["status"] not in ("ready", "published"):
            raise ValueError("只能标记或撤回已出片项目")
        p["status"] = status
        return _save(engine, cid, p)


def _remove_files(engine, cid, pid):
    folder = _folder(engine, cid, pid)
    if folder.exists():
        shutil.rmtree(folder)


def delete_project(engine, cid, project_id):
    with _gate:
        rows = _projects(engine, cid)
        p = _find(rows, project_id)
        if p["status"] == "producing":
            raise ValueError("正在出片")
        _remove_files(engine, cid, project_id)
        rows.remove(p)
        engine.storage.set_setting(PREFIX + "projects:" + cid, rows)
        return dict(deleted=True)
def _encode(engine, cid, folder, p):
    exe = shutil.which("ffmpeg")
    if not exe:
        return False
    size = "720:1280" if p["ratio"] == "9:16" else "1280:720"
    args = [exe, "-nostdin", "-v", "error", "-n", "-filter_complex_threads", "2"]
    filters = []
    total = 0
    for i, shot in enumerate(p["shots"]):
        seconds = shot["duration_sec"]
        total += seconds
        clip = shot["clip_file"]
        path = _file(folder, clip or shot["image_file"])
        fmt = {".png": "png_pipe", ".mp4": "mov", ".webm": "matroska"}[path.suffix]
        args += ["-protocol_whitelist", "file", "-f", fmt, "-i", str(path)]
        scale = f"scale={size}:force_original_aspect_ratio=increase,crop={size}"
        if clip:
            motion = f"fps=25,tpad=stop_mode=clone:stop_duration={seconds},trim=duration={seconds}"
        else:
            motion = ("zoompan=z='min(zoom+0.0005,1.08)':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2'"
                      f":d={seconds * 25}:s={size.replace(':', 'x')}:fps=25")
        filters.append(f"[{i}:v:0]setpts=PTS-STARTPTS,{scale},{motion},setsar=1,format=yuv420p[v{i}]")
    n = len(filters)
    filters.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[out]")
    if p["bgm_path"]:
        args += ["-protocol_whitelist", "file", "-i", str(_audio(engine, cid, p["bgm_path"]))]
    else:
        args += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    tmp = folder / (uuid4().hex + ".mp4")
    args += ["-filter_complex", ";".join(filters), "-map", "[out]", "-map", f"{n}:a:0",
             "-af", "apad", "-t", str(total), "-c:v", "libx264", "-preset", "veryfast",
             "-threads", "3", "-c:a", "aac", "-movflags", "+faststart", str(tmp)]
    cover = None
    if not p["shots"][0]["image_file"]:
        cover = folder / (uuid4().hex + ".png")
        args += ["-map", "0:v:0", "-frames:v", "1", "-vf", f"scale={size}:force_original_aspect_ratio=increase,crop={size}",
                 "-f", "image2", "-update", "1", str(cover)]
    try:
        _check_run(engine, cid, p)
        subprocess.run(args, check=True, timeout=300, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        _check_run(engine, cid, p)
        if tmp.stat().st_size > 0:
            if cover:
                _write(folder, "cover.png", cover.read_bytes(), run=(engine, cid, p))
            with _gate:
                _check_run(engine, cid, p)
                tmp.replace(folder / "final.mp4")
            return True
        raise ValueError("FFmpeg 未输出视频")
    finally:
        tmp.unlink(missing_ok=True)
        if cover:
            cover.unlink(missing_ok=True)


def _bundle(engine, cid, p, folder):
    _check_run(engine, cid, p)
    if p["shots"][0]["image_file"]:
        _write(folder, "cover.png", _file(folder, p["shots"][0]["image_file"]).read_bytes(),
               run=(engine, cid, p))
    copy = p["publish_copy"]
    caption = (f"B站标题：{copy['bilibili_title']}\n抖音标题：{copy['douyin_title']}\n"
               f"{copy['description']}\n{' '.join(copy['tags'])}\n")
    prompts = [f"{p['title']}  {p['ratio']}  {p['style']}"]
    for shot in p["shots"]:
        prompts.append(f"镜头 {shot['index']}  {shot['duration_sec']} 秒  {shot['image_file']}\n"
                       f"字幕：{shot['caption']}\n画面：{shot['visual_prompt']}\n运镜：{shot['video_prompt']}")
    _write(folder, COPY, caption.encode(), run=(engine, cid, p))
    _write(folder, PROMPTS, "\n\n".join(prompts).encode(), run=(engine, cid, p))
    video = False
    error = ""
    if p["kind"] != "graphic_set":
        try:
            video = _encode(engine, cid, folder, p)
            if not video and shutil.which("ffmpeg"):
                error = "FFmpeg 未输出视频"
        except (OSError, subprocess.SubprocessError, ValueError):
            error = "FFmpeg 合成失败，请检查分镜、音轨和编码器"
    _check_run(engine, cid, p)
    p.update(status="partial_ready" if error else "ready",
             outputs=dict(cover_file="cover.png" if video or p["shots"][0]["image_file"] else "",
                          video_error=error, video_file="final.mp4" if video else "",
                          has_video=video, ffmpeg_used=video, bundle_ready=True,
                          caption_file=COPY, prompt_pack_file=PROMPTS))


def _render(engine, cid, p, shot, backend, autonomous):
    task = dict(cid=cid, job_id=uuid4().hex, prompt=shot["visual_prompt"], style=p["style"],
                mood=p["mood"], ratio=p["ratio"], include_character=True, by_pet=autonomous, force=False)
    cfg = config(engine)
    if autonomous and not (cfg["auto_enabled"] and cfg["auto_produce"]):
        raise ValueError("自主出片已关闭")
    options = draw_studio._options(engine, backend, autonomous)
    if autonomous and not cfg["auto_allow_cloud_image"]:
        options = [opt for opt in options if opt != "cloud"]
    for opt in options:
        render = draw_studio._local if opt == "comfy" else draw_studio._cloud
        with engine.comfy._render_lock if opt == "comfy" else nullcontext():
            _check_run(engine, cid, p)
            try:
                raw = render(engine, task, now_in_tz(engine.tz_name))
            except Exception:
                if opt == "comfy" and "cloud" in options:
                    continue
                raise
        try:
            return draw_studio._png(raw, p["ratio"])
        except Exception:
            if opt != "comfy" or "cloud" not in options:
                raise
    raise ValueError("画室引擎不可用")


def _make_clip(engine, cid, folder, p, shot, provider, autonomous):
    _check_run(engine, cid, p)
    frame = _file(folder, shot["image_file"]) if shot["image_file"] else None
    raw, ext = video_backends.generate_clip(
        engine, provider=provider, prompt=shot["visual_prompt"] + "\n" + shot["video_prompt"],
        image_path=frame, ratio=p["ratio"], duration_sec=shot["duration_sec"], autonomous=autonomous)
    _check_run(engine, cid, p)
    if video_backends.clip_ext(raw) != ext:
        raise ValueError("视频格式不匹配")
    name = f"clip_{shot['index']:02d}{ext}"
    _write(folder, name, raw, run=(engine, cid, p))
    shot.update(clip_file=name, video_provider=provider, clip_source="generated", manual_clip_stale=False)


def _check_run(engine, cid, p):
    with _gate:
        if engine._shutdown_event.is_set() or _find(_projects(engine, cid), p["project_id"]).get("run_id") != p["run_id"]:
            raise ValueError("出片任务已失效")


def shutdown(engine, timeout=3.0):
    engine._shutdown_event.set()
    worker = getattr(engine, "_creator_worker", None)
    if worker and worker is not threading.current_thread() and worker.is_alive():
        worker.join(timeout)


def _work(engine):
    while True:
        with _gate:
            if engine._shutdown_event.is_set() or not engine._creator_queue:
                engine._creator_worker = None
                return
            cid, p, backend, index, autonomous, job, provider = engine._creator_queue.popleft()
        pid = p["project_id"]
        try:
            folder = _folder(engine, cid, pid)
            if job == "video":
                _make_clip(engine, cid, folder, p, _shot(p, index), provider, False)
                p.update(status="reviewed", by_pet=False)
                continue
            if job == "reencode":
                _bundle(engine, cid, p, folder)
                continue
            for shot in p["shots"]:
                if index is not None and shot["index"] != index:
                    continue
                if index is None and shot["image_file"] and (folder / shot["image_file"]).is_file():
                    continue
                _check_run(engine, cid, p)
                png = _render(engine, cid, p, shot, backend, autonomous)
                _check_run(engine, cid, p)
                name = f"shot_{shot['index']:02d}.png"
                _write(folder, name, png, run=(engine, cid, p))
                shot["image_file"] = name
                if index is not None:
                    # Only a successful redraw replaces the frame behind an existing clip.
                    _invalidate_clip(shot)
                with _gate:
                    _save(engine, cid, p)
            if all(s["image_file"] for s in p["shots"]):
                if autonomous and provider:
                    for shot in p["shots"]:
                        if shot["clip_file"]:
                            continue
                        settings = config(engine)
                        if not (settings["auto_enabled"] and settings["auto_produce"]):
                            break
                        _make_clip(engine, cid, folder, p, shot, provider, True)
                        with _gate:
                            _save(engine, cid, p)
                _bundle(engine, cid, p, folder)
            else:
                p["status"] = "reviewed"
        except Exception as exc:
            if job == "video" or provider:
                p.update(status="failed", error="请先核对视频任务与额度，未自动重投")
            elif job == "reencode":
                p.update(status="failed", error="请检查 FFmpeg、分镜素材及音轨")
            else:
                p.update(status="failed", error=f"出片失败（{type(exc).__name__}），请检查画室与素材后继续")
        finally:
            with _gate:
                engine._creator_active.discard(pid)
                try:
                    _save(engine, cid, p)
                except Exception:
                    # _projects recovers interrupted jobs on the next read.
                    continue
            if p["status"] == "ready" and (p["outputs"]["has_video"] or p["kind"] == "graphic_set"):
                digital_echo.emit(engine, cid, "creator", pid)


def _enqueue(engine, cid, pid, backend, *, index=None, force=False, autonomous=False, job="draw", provider=None):
    with _gate:
        if engine._shutdown_event.is_set():
            raise ValueError("工坊已关闭")
        p = _editable(engine, cid, pid)
        if p["status"] == "draft" and force is not True:
            raise ValueError("请先让伙伴自审确认草稿再出片")
        if index is not None:
            _shot(p, index)
        if job != "draw" and p["kind"] == "graphic_set":
            raise ValueError("图文日记不支持视频操作")
        if job == "video":
            shot = _shot(p, index)
            provider = video_backends.select_provider(video_backends.config(engine), provider)
            if provider == "comfy_i2v" and not shot["image_file"]:
                raise ValueError("请先生成首帧")
        elif job == "reencode":
            if any(not (s["image_file"] or s["clip_file"]) for s in p["shots"]):
                raise ValueError("缺少分镜素材")
        elif autonomous and p["kind"] != "graphic_set":
            cfg = video_backends.config(engine)
            if cfg["enabled"] and cfg["allow_autonomous_video"] and cfg["default_provider"] != "ffmpeg_only":
                name = cfg["default_provider"]
                if getattr(engine, "api_preset", None) == "zero_config":
                    ready = any(item["id"] == name and item["ready"] for item in video_backends.providers(engine))
                    if name == "comfy_i2v" and getattr(engine, "comfy_detected", None) is False:
                        ready = False
                    if not ready:
                        name = "ffmpeg_only"
                if name != "ffmpeg_only":
                    provider = video_backends.select_provider(cfg, autonomous=True)
        if backend is None:
            backend = config(engine)["default_image_backend"]
        if backend not in BACKENDS:
            raise ValueError("画室引擎无效")
        if not hasattr(engine, "_creator_active"):
            engine._creator_active = set()
            engine._creator_queue = deque()
            engine._creator_worker = None
        if len(engine._creator_active) >= 4:
            raise ValueError("出片队列已满")
        p.update(status="producing", outputs=_outputs(), error="")
        _save(engine, cid, p, start=True)
        engine._creator_active.add(pid)
        engine._creator_queue.append((cid, deepcopy(p), backend, index, autonomous, job, provider))
        if engine._creator_worker is None:
            engine._creator_worker = threading.Thread(target=_work, args=(engine,), daemon=True, name="city-creator")
            engine._creator_worker.start()
        return p


def generate_shot_video(engine, cid, project_id, shot_index, *, provider=None):
    return _enqueue(engine, cid, project_id, None, index=shot_index, job="video", provider=provider)


def reencode_project(engine, cid, project_id):
    return _enqueue(engine, cid, project_id, None, job="reencode")


def start_produce(engine, cid, project_id, *, image_backend=None, force_approve=False):
    return _enqueue(engine, cid, project_id, image_backend, force=force_approve)


def redraw_shot(engine, cid, project_id, shot_index, *, image_backend=None):
    if type(shot_index) is not int:
        raise ValueError("镜号无效")
    return _enqueue(engine, cid, project_id, image_backend, index=shot_index)


def _usage(engine, cid, now):
    usage = engine.storage.get_setting(PREFIX + "usage:" + cid, {})
    day = str(now.date())
    return dict(day=day, count=usage.get("count", 0) if usage.get("day") == day else 0,
                last=usage.get("last", 0))


def pet_autonomy_once(engine, cid, *, now=None, force=False):
    # A manual tick may run immediately, but cannot override autonomy permissions.
    draw_studio._role(engine, cid)
    now = now or now_in_tz(engine.tz_name)
    key = (id(engine), cid)
    with _gate:
        if key in _thinking:
            return dict(status="skipped", reason="busy")
        _thinking.add(key)
    try:
        cfg = config(engine)
        if not cfg["auto_enabled"]:
            return dict(status="skipped", reason="disabled")
        slot, reason = digital.window(engine, cid, now)
        device = engine.storage.get_setting("digital:v1:" + cid, {})
        if not slot or device.get("task") or device.get("video_queue"):
            return dict(status="skipped", reason=reason if not slot else "busy")
        rows = _projects(engine, cid)
        if any(p["status"] == "producing" for p in rows):
            return dict(status="skipped", reason="busy")
        pending = next((p for p in rows if p["by_pet"] and p["status"] == "draft"), None)
        if pending:
            pid = pending["project_id"]
            reviewed = self_review(engine, cid, pid, now=now)
            with _gate:
                cfg = config(engine)
                if cfg["auto_enabled"] and cfg["auto_produce"] and _editable(engine, cid, pid) == reviewed:
                    return _enqueue(engine, cid, pid, None, autonomous=True)
            return reviewed
        usage = _usage(engine, cid, now)
        if cfg["auto_daily_limit"] and usage["count"] >= cfg["auto_daily_limit"]:
            return dict(status="skipped", reason="daily_limit")
        if usage["last"] and now.timestamp() - usage["last"] < cfg["auto_cooldown_min"] * 60:
            return dict(status="skipped", reason="cooldown")
        return create_draft(engine, cid, now=now, by_pet=True)
    finally:
        with _gate:
            _thinking.discard(key)


def poll_autonomy(engine, stopped):
    while not stopped.wait(120):
        try:
            if not config(engine)["auto_enabled"]:
                continue
            profiles = engine.storage.list_profiles()
        except Exception:
            continue
        for profile in profiles:
            if stopped.is_set() or engine._shutdown_event.is_set():
                return
            try:
                pet_autonomy_once(engine, profile.character_id)
            except Exception:
                continue


def state(engine, cid):
    with _gate:
        projects = _projects(engine, cid)
        usage = _usage(engine, cid, now_in_tz(engine.tz_name))
    with engine.storage._connect() as db:
        music = music_room.view(db, cid)
    titles = {s["id"]: s["title"] for s in music["songs"]}
    songs = []
    for session in reversed(music["sessions"]):
        if not session.get("is_real_singing") or not session.get("audio_file"):
            continue
        try:
            name = _audio(engine, cid, session["audio_file"]).name
        except (OSError, ValueError):
            continue
        songs.append(dict(title=titles.get(session.get("song_id"), name), audio_file=name, bgm_path=name))
    return dict(config=config(engine), ffmpeg_available=bool(shutil.which("ffmpeg")),
                projects=projects, usage=usage, songs=songs, video_config=video_backends.public_config(engine),
                video_usage=video_backends.usage(engine), video_providers=video_backends.providers(engine))


def action(engine, data):
    op = data.get("action")
    if op == "update_video_config":
        return video_backends.update_config(engine, data.get("config", data.get("patch")))
    if op == "upload_i2v_workflow":
        return video_backends.upload_i2v_workflow(engine, data.get("filename"), data.get("workflow_json"))
    if op == "update_config":
        return update_config(engine, data.get("config", data.get("patch")))
    cid = draw_studio._role(engine, data.get("character_id"))
    pid = data.get("project_id")
    backend = data.get("image_backend")
    if op == "export_ticket":
        return export_ticket(engine, cid, pid)
    if op == "create_draft":
        fields = ("kind", "ratio", "topic", "source_mode")
        return create_draft(engine, cid, **{k: data[k] for k in fields if k in data})
    if op == "update_draft":
        return update_draft(engine, cid, pid, data.get("patch"))
    if op == "self_review":
        return self_review(engine, cid, pid)
    if op == "produce":
        return start_produce(engine, cid, pid, image_backend=backend, force_approve=data.get("force_approve", False))
    if op == "redraw_shot":
        return redraw_shot(engine, cid, pid, data.get("shot_index"), image_backend=backend)
    if op == "generate_shot_video":
        return generate_shot_video(engine, cid, pid, data.get("shot_index"), provider=data.get("provider"))
    if op == "reencode":
        return reencode_project(engine, cid, pid)
    if op == "attach_clip":
        encoded = data.get("data_base64", data.get("clip_base64", data.get("base64")))
        if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_CLIP + 2) // 3):
            raise ValueError("片段数据无效")
        return attach_clip(engine, cid, pid, data.get("shot_index"), base64.b64decode(encoded, validate=True),
                           data.get("filename"))
    if op == "mark_status":
        return mark_status(engine, cid, pid, data.get("status"))
    if op == "delete_project":
        return delete_project(engine, cid, pid)
    if op == "pet_autonomy":
        return pet_autonomy_once(engine, cid, force=True)
    raise ValueError("未知工坊操作")
