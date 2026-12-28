import base64,json,tempfile,unittest
from unittest.mock import Mock,patch
from pathlib import Path
from core.engine import CityLifeEngine
from core import local_books,reading_review as rr,phone_autonomy as pa,novel,digital_echo

BODY='夜里走到海边时，我看见一只鲸鱼慢慢跃出海面。它的身后是一片寂静的海洋。'
STAMP='2026-12-25T12:00:00+08:00'
def reply(**kw):
    d=dict(evidence='鲸鱼慢慢跃出海面',comment='我原本以为会听见巨响，没想到最打动我的却是那一刻的安静。',feeling='calm',remember=True)
    return json.dumps(dict(d,**kw))

class Review(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.e=e=CityLifeEngine(data_dir=Path(root.name)/'data',backup_dir=Path(root.name)/'backup',enable_desktop_toast=False)
        e.get_or_create_profile('a','A')
        e.cloud_models=Mock()
        e.leisure_ai_ids={'a'}
        e.cloud_models.identity.return_value='fixture'
        e.cloud_models.sync.return_value=reply()
        e.storage.set_setting('digital:v1:a',dict(enabled=True,online=True,interests='海洋'))
        self.path=e.storage.db_path.with_name('local_books.sqlite')
        self.k=self.book('import',name='私人标题.txt',data=base64.b64encode(BODY.encode()).decode())['current']['key']
        self.book('follow',key=self.k,enabled=True)
        self.key='local:'+self.k
    def book(self,op,**args):
        return local_books.library(self.path,dict(op=op,cid='a',**args))
    def grant(self,enabled=True,echo=True):
        rr.configure(self.e,'a',dict(op='set',key=self.key,enabled=enabled,echo=echo,model='fixture'))
    def rows(self):
        return next(b['rows'] for b in rr.configure(self.e,'a',dict(op='list'))['items'] if b['key']==self.key)
    def read(self):
        return pa.run_novel_step(self.e,'a',STAMP,online=True)
    def test_no_consent(self):
        self.assertTrue(self.read()['acted'])
        self.e.cloud_models.sync.assert_not_called()
    def test_automatic(self):
        self.grant()
        state=self.e.storage.get_setting('digital:v1:a',{})
        with patch.object(digital_echo,'deliver') as send:
            self.assertTrue(pa.auto_tick(self.e,'a',rr.datetime.fromisoformat(STAMP),{'key':'day'},state)['acted'])
            send.assert_called_once()
            self.assertFalse(pa.auto_tick(self.e,'a',rr.datetime.fromisoformat(STAMP),{'key':'day'},state)['acted'])
        self.assertEqual(self.rows()[0]['label'],'平静')
        self.assertNotIn('私人标题',str(self.e.cloud_models.sync.call_args))
        self.assertNotIn('鲸鱼',str(self.rows()))
        self.assertIn('鲸鱼',self.e.cloud_models.sync.call_args.args[1])
    def test_invalid(self):
        self.grant()
        self.e.cloud_models.sync.return_value=reply(evidence='不存在的龙宫和宝藏')
        with patch.object(digital_echo,'deliver') as send:
            self.read()
            send.assert_not_called()
        self.assertIn('error',self.rows()[0])
    def test_no_memory(self):
        self.grant()
        self.e.cloud_models.sync.return_value=reply(remember=False)
        with patch.object(digital_echo,'deliver') as send:
            self.read()
            send.assert_not_called()
        self.assertFalse(self.rows()[0]['remember'])
    def test_cancel(self):
        self.grant()
        def revoke(*args,**kwargs):
            self.grant(False,False)
            return reply()
        self.e.cloud_models.sync.side_effect=revoke
        self.read()
        self.assertFalse(self.rows())
    def test_change(self):
        self.grant()
        self.e.cloud_models.identity.return_value='different'
        self.read()
        self.e.cloud_models.sync.assert_not_called()
    def test_forget(self):
        self.grant()
        self.book('remove',key=self.k)
        with rr.database(self.e) as db:
            self.assertFalse(rr.get(db,'a',self.key))
    def test_public(self):
        self.book('follow',key=self.k,enabled=False)
        self.key='public'
        self.grant(echo=False)
        with self.e.storage._connect(immediate=True) as db:
            pa.update_settings(db,'a',novel_fetch_public=True)
            novel.fetch_chapter(db,'a','west1',rr.PUBLIC['west1'],'西游记',downloaded_text=BODY)
        with patch.object(digital_echo,'deliver') as send:
            self.read()
            send.assert_not_called()
        self.assertEqual(self.rows()[0]['label'],'平静')
    def test_isolation(self):
        self.grant()
        self.assertEqual(len(rr.configure(self.e,'b',dict(op='list'))['items']),1)
        with rr.database(self.e) as db:
            self.assertFalse(rr.get(db,'b',self.key))
    def test_echo(self):
        self.grant()
        self.book('echo',enabled=True)
        self.e.social_cid='a'
        self.e.emotion_engine_url='http://127.0.0.1:12345'
        with patch('core.video_feedback._local',return_value=dict(enabled=True,character_id='a')) as call:
            self.read()
        self.assertEqual(call.call_count,2)
        self.assertNotIn('鲸鱼',str(call.call_args_list))
        self.assertEqual(call.call_args.args[2]['deltas'][0]['axis'],'calmness')
    def test_cached(self):
        self.book('follow',key=self.k,enabled=False)
        with self.e.storage._connect(immediate=True) as db:
            bid=novel.import_local_txt(db,'a','随笔',BODY)['id']
        self.key='cache:'+bid
        self.grant(echo=False)
        self.read()
        self.assertEqual(self.rows()[0]['label'],'平静')

    def test_offline(self):
        self.grant()
        self.e.storage.set_setting('digital:v1:a',dict(enabled=True,online=False))
        self.read()
        self.e.cloud_models.sync.assert_not_called()
    def test_clear(self):
        self.grant()
        rr.configure(self.e,'a',dict(op='clear'))
        self.read()
        self.e.cloud_models.sync.assert_not_called()
        self.assertEqual(self.rows(),[])
    def test_timeout(self):
        self.grant()
        self.e.cloud_models.sync.side_effect=TimeoutError
        self.assertTrue(self.read()['acted'])
        self.assertIn('error',self.rows()[0])
        self.e.cloud_models.sync.assert_called_once()
    def test_whitespace(self):
        for e in ['','      ','。。。。。。。。','鲸鱼',None,'z'*100]:
            self.assertFalse(rr.grounded(BODY,e))
        self.assertTrue(rr.grounded(BODY,'鲸鱼 慢慢跃出海面'))
