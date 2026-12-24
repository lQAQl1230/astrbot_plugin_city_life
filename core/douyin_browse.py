"""One guarded Douyin trial, with role-specific Edge profiles and verified progress."""
import hashlib
import math
import os
from pathlib import Path
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from . import douyin_video, interests
from .discover import SEARCH
from .intervals import Tracker
from .models import now_in_tz

HOME = "https://www.douyin.com/"
BLOCKED = "遇到抖音登录或验证码拦截，已停止；如需登录请先点『打开独立 Edge 登录抖音』"
VIDEO = re.compile(r"https://www\.douyin\.com/video/[0-9]{10,22}")
AD = re.compile(r"广告|推广|赞助|带货|sponsored", re.I)
MEDIA = douyin_video.ALLOWED_MEDIA_SUFFIXES + (
    ".douyinstatic.com", ".snssdk.com", ".zjcdn.com",
)


def profile_dir(engine, cid):
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    key = str(Path(engine.data_dir).resolve()) + "\0" + cid
    return root / "CityLife" / "DouyinProfiles" / hashlib.sha256(key.encode()).hexdigest()


def permitted_browse_url(url, kind):
    if not isinstance(url, str) or not url.isascii() or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return False
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    if u.scheme != "https" or not u.hostname or u.netloc.lower() != u.hostname:
        return False
    host = u.hostname
    if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
               for label in host.split(".")):
        return False
    if kind == "document":
        return host in douyin_video.ALLOWED_HOSTS
    return (kind in {"script", "stylesheet", "xhr", "fetch", "media", "font", "image"}
            and (host in douyin_video.ALLOWED_HOSTS or host.endswith(MEDIA)))


def _query(value):
    if not isinstance(value, str) or (value and (len(value) > 80 or not value.isprintable())):
        raise ValueError("关键词须为 1–80 个可打印字符")
    return value.strip()


def choose_query(engine, cid, explicit_query=""):
    explicit = _query(explicit_query)
    if explicit:
        return explicit
    profile = engine.storage.load_profile(cid)
    digital = engine.storage.get_setting("digital:v1:" + cid, {})
    key, _ = interests.choose(SEARCH, getattr(profile, "persona_summary", ""),
                              digital.get("interests", ""), [], 0)
    return SEARCH[key]


def _seconds(value):
    if type(value) is not int or not 10 <= value <= 120:
        raise ValueError("试播时长须为 10–120 的整数秒")
    return value


def open_login_window(path, stop):
    from playwright.sync_api import sync_playwright

    if stop.is_set():
        return
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            str(path), channel="msedge", headless=False, chromium_sandbox=True,
            accept_downloads=False, args=["--disable-sync"], timeout=8000,
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            ctx.on("page", lambda other: other.close())
            page.on("download", lambda download: download.cancel())
            if not stop.is_set():
                page.goto(HOME, wait_until="commit", timeout=8000)
            while not page.is_closed() and not stop.is_set():
                page.wait_for_timeout(250)
        except Exception:
            if not page.is_closed() and not stop.is_set():
                raise
        finally:
            ctx.close()


# Inspect visible modal content, never the ordinary top-bar login button or video captions.
GATE_SCRIPT = """() => {
  const visible = el => el.getClientRects().length && el.checkVisibility({
    checkOpacity:true, checkVisibilityCSS:true
  });
  const captcha = 'iframe[src*="captcha" i], [class*="captcha" i], [id*="captcha" i], .secsdk-captcha-drag-wrapper';
  const dialogs = '[role="dialog"], [aria-modal="true"], dialog[open], [class*="login" i][class*="modal" i], [class*="login" i][class*="panel" i], [class*="login" i][class*="popup" i], [id*="login" i][id*="modal" i]';
  const prompt = /请先登录|登录后[观看继续]|登录即可|登录抖音|扫码登录|密码登录|短信登录|验证码登录|请拖动滑块|完成安全验证|人机验证|captcha required/i;
  if ([...document.querySelectorAll(captcha)].some(visible)) return 'captcha';
  for (const el of document.querySelectorAll(dialogs))
    if (visible(el) && el.innerText?.trim()) {
      const text = el.innerText.slice(0, 1000);
      if (/登录|登錄|login|sign.?in|滑块|验证码|安全验证|captcha/i.test(text)) return text;
    }
  const body = document.body?.innerText.trim() || '';
  return prompt.test(body) ? (body.match(prompt)?.[0] || '') : '';
}"""

GATE_OBSERVER = """(() => {
  const detect = %s;
  let gate = '';
  Object.defineProperty(window, '__cityDouyinGate', {get: () => gate || (gate = detect())});
  new MutationObserver(() => { if (!gate) gate = detect(); }).observe(document, {
    childList:true, subtree:true, attributes:true, characterData:true
  });
})();""" % GATE_SCRIPT

CARDS = """() => [...document.querySelectorAll('a[href*="/video/"]')].slice(0, 100)
  .filter(a => a.getClientRects().length)
  .map(a => ({url:a.href, text:(a.closest('[data-e2e*="item"], li, article')
      || a.parentElement || a).innerText?.slice(0, 1500) || ''}))"""

SAMPLE = """() => {
  if (window.__cityDouyinGate) return null;
  const videos = [...document.querySelectorAll('video')].filter(v => {
    const r = v.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight &&
      r.right > 0 && r.left < innerWidth && v.checkVisibility();
  });
  if (videos.length !== 1) return null;
  const v = videos[0];
  if (!v.currentSrc || !v.videoWidth || v.readyState < 2) return null;
  if (!window.__cityDouyinPlayer) {
    const state = window.__cityDouyinPlayer = {v, src:v.currentSrc, epoch:0};
    for (const event of ['seeking','waiting','pause','emptied','ratechange','stalled'])
      v.addEventListener(event, () => state.epoch++);
    v.muted = true;
    if (v.paused && !v.ended) v.play().catch(() => {});
  }
  const s = window.__cityDouyinPlayer;
  return {pos:v.currentTime, duration:v.duration, ended:v.ended, epoch:s.epoch,
    changed:s.v !== v || s.src !== v.currentSrc,
    valid:!v.paused && !v.seeking && !v.ended && !v.error && v.readyState >= 2 &&
      v.playbackRate === 1 && v.muted,
    frames:v.getVideoPlaybackQuality().totalVideoFrames};
}"""


def _candidate(rows, seen):
    for row in rows:
        url = row["url"].split("#", 1)[0].split("?", 1)[0].rstrip("/")
        if VIDEO.fullmatch(url) and not AD.search(row["text"]):
            vid, _ = douyin_video.canonical(url)
            if vid not in seen and vid[7:] not in seen:
                return url
    return ""


def _failure(error):
    return dict(status="blocked", error=error)


def _cancelled():
    return dict(status="cancelled", error="抖音试播已取消")


class _Trial:
    def __init__(self, page, ctx, stop):
        self.page = page
        self.stop = stop
        self.target = ""
        self.blocked = False
        self.cdp = ctx.new_cdp_session(page)
        self.frame = self.cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
        self.cdp.on("Fetch.requestPaused", self._request)
        self.cdp.send("Fetch.enable", {"patterns": [
            {"urlPattern": "*", "requestStage": "Request"},
            {"urlPattern": "*", "requestStage": "Response"},
        ]})
        ctx.add_init_script(GATE_OBSERVER)
        ctx.route_web_socket("**/*", lambda ws: ws.close())
        ctx.on("page", lambda other: other.close())
        page.on("framenavigated", self._navigated)
        page.on("download", self._download)

    def _navigated(self, frame):
        if frame == self.page.main_frame and frame.url != self.target:
            self.blocked = True

    def _download(self, download):
        self.blocked = True
        download.cancel()

    def _request(self, event):
        req = event["request"]
        url, kind = req["url"], event["resourceType"].lower()
        main = event.get("frameId") == self.frame
        status = event.get("responseStatusCode")
        response_stage = status is not None or "responseErrorReason" in event
        attachment = any(h["name"].lower() == "content-disposition" and
                         "attachment" in h["value"].lower()
                         for h in event.get("responseHeaders", []))
        if (status in (401, 403, 412, 429) or (kind == "document" and main and
                (url != self.target or event.get("redirectedRequestId") or
                 (status is not None and status >= 300 and status != 304)))):
            self.blocked = True
        if kind == "document" and not main and douyin_video.detect_gate(urlsplit(url).path):
            self.blocked = True
        allow = (not self.blocked and not self.stop.is_set() and main and not attachment
                 and req["method"] in {"GET", "HEAD"}
                 and permitted_browse_url(url, kind))
        command = "Fetch.continueResponse" if response_stage else "Fetch.continueRequest"
        args = {"requestId": event["requestId"]}
        if not allow:
            command = "Fetch.failRequest"
            args["errorReason"] = "BlockedByClient"
        self.cdp.send(command, args)

    def issue(self):
        if self.blocked:
            return _failure(BLOCKED)
        if self.stop.is_set():
            return _cancelled()
        if self.page.url != self.target or self.page.evaluate("() => window.__cityDouyinGate || ''"):
            self.blocked = True
            return _failure(BLOCKED)
        # A network callback can fire during evaluate.
        if self.blocked or self.stop.is_set():
            return _failure(BLOCKED) if self.blocked else _cancelled()
        return None

    def navigate(self, url):
        self.target = url
        if self.stop.is_set():
            return _cancelled()
        self.page.goto(url, wait_until="commit", timeout=8000)
        return self.issue()

    def find_video(self, seen):
        until = time.monotonic() + 10
        while time.monotonic() < until:
            if issue := self.issue():
                return issue
            candidate = _candidate(self.page.evaluate(CARDS), seen)
            if candidate:
                return self.issue() or candidate
            self.page.wait_for_timeout(250)
        return self.issue() or _failure("没有找到可试播的新视频")

    def watch(self, query, seconds):
        tracker = Tracker()
        duration, previous_frames = 0, None
        started = time.monotonic()
        deadline = started + seconds
        while time.monotonic() < deadline:
            if issue := self.issue():
                return issue
            sample = self.page.evaluate(SAMPLE)
            t = time.monotonic()
            if t >= deadline:
                break
            if sample:
                if sample["changed"]:
                    return _failure("播放器已切换，未记录观看")
                if sample["ended"]:
                    break
                frames = sample["frames"]
                moving = previous_frames is not None and frames > previous_frames
                tracker.feed(t, sample["pos"], sample["valid"] and moving, sample["epoch"])
                previous_frames = frames
                value = sample["duration"]
                if type(value) in (int, float) and math.isfinite(value) and 0 < value <= 86400:
                    duration = value
            else:
                previous_frames = None
                tracker.feed(t, 0, False, None)
            self.page.wait_for_timeout(min(350, max(0, (deadline - t) * 1000)))
        if issue := self.issue():
            return issue
        watched = min(seconds, sum(b - a for a, b in tracker.ranges))
        if duration:
            watched = min(watched, duration)
        if round(watched, 2) <= 0:
            return _failure("未核实连续播放，未记录观看")
        metadata = self.page.evaluate("""() => ({
          title: document.querySelector('meta[property="og:title"]')?.content || document.title,
          author: document.querySelector('meta[name="author"]')?.content || ''
        })""")
        if issue := self.issue():
            return issue
        vid, url = douyin_video.canonical(self.target)
        return dict(status="watched", video_id=vid, url=url, title=metadata["title"][:200],
                    author=metadata["author"][:120], watched_sec=round(watched, 2),
                    duration_sec=round(duration, 2), query=query)


def browse_and_watch(query, *, profile_path=None, seconds=30, stop_event=None,
                     seen_ids=(), target_url=""):
    query = _query(query)
    seconds = _seconds(seconds)
    if target_url and not VIDEO.fullmatch(target_url):
        raise ValueError("仅支持标准抖音视频链接")
    stop = stop_event if stop_event is not None else threading.Event()
    if stop.is_set():
        return _cancelled()
    target = target_url or (HOME + "search/" + quote(query, safe="") + "?type=video" if query else HOME)
    trial = None
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            flags = dict(channel="msedge", headless=True, chromium_sandbox=True, timeout=8000,
                         args=["--mute-audio", "--disable-background-networking", "--disable-sync"])
            settings = dict(service_workers="block", accept_downloads=False)
            if profile_path is None:
                browser = pw.chromium.launch(**flags)
            else:
                if not profile_path.is_dir():
                    return _failure("个人浏览器不存在，请重新登录")
                browser = pw.chromium.launch_persistent_context(str(profile_path), **settings, **flags)
            try:
                ctx = browser.new_context(**settings) if profile_path is None else browser
                page = ctx.new_page()
                for other in ctx.pages:
                    if other != page:
                        other.close()
                trial = _Trial(page, ctx, stop)
                if issue := trial.navigate(target):
                    return issue
                if not target_url:
                    candidate = trial.find_video(set(seen_ids))
                    if isinstance(candidate, dict):
                        return candidate
                    if issue := trial.navigate(candidate):
                        return issue
                return trial.watch(query, seconds)
            finally:
                browser.close()
    except Exception:
        if trial and trial.blocked:
            return _failure(BLOCKED)
        if stop.is_set():
            return _cancelled()
        return _failure("Edge 未就绪或抖音页面无法播放")


@dataclass
class _Job:
    kind: str
    stop: threading.Event
    parent_stop: threading.Event | None = None
    forgotten: bool = False

    def is_set(self):
        return self.stop.is_set() or bool(self.parent_stop and self.parent_stop.is_set())

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            remaining = 0.1 if deadline is None else deadline - time.monotonic()
            if remaining <= 0:
                return False
            self.stop.wait(min(0.1, remaining))
        return True


def _runtime(engine):
    owner = getattr(engine, "_digital_host", engine)
    return vars(owner).setdefault("_douyin_runtime", ({}, {}, {}, {}))


def _state(engine, cid):
    with engine.storage._connect() as db:
        return douyin_video.view(db, cid)


def video_busy(engine, cid):
    with engine._mutation_thread_lock:
        jobs, _, _, _ = _runtime(engine)
        return cid in jobs and jobs[cid].kind == "browse"


def status_snapshot(engine, cid, state=None):
    with engine._mutation_thread_lock:
        if state is None:
            state = _state(engine, cid)
        jobs, messages, queries, _ = _runtime(engine)
        kind = jobs[cid].kind if cid in jobs else ""
        return dict(mode=state["mode"], has_profile=profile_dir(engine, cid).is_dir(),
                    auto_browse=state["auto_browse"], watch_seconds=state["watch_seconds"],
                    busy=kind == "browse", login_busy=kind == "login",
                    status_text=messages.get(cid, ""), last_query=queries.get(cid, ""))


def set_mode(engine, cid, mode):
    with engine._mutation_thread_lock:
        jobs, messages, _, _ = _runtime(engine)
        if mode not in ("guest", "personal") or cid in jobs:
            raise ValueError("抖音模式无效或正在使用 Edge")
        if mode == "personal" and not profile_dir(engine, cid).is_dir():
            raise ValueError("请先打开独立 Edge 登录抖音")
        with engine.storage._connect(immediate=True) as db:
            state = douyin_video.view(db, cid)
            state["mode"] = mode
            douyin_video._save(db, cid, state)
        messages.pop(cid, None)


def set_auto(engine, cid, enabled, watch_seconds=None):
    if type(enabled) is not bool:
        raise ValueError("自主刷取开关须为布尔值")
    with engine._mutation_thread_lock, engine.storage._connect(immediate=True) as db:
        state = douyin_video.view(db, cid)
        state["auto_browse"] = enabled
        if watch_seconds is not None:
            state["watch_seconds"] = _seconds(watch_seconds)
        douyin_video._save(db, cid, state)


def _launch(jobs, messages, cid, job, run, message):
    jobs[cid] = job
    messages[cid] = message
    try:
        threading.Thread(target=run, daemon=True).start()
    except RuntimeError as err:
        jobs.pop(cid)
        messages.pop(cid)
        raise ValueError("无法启动抖音后台任务") from err


def open_login(engine, cid, stop_event, login_runner=None):
    with engine._mutation_thread_lock:
        jobs, messages, _, _ = _runtime(engine)
        if cid in jobs or (stop_event and stop_event.is_set()):
            raise ValueError("抖音 Edge 正在使用或服务已关闭")
        path = profile_dir(engine, cid)
        job = _Job("login", threading.Event(), stop_event)

        def run():
            message = "登录窗口已关闭，可选择个人模式试播"
            try:
                (login_runner or open_login_window)(path, job)
            except Exception:
                message = "登录窗口未就绪，请检查 Edge 和 Playwright"
            finally:
                with engine._mutation_thread_lock:
                    jobs.pop(cid)
                    if not job.forgotten:
                        messages[cid] = "登录窗口已取消" if job.is_set() else message

        _launch(jobs, messages, cid, job, run, "请在独立 Edge 窗口登录，完成后关闭窗口")


def _commit(engine, cid, result, target, seconds, now_iso):
    vid, url = douyin_video.canonical(result["url"])
    if not VIDEO.fullmatch(result["url"]) or result["video_id"] != vid or (target and target != url):
        raise ValueError("试播视频与所选链接不一致")
    watched = douyin_video._seconds(result["watched_sec"])
    duration = douyin_video._seconds(result["duration_sec"])
    if not 0 < watched <= seconds or (duration and watched > duration):
        raise ValueError("试播时长无效")
    with engine.storage._connect(immediate=True) as db:
        state = douyin_video.view(db, cid)
        existing = next((v for v in state["videos"] if v["id"] == vid), None)
        if existing and duration and duration < existing["watched_sec"]:
            raise ValueError("视频总长与已有观看记录冲突")
        item = douyin_video.add_video(db, cid, url, result["title"], result["author"], duration, now_iso)
        douyin_video.record_watch(db, cid, item["id"], watched,
                                  bool(duration and watched == duration), now_iso)
    if result["title"].strip():
        try:
            from . import phone_autonomy
            phone_autonomy.on_douyin_watched(engine, cid, item, now_iso)
        except Exception:
            # The verified watch has already committed.
            pass
    return f"已核实播放 {watched:g} 秒"


def start_browse(engine, cid, *, query="", watch_seconds=None, video_id="", now_iso="", runner=None, stop_event=None):
    with engine._mutation_thread_lock:
        jobs, messages, queries, _ = _runtime(engine)
        if cid in jobs or (stop_event and stop_event.is_set()) or not engine.storage.load_profile(cid):
            raise ValueError("抖音 Edge 正在使用或角色不存在")
        state = _state(engine, cid)
        path = profile_dir(engine, cid) if state["mode"] == "personal" else None
        if path is not None and not path.is_dir():
            raise ValueError("请先打开独立 Edge 登录抖音")
        query = _query(query)
        target = ""
        if video_id:
            vid, url = douyin_video.canonical(video_id)
            if not any(v["id"] == vid for v in state["videos"]):
                raise ValueError("抖音视频记录不存在")
            target = url
        elif not query and path is None:
            query = choose_query(engine, cid)
        seconds = _seconds(state["watch_seconds"] if watch_seconds is None else watch_seconds)
        seen = tuple(v["id"] for v in state["videos"] if v["watched_sec"] > 0)
        job = _Job("browse", threading.Event(), stop_event)
        queries[cid] = query

        def run():
            try:
                result = (runner or browse_and_watch)(query, profile_path=path, seconds=seconds,
                                                      stop_event=job, seen_ids=seen, target_url=target)
            except Exception:
                result = _failure("抖音试播失败")
            with engine._mutation_thread_lock:
                try:
                    if job.forgotten:
                        return
                    if job.is_set():
                        message = _cancelled()["error"]
                    elif douyin_video.detect_gate(result.get("page_text")):
                        message = BLOCKED
                    elif result.get("status") == "watched":
                        stamp = now_iso or now_in_tz(engine.tz_name).isoformat()
                        message = _commit(engine, cid, result, target, seconds, stamp)
                    else:
                        message = result.get("error") or "未记录观看"
                    messages[cid] = message
                except Exception:
                    messages[cid] = "抖音试播结果无法保存"
                finally:
                    jobs.pop(cid)

        _launch(jobs, messages, cid, job, run, "正在使用独立 Edge 试播")


def cancel_browse(engine, cid, *, forget=False):
    with engine._mutation_thread_lock:
        jobs, messages, queries, slots = _runtime(engine)
        job = jobs.get(cid)
        if job:
            job.stop.set()
            if forget:
                job.forgotten = True
            elif not job.forgotten:
                messages[cid] = "正在停止抖音 Edge"
        if forget:
            for entries in (messages, queries, slots):
                entries.pop(cid, None)


def auto_tick(engine, cid, now, block, digital_state):
    """Try at most once in an eligible digital-life free window."""
    with engine._mutation_thread_lock:
        jobs, _, _, slots = _runtime(engine)
        if not block or not digital_state.get("online") or digital_state.get("task") or (
                digital_state.get("video_queue") or cid in jobs or slots.get(cid) == block["key"]):
            return
        state = _state(engine, cid)
        remaining = block["end"] - int(now.timestamp())
        if not state["auto_browse"] or remaining < state["watch_seconds"] + 28:
            return
        slots[cid] = block["key"]
        try:
            start_browse(engine, cid, now_iso=now.isoformat())
        except ValueError:
            return
