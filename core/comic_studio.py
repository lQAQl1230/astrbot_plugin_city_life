"""Stage 2+3: Four-Panel Memory Comic Studio (verified events -> 4-panel storyboard -> dual-backend render -> Pillow 2x2/1x4 export & sharing)."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .image_backends import CloudOpenAIImageBackend, ImageGenRequest
from .image_composition import CLOUD_CHARACTER_APPEARANCE, build_cloud_natural_prompt
from .image_quota import ImageQuotaLedger, resolve_quota_limit

_COMIC_LOCK = threading.RLock()
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{6,}|Bearer\s+\S+)", re.IGNORECASE)
_FONT_CANDIDATES = (
    *(str(Path(os.environ["SystemRoot"]) / "Fonts" / font)
      for font in ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "NotoSansSC-VF.ttf")
      if os.environ.get("SystemRoot")),
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)


def _safe_id(raw: str) -> str:
    val = str(raw or "").strip()
    if not _ID_RE.match(val):
        raise ValueError("标识格式无效")
    return val


def _validate_character(engine, character_id: str) -> str:
    cid = _safe_id(character_id)
    known: set[str] = set()
    profiles = getattr(engine, "profiles", None)
    if isinstance(profiles, dict):
        known.update(str(k) for k in profiles.keys())
    list_fn = getattr(engine, "list_characters", None)
    if callable(list_fn):
        for c in (list_fn() or []):
            if isinstance(c, dict) and c.get("character_id"):
                known.add(str(c["character_id"]))
    if not known:
        known = {"hajimi", "dafeiyu", "gpt", "mang"}
    if cid not in known:
        raise ValueError("未知角色标识")
    return cid


def _sanitize_error(msg: Any, secret: str = "") -> str:
    text = str(msg or "渲染失败").strip()
    if secret:
        text = text.replace(secret, "[REDACTED]")
    text = _SECRET_RE.sub("[REDACTED]", text)
    return text[:200]


def _comics_root(engine) -> Path:
    return Path(engine.data_dir) / "comics"


def _store_path(engine, character_id: str) -> Path:
    return _comics_root(engine) / _safe_id(character_id) / "comics.json"


def _load_comics(engine, character_id: str) -> list[dict[str, Any]]:
    p = _store_path(engine, character_id)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError("漫画存档 JSON 损坏，已中止操作以保护原文件") from exc
    if not isinstance(raw, list):
        raise RuntimeError("漫画存档格式异常，已中止操作以保护原文件")
    return raw


def _save_comics(engine, character_id: str, rows: list[dict[str, Any]]) -> None:
    p = _store_path(engine, character_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(rows[-80:], ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def list_candidate_events(engine, character_id: str, limit: int = 12) -> list[dict[str, Any]]:
    """Collect real, already-occurred high-signal events for comic creation (never fabricated)."""
    cid = _validate_character(engine, character_id)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    now_dt = engine._career_now(None).replace(tzinfo=None)
    today = now_dt.date().isoformat()

    # 1. Today's occurred plan blocks (completed / active / modified, or start_at <= now)
    plan = engine.storage.load_plan(cid, today)
    if plan and getattr(plan, "blocks", None):
        for blk in reversed(plan.blocks):
            st = str(getattr(blk, "status", "") or "")
            if st == "cancelled":
                continue
            started = st in ("completed", "active", "modified")
            if not started:
                try:
                    blk_start = datetime.fromisoformat(str(getattr(blk, "start_at", ""))).replace(tzinfo=None)
                    started = blk_start <= now_dt
                except Exception:
                    started = False
            if not started:
                continue
            act = str(getattr(blk, "activity", "") or "").strip()
            if not act or any(k in act for k in ("睡觉", "熟睡", "入睡")):
                continue
            eid = f"blk:{plan.date}:{blk.block_id}"
            if eid in seen:
                continue
            seen.add(eid)
            out.append({
                "event_id": eid,
                "date": plan.date,
                "title": f"{blk.poi_name} · {act[:14]}",
                "summary": f"在{blk.poi_name}：{act}",
                "poi_name": str(blk.poi_name or ""),
                "scene_hint_en": str(getattr(blk, "scene_hint_en", "") or ""),
                "mood": str(getattr(blk, "mood", "") or "开心"),
                "is_indoor": bool(getattr(blk, "is_indoor", False)),
                "is_meetup": bool(getattr(blk, "meetup_id", "")),
                "source": "plan_block",
            })

    # 2. Recent character memories (location / relation / mood)
    try:
        mems = engine.memory.retrieve_memories(cid, poi_id="", limit_per_category=4)
        for cat in ("relation", "mood", "location"):
            for m in mems.get(cat) or []:
                summary = str(m.get("summary") or "").strip()
                if not summary:
                    continue
                eid = f"mem:{m.get('id') or uuid.uuid4().hex[:8]}"
                if eid in seen:
                    continue
                seen.add(eid)
                out.append({
                    "event_id": eid,
                    "date": str(m.get("date") or m.get("created_at") or today)[:10],
                    "title": summary[:16],
                    "summary": summary,
                    "poi_name": str(m.get("poi_name") or "城市一角"),
                    "scene_hint_en": "",
                    "mood": "开心" if cat == "relation" else "平静",
                    "is_indoor": False,
                    "is_meetup": cat == "relation",
                    "source": f"memory:{cat}",
                })
    except Exception:
        pass
    return out[:max(1, int(limit))]


_COMIC_STYLE_PRESETS: dict[str, dict[str, Any]] = {
    "cel": {
        "label": "明亮赛璐璐四格",
        "lora": "style_明亮赛璐璐_Anima.safetensors",
        "strength_model": 0.55,
        "strength_clip": 0.45,
        "tags": "cel shading, crisp clean anime lineart, vibrant clear colors",
    },
    "ba": {
        "label": "蔚蓝档案四格",
        "lora": "蔚蓝档案画风_Anima.safetensors",
        "strength_model": 0.6,
        "strength_clip": 0.5,
        "tags": "clean bright anime illustration, soft pastel cel shading, crisp lineart",
    },
    "anime": {
        "label": "标准日漫四格",
        "lora": "正常动漫_Anima.safetensors",
        "strength_model": 0.55,
        "strength_clip": 0.45,
        "tags": "anime screenshot style, clean lineart, expressive face",
    },
    "chibi": {
        "label": "Q版萌系四格",
        "lora": "q版小人anima.safetensors",
        "strength_model": 0.65,
        "strength_clip": 0.55,
        "tags": "chibi, cute super-deformed anime style, expressive big eyes, clean cel shading",
    },
}

_CHAR_META = {
    "hajimi": ("哈基米", "活泼元气、爱吐槽的蓝紫渐变发猫耳少女", "white oversized t-shirt, pleated skirt"),
    "dafeiyu": ("澜", "温柔淡定、偶尔毒舌的蓝发细框眼镜少女", "light blue cardigan, white blouse, navy skirt"),
    "gpt": ("龙娘", "优雅带点小骄傲的白紫长发龙角少女", "white dress, lavender shawl"),
    "mang": ("芒", "安静文艺、暖橙长发的温柔少女", "cream knit dress, brown ribbon"),
}

_FORBIDDEN_POS_RE = re.compile(
    r"\b(4-?koma|comic|manga|panels?|split[\s_-]?screen|multiple views|no text|no speech bubbles?|no letters|no watermark)\b",
    re.IGNORECASE,
)

_COMIC_NEGATIVE_EXTRA = (
    ", 4koma, comic, manga, manga panels, split screen, multiple views, multiple panels, "
    "collage, border, white border, black border, frame, speech bubble, text, letters, "
    "dialogue, comic caption, logo, watermark, 2girls, multiple girls, duplicate"
)


_PANEL_FRAMING_HINTS = (
    "character slightly on left side, headroom above head, clean open space on right",
    "character slightly on right side, headroom above head, clean open space on left",
    "character slightly on lower left, headroom above head, dramatic open background on upper right",
    "character slightly on lower right, generous headroom above head, clean bright background on upper left",
)

def _clean_panel_tags(raw: str) -> str:
    cleaned = _FORBIDDEN_POS_RE.sub("", str(raw or ""))
    parts = [p.strip(" ,.;") for p in cleaned.split(",") if p.strip(" ,.;")]
    return ", ".join(parts)


def _short_clean_title(title: str, poi_name: str, summary: str) -> str:
    t = str(title or "").strip()
    if t and len(t) <= 16 and "·" not in t:
        return t
    text = f"{poi_name} {summary}"
    if any(k in text for k in ("剪辑", "上班", "办公", "写代码", "工作")):
        return "打工人的摸鱼防困记"
    if any(k in text for k in ("奶茶", "咖啡", "甜品", "猫咖", "饮品")):
        return "下午茶的小小插曲"
    if any(k in text for k in ("公园", "散步", "湖边", "晚霞", "逛街")):
        return "今日漫步小剧场"
    if any(k in text for k in ("游戏", "电脑", "追番", "电影", "看剧")):
        return "宅家快乐时光"
    place = re.sub(r"[（(].*?[）)]", "", str(poi_name or "")).strip()[:8] or "城市"
    return f"{place}今日小剧场"


def _default_panels(summary: str, poi_name: str, scene_hint: str, mood: str) -> list[dict[str, Any]]:
    place = re.sub(r"[（(].*?[）)]", "", str(poi_name or "城市一角")).strip()[:8] or "城市一角"
    text = f"{poi_name} {summary}"
    base_en = _clean_panel_tags(scene_hint or "cozy modern room, soft natural daylight")

    if any(k in text for k in ("剪辑", "上班", "办公", "写代码", "工作")):
        beats_data = [
            ("起", "wide_shot", "eye_level", f"今天在{place}开工，干劲满满！",
             f"{base_en}, wide shot, sitting in office chair, energetic bright smile, raising one hand cheerfully, morning sunlight through window"),
            ("承", "medium_shot", "three_quarter", "这段时间轴怎么越剪越长呀…",
             f"{base_en}, medium shot, three-quarter view, leaning forward toward monitor, hands on keyboard, focused serious eyes, iced coffee on desk"),
            ("转", "close_up", "slight_low_angle", "糟了！刚才忘记按保存啦？！",
             f"{base_en}, close-up portrait, shocked panicked expression, wide eyes, sweatdrop, both hands on cheeks, dramatic lighting"),
            ("合", "medium_shot", "eye_level", "还好有自动保存，松了一大口气~",
             f"{base_en}, upper body, relieved happy smile, leaning back stretching arms up, warm golden afternoon light"),
        ]
    elif any(k in text for k in ("奶茶", "咖啡", "甜品", "猫咖", "饮品")):
        beats_data = [
            ("起", "wide_shot", "eye_level", f"终于打卡{place}，先点杯最爱的！",
             f"{base_en}, wide shot, cozy cafe interior, cheerful smile, looking at menu, warm ambient daylight"),
            ("承", "medium_shot", "three_quarter", "哇这杯颜值好高，先拍一张~",
             f"{base_en}, medium shot, holding iced drink cup with both hands, sparkling happy eyes, tabletop perspective"),
            ("转", "close_up", "slight_low_angle", "哎呀冰块太冰啦，冻到牙齿了！",
             f"{base_en}, close-up face, cute surprised flustered expression, blushing, puffy cheeks, holding straw"),
            ("合", "medium_shot", "eye_level", f"慢悠悠喝完，此刻心情{mood or '超开心'}~",
             f"{base_en}, upper body, gentle relaxed smile, resting chin on hand near sunlit window, warm cozy bokeh"),
        ]
    else:
        beats_data = [
            ("起", "wide_shot", "eye_level", f"出门来到{place}，今天天气正好！",
             f"{base_en}, wide shot, walking cheerfully, lively happy smile, looking around curiously, bright daylight"),
            ("承", "medium_shot", "three_quarter", "咦？前面那个角落看起来很有趣~",
             f"{base_en}, medium shot, three-quarter view, pointing forward excitedly, sparkling eyes, dynamic candid pose"),
            ("转", "close_up", "slight_low_angle", "哇塞，居然遇上这么可爱的小惊喜！",
             f"{base_en}, close-up portrait, delighted surprised expression, wide sparkling eyes, hands near chin, glowing highlights"),
            ("合", "medium_shot", "eye_level", f"把今天收进回忆里，心情{mood or '超棒'}！",
             f"{base_en}, upper body, warm satisfied smile, peace sign, golden hour rim lighting"),
        ]

    panels: list[dict[str, Any]] = []
    for idx, (beat, shot, angle, caption, prompt_en) in enumerate(beats_data):
        panels.append({
            "panel_index": idx,
            "beat": beat,
            "caption": caption[:32],
            "visual_prompt_en": _clean_panel_tags(prompt_en),
            "shot": shot,
            "angle": angle,
            "status": "pending",
            "image_file": "",
            "backend": "",
            "error": "",
        })
    return panels


async def generate_storyboard_with_llm(
    cid: str,
    title: str,
    summary: str,
    poi_name: str,
    scene_hint: str,
    mood: str,
    outfit_tags: str,
    llm_fn: Any,
) -> dict[str, Any] | None:
    if not callable(llm_fn):
        return None
    import asyncio, inspect
    from .planner import extract_json_block
    cname, persona, _ = _CHAR_META.get(cid, (cid, "可爱的二次元桌宠", ""))
    prompt = (
        f"你是四格漫画编剧兼分镜师。请把下面真实发生的一件日常小事，改编成一篇生动可爱、有反差或笑点的「起/承/转/合」四格漫画分镜。\n"
        f"角色：{cname}（人设：{persona}）\n"
        f"地点：{poi_name}\n"
        f"事件：{summary}\n"
        f"心情：{mood}\n"
        f"固定服装（4格保持一致）：{outfit_tags}\n"
        f"场景参考（英文）：{scene_hint or 'cozy daily city scene'}\n\n"
        "严格输出一个 JSON 对象，不要附加任何解释或 Markdown 之外的文字：\n"
        "{\n"
        '  "title": "6到14字的有趣中文漫画标题（不要照抄完整地址）",\n'
        '  "panels": [\n'
        '    {"beat": "起", "caption": "22字以内生动口语台词/内心OS", "visual_prompt_en": "Danbooru英文标签：景别(wide shot)+具体动作姿态+开心表情+具体场景道具"},\n'
        '    {"beat": "承", "caption": "22字以内推进动作或小插曲", "visual_prompt_en": "Danbooru英文标签：景别(medium shot)+具体互动动作+专注或好奇表情+道具"},\n'
        '    {"beat": "转", "caption": "22字以内搞笑反转/意外细节", "visual_prompt_en": "Danbooru英文标签：景别(close-up portrait)+夸张可爱反应(如surprised/blushing/sweatdrop/pouting)+手部动作"},\n'
        '    {"beat": "合", "caption": "22字以内温暖或搞笑收尾", "visual_prompt_en": "Danbooru英文标签：景别(upper body)+轻松笑脸/伸懒腰/比耶等收尾动作+温暖光线"}\n'
        "  ]\n"
        "}\n"
        "注意：visual_prompt_en 绝对禁止出现 4koma、comic、manga、panel、split screen、no text、speech bubble 等词，每格只描述单个完整画面！"
    )
    try:
        if inspect.iscoroutinefunction(llm_fn):
            raw = await asyncio.wait_for(llm_fn(prompt), timeout=25)
        else:
            res = await asyncio.wait_for(asyncio.to_thread(llm_fn, prompt), timeout=25)
            raw = await res if inspect.isawaitable(res) else res
        if not isinstance(raw, str) or not raw.strip():
            return None
        parsed = extract_json_block(raw)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("panels"), list) or len(parsed["panels"]) < 4:
            return None
        beats = ("起", "承", "转", "合")
        shots = ("wide_shot", "medium_shot", "close_up", "medium_shot")
        angles = ("eye_level", "three_quarter", "slight_low_angle", "eye_level")
        out_panels: list[dict[str, Any]] = []
        for idx in range(4):
            item = parsed["panels"][idx] if isinstance(parsed["panels"][idx], dict) else {}
            cap = str(item.get("caption") or "").strip()[:32]
            vis = _clean_panel_tags(str(item.get("visual_prompt_en") or ""))
            if not cap or not vis:
                return None
            out_panels.append({
                "panel_index": idx,
                "beat": beats[idx],
                "caption": cap,
                "visual_prompt_en": vis[:340],
                "shot": shots[idx],
                "angle": angles[idx],
                "status": "pending",
                "image_file": "",
                "backend": "",
                "error": "",
            })
        clean_title = str(parsed.get("title") or "").strip()[:24]
        return {"title": clean_title or _short_clean_title(title, poi_name, summary), "panels": out_panels}
    except Exception:
        return None


def list_comics(engine, character_id: str) -> list[dict[str, Any]]:
    cid = _validate_character(engine, character_id)
    with _COMIC_LOCK:
        rows = _load_comics(engine, cid)
    return list(reversed(rows))


def get_comic(engine, character_id: str, comic_id: str) -> dict[str, Any] | None:
    cid = _validate_character(engine, character_id)
    target = _safe_id(comic_id)
    with _COMIC_LOCK:
        for row in _load_comics(engine, cid):
            if row.get("comic_id") == target:
                return dict(row)
    return None


def create_draft(
    engine,
    character_id: str,
    *,
    event_id: str = "",
    title: str = "",
    summary: str = "",
    layout: str = "2x2",
    mode: str = "four_panel",
    backend: str = "",
    comic_style: str = "cel",
    bubble_mode: str = "outside",
) -> dict[str, Any]:
    cid = _validate_character(engine, character_id)
    candidates = list_candidate_events(engine, cid, limit=30)
    ev_req = str(event_id or "").strip()
    picked = next((c for c in candidates if c["event_id"] == ev_req), None) if ev_req else (candidates[0] if candidates and not summary.strip() else None)
    if ev_req and picked is None:
        raise ValueError("未找到对应的真实已发生事件，请刷新事件列表后重试")
    if picked is None and not summary.strip():
        raise ValueError("当前暂无可绘制的真实事件，请先完成今日行程或填写事件摘要")

    ev_summary = (summary or (picked["summary"] if picked else "")).strip()[:200]
    poi_name = str((picked or {}).get("poi_name") or "城市一角")
    ev_title = (title.strip()[:40] if title.strip() else _short_clean_title(picked["title"] if picked else "", poi_name, ev_summary))
    scene_hint = str((picked or {}).get("scene_hint_en") or "")
    mood = str((picked or {}).get("mood") or "开心")
    ev_date = str((picked or {}).get("date") or engine._career_now(None).date().isoformat())[:10]
    layout_val = "1x4" if str(layout).strip() == "1x4" else "2x2"
    mode_val = "cloud_direct" if str(mode).strip() == "cloud_direct" else "four_panel"
    settings = engine.get_panel_settings()
    be_raw = str(backend or ("cloud" if settings.get("single_image_active") else settings.get("image_backend")) or "comfy").strip().lower()
    be_val = "cloud" if be_raw in ("cloud", "cloud_openai") else "comfy"

    outfit_tags = ""
    try:
        resolved_outfit, _ = engine.comfy._resolve_outfit(cid, {"date": ev_date, "poi_name": poi_name})
        outfit_tags = _clean_panel_tags(resolved_outfit)
    except Exception:
        outfit_tags = ""
    if not outfit_tags:
        outfit_tags = _CHAR_META.get(cid, (cid, "", "casual everyday outfit"))[2]

    style_val = str(comic_style or "cel").strip().lower()
    if style_val not in _COMIC_STYLE_PRESETS:
        style_val = "cel"
    bmode_val = str(bubble_mode or "outside").strip().lower()
    if bmode_val not in ("outside", "smart_v", "smart_h"):
        bmode_val = "outside"

    comic_id = f"comic_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    record: dict[str, Any] = {
        "comic_id": comic_id,
        "character_id": cid,
        "source_type": "verified_event" if picked else "custom_note",
        "source_event_id": str(picked["event_id"]) if picked else "",
        "date": ev_date,
        "title": ev_title,
        "summary": ev_summary,
        "poi_name": poi_name,
        "mood": mood,
        "outfit_tags": outfit_tags,
        "comic_style": style_val,
        "bubble_mode": bmode_val,
        "layout": layout_val,
        "mode": mode_val,
        "backend": be_val,
        "status": "draft",
        "quota_charged": False,
        "panels": _default_panels(ev_summary, poi_name, scene_hint, mood),
        "direct_file": "",
        "composed_file": "",
        "shared": False,
        "share_targets": [],
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    with _COMIC_LOCK:
        rows = _load_comics(engine, cid)
        rows.append(record)
        _save_comics(engine, cid, rows)
    return record


async def create_draft_with_llm(
    engine,
    character_id: str,
    *,
    event_id: str = "",
    title: str = "",
    summary: str = "",
    layout: str = "2x2",
    mode: str = "four_panel",
    backend: str = "",
    comic_style: str = "cel",
    bubble_mode: str = "outside",
    llm_fn: Any = None,
) -> dict[str, Any]:
    draft = create_draft(
        engine, character_id, event_id=event_id, title=title,
        summary=summary, layout=layout, mode=mode, backend=backend,
        comic_style=comic_style, bubble_mode=bubble_mode,
    )
    if callable(llm_fn):
        cid = draft["character_id"]
        scene_hint = ""
        try:
            cands = list_candidate_events(engine, cid, limit=30)
            hit = next((c for c in cands if c["event_id"] == draft.get("source_event_id")), None)
            if hit:
                scene_hint = str(hit.get("scene_hint_en") or "")
        except Exception:
            pass
        ai_story = await generate_storyboard_with_llm(
            cid, draft["title"], draft["summary"], draft["poi_name"],
            scene_hint, draft.get("mood") or "开心", draft.get("outfit_tags") or "", llm_fn,
        )
        if ai_story:
            if not title.strip():
                draft["title"] = ai_story["title"]
            draft["panels"] = ai_story["panels"]
            draft["script_source"] = "llm"
            _replace_record(engine, cid, draft)
    return draft


def _replace_record(engine, character_id: str, comic: dict[str, Any]) -> dict[str, Any]:
    cid = _validate_character(engine, character_id)
    comic["updated_at"] = datetime.now().isoformat(timespec="seconds")
    with _COMIC_LOCK:
        rows = _load_comics(engine, cid)
        replaced = False
        for i, row in enumerate(rows):
            if row.get("comic_id") == comic["comic_id"]:
                rows[i] = comic
                replaced = True
                break
        if not replaced:
            raise ValueError("漫画已被删除，已中止写入")
        _save_comics(engine, cid, rows)
    return comic


def update_draft(engine, character_id: str, comic_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    cid = _validate_character(engine, character_id)
    with _COMIC_LOCK:
        comic = get_comic(engine, cid, comic_id)
        if comic is None:
            raise ValueError("漫画草稿不存在")
        charged = bool(comic.get("quota_charged"))
        if "title" in patch and str(patch["title"]).strip():
            comic["title"] = str(patch["title"]).strip()[:40]
        if "layout" in patch and str(patch["layout"]) in ("2x2", "1x4"):
            if comic.get("mode") != "cloud_direct":
                comic["layout"] = str(patch["layout"])
        if "bubble_mode" in patch and str(patch["bubble_mode"]) in ("outside", "smart_v", "smart_h"):
            comic["bubble_mode"] = str(patch["bubble_mode"])
        if "mode" in patch and str(patch["mode"]) in ("four_panel", "cloud_direct"):
            if not charged:
                comic["mode"] = str(patch["mode"])
        if "backend" in patch and str(patch["backend"]).strip().lower() in ("comfy", "local_comfy", "cloud", "cloud_openai"):
            if not charged:
                comic["backend"] = "cloud" if str(patch["backend"]).strip().lower() in ("cloud", "cloud_openai") else "comfy"
        if isinstance(patch.get("panels"), list):
            by_idx = {int(p.get("panel_index", -1)): p for p in patch["panels"] if isinstance(p, dict)}
            for p in comic["panels"]:
                upd = by_idx.get(p["panel_index"])
                if not upd:
                    continue
                if "caption" in upd:
                    p["caption"] = str(upd["caption"] or "").strip()[:36]
                if "visual_prompt_en" in upd and str(upd["visual_prompt_en"] or "").strip():
                    p["visual_prompt_en"] = str(upd["visual_prompt_en"]).strip()[:360]
        _replace_record(engine, cid, comic)
    if comic.get("composed_file") or any(p.get("image_file") for p in comic["panels"]) or comic.get("direct_file"):
        compose_comic_image(engine, cid, comic["comic_id"])
        comic = get_comic(engine, cid, comic["comic_id"]) or comic
    return comic


def delete_comic(engine, character_id: str, comic_id: str) -> bool:
    cid = _validate_character(engine, character_id)
    target = _safe_id(comic_id)
    with _COMIC_LOCK:
        rows = _load_comics(engine, cid)
        kept = [r for r in rows if r.get("comic_id") != target]
        if len(kept) == len(rows):
            return False
        _save_comics(engine, cid, kept)
    folder = (_comics_root(engine) / cid / target).resolve()
    root = _comics_root(engine).resolve()
    if folder.is_relative_to(root) and folder.is_dir():
        for child in folder.iterdir():
            if child.is_file():
                child.unlink(missing_ok=True)
        try:
            folder.rmdir()
        except OSError:
            pass
    return True


def safe_comic_image_path(engine, character_id: str, comic_id: str, filename: str) -> Path | None:
    if not isinstance(filename, str) or not filename or Path(filename).name != filename:
        raise ValueError("漫画图片文件名无效")
    if Path(filename).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise ValueError("不支持的漫画图片格式")
    cid = _validate_character(engine, character_id)
    cmid = _safe_id(comic_id)
    comic = get_comic(engine, cid, cmid)
    if comic is None:
        return None
    registered = {
        str(comic.get("composed_file") or ""),
        str(comic.get("direct_file") or ""),
        *(str(p.get("image_file") or "") for p in (comic.get("panels") or [])),
    }
    if filename not in registered:
        return None
    comic_dir = (_comics_root(engine) / cid / cmid).resolve()
    target = (comic_dir / filename).resolve()
    if not target.is_relative_to(comic_dir) or not target.is_file():
        return None
    return target


def _resolve_cloud_cfg(engine, settings: dict[str, Any]) -> dict[str, Any]:
    priv = engine.comfy.secret_settings_lookup() if callable(getattr(engine.comfy, "secret_settings_lookup", None)) else {}
    use_ref = bool(settings.get("cloud_image_use_ref", False)) and bool(settings.get("allow_cloud_ref_photo", True))
    return {
        "api_base": str(priv.get("cloud_image_api_base", settings.get("cloud_image_api_base")) or "").strip(),
        "api_key": str(priv.get("cloud_image_api_key", settings.get("cloud_image_api_key")) or "").strip(),
        "model": str(priv.get("cloud_image_model", settings.get("cloud_image_model")) or "gpt-image-1").strip(),
        "size": str(settings.get("cloud_image_size") or priv.get("cloud_image_size") or "1024x1024").strip(),
        "use_ref": use_ref,
    }


def _open_local_comfy(engine, *, vram_locked=False) -> tuple[Any, bool]:
    from .comfy_bridge import ComfyProcess, _ollama_keepalive
    comfy = ComfyProcess(engine.comfy.comfy_url, request_timeout=5)
    try:
        comfy.connect_existing(timeout_sec=4)
        return comfy, False
    except Exception:
        if engine.comfy.python_exe and engine.comfy.main_py:
            started = False
            try:
                _ollama_keepalive(engine.comfy.ollama_url, engine.comfy.ollama_evict_models, "0s")
                try:
                    from ..comfy_renderer.vram_guard import check_vram_available
                except ImportError:
                    from comfy_renderer.vram_guard import check_vram_available
                vram_ok, vram_msg = check_vram_available(
                    min_free_mb=engine.comfy.min_free_mb,
                    max_utilization=75,
                    query_fn=engine.comfy.query_fn,
                    lock_path=None if vram_locked else engine.comfy.cache_dir / "city_life_vram.lock",
                )
                if not vram_ok:
                    raise RuntimeError(f"显存正被占用，已放弃本次本地漫画绘制：{vram_msg}")
                host_port = engine.comfy.comfy_url.split("://", 1)[-1].split("/")[0]
                host, _, port_str = host_port.partition(":")
                comfy.spawn_headless(
                    python_exe=engine.comfy.python_exe,
                    main_py=engine.comfy.main_py,
                    extra_args=engine.comfy.extra_args,
                    host=host or "127.0.0.1",
                    port=int(port_str or 8188),
                    timeout_sec=180,
                )
                started = True
                return comfy, True
            finally:
                if not started:
                    _ollama_keepalive(engine.comfy.ollama_url, engine.comfy.ollama_evict_models, "30m")
        raise RuntimeError("本地 ComfyUI 未启动（8188 不可达），且未配置自动启动路径")


def _probe_comfy_comic_caps(comfy_url: str) -> dict[str, Any]:
    """Detect whether ComfyUI has AnimaRefAdapter + installed LoRAs (graceful fallback on other PCs)."""
    import urllib.request
    base = comfy_url.rstrip("/")
    caps: dict[str, Any] = {"has_ref_adapter": False, "available_loras": set()}
    try:
        with urllib.request.urlopen(f"{base}/object_info/LoraLoader", timeout=3) as r:
            info = json.loads(r.read().decode("utf-8"))
            loras = info.get("LoraLoader", {}).get("input", {}).get("required", {}).get("lora_name", [[]])[0]
            if isinstance(loras, list):
                caps["available_loras"] = {str(x) for x in loras}
    except Exception:
        pass
    try:
        with urllib.request.urlopen(f"{base}/object_info/AnimaRefAdapter", timeout=3) as r:
            info = json.loads(r.read().decode("utf-8"))
            if "AnimaRefAdapter" in info:
                adapter_choices = info["AnimaRefAdapter"].get("input", {}).get("required", {}).get("lora_name", [[]])[0]
                if isinstance(adapter_choices, list) and "anima_ref_adapter_v2_r64.safetensors" in adapter_choices:
                    caps["has_ref_adapter"] = True
    except Exception:
        pass
    return caps


def _upload_comfy_image(comfy_url: str, img_path: Path) -> str:
    """Upload Panel 0 anchor PNG to ComfyUI /upload/image for AnimaRefAdapter LoadImage."""
    import urllib.request
    boundary = f"----CityLifeComic{uuid.uuid4().hex[:10]}"
    fname = f"citylife_comic_ref_{img_path.stem[:24]}{img_path.suffix or '.png'}"
    raw = img_path.read_bytes()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="image"; filename="{fname}"\r\n'
        f"Content-Type: image/png\r\n\r\n"
    ).encode("utf-8") + raw + f"\r\n--{boundary}--\r\n".encode("utf-8")
    req = urllib.request.Request(
        f"{comfy_url.rstrip('/')}/upload/image",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
        return str(data.get("name") or fname)


def _prepare_comic_workflow(
    engine,
    cid: str,
    comic: dict[str, Any],
    model_family: str,
    caps: dict[str, Any],
    ref_upload_name: str = "",
) -> tuple[Path, bool]:
    """Build dedicated comic workflow (anima_comic_ref_api.json for panels 1-3 if Ref-Adapter available, else anima_comic_anchor_api.json)."""
    import os, tempfile
    from .comfy_bridge import CHARACTER_VISUAL_PRESETS
    wf_dir = Path(engine.comfy.workflows_dir)
    use_ref = bool(model_family == "anima" and ref_upload_name and caps.get("has_ref_adapter") and (wf_dir / "anima_comic_ref_api.json").is_file())
    if model_family == "anima" and (wf_dir / ("anima_comic_ref_api.json" if use_ref else "anima_comic_anchor_api.json")).is_file():
        src = wf_dir / ("anima_comic_ref_api.json" if use_ref else "anima_comic_anchor_api.json")
        wf = json.loads(src.read_text(encoding="utf-8-sig"))
        preset = CHARACTER_VISUAL_PRESETS.get(cid, CHARACTER_VISUAL_PRESETS["hajimi"])
        style_key = str(comic.get("comic_style") or "cel")
        style_cfg = _COMIC_STYLE_PRESETS.get(style_key, _COMIC_STYLE_PRESETS["cel"])
        avail = caps.get("available_loras") or set()

        char_lora = preset["lora_name"]
        if "90" in wf and wf["90"].get("class_type") == "LoraLoader":
            wf["90"]["inputs"]["lora_name"] = char_lora
            wf["90"]["inputs"]["strength_model"] = min(preset["lora_strength_model"], 0.78) if use_ref else preset["lora_strength_model"]
            wf["90"]["inputs"]["strength_clip"] = min(preset["lora_strength_clip"], 0.65) if use_ref else preset["lora_strength_clip"]
        if "95" in wf and wf["95"].get("class_type") == "LoraLoader":
            if not avail or style_cfg["lora"] in avail:
                wf["95"]["inputs"]["lora_name"] = style_cfg["lora"]
                wf["95"]["inputs"]["strength_model"] = style_cfg["strength_model"] * (0.85 if use_ref else 1.0)
                wf["95"]["inputs"]["strength_clip"] = style_cfg["strength_clip"] * (0.85 if use_ref else 1.0)
            else:
                wf["95"]["inputs"]["lora_name"] = char_lora
                wf["95"]["inputs"]["strength_model"] = 0.0
                wf["95"]["inputs"]["strength_clip"] = 0.0
        if "96" in wf and wf["96"].get("class_type") == "LoraLoader":
            line_lora = wf["96"]["inputs"].get("lora_name", "")
            if avail and line_lora not in avail:
                wf["96"]["inputs"]["lora_name"] = char_lora
                wf["96"]["inputs"]["strength_model"] = 0.0
                wf["96"]["inputs"]["strength_clip"] = 0.0
        if use_ref and "98" in wf:
            wf["98"]["inputs"]["image"] = ref_upload_name

        # Classic Japanese 4-koma 4:3 wide aspect ratio (1152x864) — gives natural headroom & side space!
        lat_w, lat_h = 1152, 864
        for node in wf.values():
            if isinstance(node, dict) and "Empty" in str(node.get("class_type", "")) and "Latent" in str(node.get("class_type", "")):
                inputs = node.get("inputs")
                if isinstance(inputs, dict) and "width" in inputs and "height" in inputs:
                    inputs["width"] = lat_w
                    inputs["height"] = lat_h

        engine.comfy.cache_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix="wf_comic_", suffix=".json", dir=str(engine.comfy.cache_dir))
        os.close(fd)
        Path(tmp_name).write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
        return Path(tmp_name), use_ref

    return engine.comfy._prepare_temp_workflow(cid, model_family), False


def _render_single_panel(engine, comic: dict[str, Any], panel: dict[str, Any], settings: dict[str, Any], folder: Path, *, shared_comfy: Any = None, comfy_caps: dict[str, Any] | None = None) -> tuple[bool, str, str]:
    cid = comic["character_id"]
    idx = int(panel["panel_index"])
    be = comic.get("backend", "comfy")
    appearance = CLOUD_CHARACTER_APPEARANCE.get(cid, "anime girl companion, vivid expressive eyes")
    if be == "cloud":
        cfg = _resolve_cloud_cfg(engine, settings)
        style_cfg = _COMIC_STYLE_PRESETS.get(str(comic.get("comic_style") or "cel"), _COMIC_STYLE_PRESETS["cel"])
        prompt = (
            f"Single anime comic illustration. Character: {appearance}. "
            f"Outfit: {comic.get('outfit_tags') or 'casual everyday outfit'}. "
            f"Scene: {panel['visual_prompt_en']}. Style: {style_cfg['tags']}. "
            f"Strictly NO text, NO speech bubbles, NO panel borders, NO split screen, NO watermark."
        )
        backend = CloudOpenAIImageBackend(cfg["api_base"], cfg["api_key"], model=cfg["model"], http_fn=engine.comfy.cloud_http_fn)
        ref = engine.comfy._resolve_avatar_ref(cid) if cfg["use_ref"] else None
        res = backend.generate(ImageGenRequest(
            character_id=cid, date_str=comic["date"], kind="comic_panel",
            source_id=f"{comic['comic_id']}_p{idx}", prompt=prompt, size=cfg["size"],
            reference_path=ref, use_reference=cfg["use_ref"],
        ))
        if not res.ok:
            return False, "", _sanitize_error(res.error_message, cfg["api_key"])
        fname = f"panel_{idx}_{uuid.uuid4().hex[:6]}{res.ext}"
        (folder / fname).write_bytes(res.image_bytes)
        return True, fname, f"cloud:{res.model}"

    local_hook = getattr(engine.comfy, "comic_local_render_fn", None)
    if callable(local_hook):
        ok, raw_bytes, ext_or_err = local_hook(cid, comic, panel, settings)
        if not ok:
            return False, "", str(ext_or_err or "本地 ComfyUI 渲染失败")
        ext = ext_or_err if str(ext_or_err).startswith(".") else ".png"
        fname = f"panel_{idx}_{uuid.uuid4().hex[:6]}{ext}"
        (folder / fname).write_bytes(raw_bytes)
        return True, fname, "comfy:local"

    # Dedicated comic ComfyUI pipeline: Panel 0 anchor + Panels 1-3 AnimaRefAdapter visual continuity!
    from .comfy_bridge import CHARACTER_VISUAL_PRESETS, DEFAULT_NEGATIVE_PROMPT, WorkflowRunner, _ollama_keepalive
    model_family = "sdxl" if str(settings.get("model_family", "anima")).lower() == "sdxl" else "anima"
    preset = CHARACTER_VISUAL_PRESETS.get(cid, CHARACTER_VISUAL_PRESETS["hajimi"])
    base_tags = preset["sdxl_prompt"] if model_family == "sdxl" else preset["base_prompt"]
    style_cfg = _COMIC_STYLE_PRESETS.get(str(comic.get("comic_style") or "cel"), _COMIC_STYLE_PRESETS["cel"])
    comfy = shared_comfy
    spawned_here = False
    tmp_wf: Path | None = None
    try:
        if comfy is None:
            comfy, spawned_here = _open_local_comfy(engine)
        caps = comfy_caps if comfy_caps is not None else _probe_comfy_comic_caps(engine.comfy.comfy_url)
        ref_upload_name = ""
        if idx > 0 and caps.get("has_ref_adapter"):
            p0_file = str((comic.get("panels") or [{}])[0].get("image_file") or "")
            p0_path = folder / p0_file if p0_file else None
            if p0_path is not None and p0_path.is_file():
                try:
                    ref_upload_name = _upload_comfy_image(engine.comfy.comfy_url, p0_path)
                except Exception:
                    ref_upload_name = ""

        tmp_wf, used_ref = _prepare_comic_workflow(engine, cid, comic, model_family, caps, ref_upload_name)
        runner = WorkflowRunner(
            comfy,
            tmp_wf,
            positive_node_id="67",
            negative_node_id="71",
            seed_node_id="70",
            cache_dir=folder / "_comfy_tmp",
            lock_path=engine.comfy.cache_dir / "city_life_vram.lock",
            min_free_mb=engine.comfy.min_free_mb,
            vram_timeout_sec=0,
            query_fn=engine.comfy.query_fn,
            model_family=model_family,
        )
        outfit_tags = _clean_panel_tags(str(comic.get("outfit_tags") or _CHAR_META.get(cid, (cid, "", ""))[2]))
        panel_tags = _clean_panel_tags(str(panel.get("visual_prompt_en") or ""))
        framing_hint = _PANEL_FRAMING_HINTS[idx % len(_PANEL_FRAMING_HINTS)]
        if used_ref:
            # With AnimaRefAdapter active, keep prompt focused on character+style+pose/scene+headroom so pose changes cleanly
            pos = ", ".join(p for p in ("masterpiece, best quality, 1girl, solo", style_cfg["tags"], outfit_tags, panel_tags, framing_hint) if p)
        else:
            pos = ", ".join(p for p in (base_tags, style_cfg["tags"], outfit_tags, panel_tags, framing_hint) if p)
        neg = DEFAULT_NEGATIVE_PROMPT + _COMIC_NEGATIVE_EXTRA
        records = runner.render(
            date_str=comic["date"],
            character_id=cid,
            block_id=f"{comic['comic_id']}_p{idx}",
            poi_id="comic",
            view_mode="third_person",
            mood=engine.comfy._normalise_mood(str(comic.get("mood") or "开心")),
            start_at=f"{comic['date']}T12:00:00",
            positive=pos,
            negative=neg,
        )
        if not records or not Path(str(records[0].get("image_path") or "")).is_file():
            return False, "", "ComfyUI 未返回有效面板图片"
        src = Path(str(records[0]["image_path"]))
        fname = f"panel_{idx}_{uuid.uuid4().hex[:6]}{src.suffix or '.png'}"
        (folder / fname).write_bytes(src.read_bytes())
        for rec in records:
            rp = Path(str(rec.get("image_path") or ""))
            if rp.is_file():
                rp.unlink(missing_ok=True)
        tag = f"comfy:{model_family}:ref" if used_ref else f"comfy:{model_family}:comic"
        return True, fname, tag
    except Exception as exc:
        return False, "", _sanitize_error(exc)
    finally:
        if tmp_wf is not None:
            tmp_wf.unlink(missing_ok=True)
        if spawned_here and comfy is not None:
            comfy.stop()
            _ollama_keepalive(engine.comfy.ollama_url, engine.comfy.ollama_evict_models, "30m")


def render_comic(engine, character_id: str, comic_id: str, *, resume: bool = True) -> dict[str, Any]:
    cid = _validate_character(engine, character_id)
    cmid = _safe_id(comic_id)
    settings = engine.get_panel_settings()
    today = engine._career_now(None).date().isoformat()

    with engine.comfy._render_lock:
        comic = get_comic(engine, cid, cmid)
        if comic is None:
            raise ValueError("漫画草稿不存在")
        if not bool(settings.get("enable_comfy_render", False)):
            return {"ok": False, "status": "policy_skipped", "reason": "未开启生图总开关", "comic": comic}
        if comic["mode"] == "cloud_direct" and comic["backend"] != "cloud":
            raise ValueError("云端直出四格模式需要先将生图后端切换为云端生图")

        folder = _comics_root(engine) / cid / comic["comic_id"]
        folder.mkdir(parents=True, exist_ok=True)
        if comic["mode"] == "cloud_direct" and resume and comic.get("direct_file") and (folder / comic["direct_file"]).is_file():
            compose_comic_image(engine, cid, comic["comic_id"])
            return {"ok": True, "status": "rendered", "reason": "复用已生成的云端直出四格并重新合成", "comic": get_comic(engine, cid, comic["comic_id"])}

        q_token = ""
        committed = bool(comic.get("quota_charged"))
        if not committed:
            cap = resolve_quota_limit(settings, cid, "comic")
            ok_q, token, msg = engine.comfy.quota.reserve(cid, today, "comic", cap, source_id=comic["comic_id"])
            if not ok_q or not token:
                return {"ok": False, "status": "quota_exhausted", "reason": msg, "comic": comic}
            q_token = token

        try:
            if comic["mode"] == "cloud_direct":
                cfg = _resolve_cloud_cfg(engine, settings)
                appearance = CLOUD_CHARACTER_APPEARANCE.get(cid, "anime girl companion")
                beats_desc = " | ".join(f"Panel {p['panel_index']+1} ({p['beat']}): {p['visual_prompt_en']}" for p in comic["panels"])
                prompt = (
                    f"A clean 2x2 four-panel anime comic strip (4-koma). Character: {appearance}. "
                    f"Story beats: {beats_desc}. Expressive warm cel-shaded anime art, crisp panel borders, "
                    f"strictly NO text, NO speech bubbles, NO watermark."
                )
                backend = CloudOpenAIImageBackend(cfg["api_base"], cfg["api_key"], model=cfg["model"], http_fn=engine.comfy.cloud_http_fn)
                ref = engine.comfy._resolve_avatar_ref(cid) if cfg["use_ref"] else None
                res = backend.generate(ImageGenRequest(
                    character_id=cid, date_str=today, kind="comic_direct", source_id=comic["comic_id"],
                    prompt=prompt, size=cfg["size"], reference_path=ref, use_reference=cfg["use_ref"],
                ))
                if not res.ok:
                    safe_err = _sanitize_error(res.error_message, cfg["api_key"])
                    comic["status"] = "failed"
                    _replace_record(engine, cid, comic)
                    return {"ok": False, "status": "render_failed", "reason": safe_err, "comic": comic}
                fname = f"direct_{uuid.uuid4().hex[:6]}{res.ext}"
                (folder / fname).write_bytes(res.image_bytes)
                comic["direct_file"] = fname
                comic["status"] = "rendered"
                if q_token and not committed:
                    engine.comfy.quota.commit(cid, today, "comic", q_token, asset_id=fname)
                    committed = True
                    comic["quota_charged"] = True
                _replace_record(engine, cid, comic)
                compose_comic_image(engine, cid, comic["comic_id"])
                return {"ok": True, "status": "rendered", "reason": f"云端直出四格完成（{res.model}）", "comic": get_comic(engine, cid, comic["comic_id"])}

            rendered_now = 0
            errors: list[str] = []
            shared_comfy = None
            spawned_batch = False
            batch_caps = None
            try:
                if comic.get("backend") == "comfy" and not callable(getattr(engine.comfy, "comic_local_render_fn", None)):
                    need_any = any(
                        not (resume and p.get("image_file") and (folder / p["image_file"]).is_file() and p.get("status") == "rendered")
                        for p in comic["panels"]
                    )
                    if need_any:
                        shared_comfy, spawned_batch = _open_local_comfy(engine)
                        batch_caps = _probe_comfy_comic_caps(engine.comfy.comfy_url)
                for p in comic["panels"]:
                    existing = folder / p["image_file"] if p.get("image_file") else None
                    if resume and existing is not None and existing.is_file() and p.get("status") == "rendered":
                        continue
                    ok_p, fname, info = _render_single_panel(engine, comic, p, settings, folder, shared_comfy=shared_comfy, comfy_caps=batch_caps)
                    if ok_p:
                        p["status"] = "rendered"
                        p["image_file"] = fname
                        p["backend"] = info
                        p["error"] = ""
                        rendered_now += 1
                        if q_token and not committed:
                            engine.comfy.quota.commit(cid, today, "comic", q_token, asset_id=comic["comic_id"])
                            committed = True
                            comic["quota_charged"] = True
                    else:
                        p["status"] = "failed"
                        p["error"] = info
                        errors.append(f"第{p['panel_index']+1}格: {info}")
                    _replace_record(engine, cid, comic)
            except Exception as exc:
                errors.append(_sanitize_error(exc))
            finally:
                if spawned_batch and shared_comfy is not None:
                    shared_comfy.stop()
                    from .comfy_bridge import _ollama_keepalive
                    _ollama_keepalive(engine.comfy.ollama_url, engine.comfy.ollama_evict_models, "30m")

            done_cnt = sum(1 for p in comic["panels"] if p.get("status") == "rendered" and (folder / p["image_file"]).is_file())
            comic["status"] = "rendered" if done_cnt == 4 else ("partial" if done_cnt > 0 else "failed")
            _replace_record(engine, cid, comic)
            if done_cnt > 0:
                compose_comic_image(engine, cid, comic["comic_id"])
            updated = get_comic(engine, cid, comic["comic_id"])
            if done_cnt == 4:
                return {"ok": True, "status": "rendered", "reason": "四格漫画生成并合成完成", "comic": updated}
            if done_cnt > 0:
                return {"ok": False, "status": "partial", "reason": f"已完成 {done_cnt}/4 格，可断点续画：" + "；".join(errors), "comic": updated}
            return {"ok": False, "status": "render_failed", "reason": "；".join(errors) or "四格渲染失败", "comic": updated}
        finally:
            if q_token and not committed:
                engine.comfy.quota.release(cid, today, "comic", q_token)


def redraw_panel(engine, character_id: str, comic_id: str, panel_index: int) -> dict[str, Any]:
    cid = _validate_character(engine, character_id)
    cmid = _safe_id(comic_id)
    idx = int(panel_index)
    if idx < 0 or idx > 3:
        raise ValueError("格序号须在 0 到 3 之间")
    settings = engine.get_panel_settings()
    today = engine._career_now(None).date().isoformat()

    with engine.comfy._render_lock:
        comic = get_comic(engine, cid, cmid)
        if comic is None:
            raise ValueError("漫画不存在")
        if comic.get("mode") != "four_panel":
            raise ValueError("仅逐格合成模式支持单格重画")
        if not bool(settings.get("enable_comfy_render", False)):
            return {"ok": False, "status": "policy_skipped", "reason": "未开启生图总开关", "comic": comic}

        folder = _comics_root(engine) / cid / comic["comic_id"]
        folder.mkdir(parents=True, exist_ok=True)
        q_token = ""
        committed = bool(comic.get("quota_charged"))
        if not committed:
            cap = resolve_quota_limit(settings, cid, "comic")
            ok_q, token, msg = engine.comfy.quota.reserve(cid, today, "comic", cap, source_id=comic["comic_id"])
            if not ok_q or not token:
                return {"ok": False, "status": "quota_exhausted", "reason": msg, "comic": comic}
            q_token = token
        try:
            panel = comic["panels"][idx]
            ok_p, fname, info = _render_single_panel(engine, comic, panel, settings, folder)
            if not ok_p:
                safe_err = _sanitize_error(info)
                panel["error"] = safe_err
                _replace_record(engine, cid, comic)
                return {"ok": False, "status": "render_failed", "reason": safe_err, "comic": comic}
            old_file = panel.get("image_file")
            panel["image_file"] = fname
            panel["status"] = "rendered"
            panel["backend"] = info
            panel["error"] = ""
            if q_token and not committed:
                engine.comfy.quota.commit(cid, today, "comic", q_token, asset_id=comic["comic_id"])
                committed = True
                comic["quota_charged"] = True
            done_cnt = sum(1 for p in comic["panels"] if p.get("status") == "rendered" and (folder / p["image_file"]).is_file())
            comic["status"] = "rendered" if done_cnt == 4 else "partial"
            _replace_record(engine, cid, comic)
            if old_file and old_file != fname:
                (folder / old_file).unlink(missing_ok=True)
            compose_comic_image(engine, cid, comic["comic_id"])
            return {"ok": True, "status": "rendered", "reason": f"第 {idx + 1} 格重画完成（未重复扣周额度）", "comic": get_comic(engine, cid, comic["comic_id"])}
        finally:
            if q_token and not committed:
                engine.comfy.quota.release(cid, today, "comic", q_token)


def share_comic(engine, character_id: str, comic_id: str, target: str = "city_feed", note: str = "") -> dict[str, Any]:
    """Explicit user-authorized sharing to local city feed or virtual QQ."""
    cid = _validate_character(engine, character_id)
    tgt = str(target or "city_feed").strip()
    if tgt not in ("city_feed", "virtual_qq"):
        raise ValueError("分享目标仅支持 city_feed 或 virtual_qq")
    comic = get_comic(engine, cid, comic_id)
    if comic is None:
        raise ValueError("漫画不存在")
    if comic.get("status") != "rendered":
        raise ValueError("请先完成全部四格绘制后再分享")
    img_name = str(comic.get("composed_file") or comic.get("direct_file") or "")
    if not img_name or safe_comic_image_path(engine, cid, comic["comic_id"], img_name) is None:
        raise ValueError("成品漫画文件缺失，请先重新合成后再分享")

    clean_note = str(note or "").strip()[:120]
    targets = list(comic.get("share_targets") or [])
    if tgt not in targets:
        targets.append(tgt)
    comic["shared"] = True
    comic["share_targets"] = targets
    comic["shared_note"] = clean_note
    _replace_record(engine, cid, comic)

    feed_path = _comics_root(engine) / "shared_feed.json"
    with _COMIC_LOCK:
        feed: list[dict[str, Any]] = []
        if feed_path.is_file():
            try:
                raw = json.loads(feed_path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise RuntimeError("共享漫画动态存档损坏，已中止写入以保护原文件") from exc
            if not isinstance(raw, list):
                raise RuntimeError("共享漫画动态存档格式异常，已中止写入")
            feed = raw
        feed.append({
            "share_id": uuid.uuid4().hex[:10],
            "comic_id": comic["comic_id"],
            "character_id": cid,
            "target": tgt,
            "title": comic["title"],
            "date": comic["date"],
            "composed_file": img_name,
            "note": clean_note,
            "shared_at": datetime.now().isoformat(timespec="seconds"),
        })
        feed_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = feed_path.with_name(f"{feed_path.name}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(json.dumps(feed[-60:], ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(feed_path)

    try:
        engine.memory.record_long_term_memory(
            character_id=cid, category="mood", event_type="mood_spike",
            summary=f"把四格回忆漫画《{comic['title']}》分享到了{'同城动态' if tgt == 'city_feed' else '虚拟QQ'}。",
            poi_id="", dedup_key=f"comic_share:{comic['comic_id']}:{tgt}",
        )
    except Exception:
        pass
    return {"ok": True, "comic": comic, "target": tgt}


def list_shared_comics(engine, limit: int = 20) -> list[dict[str, Any]]:
    feed_path = _comics_root(engine) / "shared_feed.json"
    if not feed_path.is_file():
        return []
    try:
        raw = json.loads(feed_path.read_text(encoding="utf-8"))
        return list(reversed(raw))[:max(1, int(limit))] if isinstance(raw, list) else []
    except Exception:
        return []


def _load_font(size: int):
    from PIL import ImageFont
    for candidate in _FONT_CANDIDATES:
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _wrap_cn_text(draw, text: str, font, max_width: int) -> list[str]:
    lines: list[str] = []
    cur = ""
    for ch in str(text or "").strip():
        if ch == "\n":
            if cur:
                lines.append(cur)
                cur = ""
            continue
        test = cur + ch
        box = draw.textbbox((0, 0), test, font=font)
        if (box[2] - box[0]) <= max_width or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines[:3]


def _pick_emptiest_corner(panel_img, fallback_idx: int) -> str:
    """Use fast edge-density saliency to find the emptiest corner (never covers faces/eyes)."""
    if panel_img is None:
        return ("tr", "br", "tr", "bl")[fallback_idx % 4]
    from PIL import ImageFilter, ImageStat
    gray = panel_img.convert("L").resize((120, 90))
    edges = gray.filter(ImageFilter.FIND_EDGES)
    w, h = edges.size
    boxes = {
        "tl": (0, 0, w // 2, h // 2),
        "tr": (w // 2, 0, w, h // 2),
        "bl": (0, h // 2, w // 2, h),
        "br": (w // 2, h // 2, w, h),
    }
    scores: dict[str, float] = {}
    for k, box in boxes.items():
        # Lower edge mean = cleaner negative space; slightly favor upper corners for natural reading
        mean_edge = float(ImageStat.Stat(edges.crop(box)).mean[0])
        bias = -2.5 if k in ("tr", "tl") else 0.0
        scores[k] = mean_edge + bias
    return min(scores, key=scores.get)


def _draw_outside_bubble(
    draw,
    zone_x: int,
    zone_y: int,
    zone_w: int,
    zone_h: int,
    tail_dir: str,
    text: str,
    font,
    panel_idx: int,
    ink: tuple[int, int, int],
) -> None:
    """0%-occlusion cross-border manga speech bubble sitting outside artwork with tail crossing border."""
    clean = str(text or "").strip()
    if not clean:
        return
    pad_x, pad_y = 20, 12
    max_tw = max(140, zone_w - pad_x * 2 - 16)
    lines = _wrap_cn_text(draw, clean, font, max_tw)[:3]
    if not lines:
        return
    boxes = [draw.textbbox((0, 0), ln, font=font) for ln in lines]
    max_lw = max((b[2] - b[0]) for b in boxes)
    lh = 30
    bw = max(130, min(zone_w - 12, max_lw + pad_x * 2))
    bh = min(zone_h - 10, lh * len(lines) + pad_y * 2)

    if tail_dir == "down":
        # 2x2 top margin: center-right bubble with tail crossing DOWN across top panel border
        bx0 = zone_x + max(8, (zone_w - bw) // 2 + 18)
        if bx0 + bw > zone_x + zone_w - 6:
            bx0 = zone_x + zone_w - bw - 6
        by0 = zone_y + max(2, zone_h - bh - 12)
    else:
        # 1x4 right margin: bubble sits outside right border with tail crossing LEFT into artwork
        bx0 = zone_x + 14
        by0 = zone_y + max(8, (zone_h - bh) // 2)
    bx1, by1 = bx0 + bw, by0 + bh

    is_thought = panel_idx == 1 and ("…" in clean or "..." in clean)
    is_shout = panel_idx == 2 or ("！" in clean and "？" in clean) or "！？" in clean
    fill_rgba = ((255, 251, 232) if is_shout else (255, 255, 255)) + (255,)
    shadow_rgba = (42, 38, 32, 42)
    rad = min(24, bh // 2)

    tail_poly = None
    dots: list[tuple[int, int, int]] = []
    if is_thought:
        if tail_dir == "down":
            tx = bx0 + bw // 2
            dots = [(tx, by1 + 8, 6), (tx - 8, by1 + 21, 4)]
        else:
            ty = by0 + bh // 2
            dots = [(bx0 - 8, ty, 6), (bx0 - 22, ty + 6, 4)]
    elif tail_dir == "down":
        tx = bx0 + bw // 2 + (-28 if panel_idx % 2 == 0 else 28)
        tx = max(bx0 + 26, min(bx1 - 26, tx))
        tail_poly = [(tx - 11, by1 - 3), (tx + 11, by1 - 3), (tx - 6, by1 + 22)]
    else:
        ty = by0 + bh // 2
        tail_poly = [(bx0 + 3, ty - 11), (bx0 + 3, ty + 11), (bx0 - 24, ty + 4)]

    draw.rounded_rectangle([bx0 + 3, by0 + 4, bx1 + 3, by1 + 4], radius=rad, fill=shadow_rgba)
    if tail_poly:
        draw.polygon([(x + 3, y + 4) for x, y in tail_poly], fill=shadow_rgba)
    draw.rounded_rectangle([bx0, by0, bx1, by1], radius=rad, fill=fill_rgba, outline=ink + (255,), width=3)
    if tail_poly:
        draw.polygon(tail_poly, fill=fill_rgba)
        draw.line([tail_poly[0], tail_poly[2], tail_poly[1]], fill=ink + (255,), width=3)
    for cx, cy, cr in dots:
        draw.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], fill=fill_rgba, outline=ink + (255,), width=2)

    ty0 = by0 + max(8, (bh - lh * len(lines)) // 2) - 2
    for li, ln in enumerate(lines):
        lw = boxes[li][2] - boxes[li][0]
        draw.text((bx0 + (bw - lw) // 2, ty0 + li * lh), ln, fill=ink + (255,), font=font)


def _draw_manga_bubble(
    draw,
    px: int,
    py: int,
    pw: int,
    ph: int,
    text: str,
    font,
    panel_idx: int,
    ink: tuple[int, int, int],
    *,
    anchor_override: str = "",
) -> None:
    """Draw a compact authentic manga speech/thought/reaction bubble inside a panel."""
    clean = str(text or "").strip()
    if not clean:
        return
    max_tw = min(310, int(pw * 0.52))
    lines = _wrap_cn_text(draw, clean, font, max_tw)[:3]
    if not lines:
        return
    line_boxes = [draw.textbbox((0, 0), ln, font=font) for ln in lines]
    max_lw = max((b[2] - b[0]) for b in line_boxes)
    lh = 30
    pad_x, pad_y = 20, 14
    bw = max(120, min(max_tw + pad_x * 2, max_lw + pad_x * 2))
    bh = lh * len(lines) + pad_y * 2

    margin = 16
    anchor = anchor_override if anchor_override in ("tl", "tr", "bl", "br") else ("tr", "br", "tr", "bl")[panel_idx % 4]
    bx0 = (px + margin) if anchor in ("tl", "bl") else (px + pw - bw - margin)
    by0 = (py + margin + (42 if anchor == "tl" else 0)) if anchor in ("tl", "tr") else (py + ph - bh - margin)
    bx1, by1 = bx0 + bw, by0 + bh

    is_thought = panel_idx == 1 and ("…" in clean or "..." in clean)
    is_shout = panel_idx == 2 or ("！" in clean and "？" in clean) or "？!" in clean or "！？" in clean
    fill_rgb = (255, 251, 232) if is_shout else (255, 255, 255)
    fill_rgba = fill_rgb + (246,)
    shadow_rgba = (42, 38, 32, 58)
    rad = min(24, bh // 2)

    # Tail geometry pointing cleanly toward the character near center
    tail_poly = None
    thought_dots: list[tuple[int, int, int]] = []
    if is_thought:
        if anchor == "br":
            thought_dots = [(bx0 + 18, by0 - 8, 7), (bx0 + 4, by0 - 22, 4)]
        else:
            thought_dots = [(bx0 + 22, by1 + 8, 7), (bx0 + 8, by1 + 22, 4)]
    else:
        if anchor == "tr":
            tail_poly = [(bx0 + 24, by1 - 3), (bx0 + 48, by1 - 3), (bx0 + 10, by1 + 20)]
        elif anchor == "br":
            tail_poly = [(bx0 + 24, by0 + 3), (bx0 + 48, by0 + 3), (bx0 + 10, by0 - 20)]
        else:  # bl
            tail_poly = [(bx1 - 48, by0 + 3), (bx1 - 24, by0 + 3), (bx1 - 10, by0 - 20)]

    # 1. Subtle drop shadow
    draw.rounded_rectangle([bx0 + 4, by0 + 5, bx1 + 4, by1 + 5], radius=rad, fill=shadow_rgba)
    if tail_poly:
        draw.polygon([(x + 4, y + 5) for x, y in tail_poly], fill=shadow_rgba)

    # 2. Outer bubble border + tail outline
    border_w = 3
    draw.rounded_rectangle([bx0, by0, bx1, by1], radius=rad, fill=fill_rgba, outline=ink + (255,), width=border_w)
    if tail_poly:
        # Fill tail seamlessly over the border seam, then stroke only its two outer edges
        draw.polygon(tail_poly, fill=fill_rgba)
        draw.line([tail_poly[0], tail_poly[2], tail_poly[1]], fill=ink + (255,), width=border_w)
    for cx, cy, cr in thought_dots:
        draw.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], fill=fill_rgba, outline=ink + (255,), width=2)

    # 3. Crisp centered text inside bubble
    ty0 = by0 + pad_y - 2
    for li, ln in enumerate(lines):
        lb = line_boxes[li]
        lw = lb[2] - lb[0]
        tx = bx0 + (bw - lw) // 2
        draw.text((tx, ty0 + li * lh), ln, fill=ink + (255,), font=font)


def _draw_vertical_manga_bubble(
    draw,
    px: int,
    py: int,
    pw: int,
    ph: int,
    text: str,
    font,
    panel_idx: int,
    anchor: str,
    ink: tuple[int, int, int],
) -> None:
    """Slender Japanese vertical manga bubble tucked into the emptiest side edge."""
    clean = str(text or "").strip()
    if not clean:
        return
    max_chars_col = 9
    cols = [clean[i:i + max_chars_col] for i in range(0, len(clean), max_chars_col)][:3]
    col_w = 28
    ch_h = 24
    pad_x, pad_y = 16, 16
    bw = col_w * len(cols) + pad_x * 2
    bh = ch_h * max(len(c) for c in cols) + pad_y * 2
    margin = 14
    bx0 = (px + margin) if anchor in ("tl", "bl") else (px + pw - bw - margin)
    by0 = (py + margin) if anchor in ("tl", "tr") else (py + ph - bh - margin)
    bx1, by1 = bx0 + bw, by0 + bh
    is_shout = panel_idx == 2 or "！？" in clean
    fill_rgba = ((255, 251, 232) if is_shout else (255, 255, 255)) + (246,)
    rad = min(28, bw // 2)
    ty = by0 + bh // 2
    if anchor in ("tl", "bl"):
        tail = [(bx1 - 3, ty - 9), (bx1 - 3, ty + 9), (bx1 + 18, ty + 4)]
    else:
        tail = [(bx0 + 3, ty - 9), (bx0 + 3, ty + 9), (bx0 - 18, ty + 4)]
    draw.rounded_rectangle([bx0 + 3, by0 + 4, bx1 + 3, by1 + 4], radius=rad, fill=(42, 38, 32, 50))
    draw.rounded_rectangle([bx0, by0, bx1, by1], radius=rad, fill=fill_rgba, outline=ink + (255,), width=3)
    draw.polygon(tail, fill=fill_rgba)
    draw.line([tail[0], tail[2], tail[1]], fill=ink + (255,), width=3)
    # Right-to-left vertical columns like authentic Japanese manga
    for ci, col in enumerate(cols):
        cx = bx1 - pad_x - (ci + 1) * col_w + 4
        for ri, ch in enumerate(col):
            draw.text((cx, by0 + pad_y + ri * ch_h), ch, fill=ink + (255,), font=font)


def compose_comic_image(engine, character_id: str, comic_id: str) -> Path:
    from PIL import Image, ImageDraw, ImageOps
    cid = _validate_character(engine, character_id)
    comic = get_comic(engine, cid, comic_id)
    if comic is None:
        raise ValueError("漫画不存在")
    folder = _comics_root(engine) / cid / comic["comic_id"]
    folder.mkdir(parents=True, exist_ok=True)
    layout = "1x4" if comic.get("layout") == "1x4" else "2x2"
    bmode = str(comic.get("bubble_mode") or "outside")
    if bmode not in ("outside", "smart_v", "smart_h"):
        bmode = "outside"

    title_font = _load_font(38)
    meta_font = _load_font(20)
    badge_font = _load_font(20)
    cap_font = _load_font(22)
    v_font = _load_font(20)
    paper = (252, 248, 240)
    ink = (46, 42, 36)
    sage = (74, 120, 88)
    cname = _CHAR_META.get(cid, (cid, "", ""))[0]
    short_poi = re.sub(r"[（(].*?[）)]", "", str(comic.get("poi_name") or "")).strip()[:16]
    meta_line = " · ".join(p for p in (comic["date"], cname, short_poi) if p)

    if comic.get("mode") == "cloud_direct" and comic.get("direct_file"):
        W, H = 1280, 1420
        canvas = Image.new("RGB", (W, H), paper)
        draw = ImageDraw.Draw(canvas)
        draw.text((48, 30), f"《{comic['title']}》", fill=ink, font=title_font)
        draw.text((48, 82), meta_line, fill=(120, 112, 100), font=meta_font)
        src = folder / comic["direct_file"]
        if src.is_file():
            with Image.open(src) as raw_img:
                fitted = ImageOps.fit(raw_img.convert("RGB"), (1184, 1184), method=Image.Resampling.LANCZOS)
            canvas.paste(fitted, (48, 130))
        draw.rectangle([48, 130, 1232, 1314], outline=ink, width=4)
        draw.text((48, 1348), f"{cname}的四格回忆 · 云端直出模式", fill=(135, 128, 116), font=meta_font)
    elif bmode == "outside":
        # 0%-occlusion cross-border manga bubbles on 4:3 wide frames!
        pw, ph, pad, gap, top = 640, 480, 48, 32, 126
        if layout == "1x4":
            side_w = 280
            W = pad * 2 + pw + side_w
            H = top + 4 * ph + 3 * gap + 72
            slots = [(pad, top + i * (ph + gap)) for i in range(4)]
        else:
            bub_h = 104
            W = pad * 2 + pw * 2 + gap
            H = top + (ph + bub_h) * 2 + gap + 72
            slots = [(pad + (i % 2) * (pw + gap), top + (i // 2) * (ph + bub_h + gap) + bub_h) for i in range(4)]

        canvas = Image.new("RGBA", (W, H), paper + (255,))
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.text((pad, 28), f"《{comic['title']}》", fill=ink, font=title_font)
        draw.text((pad, 80), meta_line, fill=(120, 112, 100), font=meta_font)
        draw.line([(pad, 112), (W - pad, 112)], fill=(216, 208, 194, 255), width=2)

        for i, (px, py) in enumerate(slots):
            panel = comic["panels"][i]
            p_path = folder / panel["image_file"] if panel.get("image_file") else None
            if p_path is not None and p_path.is_file():
                with Image.open(p_path) as raw_img:
                    fitted = ImageOps.fit(raw_img.convert("RGBA"), (pw, ph), method=Image.Resampling.LANCZOS, centering=(0.5, 0.2))
                canvas.paste(fitted, (px, py))
            else:
                draw.rectangle([px, py, px + pw, py + ph], fill=(238, 232, 220, 255))
                draw.text((px + 28, py + ph // 2 - 14), f"第 {i + 1} 格待绘制…", fill=(140, 132, 120), font=cap_font)
            # Outer crisp manga panel border first, then outside bubble whose tail crosses border cleanly!
            draw.rectangle([px, py, px + pw, py + ph], outline=ink, width=4)
            beat_txt = f"0{i + 1} {panel.get('beat') or ''}".strip()
            if layout == "1x4":
                draw.rounded_rectangle([px + pw + 16, py + 8, px + pw + 88, py + 40], radius=8, fill=sage + (245,))
                draw.text((px + pw + 26, py + 12), beat_txt, fill=(255, 255, 255), font=badge_font)
                _draw_outside_bubble(draw, px + pw, py + 46, side_w, ph - 54, "left", panel.get("caption", ""), cap_font, i, ink)
            else:
                draw.rounded_rectangle([px, py - 52, px + 76, py - 18], radius=8, fill=sage + (245,))
                draw.text((px + 10, py - 47), beat_txt, fill=(255, 255, 255), font=badge_font)
                _draw_outside_bubble(draw, px + 84, py - 104, pw - 84, 104, "down", panel.get("caption", ""), cap_font, i, ink)

        footer = f"{cname}的四格回忆 · 框外零遮挡气泡 · {'竖版条漫 1×4' if layout == '1x4' else '经典四格 2×2'} · {comic.get('backend', 'comfy')}"
        draw.text((pad, H - 46), footer, fill=(135, 128, 116), font=meta_font)
        canvas = canvas.convert("RGB")
    else:
        pw, ph, pad, gap, top = (640, 480, 48, 28, 126)
        if layout == "1x4":
            W, H = pad * 2 + pw, top + 4 * ph + 3 * gap + 72
            slots = [(pad, top + i * (ph + gap)) for i in range(4)]
        else:
            W, H = pad * 2 + pw * 2 + gap, top + 2 * ph + gap + 72
            slots = [(pad + (i % 2) * (pw + gap), top + (i // 2) * (ph + gap)) for i in range(4)]

        canvas = Image.new("RGBA", (W, H), paper + (255,))
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.text((pad, 28), f"《{comic['title']}》", fill=ink, font=title_font)
        draw.text((pad, 80), meta_line, fill=(120, 112, 100), font=meta_font)
        draw.line([(pad, 112), (W - pad, 112)], fill=(216, 208, 194, 255), width=2)

        for i, (px, py) in enumerate(slots):
            panel = comic["panels"][i]
            p_path = folder / panel["image_file"] if panel.get("image_file") else None
            fitted = None
            if p_path is not None and p_path.is_file():
                with Image.open(p_path) as raw_img:
                    fitted = ImageOps.fit(raw_img.convert("RGBA"), (pw, ph), method=Image.Resampling.LANCZOS, centering=(0.5, 0.2))
                canvas.paste(fitted, (px, py))
            else:
                draw.rectangle([px, py, px + pw, py + ph], fill=(238, 232, 220, 255))
                draw.text((px + 28, py + ph // 2 - 14), f"第 {i + 1} 格待绘制…", fill=(140, 132, 120), font=cap_font)

            anchor = _pick_emptiest_corner(fitted, i)
            if bmode == "smart_v":
                _draw_vertical_manga_bubble(draw, px, py, pw, ph, panel.get("caption", ""), v_font, i, anchor, ink)
            else:
                _draw_manga_bubble(draw, px, py, pw, ph, panel.get("caption", ""), cap_font, i, ink, anchor_override=anchor)

            beat_txt = f"0{i + 1} {panel.get('beat') or ''}".strip()
            draw.rounded_rectangle([px + 12, py + 12, px + 84, py + 44], radius=8, fill=sage + (235,))
            draw.text((px + 22, py + 16), beat_txt, fill=(255, 255, 255), font=badge_font)
            draw.rectangle([px, py, px + pw, py + ph], outline=ink, width=4)

        footer = f"{cname}的四格回忆 · {'竖排避让气泡' if bmode == 'smart_v' else '横排避让气泡'} · {'1×4' if layout == '1x4' else '2×2'}"
        draw.text((pad, H - 46), footer, fill=(135, 128, 116), font=meta_font)
        canvas = canvas.convert("RGB")

    out_name = f"composed_{layout}.png"
    out_path = folder / out_name
    tmp = folder / f"{out_name}.{uuid.uuid4().hex[:6]}.tmp"
    canvas.save(tmp, format="PNG")
    tmp.replace(out_path)
    with _COMIC_LOCK:
        latest = get_comic(engine, cid, comic["comic_id"])
        if latest is None:
            out_path.unlink(missing_ok=True)
            raise ValueError("漫画已被删除")
        latest["composed_file"] = out_name
        _replace_record(engine, cid, latest)
    return out_path
