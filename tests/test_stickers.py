"""Offline album, virtual delivery, and loopback contract tests."""
import importlib.util
import sys
import asyncio
import base64
import io
import json
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

from core import stickers as st, pocket, pocket_group, pocket_threads, video
from core.engine import CityLifeEngine
from core.server import CityLifeHTTPServer

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


def archive(files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream,"w",zipfile.ZIP_DEFLATED) as z:
        for name,data in files:
            z.writestr(name,data)
    return stream.getvalue()


class Album(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.e = CityLifeEngine(data_dir=tmp.name,enable_desktop_toast=False)
        for cid in ("a","b"):
            self.e.get_or_create_profile(cid)

    def act(self,op,cid="a",**kw):
        return st.action(self.e,cid,dict(action=op,**kw))

    def album(self,cid="a"):
        return st.get_state(self.e,cid)

    def test_defaults_and_bounds(self):
        s = self.album()
        self.assertEqual(len(s["categories"]),17)
        self.assertEqual(s["settings"]["like_threshold"],65)
        self.assertFalse(s["settings"]["real_qq_auto_send"])
        self.assertFalse(s["settings"]["real_qq_auto_steal"])
        for k,v in [("like_threshold",101),("bili_daily_limit",-1),("real_qq_auto_steal",1),
                    ("real_qq_send_prob",1.2),("bili_daily_limit",True)]:
            with self.assertRaises(ValueError):
                self.act("update_settings",settings={k:v})
        self.act("update_settings",settings=dict(like_threshold=0))
        self.assertEqual(self.album("b")["settings"]["like_threshold"],65)

    def test_magic_and_isolation(self):
        for bad in [b"",b"GIF",b"RIFFxxxxPNG",b"\x89PNG",PNG+b"x"*(4*st.MB)]:
            with self.assertRaises(ValueError):
                st.upload_sticker(self.e,"a",bad)
        for cid in ["../a","..",r"a\b","C:","/x","NUL",""]:
            with self.assertRaises(ValueError):
                st.upload_sticker(self.e,cid,PNG)
        for data,mime in [(PNG,"png"),(b"\xff\xd8\xffx","jpeg"),(b"RIFF0000WEBP","webp"),(b"GIF89a","gif")]:
            i = st.upload_sticker(self.e,"a",data)
            path,typ = st.get_sticker_file(self.e,"a",i["id"])
            self.assertEqual(path.parent,self.e.data_dir/"stickers"/"a")
            self.assertEqual(typ,"image/"+mime)
            self.assertEqual(path.read_bytes(),data)
            self.assertIsNone(st.upload_sticker(self.e,"a",data))
            with self.assertRaises(ValueError):
                st.get_sticker_file(self.e,"b",i["id"])
            self.act("delete_item",id=i["id"])
            self.assertFalse(path.exists())
        with self.assertRaises(ValueError):
            st.get_sticker_file(self.e,"a","../x")

    def test_categories(self):
        self.act("add_category",key="cat",name="小猫")
        i = st.upload_sticker(self.e,"a",PNG,"cat",broadcast_all=True)
        self.assertEqual(len(self.album("b")["items"]),1)
        self.assertEqual(len(self.album("b")["categories"]),17)
        self.act("delete_category",key="cat")
        self.assertEqual(self.album()["items"][0]["category"],"happy")
        for c in st.DEFAULT_CATEGORIES[:-1]:
            self.act("delete_category",key=c["key"])
        with self.assertRaises(ValueError):
            self.act("delete_category",key="dumb")
        self.assertTrue(st.get_sticker_file(self.e,"a",i["id"])[0].exists())

    def test_zip(self):
        raw = archive([("memes/开心/a.png",PNG),("categories/sad/b.jpg",b"\xff\xd8\xff"),
                       ("害羞/c.gif",b"GIF87a"),("previews/d.png",b"x"),("__MACOSX/x.jpg",b"bad"),
                       ("thumb_cache/y.png",b"x"),("semantic_metadata.json",json.dumps(
                           {"a.png":{"description":"好耶","tags":["猫猫"]}}))])
        items = st.import_zip(self.e,"a",raw,True)
        self.assertEqual([i["category"] for i in items],["happy","sad","shy"])
        self.assertEqual(items[0]["caption"],"好耶")
        self.assertEqual(st.search_stickers(self.e,"b",query="猫猫")[0]["source"],"zip_import")
        self.assertFalse(st.import_zip(self.e,"a",raw))

    def test_zip_unsafe(self):
        link = zipfile.ZipInfo("link.png")
        link.external_attr = 0o120777<<16
        for name in [link,"../a.png",r"x\..\b.png","/tmp/a.png","C:/x.png"]:
            with self.assertRaises(ValueError):
                st.import_zip(self.e,"a",archive([("a.png",PNG),(name,PNG)]))
        for files in [[(f"{i}.png",PNG) for i in range(201)],
                      [("a.png",PNG+b"0"*4*st.MB)],[(str(i),b"0"*st.MB) for i in range(65)]]:
            with self.assertRaises(ValueError):
                st.import_zip(self.e,"a",archive(files))
        self.assertFalse(self.album()["items"])

    def test_pick_and_edit(self):
        a = st.upload_sticker(self.e,"a",PNG,"happy")
        b = st.upload_sticker(self.e,"a",PNG+b"1","happy")
        self.act("update_item",id=a["id"],favorite=True,tags="小猫,狗",caption="哈哈")
        self.assertEqual(st.pick_for_text(self.e,"a","哈哈")["id"],a["id"])
        st.mark_used(self.e,"a",a["id"])
        self.assertEqual(st.pick_for_text(self.e,"a","哈哈")["id"],b["id"])
        self.assertIsNone(st.pick_for_text(self.e,"a","生气"))
        self.assertEqual(st.state(self.e,"a","favorite","小猫","owner_import")["items"][0]["use_count"],1)

    def test_liking_and_log(self):
        self.assertGreater(st.evaluate_liking({"interests":["小猫"]},"小猫")[0],
                           st.evaluate_liking({},"小猫")[0])
        self.assertFalse(st.collect_real(self.e,"a","开心",PNG))
        self.act("update_settings",real_qq_auto_steal=True)
        for _ in range(31):
            self.assertFalse(st.collect_real(self.e,"a","",PNG))
        self.assertTrue(st.collect_real(self.e,"a","快乐",PNG))
        self.assertEqual(len(self.album()["collect_log"]),30)
        self.assertTrue(self.album()["collect_log"][0]["accepted"])

    def test_bili(self):
        day = "2026-12-10"
        def candidate(host,alt="开心"):
            return dict(url="https://"+host+"/pic",alt=alt,kind="bili_emote")
        fetch = Mock(side_effect=lambda u: PNG+u.encode())
        def collect(rows,d=day):
            return st.collect_from_bili(self.e,"a","BV",rows,d,fetcher=fetch)
        invalid = ["evilhdslb.com","i.hdslb.com:443","user@i.hdslb.com","i.hdslb.com.evil","127.0.0.1"]
        self.assertFalse(collect([candidate(h) for h in invalid]+[candidate("i0.hdslb.com","")]))
        fetch.assert_not_called()
        rows = [candidate(f"i{j}.hdslb.com") for j in range(6)]
        self.assertEqual(collect(rows),3)
        self.assertEqual(collect(rows),0)
        self.assertEqual(fetch.call_count,3)
        self.assertEqual(collect(rows[3:],"2026-12-11"),3)
        self.act("update_settings",bili_auto_collect=False)
        self.assertEqual(collect(rows,"2026-12-12"),0)
        self.assertEqual(fetch.call_count,6)
        self.act("update_settings",bili_auto_collect=True)
        fetch.side_effect=lambda _: PNG+b"x"*(1536*1024)
        self.assertFalse(collect(rows,"2026-12-12"))
        self.assertEqual(len(self.album()["items"]),6)
        for j in range(3):
            self.assertTrue(video.permitted(rows[j]["url"],"image",""))

    def test_virtual(self):
        i = st.upload_sticker(self.e,"a",PNG,"happy")
        for peer in ("b","group"):
            st.send_to_virtual_qq(self.e,"a",i["id"],peer)
        with self.e.storage._connect() as db:
            self.assertEqual(pocket.view(db,"b")["messages"][0]["sticker"]["id"],i["id"])
            self.assertEqual(pocket._load(db)["groups"]["b"][0]["sticker"]["cid"],"a")
        self.assertEqual(self.album("b")["items"][0]["source"],"virtual_qq")
        self.assertEqual(self.album()["items"][0]["use_count"],2)
        self.act("update_settings","b",virtual_qq_enabled=False)
        with patch.object(st.random,"random",return_value=0),self.e.storage._connect(True) as db:
            self.assertIsNone(st.automatic(self.e,db,"b","开心",["a"]))
            self.assertTrue(st.automatic(self.e,db,"a","开心",["b"]))

    def test_api(self):
        server = CityLifeHTTPServer(self.e,port=0)
        server.start()
        self.addCleanup(server.stop)
        def request(route,body=None,identity=None,origin="null"):
            req = Request(f"http://127.0.0.1:{server.port}/api/v2/stickers/"+route,
                          json.dumps(body).encode() if body else None,
                          {"Origin":origin,"X-CityLife-Server-Id":identity or server.server_id})
            return build_opener(ProxyHandler({})).open(req,timeout=4)
        body = dict(character_id="a",action="upload",data=base64.b64encode(PNG).decode())
        with self.assertRaises(HTTPError):
            request("action",body,"wrong")
        with self.assertRaises(HTTPError):
            request("state?character_id=a",origin="https://invalid.example")
        with request("action",body) as r:
            self.assertEqual(json.load(r)["data"]["imported"],1)
        with request("state?character_id=a") as r:
            sid = json.load(r)["data"]["items"][0]["id"]
        with request("image?character_id=a&id="+sid) as r:
            self.assertEqual(r.read(),PNG)
            self.assertEqual(r.headers["Content-Type"],"image/png")
            self.assertEqual(r.headers["Cache-Control"],"private, max-age=3600")
            self.assertEqual(r.headers["X-Content-Type-Options"],"nosniff")

    def test_measure_comment_images(self):
        bv = "BV1234567890"
        page = Mock(url=bv)
        page.url = bv
        rows = [dict(url=f"https://i1.hdslb.com/{i}",kind="bili_comment",comment_text="开心",alt="") for i in range(9)]
        for result in [rows,RuntimeError()]:
            page.evaluate.side_effect = [dict(bv=bv,part=1,valid=True,frames=i,epoch=1,
                pos=i/2,changed=False,ended=i==5) for i in range(6)]+[result]
            with patch("core.video.time.monotonic",side_effect=[v/2 for v in range(6) for _ in range(2)]):
                answer = video.measure(page,bv+"?p=1",[],lambda:False,5)
            self.assertTrue(answer["ranges"])
            self.assertEqual(answer.get("bili_stickers",[]),rows[:6] if result is rows else [])

    def test_real_qq_adapter(self):
        # Load the actual plugin methods with inert registration decorators.
        class Image:
            @classmethod
            def fromFileSystem(cls,path):
                obj = cls()
                obj.path = path
                return obj

        class Plain:
            text = "哈哈"

        def decorator(*args,**kwargs):
            def wrap(fn):
                fn.command = decorator
                return fn
            return wrap

        filters = SimpleNamespace(EventMessageType=Mock(),**{k:decorator for k in (
            "event_message_type","llm_tool","on_decorating_result","on_llm_request","command_group","permission_type")})
        import core
        modules = {"album_stub":SimpleNamespace(__path__=[]),"album_stub.core":core,
                   "astrbot":Mock(),"astrbot.api":Mock(),"astrbot.api.event":Mock(filter=filters),
                   "astrbot.api.event.filter":Mock(),"astrbot.api.provider":Mock(),
                   "astrbot.api.message_components":SimpleNamespace(Image=Image,Plain=Plain),
                   "astrbot.api.star":Mock(Star=object,register=decorator)}
        modules.update({"album_stub."+k:v for k,v in sys.modules.items() if k.startswith("core.")})
        spec = importlib.util.spec_from_file_location("album_stub.main",Path(__file__).resolve().parents[1]/"main.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,modules):
            spec.loader.exec_module(module)
        plugin = object.__new__(module.CityLifePlugin)
        plugin.engine,plugin.config = self.e,dict(character_id="a")
        event = Mock()
        event.send = AsyncMock()
        event.get_platform_name.return_value = "aiocqhttp"
        event.chain_result.side_effect = lambda chain:chain
        received = Image()
        received.url = "https://example.qpic.cn/image"
        event.get_messages.return_value = [received]
        event.get_message_str.return_value = "开心"
        chain = [Plain()]
        event.get_result.return_value.chain = chain
        with patch.object(module.stickers,"download",return_value=PNG) as fetch:
            asyncio.run(plugin.city_sticker_receive(event))
            fetch.assert_not_called()
            self.act("update_settings",real_qq_auto_steal=True)
            asyncio.run(plugin.city_sticker_receive(event))
            fetch.assert_called_once()
        asyncio.run(plugin.city_sticker_decorate(event))
        self.assertEqual(len(chain),1)
        self.act("update_settings",real_qq_auto_send=True,real_qq_send_prob=1.)
        asyncio.run(plugin.city_sticker_decorate(event))
        self.assertEqual(chain.pop().subType,1)
        asyncio.run(plugin.city_sticker_decorate(event))
        self.assertEqual(len(chain),1)
        status = asyncio.run(plugin.city_life_send_sticker(event,category="happy"))
        self.assertTrue(json.loads(status)["ok"])
        event.send.assert_awaited_once()
        self.assertEqual(self.album()["items"][0]["use_count"],2)

    def test_automatic_private_and_group(self):
        i = st.upload_sticker(self.e,"a",PNG,"happy")
        plan = dict(day="2026-12-10",topic="放松",roster={"a":"x","b":"y"},tail="",
                    previous="",follow=False,targets={"all":""},closing=False)
        extra = dict(circle=plan,mail={"text":"哈哈","to":"all"})
        with self.e.storage._connect(True) as db, patch.object(st.random,"random",return_value=.1):
            self.assertTrue(pocket_threads.deliver(db,"a",{},"b",plan["day"],100,"开心","",engine=self.e))
            self.assertEqual(pocket.view(db,"b")["messages"][0]["sticker"]["id"],i["id"])
            with patch.object(pocket_group,"prepare",return_value=plan):
                self.assertTrue(pocket_group.settle(self.e,db,"a",{},datetime.now(),extra))
            self.assertEqual(pocket_group.panel(db,"b",{},"")["messages"][0]["sticker"]["id"],i["id"])
        self.assertEqual(self.album()["items"][0]["use_count"],2)
        self.assertEqual(len(self.album("b")["items"]),1)

    def test_capacity_rollback(self):
        with self.e.storage._connect(True) as db:
            album = st._load(db,"a")
            album["items"] = [dict(sha256=str(j)) for j in range(499)]
            st._save(db,"a",album)
        with self.assertRaises(ValueError):
            st.import_zip(self.e,"a",archive([("x.png",PNG),("y.png",PNG+b"1")]))
        self.assertEqual(len(self.album()["items"]),499)
        self.assertFalse(list((self.e.data_dir/"stickers"/"a").glob("*")))

    def test_remote_gateway(self):
        from core.client import EngineGateway
        from core.server import CityLifeHTTPServer
        item = st.upload_sticker(self.e, "a", PNG, "happy", "远程测试")
        server = CityLifeHTTPServer(self.e, port=0)
        server.start()
        self.addCleanup(server.stop)
        gw = EngineGateway(remote_url=f"http://127.0.0.1:{server.port}")
        state = gw.sticker_state("a")
        self.assertEqual(state["total"], 1)
        cached = gw.sticker_file_path("a", item["id"], cache_dir=self.e.data_dir / "remote_cache")
        self.assertTrue(cached.is_file())
        self.assertEqual(cached.read_bytes(), PNG)
        gw.sticker_mark_used("a", item["id"])
        self.assertEqual(self.album()["items"][0]["use_count"], 1)
        self.act("update_settings", real_qq_auto_steal=True)
        self.assertTrue(gw.sticker_collect_real("a", "开心可爱", PNG + b"2"))
        self.assertEqual(len(self.album()["items"]), 2)
