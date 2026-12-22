import unittest
from unittest.mock import Mock
from core.discover import shortlist
from core.video_notes import review
from core.frame_text import subtitle


def row(i, title, duration="03:00"):
    return dict(bvid=f"BV{i:010}", title=title, duration=duration)


class VideoQuality(unittest.TestCase):
    def test_topics(self):
        for key, good, bad in [
            ("cat","猫科动物野外捕猎纪录片","《猫科动物》剧情解说"),
            ("mars","火星探测科普","火星救援里的航天"),
            ("moon","月球天文科普","独行月球电影解说"),
            ("ocean","野生海豚觅食","鲸鱼座科普"),
            ("art","水彩画绘制步骤","水彩滤镜教程"),
            ("book","古典小说原著精读","古典小说电视剧解说"),
            ("music","钢琴独奏音乐会","钢琴烤漆教学"),
            ("python","Python3.12 编程教程","Pythonic 教程"),
            ("html","HTML5 网页开发","HTMLish 代码")]:
            with self.subTest(key=key):
                self.assertEqual([x["title"] for x in shortlist([row(1,bad),row(2,good)],key,[])],[good])

    def test_no_fallback(self):
        self.assertFalse(shortlist([row(1,"猫科动物"),row(2,"电影解说 猫科动物科普")],"cat",[]))

    def test_priority(self):
        a,b=row(1,"猫科动物科普"),row(2,"猫科动物野生习性科普纪录片","08:20")
        self.assertEqual(shortlist([a,b],"cat",[])[0]["title"],b["title"])
        self.assertEqual(shortlist([a,b],"cat",[b["bvid"]])[0]["title"],a["title"])

    def test_subtitle_rows(self):
        a,b=(30,25,"雪豹生活在"),(62,24,"高山地带")
        self.assertEqual(subtitle([b,a]), "雪豹生活在 高山地带")
        self.assertFalse(subtitle([a,(180,25,"无关信息")]))
        self.assertFalse(subtitle([a,a,b]))

    def test_evidence(self):
        cue={"from":1,"to":2,"content":"雪豹生活在高山地带"}
        data=dict(ranges=[[0,3]], cues=[dict(cue,content="哦")],ocr=[cue])
        ask=Mock(return_value='{"summary":"雪豹栖息地","thought":"我很好奇","evidence":1}')
        self.assertEqual(review(data,ask,lambda:False)["source"],"画面识字")
        data["ranges"]=[[5,6]]
        self.assertIn("notice",review(data,ask,lambda:False))
        ask.assert_called_once()

class Preview(unittest.TestCase):
    def run_preview(self, zone="动物", desc="自然纪录", stop=False):
        import time
        from core.discover import preview
        items=shortlist([row(i,"猫科动物科普") for i in range(5)],"cat",[])
        page=Mock()
        page.evaluate.side_effect=lambda js,arg: dict(items[int(arg["bv"][2:])],zone=zone,desc=desc)
        result=preview(page,items,"cat",[],time.monotonic()+10,lambda:stop,lambda:False)
        return result,page.evaluate.call_count

    def test_metadata(self):
        result,n=self.run_preview()
        self.assertEqual(n,1)
        self.assertEqual(set(result),{"bvid","title","matches","seconds"})
        for zone,desc in [("影视杂谈",""),("动物","电影解说"),("游戏","")]:
            result,n=self.run_preview(zone,desc)
            self.assertIn("error",result)
            self.assertEqual(n,3)
        self.assertEqual(self.run_preview(stop=True)[1],0)

    def test_preview_skip_and_stop(self):
        import time
        from core.discover import preview
        items=shortlist([row(i,"猫科动物科普") for i in range(3)],"cat",[])
        page=Mock()
        page.evaluate.side_effect=[dict(items[0],zone="电影",desc=""),dict(items[1],zone="动物",desc="")]
        args=(page,items,"cat",[],time.monotonic()+10,lambda:False,lambda:False)
        self.assertEqual(preview(*args)["bvid"],items[1]["bvid"])
        page.evaluate.side_effect=[None]
        self.assertIn("error",preview(*args))

    def test_missing_zone_needs_independent_evidence(self):
        from core.discover import preview
        import time
        title="好奇号火星探测车的火星之旅"
        items=shortlist([row(1,title)],"mars",[])
        for desc,seconds,ok in [(title,180,False),("火星电影的幕后故事内容",180,False),
                                 (title+"，介绍火星车如何降落到火星地表",180,True),
                                 ("介绍火星车如何降落到火星地表",240,False)]:
            page=Mock()
            page.evaluate.return_value=dict(items[0],desc=desc,seconds=seconds,zone="")
            result=preview(page,items,"mars",[],time.monotonic()+10,lambda:False,lambda:False)
            self.assertEqual("bvid" in result,ok)
