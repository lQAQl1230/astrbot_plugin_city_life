"""4D anti-homogenization composition engine & cloud natural-language appearance adapter."""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

_HIST_LOCK = threading.RLock()
_MAX_HISTORY = 12

SHOT_SIZES: list[dict[str, Any]] = [
    {"id": "close_up", "prompt": "close-up portrait, expressive face and hands", "allow_meetup": False, "outdoor_only": False},
    {"id": "upper_body", "prompt": "upper body shot, natural candid framing", "allow_meetup": True, "outdoor_only": False},
    {"id": "cowboy_shot", "prompt": "three-quarter cowboy shot, lively posture", "allow_meetup": True, "outdoor_only": False},
    {"id": "full_body", "prompt": "full body shot, showing outfit and surroundings", "allow_meetup": True, "outdoor_only": False},
    {"id": "wide_env", "prompt": "wide environmental shot, character nestled in rich scenery", "allow_meetup": True, "outdoor_only": False},
]

CAMERA_ANGLES: list[dict[str, Any]] = [
    {"id": "eye_three_quarter", "prompt": "three-quarter side view, eye-level lens", "forbid_shots": ()},
    {"id": "high_angle", "prompt": "gentle high-angle shot looking slightly down", "forbid_shots": ()},
    {"id": "low_angle", "prompt": "subtle low-angle perspective, airy depth", "forbid_shots": ("close_up",)},
    {"id": "over_shoulder", "prompt": "over-the-shoulder candid perspective", "forbid_shots": ("full_body",)},
    {"id": "looking_back", "prompt": "back-view turning head to glance over shoulder", "forbid_shots": ("close_up",)},
    {"id": "side_profile", "prompt": "soft side profile framing with shallow depth of field", "forbid_shots": ()},
]

ACTION_POSES: list[dict[str, Any]] = [
    {"id": "sip_drink", "prompt": "holding a warm cup with both hands, relaxed gaze", "shots": ("close_up", "upper_body", "cowboy_shot"), "indoor_pref": True},
    {"id": "chin_rest", "prompt": "resting chin on hand by a table or window, thoughtful smile", "shots": ("close_up", "upper_body"), "indoor_pref": True},
    {"id": "browse_note", "prompt": "glancing down at a notebook or phone in hand", "shots": ("close_up", "upper_body", "cowboy_shot"), "indoor_pref": None},
    {"id": "stroll_step", "prompt": "mid-stride walking candidly, hair swaying gently", "shots": ("cowboy_shot", "full_body", "wide_env"), "indoor_pref": False},
    {"id": "window_gaze", "prompt": "leaning near a window watching outside scenery", "shots": ("upper_body", "cowboy_shot", "wide_env"), "indoor_pref": True},
    {"id": "stretch_relax", "prompt": "stretching arms lightly with a carefree expression", "shots": ("upper_body", "cowboy_shot", "full_body"), "indoor_pref": None},
    {"id": "carry_bag", "prompt": "carrying a small tote bag, pausing to look around curiously", "shots": ("cowboy_shot", "full_body", "wide_env"), "indoor_pref": False},
    {"id": "chat_laugh", "prompt": "gesturing naturally mid-conversation with a bright laugh", "shots": ("upper_body", "cowboy_shot", "wide_env"), "indoor_pref": None},
]

CLOUD_CHARACTER_APPEARANCE: dict[str, str] = {
    "hajimi": "an anime girl with long blue-to-purple gradient hair, cat ears, twin hair buns, ahoge, and heterochromatic red and yellow eyes",
    "dafeiyu": "an anime girl with long deep-blue hair fading to cyan tips, ahoge, blue eyes, whale-fin ear accessories with cyan ribbons, thin round glasses, and a blue whale tail",
    "gpt": "an anime silver-dragon girl with very long lavender-tinted white hair, pointed ears, purple eyes, curved white dragon horns, translucent pale purple dragon wings, dragon tail, and a floral crescent hair ornament",
    "mang": "an anime girl with long wavy warm-orange hair, warm amber eyes, an orange sunburst flower hair ornament with black-and-white ribbon tassel, gentle quiet expression",
}


def lighting_for_time_weather(start_at: str, weather_summary: str, is_indoor: bool) -> dict[str, str]:
    hour = 12
    try:
        hour = datetime.fromisoformat(start_at[:19]).hour
    except Exception:
        pass
    w = str(weather_summary or "")
    if any(k in w for k in ("雨", "雷", "阵雨")):
        return {"id": "rainy_glow", "prompt": "rainy day ambience, soft cool window reflections and raindrops, cozy warm indoor contrast" if is_indoor else "rainy street reflections, holding a clear umbrella, soft cool overcast light"}
    if 5 <= hour < 10:
        return {"id": "morning_sun", "prompt": "crisp morning sunlight streaming diagonally, fresh warm highlights"}
    if 10 <= hour < 16:
        return {"id": "afternoon_dappled", "prompt": "bright dappled afternoon light, soft airy shadows"}
    if 16 <= hour < 19:
        return {"id": "golden_hour", "prompt": "warm golden-hour sunset backlight, soft amber rim light"}
    return {"id": "night_warm", "prompt": "cozy evening warm desk lamp glow and soft night bokeh" if is_indoor else "evening city streetlights bokeh, warm neon glow against twilight sky"}


class CompositionPlanner:
    """Selects non-repetitive 4D compositions based on recent committed renders."""

    def __init__(self, cache_dir: Path | str):
        self.path = Path(cache_dir) / "composition_history.json"

    def _load(self) -> dict[str, list[dict[str, str]]]:
        if not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def _save(self, data: dict[str, list[dict[str, str]]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def recent_for(self, character_id: str) -> list[dict[str, str]]:
        with _HIST_LOCK:
            return list(self._load().get(character_id) or [])[-_MAX_HISTORY:]

    def record_committed(self, character_id: str, comp: dict[str, str]) -> None:
        if not comp or not comp.get("signature"):
            return
        with _HIST_LOCK:
            data = self._load()
            rows = list(data.get(character_id) or [])
            rows.append({
                "signature": comp["signature"],
                "shot": comp.get("shot", ""),
                "angle": comp.get("angle", ""),
                "pose": comp.get("pose", ""),
                "lighting": comp.get("lighting", ""),
            })
            data[character_id] = rows[-_MAX_HISTORY:]
            self._save(data)

    def pick(
        self,
        character_id: str,
        block: dict[str, Any],
        weather_summary: str,
        seed_hint: str = "",
    ) -> dict[str, str]:
        is_indoor = bool(block.get("is_indoor", False))
        is_meetup = bool(block.get("meetup_id") and block.get("status") != "cancelled")
        start_at = str(block.get("start_at") or "")
        lighting = lighting_for_time_weather(start_at, weather_summary, is_indoor)

        history = self.recent_for(character_id)
        recent_sigs = {r.get("signature") for r in history[-_MAX_HISTORY:]}
        recent_3d = {f"{r.get('shot', '')}|{r.get('angle', '')}|{r.get('pose', '')}" for r in history[-6:]}
        shot_counts: dict[str, int] = {}
        angle_counts: dict[str, int] = {}
        pose_counts: dict[str, int] = {}
        for r in history:
            shot_counts[r.get("shot", "")] = shot_counts.get(r.get("shot", ""), 0) + 1
            angle_counts[r.get("angle", "")] = angle_counts.get(r.get("angle", ""), 0) + 1
            pose_counts[r.get("pose", "")] = pose_counts.get(r.get("pose", ""), 0) + 1

        candidates: list[tuple[int, dict[str, Any], dict[str, Any], dict[str, Any]]] = []
        for s in SHOT_SIZES:
            if is_meetup and not s["allow_meetup"]:
                continue
            for a in CAMERA_ANGLES:
                if s["id"] in a["forbid_shots"]:
                    continue
                for p in ACTION_POSES:
                    if s["id"] not in p["shots"]:
                        continue
                    if is_indoor and p["indoor_pref"] is False:
                        continue
                    if (not is_indoor) and p["indoor_pref"] is True and s["id"] == "wide_env":
                        continue
                    sig = f"{s['id']}|{a['id']}|{p['id']}|{lighting['id']}"
                    sig3 = f"{s['id']}|{a['id']}|{p['id']}"
                    penalty = (
                        (60 if sig in recent_sigs else 0)
                        + (30 if sig3 in recent_3d else 0)
                        + shot_counts.get(s["id"], 0) * 6
                        + angle_counts.get(a["id"], 0) * 5
                        + pose_counts.get(p["id"], 0) * 4
                    )
                    if is_meetup and p["id"] == "chat_laugh":
                        penalty -= 3
                    candidates.append((penalty, s, a, p))

        if not candidates:
            s, a, p = SHOT_SIZES[1], CAMERA_ANGLES[0], ACTION_POSES[2]
        else:
            min_pen = min(c[0] for c in candidates)
            best = [c for c in candidates if c[0] <= min_pen + 3]
            h = int(hashlib.sha256(f"{character_id}:{seed_hint}:{len(history)}".encode("utf-8")).hexdigest()[:8], 16)
            _, s, a, p = best[h % len(best)]

        sig = f"{s['id']}|{a['id']}|{p['id']}|{lighting['id']}"
        prompt = ", ".join(part for part in (s["prompt"], a["prompt"], p["prompt"], lighting["prompt"]) if part)
        return {
            "signature": sig,
            "shot": s["id"],
            "angle": a["id"],
            "pose": p["id"],
            "lighting": lighting["id"],
            "prompt": prompt,
        }


def build_cloud_natural_prompt(
    character_id: str,
    outfit_prompt: str,
    scene: str,
    mood_en: str,
    composition_prompt: str,
    weather_hint: str,
    is_meetup: bool = False,
) -> str:
    """Clean natural-language prompt for cloud models (no LoRA triggers or booru weight syntax)."""
    appearance = CLOUD_CHARACTER_APPEARANCE.get(
        character_id,
        "a cute stylized anime companion girl with crisp lineart and warm expressive eyes",
    )
    subject = f"{appearance}, accompanied by a friendly roommate companion" if is_meetup else appearance
    parts = [
        f"Warm Japanese slice-of-life anime illustration of {subject}.",
        f"Wearing {outfit_prompt}." if outfit_prompt else "",
        f"Scene: {scene}." if scene else "",
        f"Composition & camera: {composition_prompt}." if composition_prompt else "",
        f"Mood: {mood_en}." if mood_en else "",
        f"Weather & atmosphere: {weather_hint}." if weather_hint else "",
        "Clean illustration with zero embedded text, no speech bubbles, no watermarks.",
    ]
    return " ".join(p for p in parts if p)
