import unittest,sys,tempfile,io,zipfile,base64
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.local_books import pages,decode,library

class TestBooks(unittest.TestCase):
    def test_pages(self):
        self.assertEqual([len(x) for x in pages('甲'*1601)],[800,800,1])
        self.assertEqual(decode('a.txt','今天读书'.encode('gb18030')),'今天读书')
    def test_spine(self):
        f=io.BytesIO()
        with zipfile.ZipFile(f,'w') as z:
            z.writestr('META-INF/container.xml','<container><rootfile full-path="O/book.opf"/></container>')
            z.writestr('O/book.opf','<package xmlns="urn:test"><manifest><item id="b" href="b" media-type="text/html"/><item id="a" href="a" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="a"/><itemref idref="b"/></spine></package>')
            z.writestr('O/a','<script>secret</script><p>第一章</p>')
            z.writestr('O/b','<p>第二章</p>')
        self.assertEqual(decode('a.epub',f.getvalue()).split(),['第一章','第二章'])
        with zipfile.ZipFile(f,'a') as z:z.writestr('META-INF/encryption.xml','x')
        with self.assertRaises(ValueError):decode('a.epub',f.getvalue())
    def test_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            def run(op,cid='a',**kw):return library(Path(tmp)/'db',dict(cid=cid,op=op,**kw))
            data=dict(name='x.txt',data=base64.b64encode(b'x'*1000).decode())
            k=run('import',**data)['current']['key']
            run('open',key=k,page=1)
            self.assertEqual(run('import',**data)['current']['page'],1)
            self.assertFalse(run('list','b')['books'])
            self.assertEqual(run('import','b',**data)['current']['page'],0)
            with self.assertRaises(ValueError):run('open',key=k,page=2)
            self.assertFalse(run('remove',key=k)['books'])
            self.assertEqual(len(run('list','b')['books']),1)

from core.engine import CityLifeEngine
from core import phone_autonomy as phone,novel
from core.local_books import choose
from datetime import datetime,timedelta

class Follow(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        e=self.e=CityLifeEngine(data_dir=Path(tmp.name)/'data',backup_dir=Path(tmp.name)/'backup',enable_desktop_toast=False)
        self.path=e.storage.db_path.with_name('local_books.sqlite')
        self.now=datetime(2026,12,28,10,0)
        for cid in 'ab':
            e.get_or_create_profile(cid,cid)
            e.storage.set_setting('digital:v1:'+cid,dict(enabled=True,interests='绘画、海洋' if cid=='a' else '天文'))
            for title in ('海洋','天文'):
                library(self.path,dict(cid=cid,op='import',name=title+'.txt',data=base64.b64encode((title*1100).encode()).decode()))
    def books(self,c='a'):
        return library(self.path,dict(cid=c,op='list'))['books']
    def allow(self,c='a',ok=True):
        for b in self.books(c):
            library(self.path,dict(cid=c,op='follow',key=b['key'],enabled=ok))
    def tick(self,c='a',key='one'):
        return phone.auto_tick(self.e,c,self.now,dict(key=key),self.e.storage.get_setting('digital:v1:'+c,{}))
    def test_pick(self):
        for c,name in [('a','海洋'),('b','天文')]:
            self.allow(c)
            self.assertTrue(self.tick(c)['local'])
            self.assertEqual([b['name'] for b in self.books(c) if b['readCount']],[name+'.txt'])
            self.assertFalse(self.tick(c)['acted'])
    def test_pause(self):
        self.assertFalse(phone.run_novel_step(self.e,'a',self.now.isoformat())['acted'])
        self.allow()
        self.tick()
        self.allow(ok=False)
        self.assertFalse(phone.run_novel_step(self.e,'a',self.now.isoformat())['acted'])
        self.allow()
        with self.e.storage._connect(immediate=True) as db:phone.update_settings(db,'a',novel_auto=False)
        self.assertFalse(phone.run_novel_step(self.e,'a',self.now.isoformat())['acted'])
    def test_budget_and_finish(self):
        self.allow()
        for i in range(3):phone.run_novel_step(self.e,'a',self.now.isoformat())
        self.assertEqual([x['readCount'] for x in self.books()],[0,2])
        self.assertTrue(all(b['page']==0 for b in self.books()))
        self.now+=timedelta(days=1)
        self.assertEqual(self.tick()['chapter_index'],2)
        self.assertEqual(self.tick(key='two')['chapter_index'],0)
        self.assertEqual([x['readCount'] for x in self.books()],[1,3])
    def test_shared(self):
        self.allow()
        with self.e.storage._connect(immediate=True) as db:novel.import_local_txt(db,'a','日记','这是一本很有趣的日记。')
        self.assertTrue(self.tick()['local'])
        self.assertFalse(self.tick(key='two').get('local'))
        self.assertEqual(sum(b['readCount'] for b in self.books()),1)
    def test_selection(self):
        options=[dict(key='1',name='海洋.txt',pos=0),dict(key='2',name='诗歌.txt',pos=0)]
        self.assertEqual(choose(options,'','喜欢诗歌','a')['key'],'2')
        options[0]['pos']=1
        self.assertEqual(choose(options,'诗歌','','a')['key'],'1')

    def test_revoke_all(self):
        from core.local_books import revoke_all
        self.allow()
        self.allow('b')
        self.tick()
        with self.e.storage._connect(immediate=True) as db:revoke_all(db,self.path,'a')
        self.assertEqual(len(self.books()),2)
        self.assertTrue(all(not x['follow'] and not x['readCount'] for x in self.books()))
        self.assertTrue(all(x['follow'] for x in self.books('b')))

    def test_park_resume(self):
        e=self.e
        e.storage.set_setting('digital:v1:a',dict(enabled=True,interests='不喜欢海洋'))
        book=self.books()[1]
        def resume():
            library(self.path,dict(cid='a',op='follow',key=book['key'],enabled=True))
        resume()
        self.tick()
        self.assertFalse(self.books()[1]['parked'])
        self.tick(key='two')
        self.assertTrue(self.books()[1]['parked'])
        self.assertFalse(self.books()[1]['follow'])
        self.now+=timedelta(days=1)
        self.assertFalse(phone.run_novel_step(e,'a',self.now.isoformat())['acted'])
        resume()
        self.assertEqual(self.tick()['chapter_index'],2)
        self.assertFalse(self.books()[1]['parked'])

    def test_preferences_isolated(self):
        self.allow()
        self.tick()
        a=library(self.path,dict(cid='a',op='list'))
        self.assertEqual(a['weights'],{'自然':1})
        self.assertTrue(a['books'][1]['comment'])
        self.assertFalse(a['echo'])
        self.assertFalse(library(self.path,dict(cid='b',op='list'))['weights'])
        self.assertEqual(choose([dict(key='a',pos=0,name='探索森林.txt'),dict(key='b',pos=0,name='探险.txt')],'','','a',a['weights'])['key'],'a')
        self.assertFalse(library(self.path,dict(cid='a',op='remove',key=a['books'][1]['key']))['weights'])

    def test_echo(self):
        from unittest.mock import patch
        from core import digital_echo
        self.allow()
        self.e.social_cid='a'
        self.e.emotion_engine_url='http://127.0.0.1:1'
        library(self.path,dict(cid='a',op='echo',enabled=True))
        with patch.object(digital_echo.video_feedback,'_local',return_value=dict(enabled=True,character_id='a')) as rpc:
            self.tick()
            self.tick(key='two')
            self.assertEqual(rpc.call_count,2)
            payload=rpc.call_args.args[2]
            self.assertEqual(payload['event_type'],'digital_reading')
            self.assertNotIn('海洋',str(payload))
            with self.e.storage._connect() as db:
                self.assertEqual(digital_echo.read(db,'a')['rows'][0]['status'],'已接收')

    def test_echo_off(self):
        from unittest.mock import patch
        from core import digital_echo
        self.allow()
        with patch.object(digital_echo,'deliver') as rpc:
            self.tick()
            library(self.path,dict(cid='a',op='echo',enabled=True))
            self.e.storage.set_setting('digital:v1:a',dict(enabled=True,interests='海洋',digital_echo=False))
            self.tick(key='two')
            rpc.assert_not_called()
