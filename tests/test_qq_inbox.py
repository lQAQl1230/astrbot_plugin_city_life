import os,unittest,json,time
from types import SimpleNamespace as N
from uuid import uuid4
from unittest.mock import Mock
from core.qq_inbox import Inbox, snapshot, preview, handle, TTL


class Plain:
    def __init__(self,s):self.text=s


def incoming(peer="111222",mid="1",text="你好"):
    return N(is_private_chat=lambda:True,get_platform_name=lambda:"aiocqhttp",
        get_platform_id=lambda:"test",get_self_id=lambda:"87654321",get_sender_id=lambda:peer,
        message_obj=N(message_id=mid),get_messages=lambda:[Plain(text)])


class QQ(unittest.TestCase):
    def setUp(self):
        self.clients={"87654321":object()}
        p=N(meta=lambda:N(name="aiocqhttp",id="test"),bot=N(_wsr_api_clients=self.clients))
        self.c=N(platform_manager=N(platform_insts=[p]))
        self.board=uuid4().hex
        self.box=Inbox("a",self.board,True)
        self.addCleanup(self.box.close)
        self.box.refresh(self.c)
        self.e=N(qq_inbox=self.box,social_peers=["b"],social_board_path=self.board)

    def test_mixed_preview(self):
        quote=type("Reply",(),{"text":"别人的原文"})()
        image=type("Image",(),{"url":"不读取图片地址"})()
        face=type("Face",(),{})()
        for i,(parts,expected) in enumerate([
            ([quote,Plain("收到"),face],"[回复][表情] 收到"),
            ([image,Plain("来看看")],"[图片] 来看看"),
            ([image],"[图片]"),([face],"[表情]"),
            ([Plain("验"),face,Plain("证码")],"[内容已隐藏]"),
            ([Plain("上行\n下行")],"上行 下行"),
            ([image,Plain("好"*90)],"[图片] "+"好"*55),
        ]):
            event=incoming(mid=str(i+1))
            event.get_messages=lambda:parts
            self.box.receive(event,Plain)
            self.assertEqual(snapshot(self.e,"a")["rows"][0]["text"],expected)

    def test_read(self):
        for i in range(16):
            self.box.receive(incoming(mid=str(i),text="好"*70),Plain)
        self.box.receive(incoming(mid="15",text="重复"),Plain)
        rows=snapshot(self.e,"a")["rows"]
        self.assertEqual(len(rows),10)
        self.assertEqual(rows[0]["text"],"好"*60)
        self.assertNotIn("111222",str(rows))

    def test_separate(self):
        for peer in ["111222","333222"]:
            self.box.receive(incoming(peer),Plain)
        self.assertEqual(len({r["sender"] for r in self.box.rows}),2)
        self.assertFalse(snapshot(self.e,"z")["online"])

    def test_reconnect(self):
        self.box.receive(incoming(),Plain)
        self.clients["87654321"]=object()
        self.box.refresh(self.c)
        self.assertFalse(self.box.rows)
        self.clients["123"]=object()
        self.box.refresh(self.c)
        self.assertFalse(self.box.link)
        self.clients.clear()
        self.box.refresh(self.c)
        self.assertFalse(snapshot(self.e,"a")["online"])

    def test_exclusions(self):
        for key,value in [("is_private_chat",False),("get_platform_name","other"),("get_platform_id","another"),
                          ("get_self_id","999"),("get_sender_id","87654321")]:
            event=incoming()
            setattr(event,key,lambda:value)
            self.box.receive(event,Plain)
        self.assertFalse(self.box.rows)
        self.box.enabled=False
        self.box.receive(incoming(),Plain)
        self.assertFalse(self.box.rows)

    def test_expire(self):
        self.box.payload["updated"]-=TTL+1
        self.assertFalse(snapshot(self.e,"a")["online"])

    def test_hide(self):
        for s in ("验证码 1","www.example.com","https://example.org","token abc","１２３４５６","a\x00b"):
            self.assertEqual(preview(s),"[内容已隐藏]")
        self.assertEqual(preview(None),"[非文本消息]")

    @unittest.skipUnless(os.name=="nt","Windows shared view")
    def test_shared(self):
        b=Inbox("b",self.board,True)
        try:
            b.refresh(self.c)
            b.receive(incoming(),Plain)
            self.assertEqual(snapshot(self.e,"b")["rows"][0]["text"],"你好")
            self.assertFalse(snapshot(self.e,"a")["rows"])
            self.e.social_peers=[]
            self.assertFalse(snapshot(self.e,"b")["online"])
            self.e.social_peers=["b"]
        finally:b.close()
        self.assertFalse(snapshot(self.e,"b")["online"])

    def test_local(self):
        h=Mock(client_address=("127.0.0.1",1),headers={"Host":"localhost:8765","Content-Length":"11",
            "Origin":"http://localhost:8765","X-CityLife-Server-Id":"local"})
        h._read_json.return_value={"cid":"a"}
        s=N(port=8765,server_id="local",engine=self.e)
        for origin in ("http://localhost:8765","http://127.0.0.1:6185","null"):
            h.headers["Origin"]=origin
            handle(h,s)
            self.assertEqual(h._send_json.call_args.args[0],200)
        for origin in ("","https://evil.example","http://192.168.1.10:6185"):
            h.headers["Origin"]=origin
            handle(h,s)
            h._send_json.assert_called_with(403,{})
        h.headers["Origin"]="null"
        h.headers["X-CityLife-Server-Id"]="wrong"
        handle(h,s)
        h._send_json.assert_called_with(403,{})

