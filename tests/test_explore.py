import unittest
import json
from threading import Event
from unittest.mock import patch,Mock
from core import reading, web_reader
from core.interests import choose
from core.digital import device
import test_web_reading as fixtures


class Explore(unittest.TestCase):
    setUp = fixtures.Reading.setUp
    make = fixtures.Reading.make
    plan = fixtures.Reading.plan
    call = fixtures.Reading.call
    wait = fixtures.Reading.wait
    setup_read = fixtures.Reading.setup_read

    def explore(self):
        self.setup_read()
        device(self.e,'a',self.now,'topic',topic='explore')
        device(self.e,'a',self.now,'interests',topic='绘画 私人草稿')

    def test_choices(self):
        keys=list(web_reader.QUERIES)
        self.assertEqual(choose(keys,"猫咪","",[],0)[0],"cat")
        self.assertEqual(choose(keys,"猫咪","海洋",[],0)[0],"ocean")
        self.assertNotEqual(choose(keys,"猫咪","海洋",["ocean"],2)[0],"ocean")
        for i in range(500):
            key,reason=choose(keys,"宠物","编程 绝密",[keys[i%len(keys)]],i)
            self.assertNotEqual(key, keys[i%len(keys)])
            self.assertNotIn('绝密',reason)
            if i%4==3:self.assertIn("探索",reason)

    def test_per_pet(self):
        self.explore()
        self.assertFalse(self.call()['reflect'])
        self.assertEqual(device(self.e,"b",self.now)["interests"],"")
        with patch('core.reading.fetch',return_value={"excerpt":"测试内容"}) as read:
            self.call("tick")
            self.wait()
            self.assertEqual(read.call_count,1)
            self.assertEqual(read.call_args.args[0],"find-art-0")
            self.assertEqual(self.call()['article']['query'],'水彩画')
        for s in (None,"a"*61,"a\nb"):
            with self.assertRaises(ValueError):device(self.e,"a",self.now,"interests",topic=s)

    def test_model_isolation(self):
        self.explore()
        self.e.cloud_models=Mock()
        self.e.cloud_models.identity.return_value="fixture"
        device(self.e,"a",self.now,"reflect_on",topic="fixture")
        text="海洋是许多生物的家园。这里有很多鲸鱼。"
        self.e.cloud_models.sync.return_value=json.dumps({"evidence":2,"summary":"鲸鱼生活在海洋","thought":"想去看鲸鱼"})
        with patch("core.reading.fetch",return_value={"excerpt":text}) as read:
            self.call("tick")
            self.wait()
            article=self.call()["article"]
            self.assertEqual(article['evidence'],'这里有很多鲸鱼。')
            self.assertNotIn('私人草稿',str(self.e.cloud_models.sync.call_args_list))
            read.assert_called_once()
        self.assertFalse(self.call("offline")["reflect"])
        self.assertIsNone(self.call()["article"])
        self.assertNotIn("recent",self.e.storage.get_setting("digital:v1:a"))

    def test_invalid_model_no_invention(self):
        for response in (None,{},{"evidence":9,"summary":"虚构","thought":"感想"},
                         {"evidence":1,"summary":"<script>","thought":"感想"}):
            with patch("core.reading.fetch",return_value=response):
                self.assertIn("note_error",reading.note_for({"excerpt":"正常的一段文章内容。"},"主题",Event(),Mock(sync=Mock(return_value=json.dumps(response))),"scope"))

    def test_revocation(self):
        self.explore()
        self.call("reflect_on")
        began,done=Event(),Event()
        def reflect(*args):
            began.set()
            done.wait(2)
            return {"thought":"迟到感想"}
        with patch("core.reading.fetch",return_value={"excerpt":"这是一段正文。"}),patch("core.reading.note_for",side_effect=reflect):
            self.call("tick")
            self.assertTrue(began.wait(1))
            self.call("reflect_off")
            done.set()
            self.wait()
            self.assertIsNone(self.call()["article"])

    def test_untrusted_result(self):
        with patch("core.web_reader.PublicHTTPS") as c:
            r=c.return_value.getresponse.return_value
            r.status=200
            r.headers.get_content_type.return_value="application/json"
            rows=[{"title":t,"index":i,"ns":0} for i,t in enumerate(["//example.org","../","abc?x","合法条目"])]
            r.read.return_value=json.dumps({"query":{"pages":dict(enumerate(rows))}}).encode()
            url=web_reader.search("cat",0)
            self.assertEqual(url,"https://zh.wikipedia.org/wiki/"+web_reader.quote("合法条目"))
        self.assertIn("error",web_reader.visit("find-bad-0"))

