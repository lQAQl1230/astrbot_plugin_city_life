"""Manual public catalog lookup. No logins, book text or remote search terms."""
import re
import time
import threading
from html.parser import HTMLParser
from urllib.parse import urlsplit,urljoin
from . import novel,local_books

HOME={'wx':'https://weread.qq.com/','fq':'https://fanqienovel.com/','qd':'https://m.qidian.com/'}
RULES={'weread.qq.com':('wx',r'/web/(?:reader|bookDetail)/[A-Za-z0-9_-]{6,120}'),
       'fanqienovel.com':('fq',r'/page/[0-9]{6,24}'),
       'www.qidian.com':('qd',r'/book/[0-9]{4,20}')}
KEY='bookmarks:v1:'
LIMIT=2500000
_lock=threading.Lock()
_cache={}


def canonical(url):
    if not isinstance(url,str) or len(url)>2048 or re.search(r'[\s\\\x00-\x1f]',url):
        return None
    try:
        parsed=urlsplit(url)
    except ValueError:
        return None
    host=parsed.netloc.lower()
    if host in ('qidian.com','m.qidian.com'):
        host='www.qidian.com'
    if parsed.scheme!='https' or host not in RULES:
        return None
    site,pattern=RULES[host]
    path=parsed.path.removesuffix('/')
    if re.fullmatch(pattern,path):
        return site,HOME[site].rstrip('/')+path+('/' if site=='qd' else '')


def clean(s):
    if not isinstance(s,str):
        return ''
    s=' '.join(s.split())
    if not 1<=len(s)<=80 or re.search(r'[<>\x00-\x1f\u202a-\u202e\u2066-\u2069]|https?://',s):
        return ''
    return s


class Listings(HTMLParser):
    def __init__(self,site):
        super().__init__()
        self.site=site
        self.item=None
        self.results={}

    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if tag=='a':
            self.item=None
            href=attrs.get('href') or ''
            if not href or len(href)>2048:
                return
            try:
                item=canonical(urljoin(HOME[self.site],href))
            except ValueError:
                return
            if item and item[0]==self.site:
                self.item=item
                self.title=clean(attrs.get('title'))
                self.direct=[]
                self.field=None
                self.nested=False
        elif self.item:
            self.nested=True
            classes=(attrs.get('class') or '').split()
            if 'title' in classes or any(x.endswith('_title_name') for x in classes):
                self.field=tag

    def handle_data(self,data):
        if self.item:
            if self.field and clean(data):
                self.title=clean(data)
            if not self.nested:
                self.direct.append(data)

    def handle_endtag(self,tag):
        if not self.item:
            return
        if tag==self.field:
            self.field=None
        if tag=='a':
            title=self.title or clean(''.join(self.direct))
            if self.site=='qd':
                title=title.removesuffix('在线阅读').strip()
            if title and not title.isdigit() and title not in ('立即阅读','开始阅读','免费阅读','详情'):
                self.results[self.item[1]]=title
            self.item=None


def discover(site):
    if site not in HOME:
        raise ValueError
    with _lock:
        now=time.monotonic()
        age,rows=_cache.get(site,(-1000,[]))
        if now-age<300:
            return rows
        raw=novel._download(HOME[site],None,allowed={urlsplit(HOME[site]).hostname},limit=LIMIT)
        if len(raw)>LIMIT:
            raise ValueError
        parser=Listings(site)
        parser.feed(raw.decode('utf-8-sig'))
        parser.close()
        rows=[dict(url=u,title=t,site=site) for u,t in list(parser.results.items())[:60]]
        if not rows:
            raise ValueError
        _cache[site]=(now,rows)
        return rows


def lookup(engine,req):
    cid=req['cid']
    store=engine.storage
    key=KEY+cid
    op=req['op']
    from . import book_watch
    if op=='check':
        if not isinstance(req.get('url'),str):
            raise ValueError
        return book_watch.check(engine,cid,req['url'])
    if op=='discover':
        def online():
            s=store.get_setting('digital:v1:'+cid,{})
            return s.get('enabled') is True and s.get('online') is True
        if not online():
            return dict(error='offline')
        try:
            rows=discover(req['site'])
        except (OSError,ValueError):
            return dict(error='unavailable')
        if not online():
            return dict(error='offline')
        profile=store.load_profile(cid)
        interests=store.get_setting('digital:v1:'+cid,{}).get('interests','')
        pool=[dict(key=b['url'],name=b['title']+'.book',pos=0,**b) for b in rows]
        ranked=[]
        while pool and len(ranked)<8:
            item=local_books.choose(pool,interests,profile.persona_summary,cid)
            pool.remove(item)
            ranked.append({k:item[k] for k in ('title','site','url')})
        return dict(rows=ranked)
    with engine._mutation_thread_lock:
        saved=store.get_setting(key,[])
        if op=='batch':
            items=req.get('items')
            if not isinstance(items,list) or not 1<=len(items)<=20:
                raise ValueError
            merged={b['url']:b for b in saved}
            for item in items:
                if not isinstance(item,dict):
                    raise ValueError
                site,url=canonical(item.get('url')) or (None,None)
                title=clean(item.get('title'))
                if not title or site not in ('qd','fq'):
                    raise ValueError
                merged[url]=dict(merged.get(url,{}),title=title,url=url,site=site)
            if len(merged)>40:
                raise ValueError
            saved=list(merged.values())
            store.set_setting(key,saved)
        elif op in ('track','untrack','ack'):
            error=book_watch.edit(saved,req)
            if error:
                return dict(error=error)
            store.set_setting(key,saved)
        elif op in ('save','remove'):
            site,url=canonical(req['url']) or (None,None)
            if not url:
                raise ValueError
            old=next((b for b in saved if b['url']==url),{})
            saved=[b for b in saved if b['url']!=url]
            if op=='save':
                title=clean(req['title'])
                if not title or len(saved)>=40:
                    raise ValueError
                saved.insert(0,dict(old,title=title,url=url,site=site))
            store.set_setting(key,saved)
        elif op!='list':
            raise ValueError
        return dict(saved=saved,pick=book_watch.choose(engine,cid,saved))


def handle(handler,server):
    from urllib.parse import urlparse
    host=handler.headers.get("Host","")
    origin=handler.headers.get("Origin","")
    if origin=="null":
        # AstrBot WebUI plugin_page renders views inside a sandboxed/srcdoc iframe (Origin: null).
        origin_ok=True
    else:
        parsed_origin=urlparse(origin)
        origin_ok=(
            parsed_origin.scheme in ("http","https")
            and parsed_origin.hostname in ("127.0.0.1","localhost","::1")
        )
    if (host not in ("127.0.0.1:"+str(server.port),"localhost:"+str(server.port),"[::1]:"+str(server.port))
            or not origin_ok or handler.client_address[0] not in ("127.0.0.1","::1")
            or handler.headers.get("X-CityLife-Server-Id")!=server.server_id):
        return handler._send_json(403,{})

    try:
        if not 0<int(handler.headers.get('Content-Length','0'))<=8192:
            handler.close_connection=True
            raise ValueError
        req=handler._read_json()
        store=server.engine.storage
        if not isinstance(req.get('cid'),str) or not store.load_profile(req['cid']):
            raise ValueError
        if req.get('op') in ('track','check'):
            from . import reading_login
            if not reading_login.permitted(handler,server):
                return handler._send_json(403,{})
        if req.get('op') in ('window','wxShelf','wxStatus','review'):
            from . import reading_login
            if not reading_login.permitted(handler,server):
                return handler._send_json(403,{})
            if req['op']=='review':
                from . import reading_review
                data=reading_review.configure(server.engine,req['cid'],dict(req,op=req.get('action')))
            elif req['op']=='window':
                data=reading_login.open_window(server.engine,req)
            else:
                from . import weread
                data=weread.lookup(server.engine,req)
        else:
            data=lookup(server.engine,req)
    except Exception:
        return handler._send_json(400,dict(ok=False))
    handler._send_json(200,data)
