"""日程变更作废和情绪图库补位。"""

import json
from pathlib import Path
import secrets

from .vram_guard import GlobalVramLock
from .workflow_runner import atomic_json, cache_folder, read_manifest, schedule_time

ALLOWED_FALLBACK_MOODS = ("开心", "慵懒", "犯困", "委屈", "发呆")


def invalidate_conflicting_images(cache_dir, date_str, character_id,
                                  start_at_or_after, keep_poi_id=None) -> int:
    """作废阈值之后的冲突图。旧清单缺失时间时保守作废。"""
    folder = cache_folder(cache_dir, date_str, character_id)
    threshold = schedule_time(start_at_or_after, date_str)
    folder.mkdir(parents=True, exist_ok=True)
    with GlobalVramLock(folder / ".manifest.lock"):
        records = read_manifest(folder)
        changed = 0
        for record in records:
            if record.get("source") == "draw_studio":
                continue
            if keep_poi_id is not None and record.get("poi_id") == keep_poi_id:
                continue
            start_at = record.get("start_at")
            if start_at is not None and schedule_time(start_at, date_str) < threshold:
                continue
            if record.get("valid", True):
                record["valid"] = False
                changed += 1
        atomic_json(folder / "manifest.json", records)
        return changed


def select_fallback_image(gallery_dir, mood) -> Path | None:
    """从匹配情绪且实际存在的图库条目中随机选择。"""
    if mood not in ALLOWED_FALLBACK_MOODS:
        mood = "发呆"
    folder = Path(gallery_dir).resolve()
    try:
        entries = json.loads((folder / "index.json").read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            raise ValueError("图库 index.json 应为数组")
        candidates = []
        for entry in entries:
            moods = entry.get("moods", [])
            if mood not in moods:
                continue
            path = (folder / entry["image_path"]).resolve()
            if not path.is_relative_to(folder):
                raise ValueError("图库路径不能越过图库目录")
            if path.is_file():
                candidates.append(path)
        return secrets.choice(candidates) if candidates else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError("读取情绪图库失败，请检查 index.json 和图片路径") from exc
