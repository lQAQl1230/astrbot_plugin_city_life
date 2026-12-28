import tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from core import book_watch as watch,bookstores as shop
from core.engine import CityLifeEngine

class Watch(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.e=CityLifeEngine(data_dir=Path(root.name)/'data',backup_dir=Path(root.name)/'backup',enable_desktop_toast=False)
        self.e.get_or_create_profile('a','A')
        self.e.storage.set_setting('digital:v1:a',dict(enabled=True,online=True,interests='海洋'))
        self.url='https://fanqienovel.com/page/123456789'
        self.q='https://m.qidian.com/book/123456/'
        self.op('batch',items=[dict(title='冒险',url=self.q),dict(title='海洋',url=self.url)])
        self.op('track',url=self.url)
    def op(self,op,**kw):
        return shop.lookup(self.e,dict(cid='a',op=op,**kw))
    def current(self):
        return next(b for b in self.op('list')['saved'] if b['url']==self.url)
    def test_baseline(self):
        with patch.object(watch,'latest',return_value='第一章') as p:
            self.op('check',url=self.url)
            self.assertFalse(self.current()['watch']['unread'])
            self.assertEqual(self.op('check',url=self.url)['notice'],'cooldown')
            p.assert_called_once()
    def test_delta(self):
        with patch.object(watch,'latest',side_effect=['A','B','B',None]):
            for i in range(4):
                with patch.object(watch.time,'time',return_value=100000+100*i):
                    self.op('check',url=self.url)
        self.op('ack',url=self.url,last='A')
        self.assertTrue(self.current()['watch']['unread'])
        self.op('ack',url=self.url,last='B')
        self.assertFalse(self.current()['watch']['unread'])
    def test_offline(self):
        self.e.storage.set_setting('digital:v1:a',{})
        with patch.object(watch,'latest') as p:
            self.assertEqual(self.op('check',url=self.url)['error'],'offline')
            p.assert_not_called()
    def test_role(self):
        self.assertEqual(shop.lookup(self.e,dict(cid='b',op='list'))['saved'],[])
        self.assertEqual(self.op('list')['pick'],self.url)
    def test_import(self):
        self.op('batch',items=[dict(title='新书',url=self.url+'?key=no')])
        self.assertIn('watch',self.current())
        with self.assertRaises(ValueError):
            self.op('batch',items=[dict(title='改',url=self.url),dict(title='坏',url='https://invalid.com')])
        self.assertEqual(self.current()['title'],'新书')
    def test_cancel(self):
        def cancel(url):
            self.op('untrack',url=url)
            return 'A'
        with patch.object(watch,'latest',side_effect=cancel):
            self.op('check',url=self.url)
        self.assertNotIn('watch',self.current())
    def test_parsers(self):
        for url,html in [(self.url,'{"lastChapterTitle":"书 1"}'),(self.q,'<meta content="书 1" property="og:novel:latest_chapter_name">')]:
            with patch.object(watch.novel,'_download',return_value=html.encode()):
                self.assertEqual(watch.latest(url),'书 1')
        with self.assertRaises(ValueError):
            watch.latest('https://127.0.0.1/')
    def test_limit(self):
        for i in range(5):
            url=self.url+str(i)
            self.op('save',url=url,title='书')
            out=self.op('track',url=url)
        self.assertEqual(out['error'],'full')
    def test_auto(self):
        with patch.object(watch,'latest',return_value='A') as f:
            watch.check(self.e,'a')
            watch.check(self.e,'a')
            f.assert_called_once()
