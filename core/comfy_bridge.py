"""Glue layer between CityLifeEngine and bundled city_life_comfy_renderer."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from ..comfy_renderer import (
        ALLOWED_FALLBACK_MOODS,
        ComfyProcess,
        RenderSchedulePolicy,
        WorkflowRunner,
        decide_render_action,
        invalidate_conflicting_images,
        select_fallback_image,
    )
except ImportError:
    from comfy_renderer import (
        ALLOWED_FALLBACK_MOODS,
        ComfyProcess,
        RenderSchedulePolicy,
        WorkflowRunner,
        decide_render_action,
        invalidate_conflicting_images,
        select_fallback_image,
    )

CHARACTER_VISUAL_PRESETS: dict[str, dict[str, Any]] = {
    "hajimi": {
        "lora_name": "角色。Gemini，Anima-v1.0.safetensors",
        "lora_strength_model": 0.9,
        "lora_strength_clip": 0.75,
        "style_lora": "滤波风格，anima.safetensors",
        "style_strength": 0.45,
        "base_prompt": (
            "gemini_ai, 1girl, solo, blue hair, purple hair, gradient hair, long hair, "
            "cat ears, hair buns, ahoge, heterochromia, red eye, yellow eye, "
            "anime illustration, crisp lineart, best quality, masterpiece"
        ),
        "sdxl_prompt": (
            "1girl, solo, blue purple gradient hair, cat ears, hair buns, ahoge, "
            "heterochromia, red eye, yellow eye, anime illustration, best quality, masterpiece"
        ),
    },
    "dafeiyu": {
        "lora_name": "角色_大肥鱼_Anima_e08.safetensors",
        "lora_strength_model": 0.85,
        "lora_strength_clip": 0.0,
        "style_lora": "style_柔光萌系_Anima.safetensors",
        "style_strength": 0.25,
        "base_prompt": (
            "dafeiyu_whale, 1girl, solo, long blue hair, cyan gradient hair tips, ahoge, "
            "blue eyes, whale fin ears, cyan hair ribbons, thin round glasses, blue whale tail, "
            "anime illustration, soft lighting, best quality, masterpiece"
        ),
        "sdxl_prompt": (
            "1girl, solo, deep blue long hair, cyan hair tips, ahoge, blue eyes, "
            "whale fin ears, cyan hair ribbons, thin round glasses, blue whale tail, "
            "anime illustration, soft lighting, best quality, masterpiece"
        ),
    },
    "gpt": {
        "lora_name": "角色。ai娘大合集。anima.safetensors",
        "lora_strength_model": 0.9,
        "lora_strength_clip": 0.85,
        "style_lora": "style_柔光萌系_Anima.safetensors",
        "style_strength": 0.25,
        "base_prompt": (
            "gpt, 1girl, solo, gpt: white hair, very long hair, lavender tint hair, "
            "pointed ears, purple eyes, curved silver dragon horns, translucent purple dragon wings, "
            "dragon tail, white dress, blue purple shawl, blue purple overskirt, "
            "flower hair ornament, silver crescent, anime illustration, soft lighting, best quality, masterpiece"
        ),
        "sdxl_prompt": (
            "1girl, solo, white hair, very long hair, lavender tint, pointed ears, purple eyes, "
            "curved white dragon horns, translucent pale purple dragon wings, dragon tail, "
            "white dress, lavender shawl, anime illustration, soft lighting, best quality, masterpiece"
        ),
    },
    "mang": {
        "lora_name": "角色。ai娘大合集。anima.safetensors",
        "lora_strength_model": 0.9,
        "lora_strength_clip": 0.85,
        "style_lora": "style_柔光萌系_Anima.safetensors",
        "style_strength": 0.25,
        "base_prompt": (
            "claude, 1girl, solo, claude: long wavy orange hair, warm amber eyes, "
            "orange sunburst flower hair ornament, black ribbon with white tassel hairclip, "
            "cream white dress, orange and black ribbon trim, lace collar, holding brown hardcover book, "
            "gentle quiet expression, anime illustration, soft lighting, best quality, masterpiece"
        ),
        "sdxl_prompt": (
            "1girl, solo, long wavy orange hair, warm amber eyes, orange sunburst flower hair ornament, "
            "black and white ribbon hairclip, cream white dress with orange black trim, holding brown book, "
            "gentle quiet expression, anime illustration, soft lighting, best quality, masterpiece"
        ),
    },
}

DEFAULT_NEGATIVE_PROMPT = (
    "worst quality, low quality, score_1, score_2, score_3, blurry, "
    "jpeg artifacts, sepia, extra limbs, bad anatomy, 2girls, watermark"
)
_MOOD_TAGS = {
    "平静": "peaceful smile, gentle atmosphere",
    "安心": "peaceful smile, cozy warm atmosphere",
    "开心": "bright smile, cheerful expression",
    "明快": "bright warm smile, sparkling gentle expression",
    "轻快": "bright light smile, lively relaxed expression",
    "惬意": "relaxed, cozy afternoon light",
    "放松": "relaxed soft smile, warm casual atmosphere",
    "安稳": "calm gentle smile, peaceful cozy light",
    "慵懒": "sleepy relaxed expression, soft warm light",
    "舒展": "refreshed cheerful smile, gentle breeze",
    "惊喜": "sparkling eyes, excited smile",
    "悠闲": "calm smile, candid daily life",
    "专注": "focused gentle expression",
    "委屈": "slightly misty eyes, shy soft expression, seeking warmth",
    "有点委屈": "slightly misty eyes, shy soft expression, seeking warmth",
    "生气": "pouting slightly, puffed cheeks, playful stubborn expression",
    "有点生气": "pouting slightly, puffed cheeks, playful stubborn expression",
    "低落": "quiet contemplative gaze, soft moody lighting",
    "烦躁": "slightly furrowed brow, candid restless moment",
}
_ALLOWED_MEDIA_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_OLLAMA_EMBED_MODELS = {"bge-m3", "qwen3-embedding:4b", "qwen3-embedding:0.6b"}


def _safe_id(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 100:
        raise ValueError("标识格式不正确")
    if not all(c.isalnum() or c in "_-" for c in value):
        raise ValueError("标识含有非法字符")
    return value


def safe_media_path(data_dir: Path, date_str: str, character_id: str, filename: str) -> Path | None:
    """Resolve a rendered cache image strictly jailed inside data_dir/daily_cache."""
    datetime.strptime(date_str, "%Y-%m-%d")
    cid = _safe_id(character_id)
    if (
        not isinstance(filename, str)
        or not filename
        or Path(filename).name != filename
        or Path(filename).suffix.lower() not in _ALLOWED_MEDIA_EXTS
    ):
        raise ValueError("图片文件名格式不正确")
    base = (Path(data_dir) / "daily_cache").resolve()
    target = (base / date_str / cid / filename).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        return None
    return target


def read_daily_manifest(cache_dir: Path, date_str: str, character_id: str) -> list[dict[str, Any]]:
    manifest = Path(cache_dir) / date_str / _safe_id(character_id) / "manifest.json"
    if not manifest.exists():
        return []
    try:
        rows = json.loads(manifest.read_text(encoding="utf-8"))
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def manifest_image_map(data_dir: Path, date_str: str, character_id: str) -> dict[str, str]:
    """Return {block_id: image_filename} for valid cached images still present on disk."""
    cache_dir = Path(data_dir) / "daily_cache"
    result: dict[str, str] = {}
    for row in read_daily_manifest(cache_dir, date_str, character_id):
        if not isinstance(row, dict) or row.get("valid") is False:
            continue
        bid = str(row.get("block_id") or "")
        raw_path = str(row.get("image_path") or "")
        if not bid or not raw_path:
            continue
        p = Path(raw_path)
        if p.is_file():
            result[bid] = p.name
    return result


def _ollama_keepalive(ollama_url: str, models: list[str], keep: str, timeout: float = 2.0) -> None:
    if not ollama_url or not models:
        return
    base = ollama_url.rstrip("/")
    for model in models:
        try:
            if model in _OLLAMA_EMBED_MODELS:
                body = json.dumps({"model": model, "input": "hi", "keep_alive": keep}).encode()
                path = "/api/embed"
            else:
                body = json.dumps({
                    "model": model, "prompt": "hi", "stream": False,
                    "keep_alive": keep, "think": False, "options": {"num_predict": 1},
                }).encode()
                path = "/api/generate"
            req = urllib.request.Request(
                base + path, data=body, headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp.read()
        except Exception:
            continue


def _weather_visual_hint(weather: str, block: dict[str, Any]) -> str:
    """将行程天气转成简短英文画面标签。"""
    if block.get("is_indoor"):
        return ""
    text = weather.casefold()
    if any(tag in text for tag in ("雨", "rain", "降水")):
        return "rainy sky, wet pavement"
    if any(tag in text for tag in ("雪", "snow")):
        return "snowy sky, softly falling snow"
    if any(tag in text for tag in ("晴", "sun", "clear")):
        return "sunny sky, warm daylight"
    if any(tag in text for tag in ("云", "阴", "cloud", "overcast")):
        return "soft cloudy daylight"
    return ""


class ComfyLifeBridge:
    """Thread-safe orchestrator binding CityLife schedules & ComfyUI rendering."""

    def __init__(
        self,
        data_dir: Path,
        workflows_dir: Path | None = None,
        *,
        comfy_url: str = "http://127.0.0.1:8188",
        ollama_url: str = "http://127.0.0.1:11434",
        ollama_evict_models: tuple[str, ...] = ("qwen2.5:7b", "bge-m3"),
        python_exe: str = "",
        main_py: str = "",
        extra_args: tuple[str, ...] = (),
        min_free_mb: int = 5500,
        query_fn: Any = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.cache_dir = self.data_dir / "daily_cache"
        self.workflows_dir = Path(workflows_dir) if workflows_dir else (Path(__file__).resolve().parents[1] / "workflows")
        self.comfy_url = comfy_url.rstrip("/")
        self.ollama_url = ollama_url.rstrip("/")
        self.ollama_evict_models = list(ollama_evict_models)
        self.python_exe = python_exe.strip()
        self.main_py = main_py.strip()
        self.extra_args = list(extra_args)
        self.min_free_mb = min_free_mb
        self.query_fn = query_fn
        self.scene_lookup = None
        self.last_render = {"render_status": "policy_skipped", "reason": "尚未请求生图"}
        self._render_lock = threading.Lock()

    def build_policy(self, settings: dict[str, Any]) -> RenderSchedulePolicy:
        start = str(settings.get("image_window_start") or "always").strip()
        end = str(settings.get("image_window_end") or "always").strip()
        if start == end:
            start = end = "always"
        allow_missing = bool(settings.get("auto_fill_images", False))
        return RenderSchedulePolicy(
            render_window_start=start,
            render_window_end=end,
            allow_auto_render_on_missing=allow_missing,
        )

    def invalidate_after(
        self, character_id: str, date_str: str, start_at_or_after: str, keep_poi_id: str | None = None
    ) -> int:
        folder = self.cache_dir / date_str / _safe_id(character_id)
        if not (folder / "manifest.json").exists():
            return 0
        try:
            naive_start = datetime.fromisoformat(str(start_at_or_after)).replace(tzinfo=None).isoformat()
        except ValueError:
            naive_start = str(start_at_or_after)
        return invalidate_conflicting_images(
            self.cache_dir, date_str, _safe_id(character_id), naive_start, keep_poi_id=keep_poi_id
        )

    def get_existing_or_fallback(
        self, character_id: str, date_str: str, block_id: str, mood: str = "发呆"
    ) -> Path | None:
        cid = _safe_id(character_id)
        for row in read_daily_manifest(self.cache_dir, date_str, cid):
            if row.get("valid") is not False and row.get("block_id") == block_id:
                p = Path(str(row.get("image_path") or ""))
                if p.is_file():
                    return p
        gallery_dir = self.data_dir / "mood_gallery" / cid
        if (gallery_dir / "index.json").is_file():
            try:
                fb = select_fallback_image(gallery_dir, mood)
                if fb and Path(fb).is_file():
                    return Path(fb)
            except Exception:
                return None
        return None

    def _prepare_temp_workflow(self, character_id: str, model_family: str) -> Path:
        family = "sdxl" if str(model_family).lower() == "sdxl" else "anima"
        src = self.workflows_dir / (f"{family}_life_api.json")
        wf = json.loads(src.read_text(encoding="utf-8-sig"))
        preset = CHARACTER_VISUAL_PRESETS.get(character_id, CHARACTER_VISUAL_PRESETS["hajimi"])
        if family == "anima":
            if "90" in wf and wf["90"].get("class_type") == "LoraLoader":
                wf["90"]["inputs"]["lora_name"] = preset["lora_name"]
                wf["90"]["inputs"]["strength_model"] = preset["lora_strength_model"]
                wf["90"]["inputs"]["strength_clip"] = preset["lora_strength_clip"]
            if "95" in wf and wf["95"].get("class_type") == "LoraLoader":
                wf["95"]["inputs"]["lora_name"] = preset["style_lora"]
                wf["95"]["inputs"]["strength_model"] = preset["style_strength"]
                wf["95"]["inputs"]["strength_clip"] = preset["style_strength"]
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix="wf_", suffix=".json", dir=str(self.cache_dir))
        os.close(fd)
        Path(tmp_name).write_text(json.dumps(wf, ensure_ascii=False), encoding="utf-8")
        return Path(tmp_name)

    def _resolve_outfit(self, character_id: str, block: dict[str, Any]) -> tuple[str, str]:
        outfit_prompt = str(block.get("outfit_prompt_en") or "").strip()
        outfit_sig = str(block.get("outfit_sig") or "").strip()
        if not outfit_prompt or not outfit_sig:
            outfit_lookup = getattr(self, "outfit_lookup", None)
            if callable(outfit_lookup):
                try:
                    res = outfit_lookup(character_id, block)
                    if isinstance(res, tuple):
                        if not outfit_prompt and len(res) >= 1:
                            outfit_prompt = str(res[0] or "").strip()
                        if not outfit_sig and len(res) >= 2:
                            outfit_sig = str(res[1] or "").strip()
                    elif isinstance(res, str) and not outfit_prompt:
                        outfit_prompt = res.strip()
                except Exception:
                    pass
        if outfit_prompt:
            try:
                from .wardrobe import sanitize_outfit_prompt
                outfit_prompt = sanitize_outfit_prompt(outfit_prompt)
            except Exception:
                pass
        if outfit_prompt and not outfit_sig:
            import hashlib
            outfit_sig = hashlib.sha256(outfit_prompt.encode("utf-8")).hexdigest()[:10]
        return outfit_prompt, outfit_sig

    def _compose_prompt(
        self,
        character_id: str,
        block: dict[str, Any],
        weather_summary: str,
        model_family: str,
        mood_context: dict[str, Any] | None = None,
        outfit_prompt: str | None = None,
    ) -> str:
        preset = CHARACTER_VISUAL_PRESETS.get(character_id, CHARACTER_VISUAL_PRESETS["hajimi"])
        base = preset["sdxl_prompt"] if str(model_family).lower() == "sdxl" else preset["base_prompt"]
        scene = str(block.get("scene_hint_en") or "").strip()
        if not scene:
            indoor = "indoor" if block.get("is_indoor") else "outdoor urban scenery"
            scene = f"{indoor}, candid daily life slice"
        mood_raw = str(block.get("mood") or "平静")
        mood_en = _MOOD_TAGS.get(mood_raw, "gentle natural expression")
        emotion_comfy = ""
        if isinstance(mood_context, dict) and not block.get("is_commission"):
            emotion_comfy = str(mood_context.get("comfy_tags") or "").strip()
        weather_source = weather_summary
        if block.get("block_kind") == "travel":
            activity = str(block.get("activity") or "")
            marker = "当地天气："
            if marker in activity:
                weather_source = activity.split(marker, 1)[1].split("，", 1)[0]
        weather_hint = _weather_visual_hint(weather_source, block)
        prompt = block.get("scene_prompt")
        scene_lookup = getattr(self, "scene_lookup", None)
        if not prompt and scene_lookup:
            prompt = scene_lookup(block)
        if outfit_prompt is None:
            outfit_prompt, _ = self._resolve_outfit(character_id, block)
        if block.get("meetup_id") and block.get("status") != "cancelled":
            base = base.replace("1girl, solo", "two companions").replace(", solo,", ", ")
            scene += ", two companions together, candid interaction, shared activity, medium wide shot"
        from .wardrobe import sanitize_outfit_prompt
        return ", ".join(part for part in (base, sanitize_outfit_prompt(outfit_prompt or ""), scene, prompt, mood_en, emotion_comfy, weather_hint) if part)


    @staticmethod
    def _normalise_mood(raw: str) -> str:
        mapping = {
            "愉快": "开心",
            "明快": "开心",
            "惊喜": "开心",
            "轻快": "开心",
            "悠闲": "慵懒",
            "安稳": "慵懒",
            "放松": "慵懒",
            "疲惫": "犯困",
            "低落": "委屈",
            "有点委屈": "委屈",
            "平静": "发呆",
            "专注": "发呆",
        }
        text = str(raw or "").strip()
        if text in ALLOWED_FALLBACK_MOODS:
            return text
        return mapping.get(text, "发呆")

    def render_plan_blocks(
        self,
        character_id: str,
        date_str: str,
        blocks: list[dict[str, Any]],
        weather_summary: str = "",
        *,
        settings: dict[str, Any],
        now_dt: datetime | None = None,
        max_blocks: int = 2,
        mood_context: dict[str, Any] | None = None,
    ) -> int:
        """Render missing highlight/planned blocks when enabled & permitted by schedule policy."""
        if not bool(settings.get("enable_comfy_render", False)):
            return 0
        ordered = sorted(
            [b for b in blocks if b.get("status") not in {"cancelled", "completed"}],
            key=lambda b: (0 if b.get("is_highlight") else 1, str(b.get("start_at", ""))),
        )
        rendered = 0
        for blk in ordered:
            if rendered >= max_blocks:
                break
            cid = _safe_id(character_id)
            bid = str(blk.get("block_id") or "")
            if any(r.get("valid") is not False and r.get("block_id") == bid for r in read_daily_manifest(self.cache_dir, date_str, cid)):
                continue
            path = self.ensure_block_image(
                cid,
                date_str,
                blk,
                weather_summary,
                settings=settings,
                now_dt=now_dt,
                allow_render=True,
                mood_context=mood_context,
            )
            if path and path.is_relative_to((self.cache_dir / date_str / cid).resolve()):
                rendered += 1
        return rendered

    def ensure_block_image(self, *args, **kwargs):
        """Legacy callers expect a Path and rely on render exceptions."""
        return self.ensure_block_image_result(*args, **kwargs, raise_errors=True)["path"]

    def ensure_block_image_result(self, *args, raise_errors=False, **kwargs):
        try:
            path, status, reason = self._render_block(*args, **kwargs)
        except Exception as exc:
            path, status, reason = None, "render_failed", f"生图失败 ({type(exc).__name__})"
            self.last_render = dict(render_status=status, reason=reason)
            if raise_errors:
                raise
        result = dict(render_status=status, reason=reason)
        self.last_render = result
        return dict(result, path=path)

    def _render_block(
        self,
        character_id: str,
        date_str: str,
        block: dict[str, Any],
        weather_summary: str = "",
        *,
        settings: dict[str, Any],
        now_dt: datetime | None = None,
        allow_render: bool = True,
        mood_context: dict[str, Any] | None = None,
    ) -> tuple[Path | None, str, str]:
        """Return path, status and reason for a single block."""
        cid = _safe_id(character_id)
        block_id = str(block.get("block_id") or "")
        if not block_id:
            return None, "render_failed", "缺少活动编号"
        mood_raw = str(block.get("mood") or "")
        if not mood_raw and isinstance(mood_context, dict) and not block.get("is_commission"):
            mood_raw = str(mood_context.get("hint") or "")
        mood_tag = self._normalise_mood(mood_raw)
        outfit_prompt, _ = self._resolve_outfit(cid, block)
        folder = self.cache_dir / date_str / cid
        for row in read_daily_manifest(self.cache_dir, date_str, cid):
            if row.get("valid") is not False and row.get("block_id") == block_id:
                p = Path(str(row.get("image_path") or ""))
                if p.is_file():
                    return p, "cache_hit", "复用已缓存图片"

        if not allow_render or not bool(settings.get("enable_comfy_render", False)):
            return self.get_existing_or_fallback(cid, date_str, block_id, mood_tag), "policy_skipped", "未授权或未启用生图"

        policy = self.build_policy(settings)
        curr = (now_dt or datetime.now()).replace(tzinfo=None)
        action = decide_render_action(curr, has_images_for_today=False, policy=policy)
        if action != "render":
            return self.get_existing_or_fallback(cid, date_str, block_id, mood_tag), "policy_skipped", "当前不在生图时间窗"

        model_family = "sdxl" if str(settings.get("model_family", "anima")).lower() == "sdxl" else "anima"
        start_raw = str(block.get("start_at") or f"{date_str}T09:00:00")
        start_naive = datetime.fromisoformat(start_raw).replace(tzinfo=None).isoformat()
        positive = self._compose_prompt(
            cid, block, weather_summary, model_family, mood_context=mood_context, outfit_prompt=outfit_prompt
        )

        with self._render_lock:
            # Re-check inside lock to avoid duplicate renders
            for row in read_daily_manifest(self.cache_dir, date_str, cid):
                if row.get("valid") is not False and row.get("block_id") == block_id:
                    p = Path(str(row.get("image_path") or ""))
                    if p.is_file():
                        return p, "cache_hit", "复用已缓存图片"

            tmp_wf = self._prepare_temp_workflow(cid, model_family)
            comfy = ComfyProcess(self.comfy_url, request_timeout=5)
            spawned = False
            try:
                _ollama_keepalive(self.ollama_url, self.ollama_evict_models, "0s")
                try:
                    comfy.connect_existing(timeout_sec=5)
                except Exception:
                    if self.python_exe and self.main_py:
                        host_port = self.comfy_url.split("://", 1)[-1].split("/")[0]
                        host, _, port_str = host_port.partition(":")
                        comfy.spawn_headless(
                            python_exe=self.python_exe,
                            main_py=self.main_py,
                            extra_args=self.extra_args,
                            host=host or "127.0.0.1",
                            port=int(port_str or 8188),
                            timeout_sec=120,
                        )
                        spawned = True
                    else:
                        raise
                runner = WorkflowRunner(
                    comfy,
                    tmp_wf,
                    positive_node_id="67",
                    negative_node_id="71",
                    seed_node_id="70",
                    cache_dir=self.cache_dir,
                    lock_path=self.cache_dir / "city_life_vram.lock",
                    min_free_mb=self.min_free_mb,
                    query_fn=self.query_fn,
                    model_family=model_family,
                )
                records = runner.render(
                    date_str=date_str,
                    character_id=cid,
                    block_id=block_id,
                    poi_id=str(block.get("poi_id") or "city"),
                    view_mode="third_person",
                    mood=mood_tag,
                    start_at=start_naive,
                    positive=positive,
                    negative=DEFAULT_NEGATIVE_PROMPT,
                )
                if records:
                    return Path(records[0]["image_path"]), "rendered", "生图完成"
            finally:
                tmp_wf.unlink(missing_ok=True)
                if spawned:
                    comfy.stop()
                _ollama_keepalive(self.ollama_url, self.ollama_evict_models, "30m")
        return self.get_existing_or_fallback(cid, date_str, block_id, mood_tag), "render_failed", "工作流未返回图片"
