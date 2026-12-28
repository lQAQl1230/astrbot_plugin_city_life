import unittest,tempfile,sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core import bookstores as shop,novel,phone_autonomy
from core.engine import CityLifeEngine

class Stores(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.e=CityLifeEngine(data_dir=Path(root.name)/'data',backup_dir=Path(root.name)/'backup',enable_desktop_toast=False)
        shop._cache.clear()
        self.addCleanup(shop._cache.clear)
        self.url='https://www.qidian.com/book/1234567/'
    def test_links(self):
        for url in ['http://www.qidian.com/book/1234567','https://weread.qq.com@evil.com/web/reader/12345678',
                    'https://www.qidian.com.evil.com/book/1234567','https://fanqienovel.com/page/../1234567','https://www.qidian.com/book/1234567/preview','https://127.0.0.1/book/1234567/']:
            self.assertIsNone(shop.canonical(url))
        self.assertEqual(shop.canonical(self.url+'?token=x#info'),('qd','https://m.qidian.com/book/1234567/'))
        self.assertNotIn('m.qidian.com',novel.ALLOWED)
    def test_extract(self):
        p=shop.Listings('fq')
        p.feed('<a href="/page/123456789"><h3 class="title">测试书</h3><h4>作者</h4></a><a href="https://evil.com/">外部</a>')
        self.assertEqual(list(p.results.values()),['测试书'])
    def test_isolation(self):
        for i in range(2):
            out=shop.lookup(self.e,dict(cid='a',op='save',url=self.url+'?code=secret',title='测试书'))
        self.assertEqual(len(out['saved']),1)
        self.assertNotIn('secret',str(out))
        self.assertFalse(shop.lookup(self.e,dict(cid='b',op='list'))['saved'])
        with self.e.storage._connect(immediate=True) as db:
            self.assertFalse(novel.view(db,'a')['books'])
            self.assertEqual(phone_autonomy.view(db,'a')['novel_today'],0)
            phone_autonomy.clear_all(db,'a')
        self.assertFalse(shop.lookup(self.e,dict(cid='a',op='list'))['saved'])
    def test_discover(self):
        self.e.get_or_create_profile('a','A')
        req=dict(cid='a',op='discover',site='wx')
        with patch.object(novel,'_download',return_value='<a href="/web/reader/12345678">历史</a><a href="/web/reader/87654321">海洋</a>'.encode()) as pull:
            self.assertEqual(shop.lookup(self.e,req)['error'],'offline')
            pull.assert_not_called()
            self.e.storage.set_setting('digital:v1:a',dict(enabled=True,online=True,interests='海洋'))
            for i in range(2):
                self.assertEqual(shop.lookup(self.e,req)['rows'][0]['title'],'海洋')
            pull.assert_called_once()
            self.assertEqual(pull.call_args.args[0],shop.HOME['wx'])
