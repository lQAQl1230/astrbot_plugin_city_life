"""Bedtime snapshot. Only run from the scheduled life tick."""
import json
from urllib.parse import urlencode
from .comfy_bridge import manifest_image_map


def evening(engine, cid, now):
    store = engine.storage
    day = now.date().isoformat()
    key = f"journal:{cid}:{day}"
    if now.hour >= 22 and store.get_setting(key):
        return
    start_key = "opening_axes:" + cid
    opening = store.get_setting(start_key, {})
    if now.hour < 22 and opening.get("day") == day:
        return
    axes = engine._fetch_emotion_mood_hint(cid).get("axes") or {}
    if now.hour < 22:
        store.set_setting(start_key, {"day": day, "axes": axes})
        return
    plan = store.load_plan(cid, day)
    if not plan:
        return
    outfit = engine.get_character_ootd(cid, now, mutate=False) or {}
    lines = []
    if outfit.get("outfit_name"):
        lines.append("今天穿了" + outfit["outfit_name"])
    care = store.get_setting(f"care:{cid}:{day}")
    images = manifest_image_map(engine.data_dir, day, cid)
    visits = [b for b in plan.blocks if b.status != "cancelled" and b.start_at <= now.isoformat()]
    with store._connect() as db:
        row = db.execute("SELECT value FROM meta WHERE key=?", ("trpg_state:"+cid,)).fetchone()
        stories = json.loads(row[0]).get("recent_stories", []) if row else []
        for story in stories:
            if story.get("date")==day and story.get("tier") in ("crit_success","crit_failure"):
                lines.append(story.get("causal_text",""))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='visited_shops'").fetchone():
            favorite = dict(db.execute("SELECT shop_id,name FROM visited_shops WHERE character_id=? AND tier='resident'", (cid,)))
            lines.extend("又去了" + favorite[b.poi_id] for b in visits if b.poi_id in favorite)
        lines.extend(r[0] for r in db.execute("SELECT note FROM ledger_entries WHERE operation_key=?", (f"lifestyle:{day}:{cid}",)))
    for text in store.get_setting(f"road:{cid}:{day}", []):
        lines.append(text)
    if care:
        lines.append(care)
    if not lines and visits:
        lines.append(visits[-1].activity)
    first = opening.get("axes", {}) if opening.get("day") == day else {}
    labels = dict(valence="愉悦",calmness="松弛",hurt="委屈",anger="生气",energy="精力",social_drive="倾诉")
    changes = [label + ("↑" if axes[k]>first[k] else "↓" if axes[k]<first[k] else "→")
               for k,label in labels.items() if k in first and k in axes]
    best = max((b for b in visits if images.get(b.block_id)), default=None,
               key=lambda b:(bool(b.meetup_id), b.start_at))
    url = "/media?" + urlencode(dict(date=day, character_id=cid, file=images[best.block_id])) if best else ""
    card = {"day":day, "lines":list(dict.fromkeys(filter(None,lines))),"changes":changes,"image_url":url}
    with store._connect(immediate=True) as db:
        db.execute("INSERT OR IGNORE INTO meta(key,value) VALUES (?,?)",(key,json.dumps(card,ensure_ascii=False)))

