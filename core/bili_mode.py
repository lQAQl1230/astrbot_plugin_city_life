"""Role-specific Edge profiles. Login is performed by the user in Edge."""
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit

HOME="https://www.bilibili.com/"
NAV="/x/web-interface/nav"


def folder(engine,cid):
    base=Path(engine.data_dir).resolve()
    key=os.path.normcase(str(base))+"\0"+cid
    return base/"browser_profiles"/"bili"/hashlib.sha256(key.encode()).hexdigest()


def login_status(response):
    # Observe the site's own login indicator; never export browser storage.
    u=urlsplit(response.url)
    if u.scheme=="https" and u.netloc=="api.bilibili.com" and u.path==NAV and response.status==200:
        try:
            value=response.json()["data"]["isLogin"]
            return value if type(value) is bool else None
        except Exception:
            pass
    return None


def login(path,stop):
    from playwright.sync_api import sync_playwright
    path.mkdir(mode=0o700,parents=True,exist_ok=True)
    with sync_playwright() as pw:
        ctx=pw.chromium.launch_persistent_context(str(path),channel="msedge",headless=False,
            chromium_sandbox=True,accept_downloads=False,args=["--disable-sync"],timeout=15000)
        try:
            page=ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(HOME,wait_until="commit",timeout=20000)
            while ctx.pages and not stop.is_set():
                ctx.pages[0].wait_for_timeout(400)
        except Exception:
            if ctx.pages and not stop.is_set():
                raise
        finally:
            ctx.close()


def mode_info(engine,cid,state):
    personal=state.get("bili_personal") is True
    busy=cid in getattr(engine,"_bili_busy",set())
    message=getattr(engine,"_bili_status",{}).get(cid,"")
    if busy:
        message="请在独立 Edge 窗口登录，完成后关闭该窗口。"
    elif not message:
        message="个人模式 · 播放前检查登录，失效则停止。" if personal else "游客模式 · 使用临时浏览器。"
    return dict(cid=cid,personal=personal,busy=busy,message=message,
        locked=bool(state.get("video_queue") or (state.get("task") or {}).get("video") or (time.time()-(state.get("invite") or {}).get("at",time.time())<86400 and (state.get("invite") or {}).get("status") in ("pending","accepted","screening","started","finishing"))))


def report(engine,cid,message):
    with engine._mutation_thread_lock:
        status=vars(engine).setdefault("_bili_status",{})
        status[cid]=message


def change(engine,cid,op,stop):
    with engine._mutation_thread_lock:
        if not isinstance(cid,str) or not engine.storage.load_profile(cid):
            raise ValueError
        key="digital:v1:"+cid
        state=engine.storage.get_setting(key,{})
        info=mode_info(engine,cid,state)
        if op=="read":
            return info
        if info["busy"] or info["locked"] or stop.is_set():
            raise ValueError
        path=folder(engine,cid)
        if op=="login":
            busy=vars(engine).setdefault("_bili_busy",set())
            if busy:
                raise ValueError
            busy.add(cid)
            def run():
                msg="登录窗口已结束。"
                try:
                    login(path,stop)
                    msg="窗口已关闭，登录状态将在个人模式试播时确认。"
                except Exception:
                    msg="登录窗口未就绪，请检查 Edge 和 Playwright。"
                finally:
                    with engine._mutation_thread_lock:
                        busy.discard(cid)
                        report(engine,cid,msg)
            try:
                threading.Thread(target=run,daemon=True).start()
            except RuntimeError:
                busy.discard(cid)
                raise ValueError
        elif op in ("guest","personal"):
            if op=="personal" and not path.is_dir():
                raise ValueError
            if not state.get("enabled") and op=="personal":
                raise ValueError
            with engine.storage._connect(immediate=True) as db:
                row=db.execute("SELECT value FROM meta WHERE key=?",(key,)).fetchone()
                current=json.loads(row[0]) if row else {}
                if current.get("version",0)!=state.get("version",0):
                    raise ValueError
                current.update(version=current.get("version",0)+1)
                if op=="personal":
                    current["bili_personal"]=True
                else:
                    current.pop("bili_personal",None)
                db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",(key,json.dumps(current)))
            state=current
            report(engine,cid,"")
        else:
            raise ValueError
        return mode_info(engine,cid,state)


def handle(h,server):
    host=h.headers.get("Host","")
    if (host not in ("127.0.0.1:"+str(server.port),"localhost:"+str(server.port))
            or h.headers.get("Origin")!="http://"+host or h.client_address[0]!="127.0.0.1"
            or h.headers.get("X-CityLife-Server-Id")!=server.server_id):
        return h._send_json(403,{})
    try:
        if not 0<int(h.headers.get("Content-Length","0"))<=512:
            raise ValueError
        req=h._read_json()
        result=change(server.engine,req["cid"],req["op"],server.bili_stop)
    except (KeyError,ValueError,TypeError,OSError):
        return h._send_json(409,{})
    h._send_json(200,result)
