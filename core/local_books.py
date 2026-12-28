import json
from . import book_reactions as reactions
"""Local plain-text library. No network, filesystem extraction or model calls."""
import base64
import hashlib
import io
import posixpath
import sqlite3
import zipfile
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from html.parser import HTMLParser


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts=[]
        self.skip=0

    def handle_starttag(self, tag, attrs):
        if tag in ('script','style','head','svg'):
            self.skip+=1
        if not self.skip and tag in ('p','div','br','h1','h2','h3','li'):
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script','style','head','svg'):
            self.skip=max(0,self.skip-1)

    def handle_data(self,data):
        if not self.skip:
            self.parts.append(data)


def decode(name,raw):
    if not raw or len(raw)>4194304:
        raise ValueError
    if name.lower().endswith('.txt'):
        try:
            text=raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text=raw.decode('gb18030')
        if '\0' in text:
            raise ValueError
        return text
    if not name.lower().endswith('.epub'):
        raise ValueError
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        entries=z.infolist()
        if (len(entries)>2000 or sum(x.file_size for x in entries)>24000000
                or 'META-INF/encryption.xml' in z.namelist() or any(x.flag_bits&1 for x in entries)):
            raise ValueError
        def xml(path):
            data=z.read(path).decode('utf-8-sig')
            if '<!DOCTYPE' in data or '<!ENTITY' in data or '\0' in data:
                raise ValueError
            return ET.fromstring(data)
        root=xml('META-INF/container.xml').find('.//{*}rootfile').attrib['full-path']
        opf=xml(root)
        paths={i.attrib['id']:i.attrib['href'] for i in opf.findall('.//{*}manifest/{*}item')
               if i.get('media-type') in ('application/xhtml+xml','text/html')}
        parts=[]
        seen=set()
        for item in opf.findall('.//{*}spine/{*}itemref'):
            href=paths.get(item.get('idref'))
            if not href:
                continue
            path=posixpath.normpath(posixpath.join(posixpath.dirname(root),unquote(href.split('#')[0])))
            if path in seen:
                continue
            seen.add(path)
            if path.startswith(('../','/')) or ':' in path or '\\' in path:
                raise ValueError
            parser=Text()
            parser.feed(z.read(path).decode('utf-8-sig'))
            parser.close()
            parts.append(''.join(parser.parts))
        return '\n'.join(parts)


def pages(text):
    result = []
    page = ""
    separator = ""

    for line in text.splitlines():
        line = line.strip()
        if not line:
            if page:
                separator = "\n\n"
            continue

        if page and len(page) + len(separator) + len(line) > 800:
            result.append(page)
            page = ""
            separator = ""

        if len(line)>800:
            end=((len(line)-1)//800)*800
            result.extend(line[i:i+800] for i in range(0,end,800))
            line=line[end:]

        if line:
            page += (separator if page else "") + line
        separator = "\n"

    if page:
        result.append(page)
    return result

def choose(books, interests, persona, cid, learned=None):
    import re
    if not books:
        return None
    reading=[b for b in books if b['pos']>0]
    def terms(value):
        value=value.casefold() if isinstance(value,str) else ''
        tokens=re.findall(r'[a-z0-9]+|[\u3400-\u9fff]+',value[:1600])
        return set(tokens)|{w[i:i+2] for w in tokens for i in range(len(w)-1)
                            if '\u3400'<=w[i]<='\u9fff'}
    likes,traits=terms(interests),terms(persona)
    def score(book):
        name=book['name'].rsplit('.',1)[0].casefold()
        words=terms(name)
        bias=hashlib.sha256((cid+book['key']).encode()).digest()
        tags=reactions.topics(name)
        positive,negative=reactions.preferences(interests,persona)
        fit=sum((learned or {}).get(t,0) for t in tags)
        return (not bool(negative.intersection(tags)),sum(w in name for w in likes),
                fit+len(positive.intersection(tags)),len(words & traits),bias)
    return max(reading or books,key=score)


def attach_following(db,path):
    if not path.is_file():
        return None
    db.execute('ATTACH DATABASE ? AS library_db',(str(path),))
    reactions.setup(db,'library_db.')
    if not db.execute("SELECT 1 FROM library_db.sqlite_master WHERE type='table' AND name='following'").fetchone():
        return None
    return True


def revoke_all(db,path,cid):
    if attach_following(db,path):
        db.execute('DELETE FROM library_db.reactions WHERE cid=?',(cid,))
        db.execute('DELETE FROM library_db.reaction_flags WHERE cid=?',(cid,))
        db.execute('DELETE FROM library_db.following WHERE cid=?',(cid,))


    if any(r[1]=='library_db' for r in db.execute('PRAGMA database_list')):
        db.execute('DELETE FROM library_db.review_access WHERE cid=?',(cid,))


def next_page(db,path,cid,interests,persona,now_iso):
    if not attach_following(db,path):
        return None
    options=[dict(key=k,name=name,pos=i,count=n) for k,name,i,n in db.execute(
        """SELECT b.k,b.name,f.next_page,b.n FROM library_db.books b
           JOIN library_db.following f ON f.cid=b.cid AND f.k=b.k
           WHERE b.cid=? AND f.enabled=1 AND f.next_page<b.n""",(cid,))]
    prior=reactions.history(db,cid,'library_db.')
    pick=choose(options,interests,persona,cid,reactions.weights(prior))
    if not pick:
        return None
    i=pick['pos']
    row=db.execute("SELECT body FROM library_db.leaves WHERE cid=? AND k=? AND i=?",
                   (cid,pick['key'],i)).fetchone()
    if not row or not row[0].strip():
        return None
    excerpt=next((s.strip()[:64] for s in row[0].splitlines() if len(s.strip())>=8),row[0].strip()[:64])
    if not db.execute("""UPDATE library_db.following SET next_page=?,last_at=?,excerpt=?
        WHERE cid=? AND k=? AND enabled=1 AND next_page=?""",
        (i+1,now_iso,excerpt,cid,pick['key'],i)).rowcount:
        return None
    liked=reactions.react(db,cid,pick,row[0],prior,*reactions.preferences(interests,persona))
    grant=db.execute("SELECT value FROM library_db.review_access WHERE cid=? AND k=?",(cid,'local:'+pick['key'])).fetchone()
    if grant and json.loads(grant[0]).get('model'):
        liked=False
    return dict(acted=True,kind='novel',book_id=pick['key'],chapter_index=i,local=True,_echo=liked)


def library(path,req):
    cid=req['cid']
    op=req['op']
    key=req.get('key','')
    if not isinstance(cid,str) or not cid or len(cid)>128 or not isinstance(key,str):
        raise ValueError
    if op=='import':
        name=req['name']
        if not isinstance(name,str) or len(name)>180:
            raise ValueError
        raw=base64.b64decode(req['data'],validate=True)
        key=hashlib.sha256(raw).hexdigest()
        chunks=pages(decode(name,raw))
        if not 0<len(chunks)<=6000:
            raise ValueError
    from contextlib import closing
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS books(cid TEXT,k TEXT,name TEXT,n INTEGER,pos INTEGER,PRIMARY KEY(cid,k))')
        db.execute('CREATE TABLE IF NOT EXISTS leaves(cid TEXT,k TEXT,i INTEGER,body TEXT,PRIMARY KEY(cid,k,i))')
        db.execute('CREATE TABLE IF NOT EXISTS following(cid TEXT,k TEXT,enabled INTEGER,next_page INTEGER,last_at TEXT,excerpt TEXT,PRIMARY KEY(cid,k))')
        reactions.setup(db)
        db.execute('BEGIN IMMEDIATE')
        args=(cid,key)
        if op=='import':
            if not db.execute('SELECT 1 FROM books WHERE cid=? AND k=?',args).fetchone():
                if db.execute('SELECT count(*) FROM books WHERE cid=?',(cid,)).fetchone()[0]>=20:
                    raise ValueError
                db.execute('INSERT INTO books VALUES(?,?,?,?,0)',(*args,name,len(chunks)))
                db.executemany('INSERT INTO leaves VALUES(?,?,?,?)',((*args,i,s) for i,s in enumerate(chunks)))
        elif op=='echo':
            if type(req.get('enabled')) is not bool:
                raise ValueError
            db.execute('INSERT OR REPLACE INTO reaction_flags VALUES(?,?)',(cid,req['enabled']))
        elif op=='follow':
            enabled=req['enabled']
            if type(enabled)!=bool or not db.execute('SELECT 1 FROM books WHERE cid=? AND k=?',args).fetchone():
                raise ValueError
            db.execute("INSERT INTO following VALUES(?,?,?,0,'','') ON CONFLICT(cid,k) DO UPDATE SET enabled=excluded.enabled",(*args,enabled))
            record=reactions.history(db,cid).get(key)
            if record and enabled:
                record.update(streak=0,parked=False)
                reactions.save(db,cid,key,record)
            if not enabled:
                db.execute("DELETE FROM review_access WHERE cid=? AND k=?",(cid,'local:'+key))
        elif op=='remove':
            db.execute("DELETE FROM review_access WHERE cid=? AND k=?",(cid,'local:'+key))
            db.execute('DELETE FROM reactions WHERE cid=? AND k=?',args)
            db.execute('DELETE FROM following WHERE cid=? AND k=?',args)
            db.execute('DELETE FROM leaves WHERE cid=? AND k=?',args)
            db.execute('DELETE FROM books WHERE cid=? AND k=?',args)
        elif op=='open':
            if 'page' in req:
                i=req['page']
                if type(i)!=int or i<0 or not db.execute('UPDATE books SET pos=? WHERE cid=? AND k=? AND n>?',(i,*args,i)).rowcount:
                    raise ValueError
        elif op!='list':
            raise ValueError
        books=[dict(key=k,name=name,count=n,page=i) for k,name,n,i in db.execute(
            'SELECT k,name,n,pos FROM books WHERE cid=? ORDER BY rowid DESC',(cid,))]
        follows={k:dict(follow=bool(flag),readCount=i,lastAt=stamp,excerpt=quote)
                 for k,flag,i,stamp,quote in db.execute('SELECT k,enabled,next_page,last_at,excerpt FROM following WHERE cid=?',(cid,))}
        for b in books:
            b.update(follows.get(b['key'],dict(follow=False,readCount=0)))
        records=reactions.history(db,cid)
        for b in books:
            b.update(records.get(b['key'],{}))
        out=dict(books=books,echo=reactions.echo_on(db,cid),weights=reactions.weights(records))
        if op in ('open','import'):
            current=next(b for b in books if b['key']==key)
            out['current']=dict(**current,text=db.execute('SELECT body FROM leaves WHERE cid=? AND k=? AND i=?',(*args,current['page'])).fetchone()[0])
        return out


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
        if not 0<int(handler.headers.get('Content-Length','0'))<=5700000:
            handler.close_connection=True
            raise ValueError
        req=handler._read_json()
        store=server.engine.storage
        if not isinstance(req.get('cid'),str) or not store.load_profile(req['cid']):
            raise ValueError
        data=library(store.db_path.with_name('local_books.sqlite'),req)
    except Exception:
        return handler._send_json(400,dict(ok=False))
    handler._send_json(200,data)
