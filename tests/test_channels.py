import unittest
from unittest.mock import patch
import tempfile
from pathlib import Path
import test_pc_games as fx
from core import film_channels as ch, shelf, film_book,discover
from core.digital import device

class Channels(unittest.TestCase):
    call,make,plan,setUp=fx.Gaming.call,fx.Gaming.make,fx.Gaming.plan,fx.Gaming.setUp
    def test_consent(self):
        with self.assertRaises(ValueError):
            device(self.e,"a",self.now,"film_learning",topic=True)
        self.call("journal_on")
        x=device(self.e,"a",self.now,"film_learning",topic=True)
        self.assertTrue(x['film']['learning'])
        self.assertFalse(self.call("journal_off")['film']['learning'])
        for mode in ch.PUBLIC:
            self.assertEqual(device(self.e,"a",self.now,"film_source",topic=mode)['film']['source'],mode)
        with self.assertRaises(ValueError):
            device(self.e,"a",self.now,"film_source",topic='https://example.com')
    def test_decay(self):
        row=dict(at=100,score=10,rating=1,memo='private',topic='ocean',count=1)
        d=dict(film_enabled=True,film_learning=True,film_entries=[row])
        self.assertEqual(shelf.weights(d,100),{'ocean':2})
        self.assertEqual(shelf.weights(d,100+7*86400),{'ocean':1})
        self.assertEqual(shelf.weights(d,100+60*86400),{})
        row['score']=1
        self.assertLess(shelf.weights(d,100)['ocean'],0)
        film_book.update(d,'journal_off',None)
        self.assertEqual(shelf.weights(d,100),{})
    def test_identity(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)
            (p/'bili_cookie.json').write_text('{"cookie":"SESSDATA=test; other=unused"}')
            self.assertEqual(ch.session('dafeiyu',p),'SESSDATA=test')
            for cid in ['gpt','mang','hajimi','unknown']:
                self.assertFalse(ch.session(cid,p))
        with patch.object(ch,'session',return_value=''),patch.object(ch,'fetch') as f:
            self.assertIn('未借用',ch.private_read('gpt','关注',''))
            f.assert_not_called()
    def test_routes(self):
        bv='BV0000000000'
        with patch.object(ch,'session',return_value='fake'),patch.object(ch,'fetch',side_effect=[{'isLogin':True},{'items':[{'modules':{'module_dynamic':{'major':{'archive':dict(title='火星',bvid=bv)}}}}]}]):
            self.assertIn(bv,ch.private_read('gpt','关注',''))
        with patch.object(ch,'fetch',side_effect=[dict(aid=3,bvid=bv),dict(replies=[dict(content=dict(message=s)) for s in ['hi','hi','@user','https://test','好看','👍','4']])]) as f:
            self.assertEqual(ch.private_read('gpt','热评',bv).count('· '),3)
            self.assertTrue(all(len(x.args)==1 for x in f.call_args_list))
        for mode,k in [('home','item'),('popular','list'),('related',None)]:
            rows=[dict(title='鲸鱼',duration=121,bvid=bv)]
            with patch.object(ch,'fetch',return_value={k:rows} if k else rows):
                self.assertEqual(ch.feed(mode,bv)[0]['duration'],'2:01')
        with patch.object(ch,'fetch',side_effect=TimeoutError):
            self.assertIn('error',discover.find('art',[],lambda:False,lambda:False,'popular'))
    def test_push(self):
        item=dict(at=10,key='BV0000000000?p=2',seconds=7,score=9,memo='secret')
        self.assertFalse(ch.recommendation([item],10))
        self.assertFalse(ch.recommendation([dict(item,group=True)],9))
        self.assertFalse(ch.recommendation([dict(item,score=3,rating=10)],9))
        self.assertTrue(ch.recommendation([item],9).endswith('BV0000000000/?p=2'))
        self.assertNotIn('secret',ch.recommendation([item],9))

