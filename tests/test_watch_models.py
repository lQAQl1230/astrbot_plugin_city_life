import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from core.watch_models import Board, Live, worker, clean_reply

class Models(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.board=Board(Path(td.name)/"mock.sqlite")
        self.chat=Live(NS(storage=NS(load_profile=lambda c:NS(persona_summary="PRIVATE"))),
                       dict(token="receipt",screen="show",seats=list("abcd")),self.board)
        self.cues=[{"content":"火星的日落是蓝色的"}]

    def test_filter(self):
        for text in ("龙娘：你好","看 https://example.com","换行\n测试","密码在这里","你好"*30,"SKIP",None):
            self.assertEqual(clean_reply(text),"")
        self.assertTrue(clean_reply("好想亲眼看看呀！"))

    def test_missing(self):
        for k in "abc":self.board.pulse(k)
        self.assertEqual(self.chat.progress(7,self.cues)[0]["source"],"local")
        self.assertFalse(self.board.claim(self.chat.order[0]))

    def test_no_caption(self):
        for k in "abcd":self.board.pulse(k)
        self.chat.wrap_up(64,1,lambda:False)
        self.assertEqual(len(self.chat.finish(64)),6)
        self.assertFalse(any(self.board.claim(k) for k in "abcd"))

    def test_cancel(self):
        for k in "abcd":self.board.pulse(k)
        self.chat.progress(7,self.cues)
        cid=self.chat.order[0]
        nonce,_,_=self.board.claim(cid)
        self.assertIsNone(self.board.claim(cid))
        self.chat.close()
        self.board.respond(cid,nonce,"这是迟到的回复")
        self.assertEqual(self.board.result(nonce),"")
        self.assertFalse(self.chat.finish(7))

    def test_timeout(self):
        for k in "abcd":self.board.pulse(k)
        self.chat.progress(7,self.cues)
        self.chat.wrap_up(7,0,lambda:False)
        self.assertEqual([r["source"] for r in self.chat.finish(7)],["local"]*4)

    async def test_workers(self):
        calls=[]
        async def ask(cid,prompt):
            calls.append((cid,prompt))
            return ["蓝色会不会像海水一样深","我也想去看","带相机拍下来","照片记得分享","蓝色让我想到海","我们想到一起啦"][len(calls)-1]
        workers=[asyncio.create_task(worker(self.board,k,lambda p,c=k:ask(c,p),lambda:True)) for k in "abcd"]
        try:
            # Wait for all four workers, not an assumed process startup delay.
            for _ in range(100):
                with self.board.open() as db:
                    if db.execute("SELECT count(*) FROM ready").fetchone()[0]==4:
                        break
                await asyncio.sleep(.05)
            else:
                self.fail("not all four model workers registered")
            for seconds in [6,18,45,57]:
                for _ in range(50):
                    rows=self.chat.progress(seconds,self.cues)
                    if not self.chat.pending:break
                    await asyncio.sleep(.05)
            await asyncio.to_thread(self.chat.wrap_up,63,5,lambda:False)
            rows=self.chat.finish(63)
            self.assertEqual([r["source"] for r in rows],["model"]*6)
            self.assertEqual([r["cid"] for r in rows],[c for c,p in calls])
            self.assertEqual(len(set(c for c,p in calls[:4])),4)
            self.assertIn(rows[0]["text"],calls[1][1])
            self.assertNotIn("PRIVATE",str(calls))
            self.assertNotIn("receipt",str(calls))
        finally:
            for w in workers:w.cancel()
            await asyncio.gather(*workers,return_exceptions=True)

    def test_paraphrase(self):
        from core.watch_models import adds_detail
        prior=["原来火星的日落是蓝色的，好神奇！"]
        self.assertFalse(adds_detail("火星日落居然是蓝色的，真特别！",prior))
        self.assertTrue(adds_detail("要是画下来，天空该用哪种蓝呢？",prior))

    def test_old_response(self):
        for k in "abcd":self.board.pulse(k)
        cid=self.chat.order[0]
        self.chat.progress(7,self.cues)
        nonce,_,_=self.board.claim(cid)
        self.board.respond(self.chat.order[1],nonce,"不是本人的回复")
        self.assertIsNone(self.board.result(nonce))
        self.board.respond(cid,nonce,"这是正确的回复")
        self.assertEqual(self.board.result(nonce),"这是正确的回复")
        self.assertEqual(self.board.result(nonce),"")

    def test_budget(self):
        from core.watch_models import budget
        for v in (None,True,-1,0,float('nan'),float('inf')):
            self.assertEqual(budget(v,2),0)
        self.assertEqual(budget(9,2),4.5)
        self.assertEqual(budget(22,1),10)
        self.assertEqual(budget(1,2),0)

    def test_classify(self):
        for k in 'abcd':self.board.pulse(k)
        for reason in ("timeout","error","empty","skip","filtered"):
            nonce=self.board.ask(["a"],"a",[],5)
            self.board.claim("a")
            self.board.respond("a",nonce,"",reason)
            self.assertEqual(self.board.outcome(nonce),("",reason))
        self.assertEqual(self.chat.progress(6)[0]["reason"],"no_caption")

    async def test_abort_inflight(self):
        started=asyncio.Event()
        cancelled=asyncio.Event()
        async def ask(prompt):
            started.set()
            try:await asyncio.sleep(15)
            finally:cancelled.set()
        for k in "abcd":self.board.pulse(k)
        w=asyncio.create_task(worker(self.board,self.chat.order[0],ask,lambda:True))
        try:
            self.chat.progress(6,self.cues)
            await asyncio.wait_for(started.wait(),3)
            self.chat.close()
            await asyncio.wait_for(cancelled.wait(),3)
            self.assertFalse(self.chat.done)
        finally:
            w.cancel()
            await asyncio.gather(w,return_exceptions=True)

    def test_voice_and_turns(self):
        bio="温柔，PRIVATE"
        chat=Live(NS(storage=NS(load_profile=lambda c:NS(persona_summary=bio))),
                  dict(token="r",screen="n",seats=list("abcd")),self.board)
        for k in "abcd":self.board.pulse(k)
        for i,at in enumerate((6,18,45,57)):
            chat.progress(at,self.cues)
            cid=chat.order[i]
            nonce,body,_=self.board.claim(cid)
            self.assertNotIn("PRIVATE",body)
            self.assertIn("温柔",body)
            if i:self.assertEqual(json.loads(body)[1],[chat.done[-1]["text"]])
            self.board.respond(cid,nonce,["好想去看一回","要不要一起去","先准备行李吧","我想带相机"][i])
            self.assertEqual(chat.progress(at)[-1]["source"],"model")
        self.assertEqual([r["reply"] for r in chat.done],[""]+chat.order[:-1])
