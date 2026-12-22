from core.video_feedback import review_id
import unittest
class IdTest(unittest.TestCase):
    def test_review_id(self):
        a=review_id("one","BV1ouUWzPED9?p=1","开心")
        self.assertNotIn("BV",a)
        self.assertNotIn("开心",a)
        self.assertEqual(len({a,review_id("one","BV1ouUWzPED9?p=2","开心"),review_id("two","BV1ouUWzPED9?p=1","开心"),review_id("one","BV1ouUWzPED9?p=1","失落")}),4)
