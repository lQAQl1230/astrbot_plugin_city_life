import sys,unittest,tempfile
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core import public_catalog as cat,phone_autonomy as phone,novel
from core.engine import CityLifeEngine

class Discovery(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.e=e=CityLifeEngine(data_dir=Path(root.name)/'data',backup_dir=Path(root.name)/'backup',enable_desktop_toast=False)
        e.get_or_create_profile('a','A')
        e.storage.set_setting('digital:v1:a',dict(enabled=True,online=True,interests='三国'))
        self.enable(True)
        self.urls=[]
        self.enterContext(patch.object(novel,'_resolve',return_value=(None,(0,0,0,0,0))))
    def enable(self,on):
        with self.e.storage._connect(immediate=True) as db:phone.update_settings(db,'a',novel_fetch_public=on,music_auto=False)
    def runstep(self,day=1,online=True,fetch=None):
        def pull(url):
            self.urls.append(url)
            return '这是一个历史故事。'*800
        return phone.run_novel_step(self.e,'a',f'2026-12-{day:02}T10:10:10',online=online,fetcher=fetch or pull)
    def test_search(self):
        self.assertEqual(novel.discover_books(' 王· 羲之 ')[0]['title'],'兰亭集序')
        self.assertEqual(len(novel.discover_books('古腾堡')),2)
        self.assertFalse(novel.discover_books('不存在的题材'))
    def test_resume(self):
        self.assertEqual(self.runstep()['book_id'],'biao')
        with self.e.storage._connect() as db:self.assertAlmostEqual(novel.view(db,'a')['progress']['biao']['percent'],33.33)
        self.assertEqual(self.runstep()['chapter_index'],1)
        self.assertFalse(self.runstep()['acted'])
        self.assertEqual(self.runstep(2)['chapter_index'],2)
        self.assertEqual(len(self.urls),1)
        self.assertNotEqual(self.runstep(2)['book_id'],'biao')
    def test_offline(self):
        self.assertFalse(self.runstep(online=False)['acted'])
        self.runstep()
        self.enable(False)
        self.assertFalse(self.runstep()['acted'])
        self.enable(True)
        with self.e.storage._connect() as db:self.assertAlmostEqual(novel.view(db,'a')['progress']['biao']['percent'],33.33)
        self.assertEqual(self.runstep()['chapter_index'],1)
        self.assertEqual(len(self.urls),1)
    def test_failover(self):
        self.assertFalse(self.runstep(fetch=lambda _: '登录后可看')['acted'])
        self.assertNotEqual(self.runstep()['book_id'],'biao')
    def test_revoke(self):
        def cancel(url):
            self.enable(False)
            return '未授权正文'
        self.assertFalse(self.runstep(fetch=cancel)['acted'])
        with self.e.storage._connect() as db:
            self.assertFalse(novel.view(db,'a')['books'])
    def test_body(self):
        url=cat.WIKI+'桃花源記'
        text='登录<nav>菜单</nav><div id="mw-content-text"><p>山水风景</p><!-- Saved -->'
        self.assertEqual(novel.public_parts(url,lambda _:text),['山水风景'])
        with self.assertRaises(ValueError):novel.public_parts(url,lambda _:text.replace('山水风景','付费'))
        with self.assertRaises(ValueError):novel.public_parts('https://example.com/',lambda _:text)
    def test_series(self):
        s=dict(fetched_urls=[cat.WIKI+'西遊記/第001回'])
        self.assertEqual(cat.pick(s,'a','冒险','','today',{})[0],'west2')
    def test_clear(self):
        self.runstep()
        with self.e.storage._connect(immediate=True) as db:
            self.assertIsNotNone(cat.pending(db,'a'))
            self.assertIsNone(cat.pending(db,'b'))
            phone.clear_all(db,'a')
            self.assertIsNone(cat.pending(db,'a'))
