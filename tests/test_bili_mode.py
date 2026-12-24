import tempfile,threading,time,unittest
from pathlib import Path
from types import SimpleNamespace as N
from unittest.mock import Mock,patch
from core import bili_mode as b,video
from core.engine import CityLifeEngine


class Mode(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.e=CityLifeEngine(data_dir=Path(tmp.name),enable_desktop_toast=False)
        self.addCleanup(self.e.reader.shutdown)
        self.stop=threading.Event()
        for cid in "ab":
            self.e.get_or_create_profile(cid)
            self.e.storage.set_setting("digital:v1:"+cid,dict(enabled=True,online=True,version=4,auto_mail=True))
        p=patch.dict("os.environ",LOCALAPPDATA=tmp.name)
        p.start()
        self.addCleanup(p.stop)

    def change(self,op,cid="a"):
        return b.change(self.e,cid,op,self.stop)

    def test_separate(self):
        self.assertFalse(self.change("read")["personal"])
        with self.assertRaises(ValueError):self.change("personal")
        path=b.folder(self.e,"a")
        path.mkdir(parents=True)
        self.assertNotEqual(path,b.folder(self.e,"b"))
        self.assertTrue(self.change("personal")["personal"])
        self.assertFalse(self.change("read","b")["personal"])
        self.assertEqual(self.e.storage.get_setting("digital:v1:a")["version"],5)
        self.assertFalse(self.change("guest")["personal"])
        self.assertTrue(self.e.storage.get_setting("digital:v1:a")["auto_mail"])
        self.assertTrue(path.exists())

    def test_busy(self):
        for case in [dict(video_queue="x"),dict(task=dict(video=True)),dict(invite=dict(status="pending"))]:
            self.e.storage.set_setting("digital:v1:a",case)
            with self.assertRaises(ValueError):self.change("guest")
            with self.assertRaises(ValueError):self.change("login")
        with self.assertRaises(ValueError):self.change("read","unknown")

    def test_login_alone(self):
        with patch.object(b,"login",side_effect=lambda p,s:s.wait(3)):
            self.assertTrue(self.change("login")["busy"])
            try:
                with self.assertRaises(ValueError):self.change("login","b")
                with self.assertRaises(ValueError):self.change("personal")
            finally:self.stop.set()
            for _ in range(50):
                if not self.change("read")["busy"]:break
                time.sleep(.01)
            self.assertFalse(self.change("read")["personal"])
            self.assertFalse(self.change("read")["busy"])

    def test_status(self):
        r=N(url="https://api.bilibili.com/x/web-interface/nav",status=200,json=lambda:dict(data=dict(isLogin=True)))
        self.assertIs(b.login_status(r),True)
        r.json=lambda:dict(data=dict(isLogin=False))
        self.assertIs(b.login_status(r),False)
        r.json=lambda:dict(data=dict(isLogin=1))
        self.assertIsNone(b.login_status(r))
        r.url="https://example.org/x/web-interface/nav"
        self.assertIsNone(b.login_status(r))

    def test_fail_closed(self):
        for flags in [[],[False],[True,False]]:
            self.assertFalse(video.verify_login(None,flags,lambda:False,[],0))
        self.assertTrue(video.verify_login(None,[True],lambda:False,[],0))
        self.assertFalse(video.verify_login(None,[True],lambda:True,[],0))

    def test_personal_never_falls_back(self):
        with patch("playwright.sync_api.sync_playwright") as init:
            browser=init.return_value.__enter__.return_value.chromium
            browser.launch_persistent_context.side_effect=RuntimeError
            result=video.play("BV1ouUWzPED9?p=1",lambda:False,profile=self.e.data_dir)
            self.assertIn("error",result)
            browser.launch_persistent_context.assert_called_once()
            browser.launch.assert_not_called()

    def test_no_cross_origin(self):
        h=Mock(client_address=("127.0.0.1",1),headers={"Host":"localhost:8765","Origin":"null",
            "X-CityLife-Server-Id":"local","Content-Length":"26"})
        h._read_json.return_value=dict(cid="a",op="read")
        server=N(port=8765,server_id="local",engine=self.e,bili_stop=self.stop)
        b.handle(h,server)
        h._send_json.assert_called_with(403,{})
        h.headers["Origin"]="http://localhost:8765"
        b.handle(h,server)
        self.assertEqual(h._send_json.call_args.args[0],200)
