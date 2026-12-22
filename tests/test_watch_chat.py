import unittest
import test_invites as fixtures
from core.watch_chat import Conversation, unique_line


class WatchChat(unittest.TestCase):
    def setUp(self):
        self.case=fixtures.Party("test_four")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.ready()
        self.case.do("b","tick")
        self.task=self.case.e.reader.launch.call_args.args[2]
        self.chat=Conversation(self.case.e,self.task)

    def test_progress(self):
        self.assertEqual(self.chat.progress(5),[])
        first=self.chat.progress(6,[dict(content="私人字符串 火星")])
        self.assertEqual(len(first),1)
        self.assertIn("火星",first[0]["text"])
        self.assertNotIn("私人字符串",str(first))
        self.assertEqual(self.chat.progress(16),first)
        rows=self.chat.finish(89)
        self.assertEqual(len(rows),6)
        self.assertEqual(len({r["cid"] for r in rows[:4]}),4)
        for a,b in zip(rows,rows[1:]):
            self.assertNotEqual(a["cid"],b["cid"])
            if b["reply"]:self.assertEqual(a["cid"],b["reply"])
        self.assertEqual([r["phase"] for r in rows],["watch"]*4+["after"]*2)

    def test_stop(self):
        self.case.e.reader.watch_snapshot=(self.task["token"],self.chat.progress(19))
        for cid in "abcd":self.assertEqual(len(self.case.card(cid)["talk"]),2)
        self.case.do("c","video_cancel",t=20)
        for cid in "abcd":self.assertNotIn("talk",self.case.card(cid))

    def test_stale(self):
        self.case.e.reader.watch_snapshot=("older",self.chat.progress(19))
        self.assertEqual(self.case.card("d")["talk"],[])

    def test_short(self):
        self.assertEqual(self.chat.finish(5.9),[])

    def test_repeat(self):
        self.assertFalse(unique_line("ＡB！",["ab"]))
        self.assertFalse(unique_line("...",[]))
        self.assertTrue(unique_line("想看下一集",["那就等等吧"]))

    def test_double(self):
        case=fixtures.Screening("test_once")
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.start()
        chat=Conversation(case.e,case.task)
        case.finish(ranges=[[0,21]],watch_chat=chat)
        rows=case.card("b")["talk"]
        self.assertEqual(rows,case.card("a")["talk"])
        self.assertEqual(len(rows),4)
        self.assertEqual({r["cid"] for r in rows},{"a","b"})
        self.assertIsNone(case.do("b",t=86500)["social"]["card"])
