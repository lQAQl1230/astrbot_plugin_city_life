"""Local, read-only gallery built from completed ComfyUI outputs."""
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
import json

from . import invites, pocket
from .models import now_in_tz, parse_iso_dt
from .comfy_bridge import _safe_id


def scan(data_dir, cid, day):

    if (not isinstance(cid, str) or not cid or cid in {".", ".."}
            or any(c in cid for c in '/\\:\x00') or cid.endswith((" ", "."))):
        return []
    try:
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            return []
        folder = Path(data_dir).resolve() / "daily_cache" / day / cid
        manifest = folder / "manifest.json"
        if manifest.resolve() != manifest or not manifest.is_file() or manifest.stat().st_size>4_000_000:
            return []
        rows = json.loads(manifest.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError, RuntimeError):
        return []

    if not isinstance(rows, list):
        return []
    fields = ("block_id", "poi_id", "mood", "start_at")
    images = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
    found = {}
    for row in reversed(rows):
        if not isinstance(row, dict) or row.get("valid", True) is not True:
            continue
        raw = row.get("image_path")
        if not isinstance(raw, str) or not raw or not row.get("block_id") or not all(isinstance(row.get(k,""),str) for k in fields):
            continue
        if len(raw)>2048 or any(ord(x)<32 for x in raw):
            continue
        path = folder / raw
        if any(ch in path.name for ch in (":","?","#")) or path.parent != folder or path.suffix.lower() not in images:
            continue
        try:
            if path.resolve(strict=True) != path or not path.is_file() or not 0 < path.stat().st_size <= 32*1024*1024:
                continue
        except (OSError, ValueError, RuntimeError):
            continue
        found.setdefault(path, {**{k: row.get(k,"")[:180] for k in fields}, "file": path.name})
        if row["block_id"].startswith("draw:") and isinstance(row.get("title"), str):
            found[path].setdefault("title", row["title"][:180])
    return sorted(found.values(),key=lambda row:row["start_at"],reverse=True)

def same_day(rows, day, tz):
    for row in rows:
        try:
            if datetime.fromtimestamp(row["at"], tz).date().isoformat()==day:
                yield row
        except (OSError,KeyError,TypeError,ValueError,OverflowError):
            continue


def browse(engine, data, *, photos_only=False):
    if not isinstance(data,dict) or set(data)-{"character_id","day","travel","page"}:
        raise ValueError("invalid album")
    cid=_safe_id(data.get("character_id"))
    if not engine.storage.load_profile(cid):
        raise ValueError("unknown role")
    now=now_in_tz(engine.tz_name)
    chosen=data.get("day","")
    travel=data.get("travel",False)
    page=data.get("page",0)
    if type(page) is not int or not 0<=page<=100000 or type(travel) is not bool:
        raise ValueError("invalid filter")
    if not isinstance(chosen,str):
        raise ValueError("invalid day")
    if chosen:
        start=date.fromisoformat(chosen)
        if start.isoformat()!=chosen or start>now.date():
            raise ValueError("invalid day")
    else:
        start=now.date()
    photos=[]
    for offset in range(1 if chosen else 30):
        day=(start-timedelta(days=offset)).isoformat()
        rows=scan(engine.data_dir,cid,day)
        if not rows:
            continue
        plan=engine.storage.load_plan(cid,day)
        blocks={x.block_id:x for x in plan.blocks} if plan else {}
        for row in rows:
            try:
                when=parse_iso_dt(row["start_at"],engine.tz_name) if row["start_at"] else None
            except (ValueError,OverflowError):
                continue
            if when and (when>now or when.date().isoformat()!=day):
                continue
            bid=row["block_id"]
            block=blocks.get(bid)
            if block and block.status=="cancelled":
                continue
            if block:
                try:
                    start_time=parse_iso_dt(block.start_at,engine.tz_name)
                    if when is None and start_time>now:
                        continue
                    if (row["poi_id"] and block.poi_id!=row["poi_id"]) or (when and start_time!=when):
                        block=None
                except (ValueError,TypeError,OverflowError):
                    block=None
            on_trip=bid.startswith("travel:") or bool(block and (block.trip_id or block.block_kind=="travel"))
            if travel and not on_trip:
                continue
            drawing = bid.startswith("draw:")
            photos.append(dict(day=day,start_at=row["start_at"],travel=on_trip,
                end_at=block.end_at if block else "",poi_name="灵感画室" if drawing else block.poi_name if block else ("旅途留影" if on_trip else "城市留影"),
                activity=(row.get("title") or "画室作品") if drawing else block.activity if block else "",mood=row["mood"][:40],
                url="/media?"+urlencode(dict(date=day,character_id=cid,file=row["file"]))))
    if photos_only:
        return photos
    groups={}
    for photo in photos[page*12:page*12+12]:
        groups.setdefault(photo["day"],dict(day=photo["day"],photos=[]))["photos"].append(photo)
    if groups:
        with engine.storage._connect() as db:
            box=pocket._load(db)
            state=invites.load(db,cid)
        names={p.character_id:p.display_name or p.character_id for p in engine.storage.list_profiles()}
        for day,g in groups.items():
            def today(rows):
                return same_day(rows,day,now.tzinfo)
            g["notes"]=[r["text"] for r in today(box.get("notes",{}).get(cid,[]))]
            g["films"]=[r["title"] for r in today(state.get("film_entries",[])) if r.get("title")] if state.get("film_enabled") else []
            g["moments"]=[dict(peer=names.get(r["peer"],"伙伴"),kind=r["kind"],topic=r.get("topic",""))
                          for r in today(box.get("shared",{}).get(cid,[]))]
    return dict(character_id=cid,total=len(photos),page=page,today=now.date().isoformat(),groups=list(groups.values()))
