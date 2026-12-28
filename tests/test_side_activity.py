import sys,unittest,tempfile,json
from pathlib import Path
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core import side_activity as sa,digital,pocket,pocket_group,listening,invites
from core.engine import CityLifeEngine
from core.models import PlanBlock,DailyPlan,now_in_tz


class TestSide(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.e=e=CityLifeEngine(data_dir=Path(tmp.name)/'data',backup_dir=Path(tmp.name)/'backup',enable_desktop_toast=False)
        e.ensure_default_city_map()
        e.daily_enabled=e.social_enabled=e.social_autonomy_enabled=True
        e.social_cid=''
        e.leisure_ai_ids={'a','b','c'}
        e.cloud_models=SimpleNamespace(identity=lambda k:'test' if k=='leisure' else '',sync=Mock(return_value='{"activity":"reply","mail":{"to":"P1","text":"等我忙完再聊呀。"}}'))
        self.now=now_in_tz(e.tz_name).replace(hour=10,minute=20)
        self.day=str(self.now.date())
        self.stamp=int(self.now.timestamp())
        for c in 'abc':
            e.get_or_create_profile(c,c)
            self.plan(c)
            self.save(c)
        self.enterContext(patch.object(digital.starpost_status,'snapshot',return_value=dict(turn='idle',video='idle')))

    def plan(self,c,act='上班整理材料',kind='work',remote=False):
        b=PlanBlock('work'+c,(self.now-timedelta(hours=1)).isoformat(),(self.now+timedelta(hours=2)).isoformat(),
            'home','小窝',True,act,block_kind=kind,remote_work=remote)
        self.e.storage.save_plan(DailyPlan(c,self.day,'晴',[b]))

    def save(self,c,**flags):
        state=dict(enabled=True,online=True,mail_mode=True,auto_mail=True,multi_chat=True,pocket_scope='test')
        state.update(flags)
        self.e.storage.set_setting('digital:v1:'+c,state)
        return state

    def seed(self):
        with self.e.storage._connect(immediate=True) as db:
            self.assertTrue(pocket.send(db,'b','a','chat:'+self.day+':b:open','看电影吗',self.stamp-80))

    def messages(self):
        with self.e.storage._connect() as db:
            return pocket.view(db,'a')['messages']

    def test_scenes(self):
        for s in ('日常办公','远程办公','步行上班','乘车','坐地铁'):
            self.assertEqual(sa.scene(s,'leisure','',False),(True,True))
        for s in ('驾驶','骑车','通勤','自驾车'):
            self.assertEqual(sa.scene(s,'transit','',True),(True,False))
        for s in ('睡觉','开会','就医','电话会议','专注工作','看视频'):
            self.assertEqual(sa.scene(s,'work','',False),(False,False))
        self.assertFalse(sa.scene('','unknown','',False)[0])

    def test_overlay(self):
        self.assertFalse(digital.window(self.e,'a',self.now)[0])
        self.assertEqual(listening.available(self.e,'a',self.now),'')
        self.plan('a',remote=True)
        self.assertEqual(listening.available(self.e,'a',self.now),'')
        self.plan('a','电话会议')
        self.assertTrue(listening.available(self.e,'a',self.now))
        self.plan('a','骑车通勤','transit')
        self.assertEqual(listening.available(self.e,'a',self.now),'')
        self.assertFalse(sa.extra(self.e,'a',self.now,'reply'))

    def test_work_tick(self):
        self.seed()
        original=self.e.storage.load_plan('a',self.day).to_dict()
        digital.device(self.e,'a',self.now,'tick')
        self.assertEqual(len(self.messages()),2)
        self.assertEqual(self.messages()[0]['reply_to'],'chat:'+self.day+':b:open')
        self.assertEqual(original,self.e.storage.load_plan('a',self.day).to_dict())
        self.assertFalse(self.e.storage.get_setting('digital:v1:a',{}).get('task'))
        digital.device(self.e,'a',self.now+timedelta(seconds=60),'tick')
        self.e.cloud_models.sync.assert_called_once()

    def test_no_opener_or_overbudget(self):
        sa.tick(self.e,'a',self.now)
        self.seed()
        self.e.storage.set_setting('leisure_budget:v1:a',dict(day=self.day,slots=['a','b']))
        sa.tick(self.e,'a',self.now)
        self.e.cloud_models.sync.assert_not_called()
        self.assertEqual(len(self.messages()),1)

    def test_local(self):
        self.seed()
        self.save('a',auto_mail=False,online=False)
        sa.tick(self.e,'a',self.now)
        self.assertEqual(len(self.messages()),2)
        self.e.cloud_models.sync.assert_not_called()

    def test_busy_and_optout(self):
        self.seed()
        for flags in (dict(mail_mode=False),dict(video_queue='queue'),dict(enabled=False),dict(online=False),dict(invite_mode='off')):
            self.save('a',**flags)
            sa.tick(self.e,'a',self.now)
        self.save('a')
        self.plan('a','正在开车','transit')
        sa.tick(self.e,'a',self.now)
        self.e.cloud_models.sync.assert_not_called()
        self.assertEqual(len(self.messages()),1)

    def test_stale(self):
        self.seed()
        def interrupt(*args,**kwargs):
            self.plan('a','开会')
            return '{"activity":"reply","mail":{"to":"P1","text":"收到"}}'
        self.e.cloud_models.sync.side_effect=interrupt
        sa.tick(self.e,'a',self.now)
        self.assertEqual(len(self.messages()),1)

    def test_circle(self):
        for c in 'abc':
            self.save(c,group_epoch='epoch'+c)
        with self.e.storage._connect(immediate=True) as db:
            s=invites.load(db,'b')
            plan=pocket_group.prepare(self.e,'b',s,self.now,db)
            self.assertTrue(pocket_group.settle(self.e,db,'b',s,self.now,dict(circle=plan,mail=dict(to='all',text='今天过得怎么样？'))))
        self.e.cloud_models.sync.return_value='{"activity":"group","mail":{"to":"all","text":"忙着呢，晚上见。"}}'
        sa.tick(self.e,'a',self.now)
        with self.e.storage._connect() as db:
            rows=pocket._load(db)['circle']['rows']
            self.assertEqual([x['sender']for x in rows],['b','a'])

    def test_between_blocks(self):
        self.seed()
        e=self.e
        plan=e.storage.load_plan('a',self.day)
        b=plan.blocks[0]
        from copy import deepcopy
        later=deepcopy(b)
        later.block_id='later'
        b.end_at=(self.now-timedelta(minutes=10)).isoformat()
        later.start_at=(self.now+timedelta(minutes=10)).isoformat()
        plan.blocks.append(later)
        e.storage.save_plan(plan)
        self.assertIsNone(e.get_current_block('a',self.now)[1])
        transit=SimpleNamespace(in_transit=True,transport_name='自行车')
        with patch.object(digital,'compute_transit_state',return_value=transit):
            self.assertEqual(listening.available(e,'a',self.now),'')
            sa.tick(e,'a',self.now)
            e.cloud_models.sync.assert_not_called()
            transit.transport_name='地铁'
            digital.device(e,'a',self.now,'tick')
            self.assertEqual(len(self.messages()),2)
            self.assertEqual(plan.to_dict(),e.storage.load_plan('a',self.day).to_dict())
