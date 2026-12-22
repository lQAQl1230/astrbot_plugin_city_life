"""Small static reader. Run in an isolated interpreter without browser credentials."""
from html.parser import HTMLParser
from http.client import HTTPConnection, HTTPSConnection
from urllib.parse import urlsplit, quote
import ipaddress
import socket
import sys
import json

PAGES = {
    "cat": ("猫的世界", "https://zh.wikipedia.org/wiki/家猫"),
    "moon": ("月球漫游", "https://science.nasa.gov/moon/facts/"),
    "mars": ("火星探索", "https://science.nasa.gov/mars/facts/"),
    "python": ("编程入门", "https://docs.python.org/zh-cn/3/tutorial/appetite.html"),
    "html": ("网页是怎样写的", "https://developer.mozilla.org/zh-CN/docs/Web/HTML"),
}
QUERIES = {"cat":"猫科动物","moon":"月球探测","mars":"火星探测",
           "python":"Python编程","html":"超文本","ocean":"鲸类",
           "art":"水彩画","music":"钢琴","book":"中国古典小说"}
LIMIT = 1800000
VOID = set("area base br col embed hr img input link meta param source track wbr".split())
OMIT = set("script style nav form noscript template aside footer header svg button dialog table figure".split())


class _Extractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = []
        self.in_title = 0
        self.in_paragraph = 0
        self.title_parts = []
        self.paragraphs = []
        self.current = []

    def handle_starttag(self, tag, attrs):
        attrs = {k: (v or '') for k,v in attrs}
        if tag in VOID:
            return
        hidden = (
            "hidden" in attrs
            or attrs.get("aria-hidden", "").lower() == "true"
            or any(
                word in (attrs.get("class", "") + " " + "".join(attrs.get("style", "").split())).lower()
                for word in ("hidden", "display:none", "visibility:hidden")
            )
        )
        if self.skip or tag in OMIT or hidden:
            self.skip.append(tag)
        elif tag == "title":
            self.in_title += 1
        elif tag == "p":
            self.in_paragraph += 1
            if self.in_paragraph == 1:
                self.current = []

    def handle_endtag(self, tag):
        if self.skip:
            # HTML permits implicit closing of list items inside navigation.
            if tag in self.skip:
                del self.skip[len(self.skip)-1-self.skip[::-1].index(tag):]
            return
        if tag == "title":
            self.in_title = max(0, self.in_title - 1)
        elif tag == "p" and self.in_paragraph:
            self.in_paragraph -= 1
            if self.in_paragraph == 0:
                text = " ".join("".join(self.current).split())
                if text:
                    self.paragraphs.append(text)
                self.current = []

    def handle_data(self, data):
        if self.skip:
            return
        if self.in_title:
            self.title_parts.append(data)
        if self.in_paragraph:
            self.current.append(data)


def extract(html: str) -> tuple[str, str]:
    if not isinstance(html, str):
        raise TypeError("html must be a string")

    parser = _Extractor()
    parser.feed(html)
    parser.close()

    title = " ".join("".join(parser.title_parts).split())
    ignore = ("此页面由社区", "View in English", "此页面由英文", "Skip to", "This page was")
    body = next((p for p in parser.paragraphs if len(p) >= 30 and not p.startswith(ignore)), "")
    if title.casefold() in ("登录","login","sign in","log in") or any(
        marker in (title + " " + " ".join(parser.paragraphs[:3])).casefold()
        for marker in ("登录后", "请登录", "立即登录", "login required", "sign in to continue")
    ):
        raise ValueError("login wall detected")
    if len(body) < 30:
        raise ValueError("正文不足30字符")

    return title[:60], body[:90]

class PublicHTTPS(HTTPSConnection):
    def connect(self):
        # Resolve once and pin the validated address while TLS verifies the original host.
        for family, kind, proto, _, addr in socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM):
            ip = ipaddress.ip_address(addr[0])
            if not ip.is_global or ip.is_multicast or getattr(ip, "ipv4_mapped", None):
                continue
            raw = socket.socket(family, kind, proto)
            try:
                raw.settimeout(self.timeout)
                raw.connect(addr)
                self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
                return
            except OSError:
                raw.close()
                raise
        raise ValueError("private")


def search(key, turn):
    # Only pre-defined public terms leave the machine. Never accept result URLs.
    conn = PublicHTTPS("zh.wikipedia.org", timeout=9)
    try:
        path = "/w/api.php?action=query&generator=search&gsrnamespace=0&gsrlimit=3&prop=info&format=json&gsrsearch="
        conn.request("GET", path+quote(QUERIES[key]), headers={
            "User-Agent":"CityLifeReader/2.7.1 (personal reading; https://www.npmjs.com/package/cortico-world-city-life)"})
        response = conn.getresponse()
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError("search")
        raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("size")
        pages = json.loads(raw)["query"]["pages"].values()
        titles = [p["title"] for p in sorted(pages,key=lambda p:p["index"])
                  if p.get("ns")==0 and "redirect" not in p and 0<len(p["title"])<=100
                  and not any(c in p["title"] for c in ":/\\?#%") and p["title"] not in (".","..")]
        return "https://zh.wikipedia.org/wiki/"+quote(titles[turn % len(titles)].replace(" ","_"),safe="")
    finally:
        conn.close()


def visit(page):
    if page.startswith("find-"):
        _,key,turn = page.split("-")
        try:
            url = search(key,int(turn))
        except Exception:
            return {"error":"站内搜索失败或没有可读条目"}
    else:
        _, url = PAGES[page]
    u = urlsplit(url)
    conn = PublicHTTPS(u.hostname, timeout=12)
    try:
        conn.request("GET", quote(u.path, safe="/%"), headers={"Accept":"text/html", "User-Agent":"CityLifeReader/2.7 (personal reading)"})
        response = conn.getresponse()
        if response.status != 200:
            return {"error": "未跟随跳转" if 300 <= response.status < 400 else "站点未返回正文"}
        if response.headers.get_content_type() != "text/html":
            return {"error":"内容格式不支持"}
        raw = response.read(LIMIT + 1)
        if len(raw) > LIMIT:
            return {"error":"页面超过大小限制"}
        try:
            title, excerpt = extract(raw.decode("utf-8"))
        except ValueError as exc:
            return {"error":"需要登录" if "login" in str(exc) else "未找到可读正文"}
        return {"title":title, "excerpt":excerpt, "url":url}
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        result = visit(sys.argv[1])
    except TimeoutError:
        result = {"error":"网页加载超时"}
    except Exception:
        result = {"error":"连接失败或地址不允许"}
    print(json.dumps(result, ensure_ascii=True))
