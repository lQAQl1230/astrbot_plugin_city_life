"""Character-local activities for the phone's idle windows."""
import json
import re
import threading
from datetime import datetime

try:
    from astrbot.api import logger
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
    logger = _NullLogger()

from . import douyin_browse, memo, music_room, novel, song_engine, takeout_market
from .models import now_in_tz

KEY = "phone_auto:v1:"
FLAGS = dict(novel_auto=True, novel_fetch_public=False, music_auto=True,
             auto_sing_render=False, memo_auto=True,
             takeout_auto=True, market_auto=True)
COUNTERS = dict(novel_today=2, music_today=2, sing_today=1, memo_today=3,
                takeout_today=1, market_today=1)
from . import public_catalog as catalog
PUBLIC_BOOKS = tuple((b["id"],b["title"],b["url"]) for b in catalog.CATALOG)

def view(db, cid, today=""):
    state = dict(FLAGS, **dict.fromkeys(COUNTERS, 0), daily_day="", last_block_key="",
                 last_action="", last_at="", turn=0, fetched_urls=[])
    row = db.execute("SELECT value FROM meta WHERE key=?", (KEY + cid,)).fetchone()
    if row:
        state.update(json.loads(row[0]))
    if today and today > state["daily_day"]:
        state.update(dict.fromkeys(COUNTERS, 0), daily_day=today)
    return state


def _save(db, cid, state):
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
               (KEY + cid, json.dumps(state, ensure_ascii=False)))


def update_settings(db, cid, **flags):
    if not flags or flags.keys() - FLAGS.keys() or any(type(value) is not bool for value in flags.values()):
        raise ValueError("自主行为设置须为布尔值")
    state = view(db, cid)
    state.update(flags)
    _save(db, cid, state)
    return state


def clear_all(db, cid):
    catalog.remember(db,cid)
    db.execute("DELETE FROM meta WHERE key=?",("bookmarks:v1:"+cid,))
    db.execute("DELETE FROM meta WHERE key=?", (KEY + cid,))


class _Cancellation(threading.Event):
    def __init__(self, parent):
        super().__init__()
        self.parent = parent

    def is_set(self):
        return super().is_set() or bool(self.parent and self.parent.is_set())

    def wait(self, timeout=None):
        return self.is_set() or super().wait(timeout) or self.is_set()


def _jobs(engine):
    owner = getattr(engine, "_digital_host", engine)
    return vars(owner).setdefault("_phone_autonomy_jobs", {})


def cancel_active(engine, cid, *, forget=False, kinds=("novel", "music")):
    with engine._mutation_thread_lock:
        jobs = _jobs(engine)
        for kind in kinds:
            key = (cid, kind)
            job = jobs.get(key)
            if job:
                job.set()
                if forget:
                    jobs.pop(key)


def runtime_status(engine, cid):
    with engine._mutation_thread_lock:
        job = _jobs(engine).get((cid, "music"))
        return {"rendering": job is not None, "cancelling": bool(job and job.is_set())}


def _unread(db, cid):
    shelf = novel.view(db, cid)
    for book in shelf["books"].values():
        for index in book["chapters"]:
            chapter = shelf["chapters"].get(f'{book["id"]}:{index}')
            if chapter and chapter["status"] != "read":
                return book, chapter
    return None


def _read(db, cid, state, book, chapter, now_iso):
    excerpts = [part.strip() for part in re.split(r"(?<=[。！？!?；;])|\n", chapter["text"])]
    quote = next((part[:60].strip() for part in excerpts if len(part) >= 8),
                 chapter["text"][:60].strip())
    index = chapter["index"]
    state['last_reader']='pocket'
    novel.mark_read(db, cid, book["id"], index, now_iso=now_iso)
    reflection = f"读到「{quote}」，想记下这段原文的措辞，留待回看。"
    novel.add_note(db, cid, book["id"], index, reflection, now_iso=now_iso)
    if state["memo_auto"] and state["memo_today"] < COUNTERS["memo_today"] and quote:
        memo.add_excerpt(db, cid, quote, "novel", book["title"],
                         ref=f'{book["id"]}:{index}', note=reflection, now_iso=now_iso)
        state["memo_today"] += 1
    _record(db, cid, state, "novel", now_iso)
    return dict(acted=True, kind="novel", book_id=book["id"], chapter_index=index)


def _record(db, cid, state, kind, now_iso):
    state[f"{kind}_today"] += 1
    state.update(last_action=kind, last_at=now_iso, turn=int(kind == "novel"))
    _save(db, cid, state)


def _inspiration(db, cid, profile):
    items = memo.inspiration_items(db, cid)
    latest = max(items, key=lambda item: item.get("at", ""), default={})
    text = latest.get("quote") or latest.get("text") or profile.persona_summary or profile.display_name
    return " ".join(text.split())[:28]


def _practice(db, cid, state, profile, now_iso):
    songs = music_room.view(db, cid)["songs"]
    inspiration = _inspiration(db, cid, profile)
    if not songs:
        lines = [
            f"把「{inspiration}」留在今天的口袋",
            "街灯挨着街灯，在窗边亮起来",
            "我沿着回家的路，轻轻数着节拍",
            "等下一扇窗亮起，再把今天唱一遍",
        ]
        style = "轻快二次元流行女声" if cid == "hajimi" else f"轻柔流行，取材于{inspiration}"
        song = music_room.create_song(db, cid, "口袋里的今天", lines, style, now_iso)
        music_room.record_vocal_practice(db, cid, song["id"], mode="rehearsal",
                                         note="试读草稿并练习分句", now_iso=now_iso)
        result = dict(acted=True, kind="music", song_id=song["id"], action="create")
    else:
        song = songs[-1]
        lines = song["lines"].copy()
        new_line = f"我把「{inspiration}」轻轻写进回家的灯光"
        if "".join(new_line.split()) == "".join(lines[0].split()):
            new_line = f"「{inspiration}」沿着晚风，落进摊开的手心"
        lines[0] = new_line
        revision = music_room.revise_lyrics(db, cid, song["id"], lines,
                                            next_try="下一次练习留意首句换气", now_iso=now_iso)
        song = revision["song"]
        result = dict(acted=True, kind="music", song_id=song["id"], action="revise",
                      changed_count=revision["changed_count"])
        if state["memo_auto"] and state["memo_today"] < COUNTERS["memo_today"]:
            memo.add_note(db, cid, f"《{song['title']}》改词灵感：{new_line}",
                          tag="写歌灵感", now_iso=now_iso)
            state["memo_today"] += 1
    _record(db, cid, state, "music", now_iso)
    return result, song


def _start_render(engine, cid, state, song, now_iso, stop_event):
    config = getattr(engine, "song_engine_config", None)
    jobs = _jobs(engine)
    key = (cid, "music")
    if (not state["auto_sing_render"] or not getattr(config, "acestep_url", "")
            or state["sing_today"] >= COUNTERS["sing_today"] or key in jobs
            or (stop_event and stop_event.is_set())):
        return False

    voice = cid if cid in (config.voice_models or {}) else ""
    cancel = jobs[key] = _Cancellation(stop_event)

    def render():
        filename = None
        saved = False
        try:
            provider = song_engine.make_provider(engine.data_dir, cid, config, cancel_event=cancel)

            def capture_file(draft, model):
                nonlocal filename
                output = provider(draft, model)
                if isinstance(output, dict):
                    filename = output.get("audio_file")
                return output

            session = music_room.render_session(
                song, provider_name="acestep", voice_model=voice, now_iso=now_iso,
                cancel_event=cancel, provider_fn=capture_file)
            if session["status"] != "rendered" or not session.get("audio_file"):
                return
            session.pop("audio_path", None)
            with engine._mutation_thread_lock:
                with engine.storage._connect(immediate=True) as db:
                    current = view(db, cid)
                    if (cancel.is_set() or current["daily_day"] != now_iso[:10]
                            or not current["music_auto"] or not current["auto_sing_render"]
                            or current["sing_today"] >= COUNTERS["sing_today"]
                            or music_room.song_for_render(db, cid, song["id"]) != song):
                        return
                    music_room.save_render_session(db, cid, session)
                    current["sing_today"] += 1
                    _save(db, cid, current)
                    if cancel.is_set():
                        raise InterruptedError
                saved = True
        except (ValueError, InterruptedError):
            pass
        except Exception:
            logger.warning("手机自动真唱写回失败", exc_info=True)
        finally:
            try:
                if filename and not saved:
                    song_engine.remove_song_files(engine.data_dir, cid, [filename])
            finally:
                with engine._mutation_thread_lock:
                    if jobs.get(key) is cancel:
                        jobs.pop(key)

    try:
        threading.Thread(target=render, name="phone-auto-singing", daemon=True).start()
    except RuntimeError:
        jobs.pop(key)
        return False
    return True


def _public_read(db,cid,state,queue,now_iso):
    key=queue['key']
    part=queue['parts'].pop(0)
    chapter=novel.fetch_chapter(db,cid,key,queue['url'],queue['title'],now_iso=now_iso,downloaded_text=part)
    catalog.remember(db,cid,queue)
    shelf=novel.view(db,cid)
    book=shelf['books'][key]
    book['totalParts']=queue['total']
    book['author']=next(b['author'] for b in catalog.CATALOG if b['id']==key)
    novel._save(db,cid,shelf)
    return _read(db,cid,state,book,chapter,now_iso)


def _run(engine,cid,kind,now_iso,**kwargs):
    from . import digital_echo
    jobs=[]
    result=_perform(engine,cid,kind,now_iso,jobs=jobs,**kwargs)
    for job in jobs:
        digital_echo.deliver(engine,job)
    if result.get("acted") and result.get("kind")=="novel":
        try:
            from . import reading_review
            reading_review.reflect(engine,cid,result,now_iso,kwargs.get("stop_event"))
        except Exception as exc:
            logger.warning("阅读感想跳过 %s",type(exc).__name__)
    return result


def _perform(engine, cid, kind, now_iso, *, jobs, online=None, fetcher=None, stop_event=None,
         block=None, digital_state=None):
    idle = dict(acted=False)
    store = engine.storage
    day = now_iso[:10]
    with engine._mutation_thread_lock:
        current = store.get_setting("digital:v1:" + cid, {})
        if block and (current != digital_state or not current.get("enabled")
                      or douyin_browse.video_busy(engine, cid)):
            return idle
        if stop_event and stop_event.is_set():
            return idle
        can_fetch = current.get("online", False) if online is None else online
        with store._connect(immediate=True) as db:
            state = view(db, cid, day)
            if state["daily_day"] != day or (block and state["last_block_key"] == block["key"]):
                return idle
            can_read = kind in ("auto", "novel") and state["novel_auto"] and state["novel_today"] < COUNTERS["novel_today"]
            chapter = _unread(db, cid) if can_read else None
            queue=catalog.pending(db,cid) if can_read and can_fetch and state['novel_fetch_public'] else None
            if can_read and (not (chapter or queue) or state.get('last_reader')!='local'):
                from .local_books import next_page
                path=store.db_path.with_name('local_books.sqlite')
                if path.is_file():
                    profile=store.load_profile(cid)
                    local=next_page(db,path,cid,current.get('interests'),getattr(profile,'persona_summary',''),now_iso)
                    if local:
                        if block:
                            state['last_block_key']=block['key']
                        if local.pop('_echo',False):
                            from . import digital_echo
                            job=digital_echo.reserve(db,cid,current,'reading',local['book_id'],datetime.fromisoformat(now_iso))
                            if job:
                                jobs.append((*job,local['book_id']))
                        state['last_reader']='local'
                        _record(db,cid,state,'novel',now_iso)
                        return local
            if queue and not chapter:
                if block:
                    state['last_block_key']=block['key']
                return _public_read(db,cid,state,queue,now_iso)
            # Revising the draft while its render is pending would invalidate the output.
            rendering = (cid, "music") in _jobs(engine)
            if kind == "music" and rendering:
                return dict(acted=False, reason="真唱任务尚未结束，请稍后再练")
            can_practice = (kind in ("auto", "music") and not rendering and state["music_auto"]
                            and state["music_today"] < COUNTERS["music_today"])
            can_takeout = (kind in ("auto", "takeout") and state["takeout_auto"]
                           and state["takeout_today"] < COUNTERS["takeout_today"])
            can_market = (kind in ("auto", "market") and state["market_auto"]
                          and state["market_today"] < COUNTERS["market_today"])
            source = None
            if can_read and not chapter and can_fetch and state["novel_fetch_public"] and (
                    not can_practice or state["turn"] == 0):
                from . import book_reactions
                profile=store.load_profile(cid)
                weights={}
                if any(r[1]=='library_db' for r in db.execute('PRAGMA database_list')) and db.execute("SELECT 1 FROM library_db.sqlite_master WHERE name='reactions'").fetchone():
                    weights=book_reactions.weights(book_reactions.history(db,cid,'library_db.'))
                source=catalog.pick(state,cid,current.get('interests'),getattr(profile,'persona_summary',''),day,weights)
            takeout_or_market = None
            if block and (chapter or source or can_practice or can_takeout or can_market):
                state["last_block_key"] = block["key"]
            if chapter:
                return _read(db, cid, state, *chapter, now_iso)
            if source:
                key = (cid, "novel")
                jobs = _jobs(engine)
                if key in jobs:
                    return idle
                if block:
                    _save(db, cid, state)
            elif can_practice:
                profile = store.load_profile(cid)
                if not profile:
                    return idle
                result, song = _practice(db, cid, state, profile, now_iso)
            elif can_takeout and (kind == "takeout" or not can_market or state["turn"] == 0):
                takeout_or_market = "takeout"
                if block:
                    _save(db, cid, state)
            elif can_market:
                takeout_or_market = "market"
                if block:
                    _save(db, cid, state)
            else:
                return idle
        if takeout_or_market:
            res = (takeout_market.auto_takeout_pick(engine, cid, now_iso)
                   if takeout_or_market == "takeout"
                   else takeout_market.auto_market_browse(engine, cid, now_iso))
            if res.get("acted"):
                with store._connect(immediate=True) as db:
                    state = view(db, cid, day)
                    if state["daily_day"] == day:
                        state[f"{takeout_or_market}_today"] += 1
                        state.update(last_action=takeout_or_market, last_at=now_iso,
                                     turn=int(takeout_or_market == "takeout"))
                        _save(db, cid, state)
            return res
        if not source:
            result["render_started"] = _start_render(engine, cid, state, song, now_iso, stop_event)
            return result
        cancel = jobs[key] = _Cancellation(stop_event)
    book_id, title, url = source
    try:
        try:
            parts = novel.public_parts(url,fetcher)
        except (OSError, ValueError):
            parts=[]
        if not parts:
            with engine._mutation_thread_lock,store._connect(immediate=True) as db:
                state=view(db,cid,day)
                if not cancel.is_set() and state["daily_day"]==day and state["novel_fetch_public"]:
                    state.setdefault("book_failed",{})[book_id]=day
                    _save(db,cid,state)
            return dict(acted=False, reason="本书暂不可用，今天稍后会尝试其他书")
        with engine._mutation_thread_lock:
            if cancel.is_set():
                return idle
            current = store.get_setting("digital:v1:" + cid, {})
            if online is None and not current.get("online"):
                return idle
            if block and (current != digital_state or douyin_browse.video_busy(engine, cid)):
                return idle
            with store._connect(immediate=True) as db:
                state = view(db, cid, day)
                if (not state["novel_auto"] or not state["novel_fetch_public"]
                        or state["daily_day"] != day or state["novel_today"] >= COUNTERS["novel_today"]
                        or url in state["fetched_urls"] or (block and state["last_block_key"] != block["key"])):
                    return idle
                # A local import made during the network request takes priority.
                cached = _unread(db, cid)
                if cached:
                    return _read(db, cid, state, *cached, now_iso)
                state["fetched_urls"] = [*state["fetched_urls"], url]
                return _public_read(db,cid,state,dict(key=book_id,title=title,url=url,parts=parts,total=len(parts)),now_iso)
    finally:
        with engine._mutation_thread_lock:
            if jobs.get(key) is cancel:
                jobs.pop(key)


def run_novel_step(engine, cid, now_iso, *, online=False, fetcher=None):
    return _run(engine, cid, "novel", now_iso, online=online, fetcher=fetcher)


def run_music_step(engine, cid, now_iso, *, stop_event=None):
    return _run(engine, cid, "music", now_iso, stop_event=stop_event)


def on_douyin_watched(engine, cid, item, now_iso):
    with engine.storage._connect(immediate=True) as db:
        state = view(db, cid, now_iso[:10])
        if (state["daily_day"] != now_iso[:10] or not state["memo_auto"]
                or state["memo_today"] >= COUNTERS["memo_today"]):
            return
        memo.add_excerpt(db, cid, item["title"], "douyin", item["title"],
                         ref=item["id"], note="自主刷抖音灵感", now_iso=now_iso)
        state["memo_today"] += 1
        _save(db, cid, state)


def auto_tick(engine, cid, now, block, digital_state, *, stop_event=None):
    task = digital_state.get("task") or {}
    if not digital_state.get("enabled") or not block or task or digital_state.get("video_queue"):
        return dict(acted=False)
    return _run(engine, cid, "auto", now.isoformat(), stop_event=stop_event,
                block=block, digital_state=digital_state)


def run_now(engine, cid, kind="auto", now_iso="", *, stop_event=None):
    if kind not in ("auto", "novel", "music", "takeout", "market"):
        raise ValueError("未知的自主行为")
    stamp = datetime.fromisoformat(now_iso) if now_iso else now_in_tz(engine.tz_name)
    return _run(engine, cid, kind, stamp.isoformat(), stop_event=stop_event)
