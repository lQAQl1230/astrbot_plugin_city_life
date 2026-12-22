import unittest
import json
import time
from threading import Event
from unittest.mock import patch
from datetime import timedelta
from core import reading
from core.digital import device
from core.web_reader import extract, visit, PublicHTTPS, LIMIT
import test_digital as fixture


class Reading(unittest.TestCase):
    setUp = fixture.Offline.setUp
    make = fixture.Offline.make
    plan = fixture.Offline.plan
    call = fixture.Offline.call

    def setup_read(self):
        self.call("enable")
        self.call("online")
        clock = patch("core.reading.now_in_tz",return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.addCleanup(self.e.reader.shutdown)

    def wait(self):
        for _ in range(150):
            if self.e.reader.job is None:
                return
            time.sleep(.02)
        self.fail("reading worker leaked")

    def test_no_consent(self):
        with patch("core.reading.fetch") as f:
            self.call("enable")
            self.call("tick")
            f.assert_not_called()
        with self.assertRaises(ValueError):
            device(self.e,"a",self.now,"topic",topic="https://example.org")
        with self.assertRaises(KeyError):
            visit("http://localhost/")
        self.call("online")
        self.call("disable")
        self.assertFalse(self.call("enable")["online_access"])

    def test_safe_paragraph(self):
        html = '<nav><ul><li>导航<li><p>不应该展示</p></ul></nav><div hidden><span></span><p>'+'隐私'*32+'</p></div>'
        html += '<p>此页面由社区翻译'+'甲'*40+'</p><p>'+'乙'*110+'</p>'
        self.assertEqual(extract(html)[1],"乙"*90)
        for doc in ("<p>只有标题</p>", "<title>登录</title><p>"+"密码"*25+"</p>"):
            with self.assertRaises(ValueError):
                extract(doc)

    def test_worker_timeout(self):
        with patch("core.reading.subprocess.Popen") as proc:
            proc.return_value.poll.return_value=None
            result=reading.fetch("moon",Event(),timeout=0)
            self.assertIn("error",result)
            proc.return_value.kill.assert_called_once()

    def test_public_only(self):
        with patch("core.web_reader.socket.getaddrinfo",return_value=[(2,1,6,"",("127.0.0.1",443))]),patch("core.web_reader.socket.socket") as sock:
            with self.assertRaises(ValueError):PublicHTTPS("test.invalid").connect()
            sock.assert_not_called()

    def test_no_redirect_or_huge_file(self):
        with patch("core.web_reader.PublicHTTPS") as c:
            res=c.return_value.getresponse.return_value
            res.status=302
            self.assertIn("error",visit("cat"))
            self.assertEqual(c.return_value.request.call_count,1)
            res.status=200
            res.headers.get_content_type.return_value="text/html"
            res.read.return_value=b"x"*(LIMIT+1)
            self.assertIn("error",visit("moon"))
            res.headers.get_content_type.return_value="application/javascript"
            self.assertIn("error",visit("moon"))

    def test_limit_and_forget(self):
        self.setup_read()
        with patch("core.reading.fetch",return_value={"title":"试读","excerpt":"原文"}) as f:
            for i in range(3):
                self.plan()
                plan=self.e.storage.load_plan("a",self.now.date().isoformat())
                plan.blocks[0].block_id=str(i)
                self.e.storage.save_plan(plan)
                self.call("tick")
                self.wait()
                self.assertEqual(self.call()["attempts"],min(i+1,2))
            self.assertEqual(f.call_count,2)
            self.assertEqual(self.call()["article"]["excerpt"],"原文")
            self.assertIsNone(self.call("read",86400)["article"])
            self.assertIn("本时段已结束",self.call("stop")["status"])
            self.assertIsNone(self.call("forget")["article"])
            self.assertEqual(self.call("offline")["enabled"], True)
            self.assertEqual(self.call()["attempts"],2)

    def test_starpost(self):
        self.setup_read()
        self.e.starpost_directory=str(self.path)
        self.assertTrue(reading.busy(self.e,"hajimi"))
        f=self.path/"bili_browse_hajimi_state.json"
        for val in (True,False):
            f.write_text(json.dumps({"running":val}),encoding="utf8")
            self.assertEqual(reading.busy(self.e,"hajimi"),val)
        with patch("core.reading.busy",return_value=True),patch("core.reading.fetch") as fetch:
            self.assertEqual(self.call("tick")["attempts"],0)
            fetch.assert_not_called()

    def test_stop_revoke_replan_and_contention(self):
        self.setup_read()
        for i,action in enumerate(("stop","offline","disable","forget","replan","shutdown")):
            self.call("enable")
            self.call("online")
            self.plan()
            plan=self.e.storage.load_plan("a",self.now.date().isoformat())
            plan.blocks[0].block_id=str(i)
            self.e.storage.save_plan(plan)
            began,done=Event(),Event()
            def slow(page,cancel):
                began.set()
                done.wait(1)
                return {"excerpt":"迟到"}
            with patch("core.reading.fetch",side_effect=slow):
                if i%2==0:
                    self.now+=timedelta(days=1)
                    self.plan()
                    with patch("core.reading.now_in_tz",return_value=self.now):
                        self.call("tick")
                else:self.call("tick")
                self.assertTrue(began.wait(1))
                with patch("core.reading.now_in_tz",return_value=self.now):
                    if i==0:
                        for a in ("enable","online","tick"):
                            other=device(self.e,"b",self.now,a)
                        self.assertEqual(other["attempts"],0)
                    if action=="replan":self.plan(activity="上班")
                    elif action=="shutdown":self.e.reader.shutdown()
                    else:self.call(action)
                    done.set()
                    self.wait()
                    self.assertIsNone(self.call()["article"])

    def test_thirty_cases(self):
        for i in range(5):
            for mode in ("ok","slow","login","empty","cancel","duplicate"):
                with self.subTest(i=i,mode=mode):
                    now=self.now+timedelta(days=i*6+("ok","slow","login","empty","cancel","duplicate").index(mode))
                    self.now=now
                    self.plan()
                    self.call("enable")
                    self.call("online")
                    with patch.object(self.e.reader,"launch") as launch:
                        self.call("tick")
                        token=launch.call_args.args[-1]["token"]
                    if mode=="cancel":self.call("stop")
                    text="<title>示例</title><p>"+"正文"*30+"</p>"
                    if mode=="login":text="<title>请登录</title>"+text
                    if mode=="empty":text="<p></p>"
                    try:answer=dict(zip(("title","excerpt"),extract(text)))
                    except ValueError:answer={"error":"无法提取"}
                    stamp=now+timedelta(seconds=30 if mode=="slow" else 1)
                    device(self.e,"a",stamp,"finish",delivery=(token,answer))
                    result=device(self.e,"a",stamp)
                    if mode=="duplicate":
                        device(self.e,"a",stamp,"finish",delivery=(token,{"excerpt":"错误"}))
                        self.assertEqual(result,device(self.e,"a",stamp))
                    self.assertEqual(bool((result["article"] or {}).get("excerpt")),mode in ("ok","duplicate"))
                    self.call("forget")

