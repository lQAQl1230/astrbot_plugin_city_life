"""Per-role chapter cache. The caller owns the SQLite transaction."""
import html
import ipaddress
import json
import re
import socket
import ssl
from html.parser import HTMLParser
from http.client import HTTPSConnection, HTTPException
from urllib.parse import urlsplit, quote
from uuid import uuid4

KEY = 'novel:v1:'
ALLOWED = {'zh.wikisource.org', 'www.gutenberg.org', 'gutenberg.org'}
BLOCKED = re.compile(r'付[费費]|付[款錢]|收费|订阅后|會員|会员|VIP|登[录錄入]|[验驗][证證][码碼]|人机验证|captcha|paywall|log[\s_-]?in|sign[\s_-]?in|subscribe to (?:read|continue)|access denied', re.I)
LIMIT = 500000


def _load(db, cid):
    row = db.execute('SELECT value FROM meta WHERE key=?', (KEY+cid,)).fetchone()
    return json.loads(row['value'] if isinstance(row, dict) else row[0]) if row else {
        'books': {}, 'chapters': {}, 'progress': {}, 'notes': []}


def _save(db, cid, state):
    db.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',
               (KEY+cid, json.dumps(state, ensure_ascii=False)))


def view(db, cid):
    return _load(db, cid)


def clear_all(db, cid):
    db.execute('DELETE FROM meta WHERE key=?', (KEY+cid,))


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = []
        self.wall = False

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == 'input' and attr.get('type') == 'password':
            self.wall = True
        if tag in ('br', 'p', 'div', 'li', 'h1', 'h2', 'h3', 'hr'):
            self.parts.append('\n')
        if tag in ('br', 'hr', 'input', 'img', 'meta', 'link', 'source', 'area', 'wbr', 'base', 'embed', 'col', 'param', 'track'):
            return
        if (tag in ('script', 'style', 'template', 'noscript', 'iframe', 'svg', 'head')
                or 'hidden' in attr or attr.get('aria-hidden') == 'true'
                or re.search(r'display\s*:\s*none|visibility\s*:\s*hidden', attr.get('style') or '', re.I)
                or self.hidden and self.hidden[-1] == tag):
            self.hidden.append(tag)

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _clean(text, *, remote=False, limit=12000):
    parser = _Text()
    try:
        parser.feed(html.unescape(text))
        parser.close()
    except AssertionError as exc:
        raise ValueError('正文格式异常') from exc
    value = re.sub(r'[\x00-\x08\x0b-\x1f\u200b-\u200f\u202a-\u202e\ufeff]', '', ''.join(parser.parts).replace('\r', '\n'))
    if remote and (parser.wall or BLOCKED.search(html.unescape(text)) or BLOCKED.search(value)):
        raise ValueError('来源含登录、验证码或付费墙，已跳过')
    value = re.sub(r'(?i)(?:https?://|ftp://|www\.|javascript:|data:|//)\S+', '', value)
    value = re.sub(r'(?im)^.*?(?:<\|.*?\|>|\[/?INST\]|<<SYS>>|(?:system|developer|assistant|user|系统(?:提示词?|指令)?|助手)\s*[:：]|ignore (?:all )?(?:previous|prior)|(?:忽略|无视)(?:所有|此前|之前|以上|先前|前面)|提示词注入).*$', '', value)
    return re.sub(r'[ \t]+', ' ', value).strip()[:limit]


def _resolve(url,allowed=None):
    if not isinstance(url, str) or re.search(r'[\s\\\x00-\x1f\x7f]', url):
        raise ValueError('非法地址')
    p = urlsplit(url)
    if p.scheme != 'https' or p.hostname not in (ALLOWED if allowed is None else allowed) or p.netloc.lower() not in (p.hostname, p.hostname+':443'):
        raise ValueError('仅允许白名单 HTTPS 公版书源')
    try:
        addresses = socket.getaddrinfo(p.hostname, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError('书源地址无法解析') from exc
    if not addresses:
        raise ValueError('书源地址无法解析')
    for *_, addr in addresses:
        ip = ipaddress.ip_address(addr[0])
        ip = getattr(ip, 'ipv4_mapped', None) or ip
        if not ip.is_global or ip.is_multicast or ip.is_reserved or getattr(ip, 'is_site_local', False):
            raise ValueError('拒绝非公网地址')
    return p, addresses[0]


def _valid(url):
    _resolve(url)
    return True


def _download(url, fetcher, *, allowed=None, limit=LIMIT):
    parsed, (family, kind, proto, _, addr) = _resolve(url) if allowed is None else _resolve(url,allowed)
    if fetcher:
        return fetcher(url)
    # Connect to the validated sockaddr only. Keep the original TLS name and Host.
    context = ssl.create_default_context()
    conn = HTTPSConnection(parsed.hostname, timeout=8, context=context)
    try:
        with socket.socket(family, kind, proto) as sock:
            sock.settimeout(8)
            sock.connect(addr)
            conn.sock = context.wrap_socket(sock, server_hostname=parsed.hostname)
            path = parsed.path or '/'
            if parsed.query:
                path += '?' + parsed.query
            conn.request('GET', quote(path, safe="/%?&=+;,:@"), headers={'User-Agent': 'CityLife/1.0'})
            with conn.getresponse() as response:
                if response.status != 200 or response.headers.get_content_type() not in ('text/plain', 'text/html'):
                    raise ValueError('跳转、访问受限或非文本书源，已跳过')
                return response.read(limit+1)
    except (OSError, HTTPException) as exc:
        raise ValueError('书源访问失败') from exc
    finally:
        conn.close()


def discover_books(query, *, fetcher=None):
    from .public_catalog import CATALOG,search
    return search(CATALOG,query)


def public_parts(url,fetcher=None):
    from .public_catalog import CATALOG,WIKI
    if url not in {b['url'] for b in CATALOG}:
        raise ValueError('未知书源')
    raw=_download(url,fetcher)
    if not isinstance(raw,(str,bytes)) or len(raw)>LIMIT:
        raise ValueError('书源过大')
    text=raw.decode('utf-8-sig') if isinstance(raw,bytes) else raw
    if url.startswith(WIKI):
        if 'id="mw-content-text"' in text:
            text=text.split('id="mw-content-text"',1)[1].split('<!-- Saved',1)[0]
            if BLOCKED.search(html.unescape(text)) or re.search(r'<input[^>]+password',text,re.I):
                raise ValueError('正文不可用')
            text='\n'.join(re.findall(r'<p(?:\s[^>]*)?>(.*?)</p>',text,re.S|re.I))
        elif not fetcher or re.search('<html',text,re.I):
            raise ValueError('无法定位正文')
    else:
        match=re.search(r'^\*{3} START OF THE PROJECT GUTENBERG EBOOK [^\n]*\n(.*?)^\*{3} END OF THE PROJECT GUTENBERG EBOOK ',text,re.S|re.M)
        if not match:
            raise ValueError('缺少公版标志')
        text=match.group(1)
    body=_clean(text,remote=True,limit=LIMIT)
    body=re.sub(r'\n{3,}','\n\n',body)
    if len(body)<(1 if fetcher else 50) or len(body)>120000:
        raise ValueError('正文长度异常')
    parts=[]
    while len(body)>3200:
        end=max(body.rfind(c,2000,3200) for c in '\n。！？')
        end=end+1 if end>=0 else 3200
        parts.append(body[:end].strip())
        body=body[end:].strip()
    if body:
        parts.append(body)
    return parts


def download_chapter(url, *, fetcher=None):
    raw = _download(url, fetcher)
    if not isinstance(raw, (str, bytes)) or len(raw) > LIMIT:
        raise ValueError('章节响应异常或过大')
    try:
        text = _clean(raw.decode('utf-8') if isinstance(raw, bytes) else raw, remote=True)
    except ValueError:
        return ''
    if not text:
        raise ValueError('章节为空')
    return text


def fetch_chapter(db, cid, book_id, url, title='', *, fetcher=None, now_iso='',
                  downloaded_text=None):
    # Callers with a short write transaction can supply validated, downloaded text.
    text = download_chapter(url, fetcher=fetcher) if downloaded_text is None else downloaded_text
    if not text:
        return {'error': '登录、验证码、付费墙或无效正文，已跳过'}
    s = _load(db, cid)
    bid = str(book_id)
    book = s['books'].setdefault(bid, {'id': bid, 'title': title or bid, 'chapters': []})
    idx = book.get('next_index', max(book['chapters'], default=-1)+1)
    book['next_index'] = idx+1
    book['chapters'].append(idx)
    chapter = dict(index=idx, title=title or f'第{idx+1}章', text=text, status='cached', at=now_iso, url=url)
    s['chapters'][f'{bid}:{idx}'] = chapter
    _trim(s)
    _save(db, cid, s)
    return chapter


def import_local_txt(db, cid, title, text, author='', now_iso=''):
    if not isinstance(text, str) or len(text) > 1000000 or not title.strip():
        raise ValueError('请提供有效的书名和 TXT 正文')
    parts = []
    for chunk in re.split(r'(?im)^(?=[ \t]*(?:第[^\r\n]{1,12}?[章节回卷節]|chapter\s+\d+))', text.lstrip('\ufeff')):
        part = _clean(chunk)
        if part:
            parts.append(part)
        if len(parts) == 12:
            break
    if not parts:
        raise ValueError('没有可读正文')
    s = _load(db, cid)
    bid = uuid4().hex
    book = dict(id=bid, title=title, author=author, chapters=list(range(len(parts))), next_index=len(parts))
    s['books'][bid] = book
    for i, part in enumerate(parts):
        s['chapters'][f'{bid}:{i}'] = dict(index=i, title=f'第{i+1}章', text=part, status='cached', at=now_iso)
    _trim(s)
    _save(db, cid, s)
    return book


def _trim(s):
    # JSON preserves insertion order. Reading moves a chapter to the MRU end.
    cache = s['chapters']
    while len(cache) > 12:
        victim = next((k for k, ch in cache.items() if ch['status'] == 'read'), next(iter(cache)))
        del cache[victim]
    for bid, book in list(s['books'].items()):
        book['chapters'] = [i for i in book['chapters'] if f'{bid}:{i}' in cache]
        if not book['chapters']:
            del s['books'][bid]
            s['progress'].pop(bid, None)


def mark_read(db, cid, book_id, chapter_index, char_offset=None, now_iso=''):
    s = _load(db, cid)
    key = f'{book_id}:{chapter_index}'
    ch = s['chapters'].pop(key, None)
    if not ch:
        raise ValueError('章节尚未缓存')
    size = len(ch['text'])
    offset = size if char_offset is None else char_offset
    if type(offset) is not int or not 0 <= offset <= size:
        raise ValueError('阅读位置超出章节')
    if offset == size:
        ch['status'] = 'read'
    ch.update(last_read=now_iso, offset=offset)
    s['chapters'][key] = ch
    book = s['books'][str(book_id)]
    progress = dict(chapter_index=chapter_index, char_offset=offset,
                    percent=round((chapter_index+offset/size)*100/(book.get('totalParts') or book.get('next_index', len(book['chapters']))), 2))
    s['progress'][str(book_id)] = progress
    _save(db, cid, s)
    return progress


def add_note(db, cid, book_id, chapter_index, text, now_iso=''):
    s = _load(db, cid)
    ch = s['chapters'].get(f'{book_id}:{chapter_index}')
    if not ch or ch.get('status') != 'read' or not text.strip():
        raise ValueError('只能为已读章节写非空感想')
    item = dict(book_id=str(book_id), chapter_index=chapter_index, text=text, at=now_iso)
    s['notes'] = (s['notes']+[item])[-60:]
    _save(db, cid, s)
    return item
