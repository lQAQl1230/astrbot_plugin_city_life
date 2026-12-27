"""One muted Bilibili trial, guest by default. Never derive content from metadata."""
import re
import time
from urllib.parse import urlsplit, parse_qs
from .intervals import Tracker, merge


def canonical(value):
    if not isinstance(value, str) or len(value) > 1024 or not value.isprintable():
        raise ValueError("invalid video")
    m = re.fullmatch(r"(?:https://www\.bilibili\.com/video/)?(BV[0-9a-zA-Z]{10})/?(?:\?([^#]*))?(?:#.*)?", value.strip())
    if not m:
        raise ValueError("invalid video")
    parts = parse_qs(m[2] or "", keep_blank_values=True).get("p", ["1"])
    if len(parts) != 1 or not re.fullmatch("[1-9][0-9]{0,3}", parts[0]):
        raise ValueError("invalid part")
    return m[1] + "?p=" + parts[0]


def permitted(url, kind, target):
    if kind == "document":
        return url == target
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname or u.netloc != u.hostname:
        return False
    if kind=="image" and u.hostname in {"i0.hdslb.com","i1.hdslb.com","i2.hdslb.com"}:
        return True
    if kind not in {"script","stylesheet","xhr","fetch","media","font","image"}:
        return False
    return (u.hostname.endswith((".bilivideo.com",".hdslb.com",".bilivideo.cn"))
            or u.hostname in {"api.bilibili.com","www.bilibili.com","s1.hdslb.com","i0.hdslb.com"})


COMMENT_IMAGES = r"""() => {
  const found=[], seen=new Set();
  function walk(root,comment=null) {
    for(const node of root.children || []){
      if(found.length>=6)return;
      const scope=node.matches('bili-comment-renderer,bili-comment-reply-renderer,.reply-item,.reply-content,.root-reply-container') ? node : comment;
      if(scope && node.matches('img')){
        const url=node.currentSrc || node.src, alt=node.alt || '';
        const kind=/emoji|emote|\/bfs\/emote/i.test(node.className+' '+url) ? 'bili_emote':'bili_comment';
        if(/^https:\/\/[a-z0-9.-]+\.hdslb\.com\//.test(url) && !seen.has(url) &&
           (kind==='bili_emote'||/\/bfs\/new_dyn\/|\/bfs\/album\/|picture|photo|reply-image/.test(url+' '+node.className))){
          seen.add(url);
          const body=scope.shadowRoot||scope;
          const rich=body.querySelector('bili-rich-text,.reply-content,#content');
          found.push({url,kind,alt:alt.slice(0,100),comment_text:((rich?.shadowRoot||rich||body).textContent||'').trim().slice(0,200)});
        }
      }
      if(node.shadowRoot)walk(node.shadowRoot,scope);
      walk(node,scope);
    }
  }
  walk(document);
  return found;
}"""


SAMPLE = """() => {
  const vs = [...document.querySelectorAll('video')].filter(v=>v.clientWidth>0 && v.clientHeight>0);
  if (vs.length!==1) return null;
  const v=vs[0];
  if (!window.__cityTrial) {
    if (!v.currentSrc || !v.videoWidth || v.readyState < 2) return null;
    const state=window.__cityTrial={v,epoch:0,src:v.currentSrc};
    for (const ev of ['seeking','waiting','pause','emptied','ratechange','stalled','ended'])
      v.addEventListener(ev,()=>state.epoch++);
    v.muted=true;
    if(v.paused) v.play().catch(()=>{});
  }
  const s=window.__cityTrial;
  if(!s.src) s.src=v.currentSrc;
  const info=window.__INITIAL_STATE__?.videoData;
  return {pos:v.currentTime,valid:!v.paused && !v.seeking && !v.ended && !v.error &&
    v.readyState>=3 && v.playbackRate===1 && v.muted && v.videoWidth>0,
    ended:v.ended,epoch:s.epoch,changed:s.v!==v||s.src!==v.currentSrc,
    bv:info?.bvid, part:Number(window.__INITIAL_STATE__?.p || 1),
    frames:v.getVideoPlaybackQuality().totalVideoFrames};
}"""


CAPTURE = """ocr => {
  const s=window.__cityTrial,v=s?.v;
  if(!v || !v.isConnected || v.currentSrc!==s.src || v.paused || v.seeking ||
     v.readyState<3 || !v.muted || v.playbackRate!==1) return null;
  const pos=v.currentTime;
  const cues=[];
  for(const track of v.textTracks) {
    if(!['subtitles','captions'].includes(track.kind))continue;
    for(const cue of Array.from(track.activeCues || []).slice(0,3)){
      if(typeof cue.text==='string' && cue.text.length<=360)
        cues.push({from:cue.startTime,to:cue.endTime,content:cue.text});
    }
    if(cues.length)break;
  }
  if(cues.length || !ocr)return {cues};
  const c=document.createElement('canvas');
  // Keep the subtitle strip's aspect ratio even on vertical video.
  const w=v.videoWidth*.92,h=v.videoHeight*.34;
  if(!w || !h)return null;
  const scale=Math.min(1440/w,720/h);
  c.width=Math.round(w*scale);c.height=Math.round(h*scale);
  c.getContext('2d').drawImage(v,v.videoWidth*.04,v.videoHeight*.62,w,h,0,0,c.width,c.height);
  return {pos,frame:c.toDataURL('image/jpeg',.94).split(',')[1]};
}"""


def capture(page, evidence, pos):
    try:
        want = len(evidence["ocr"]) < 16 and pos >= evidence["next"]
        if want:
            evidence["next"] = pos + 2.5
        item = page.evaluate(CAPTURE,want)
        if not item:
            return
        if item.get("cues") and len(evidence["cues"])<400:
            evidence["cues"].extend(item["cues"])
        elif want and item.get("frame") and len(item["frame"])<1400000:
            import base64
            from .frame_text import detect
            text = detect(base64.b64decode(item["frame"],validate=True))
            if text:
                evidence["ocr"].append({"from":item["pos"]-.05,"to":item["pos"]+.05,"content":text})
    except Exception:
        # A blocked canvas or missing language pack cannot invalidate playback.
        return


def measure(page, key, blocked, stop, deadline, check_slot=None, collect=False, extended=False, on_watch=None):
    media = dict(frames=[],audio=[],next=.5,frame_only=extended=="frame") if collect and extended else None
    tracker = Tracker()
    evidence = {"cues":[],"ocr":[],"next":0.5}
    last_frames = -1
    while time.monotonic() < deadline:
        if stop() or blocked or (check_slot and check_slot()):
            return {"error":blocked[0] if blocked else "试播已停止"}
        if canonical(page.url) != key:
            return {"error":"播放页面已变化"}
        sample = page.evaluate(SAMPLE)
        t = time.monotonic()
        if t >= deadline:
            break
        if sample:
            if sample.get("bv") and f'{sample["bv"]}?p={sample["part"]}' != key:
                return {"error":"视频或分集已变化"}
            if sample["changed"]:
                if tracker.ranges:
                    break
                return {"error":"播放器已重建，未核实播放"}
            if sample["ended"]:
                break
            valid = bool(sample.get("bv") and sample["valid"] and sample["frames"] > last_frames)
            tracker.feed(t,sample["pos"],valid,sample["epoch"])
            if on_watch and valid and tracker.ranges:
                try:
                    seconds = sum(b-a for a,b in tracker.ranges)
                    cues = (page.evaluate(CAPTURE,False) or {}).get("cues",[])
                    on_watch(seconds,[c for c in cues if c["from"] <= sample["pos"] < c["to"]
                                      and any(a <= sample["pos"] <= b+.01 for a,b in tracker.ranges)])
                except Exception:
                    on_watch(seconds,[])
            last_frames = sample["frames"]
            if valid and collect and not stop():
                if media is not None:
                    from .local_media import capture_media
                    capture_media(page,media,sample["pos"])
                capture(page,evidence,sample["pos"])
        else:
            tracker.feed(t,0,False,None)
        page.wait_for_timeout(min(500,max(0,int((deadline-t)*1000))))
    if stop() or blocked:
        return {"error":"试播中止"}
    if not tracker.ranges:
        return {"error":"未核实连续播放，未计时"}
    result = {"ranges":tracker.ranges}
    if collect:
        if media is not None:
            result["media"]=media
        result.update(cues=evidence["cues"],ocr=evidence["ocr"])
    try:
        from .stickers import valid_url
        candidates = page.evaluate(COMMENT_IMAGES)
        if isinstance(candidates,list):
            result["bili_stickers"] = [c for c in candidates if isinstance(c,dict)
                and valid_url(c.get("url")) and c.get("kind") in ("bili_comment","bili_emote")][:6]
    except Exception:
        pass
    return result


def play(key, stop, seconds=90, check_slot=None, collect=False, extended=False, on_watch=None, profile=None):
    if canonical(key) != key:
        raise ValueError("invalid video")
    target = "https://www.bilibili.com/video/" + key.replace("?", "/?")
    def visit(page, blocked, deadline):
        return measure(page,key,blocked,stop,deadline,check_slot,collect,extended,on_watch)
    return _session(target,stop,seconds,visit,profile) if profile is not None else _session(target,stop,seconds,visit)


def verify_login(page,signals,stop,blocked,deadline):
    until=min(deadline,time.monotonic()+8)
    while not signals and not stop() and not blocked and time.monotonic()<until:
        page.wait_for_timeout(200)
    return bool(signals and signals[-1] is True and not stop() and not blocked)


def _session(target, stop, seconds, visit,profile=None):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"error":"未安装可选组件 Playwright"}
    blocked = []
    started = time.monotonic()
    deadline = started + min(300, seconds)
    try:
        with sync_playwright() as pw:
            flags=dict(channel="msedge",headless=True,chromium_sandbox=True,
                timeout=8000,args=["--mute-audio","--disable-background-networking","--disable-sync"])
            settings=dict(service_workers="block",accept_downloads=False)
            if profile is not None:
                if not profile.is_dir():
                    return {"error":"个人浏览器不存在，请重新登录"}
                browser=pw.chromium.launch_persistent_context(str(profile),**settings,**flags)
            else:
                browser=pw.chromium.launch(**flags)
            try:
                ctx=browser if profile is not None else browser.new_context(**settings)
                page=ctx.pages[0] if profile is not None and ctx.pages else ctx.new_page()
                signals=[]
                cdp = ctx.new_cdp_session(page)
                main = cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
                def guard(event):
                    req = event["request"]
                    allow = False
                    try:
                        allow = (not blocked and not stop() and time.monotonic() < deadline
                                and req["method"] == "GET" and event.get("frameId") == main
                                and not event.get("redirectedRequestId")
                                and permitted(req["url"],event["resourceType"].lower(),target))
                    finally:
                        if allow:
                            cdp.send("Fetch.continueRequest",{"requestId":event["requestId"]})
                        else:
                            cdp.send("Fetch.failRequest",{"requestId":event["requestId"],"errorReason":"BlockedByClient"})
                def response(r):
                    if profile is not None and urlsplit(r.url).path=="/x/web-interface/nav":
                        from .bili_mode import login_status
                        signal=login_status(r)
                        if signal is not None:
                            signals.append(signal)
                            if not signal:
                                blocked.append("B 站登录已失效，请重新登录")
                    if r.status in (412,429) or (r.request.resource_type=="document" and r.status>=300):
                        blocked.append("站点拒绝访问或限制请求，已停止")
                cdp.on("Fetch.requestPaused",guard)
                cdp.send("Fetch.enable",{"patterns":[{"urlPattern":"*","requestStage":"Request"}]})
                ctx.route("**/*",lambda r: r.continue_() if r.request.frame==page.main_frame else r.abort())
                ctx.route_web_socket("**/*",lambda ws: ws.close())
                ctx.on("page",lambda other:other.close())
                page.on("response",response)
                if stop():
                    return {"error":"已取消"}
                remaining=int((deadline-time.monotonic())*1000)
                if remaining<1:
                    return {"error":"启动浏览器已用完本次时长"}
                page.goto(target,wait_until="commit",timeout=min(10000,remaining))
                if profile is not None and not verify_login(page,signals,stop,blocked,deadline):
                    return {"error":blocked[0] if blocked else "无法确认 B 站登录，已停止个人试播"}
                return visit(page,blocked,deadline)
            finally:
                browser.close()
    except Exception:
        return {"error":blocked[0] if blocked else "浏览器未就绪或页面无法播放"}
