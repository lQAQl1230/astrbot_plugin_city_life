import unittest
from unittest.mock import patch
import test_web_reading as fixture
from core import shelf,discover
from core.digital import device
from core.interests import choose


class Shelf(unittest.TestCase):
    setUp = fixture.Reading.setUp
    make = fixture.Reading.make
    plan = fixture.Reading.plan
    call = fixture.Reading.call
    setup_read = fixture.Reading.setup_read
    wait = fixture.Reading.wait

    def test_read_save_clear(self):
        self.setup_read()
        device(self.e,"a",self.now,"interests",topic="猫")
        device(self.e,"a",self.now,"topic",topic="mars")
        with patch("core.reading.fetch",return_value=dict(title="火星",excerpt="正文")):
            self.call("tick")
            self.wait()
        a=self.call("save_web")["shelf"]
        self.assertEqual(a["scores"],{"mars":2})
        self.assertEqual(self.call("save_web")["shelf"],a)
        self.assertNotIn("正文",str(a))
        for cid in "bcd":
            self.e.get_or_create_profile(cid)
            self.assertFalse(device(self.e,cid,self.now)["shelf"]["items"])
        self.assertEqual(self.call("disable")["shelf"]["items"],a["items"])
        self.call("enable")
        device(self.e,"a",self.now,"rest_topic",topic="cat")
        cleared=self.call("forget")["shelf"]
        self.assertFalse(cleared["items"] or cleared["rest"] or cleared["scores"])
        self.assertEqual(self.e.storage.get_setting("digital:v1:a")["interests"],"猫")

    def test_verified_only(self):
        self.call("enable")
        for act in ("save_video","save_web"):
            with self.assertRaises(ValueError):
                self.call(act)
        for record in (dict(last=[]),dict(last=[[0,6]],error="failed"),dict(last=[[0,6]],key="bad")):
            self.assertIsNone(shelf.item({"video_record":dict({"at":5,"key":"BV1ouUWzPED9"},**record)},"video",6))

    def test_video(self):
        key="BV1ouUWzPED9?p=2"
        st=dict(enabled=True,video_record=dict(key=key,last=[[0,6]],at=1,category="art"))
        shelf.update(st,"save_video",None,1,"01")
        self.assertIsNone(shelf.item(st,"video",86401))
        st["video_record"]["at"]=86402
        shelf.revisit(st,dict(video=discover.AUTO),86402,"02")
        self.assertNotIn("returns",st["shelf"][0])
        for _ in range(5):
            shelf.revisit(st,dict(video=key),86402,"02")
        self.assertEqual(st["shelf"][0]["returns"],[86402])
        self.assertIn("?p=2",st["shelf"][0]["url"])
        self.assertEqual(shelf.weights(st,86402+30*shelf.DAY),{})
        self.assertEqual(len(st["shelf"]),1)
        shelf.update(st,"unsave",st["shelf"][0]["id"],86403,"02")
        self.assertFalse(shelf.weights(st,86403))

    def test_decay_and_choice(self):
        self.assertEqual(shelf.scores([("book","save",0)],7*shelf.DAY),{"book":1})
        score=shelf.scores([("art","save",0)]*50,0)
        self.assertEqual(score,{"art":6})
        self.assertEqual(choose(["cat","art"],"","",[],0,score)[0],"art")
        self.assertEqual(choose(["cat","art"],"","猫",[],0,score)[0],"cat")
        self.assertEqual(choose(["cat","art"],"","",["art"],0,score)[0],"cat")

    def test_rest(self):
        st={}
        keys=shelf.active(st,1)
        for k in keys[:-1]:
            shelf.update(st,"rest_topic",k,1,"01")
        with self.assertRaises(ValueError):
            shelf.update(st,"rest_topic",keys[-1],1,"01")
        self.assertEqual(shelf.active(st,2),keys[-1:])
        self.assertEqual(shelf.active(st,1+3*shelf.DAY),keys)
        shelf.update(st,"resume_topic",keys[0],2,"01")
        self.assertIn(keys[0],shelf.active(st,2))

    def test_cross_day_read(self):
        from datetime import timedelta
        self.setup_read()
        for day in range(3):
            if day:
                self.now+=timedelta(days=1)
                self.plan()
            if day!=1:
                device(self.e,"a",self.now,"topic",topic="moon")
            with patch("core.reading.now_in_tz",return_value=self.now), patch(
                    "core.reading.fetch",return_value=dict(title="月亮",excerpt="样本")):
                self.call("tick")
                self.wait()
            if not day:
                self.call("save_web")
            self.assertAlmostEqual(self.call()["shelf"]["scores"]["moon"],
                                   2 * 2 ** (-day/7) + (day==2),delta=.006)

    def test_search_shelf_and_cap(self):
        st=dict(enabled=True)
        for i in range(51):
            st["article"]=dict(at=i,page="find-art-1",url="https://zh.wikipedia.org/wiki/"+str(i),excerpt="a")
            if i<50:
                shelf.update(st,"save_web",None,i,"01")
            else:
                with self.assertRaises(ValueError):
                    shelf.update(st,"save_web",None,i,"01")
        self.assertEqual(len(st["shelf"]),50)
        self.assertEqual(discover.prepare(self.e,"a",st,51)["category"],"art")
        shelf.update(st,"rest_topic","art",52,"01")
        self.assertNotEqual(discover.prepare(self.e,"a",st,53)["category"],"art")
        st["article"]["url"]="https://unknown.invalid"
        self.assertIsNone(shelf.item(st,"web",54))
