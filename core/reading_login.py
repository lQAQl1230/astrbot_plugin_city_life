"""User-operated Edge windows. No browser automation or account state access."""
import hashlib
import os
from pathlib import Path
import subprocess
import time
from .bookstores import HOME,canonical


def folder(root,cid,site):
    if not isinstance(cid,str) or not cid.strip() or site not in HOME:
        raise ValueError
    base=Path(root).resolve()
    key=hashlib.sha256(cid.encode('utf8')).hexdigest()
    path=base/key/site
    if path.resolve()!=path:
        raise ValueError
    return path


def edge():
    for env in ('ProgramFiles(x86)','ProgramFiles','LOCALAPPDATA'):
        if os.environ.get(env):
            exe=Path(os.environ[env])/'Microsoft/Edge/Application/msedge.exe'
            if exe.is_file():
                return exe
    raise FileNotFoundError


def root_for(engine):
    city=os.path.normcase(str(Path(engine.data_dir).resolve()))
    return Path(os.environ['LOCALAPPDATA'])/'CityLife'/'Reading'/hashlib.sha256(city.encode()).hexdigest()[:16]


def launch(exe,path,url):
    path.mkdir(parents=True,exist_ok=True)
    subprocess.Popen([str(exe),'--user-data-dir='+str(path),'--no-first-run',
                      '--disable-sync','--no-default-browser-check','--new-window',url],
                     stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                     shell=False,close_fds=True)


def open_window(engine,req):
    cid,site=req['cid'],req['site']
    if req.get('op')!='window' or site not in HOME or not engine.storage.load_profile(cid):
        raise ValueError
    url=HOME[site]
    if 'url' in req:
        platform,url=canonical(req['url']) or (None,None)
        if platform!=site:
            raise ValueError
    with engine._mutation_thread_lock:
        state=engine.storage.get_setting('digital:v1:'+cid,{})
        if state.get('enabled') is not True or state.get('online') is not True:
            return dict(error='offline')
        now=time.monotonic()
        if now-getattr(engine,'_last_book_window',-10)<2:
            return dict(error='busy')
        try:
            launch(edge(),folder(root_for(engine),cid,site),url)
        except (OSError,KeyError):
            return dict(error='edge')
        engine._last_book_window=now
        return dict(requested=True)


def permitted(handler,server):
    host=handler.headers.get('Host')
    return (handler.client_address[0] in ('127.0.0.1','::1')
            and host in [f'{h}:{server.port}' for h in ('127.0.0.1','localhost','[::1]')]
            and handler.headers.get('Origin')=='http://'+host
            and handler.headers.get('X-CityLife-Server-Id')==server.server_id
            and handler.headers.get('Sec-Fetch-Site','same-origin')=='same-origin')
