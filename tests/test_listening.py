import sys, unittest, tempfile
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.engine import CityLifeEngine
from core import listening as ls
from core.music_live import LiveMusic
from core.music_rules import increment


class TestRoom(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.e=CityLifeEngine(data_dir=Path(tmp.name)/'data',backup_dir=Path(tmp.name)/'bak',enable_desktop_toast=False)
        self.e.ensure_default_city_map()
        self.t=1
        self.room=ls.Listening(self.e,lambda:self.t)
        self.addCleanup(self.room.clear)
        self.q=lambda mode,**kw:self.room.request(dict(mode=mode,cid='a',**kw),None)
        for c in 'abcd':
            self.e.get_or_create_profile(c,c)
            self.e.storage.set_setting("digital:v1:"+c,dict(enabled=True))
            self.e.storage.set_setting("listen:v1:"+c,dict(join=True))
        self.k='a'*64
        self.start=lambda:self.q('start',source='file',group=True,queue=[self.k])
        self.p=patch.object(ls.digital,'window',return_value=({'key':'idle'},''))
        self.window=self.p.start()
        self.addCleanup(self.p.stop)

    def test_room(self):
        r=self.start()
        self.assertIn('error',self.start())
        self.assertIn('error',self.q('stop',token='bad'))
        self.q('prefs',field='echo',value=True)
        for i in range(9):
            self.t+=1
            out=self.q('pulse',**r,position=i,playing=True,energy=.4)
        self.assertEqual([x['seconds'] for x in out['members']],[8]*4)
        with patch.object(ls.digital_echo,'deliver') as mock:
            self.assertTrue(self.q('like',**r)['reserved'])
            self.assertFalse(self.q('like',**r)['reserved'])
            mock.assert_called_once()
        self.t+=10
        self.assertIn('error',self.q('pulse',**r))

    def test_busy(self):
        self.window.return_value=None,'busy'
        self.assertEqual(self.start()['error'],'busy')

    def test_wish(self):
        self.q('prefs',field='wish',value=self.k)
        self.assertEqual(self.q('start',source='file',queue=['b'*64,self.k],auto=True)['song'],self.k)

    def test_optout(self):
        self.e.storage.set_setting("listen:v1:c",{})
        r=self.start()
        self.assertEqual(len(self.q('pulse',**r,position=0)['members']),3)
        self.e.storage.set_setting("digital:v1:a",dict(enabled=True,task={'id':1}))
        self.assertIn('error',self.q('pulse',**r,position=1))

    def test_progress(self):
        frame=dict(id='a',playing=True,position=1)
        for i in range(10):
            self.assertFalse(increment(1,frame,dict(frame,id=str(i),position=2)))
        for i in range(5):
            self.assertFalse(increment(1,frame,dict(frame,playing=False,position=2)))
            self.assertEqual(increment(1,frame,dict(frame,position=2)),1)
        for p in (0,1,4,13,50,None):
            self.assertFalse(increment(1,frame,dict(frame,position=p)))

    def test_filter(self):
        rows=[dict(app=n,title=n,status='playing') for n in ('msedge.exe','cloudmusic.exe','QQMusic.exe','Luna.exe')]
        m=LiveMusic(lambda *a:('media',rows))
        self.addCleanup(m.clear)
        for i,k in enumerate(('netease','qq','soda'),1):
            self.assertEqual(m.poll(k)['title'],rows[i]['title'])

    def test_schedule_and_echo(self):
        from core.models import PlanBlock, DailyPlan
        from datetime import timedelta
        from core import video_feedback
        self.p.stop()
        now=ls.now_in_tz(self.e.tz_name).replace(hour=16,minute=0)
        self.e.daily_enabled=self.e.social_autonomy_enabled=True
        self.e.social_cid='a'
        self.e.emotion_engine_url='http://127.0.0.1:1'
        block=PlanBlock('idle',(now-timedelta(minutes=1)).isoformat(),
            (now+timedelta(minutes=12)).isoformat(),'home','家',True,'自由活动')
        plan=DailyPlan('a',str(now.date()),'晴',[block])
        self.e.storage.save_plan(plan)
        self.assertEqual(ls.available(self.e,'a',now),'')
        with patch.object(ls,'now_in_tz',return_value=now), patch.object(video_feedback,'_local',return_value=dict(enabled=True,character_id='a')) as local:
            self.q('prefs',field='echo',value=True)
            r=self.start()
            for i in range(8):
                self.t+=1
                self.q('pulse',**r,position=i,playing=True)
            self.q('like',**r)
            self.q('like',**r)
            self.assertEqual(local.call_count,2)
            self.assertNotIn(self.k,str(local.call_args))
            block.activity='开会'
            self.e.storage.save_plan(plan)
            self.assertIn('error',self.q('pulse',**r,position=9,playing=True))

    def test_meter_session(self):
        from core import video_feedback
        self.e.social_cid='a'
        self.e.emotion_engine_url='http://127.0.0.1:1'
        self.q('prefs',field='echo',value=True)
        r=self.q('start',source='netease',group=True)
        row=dict(app='cloudmusic.exe',title='fixture_secret',artist='test',pid=12,status='playing',peak=.3)
        observer=LiveMusic(lambda:('meter',[row]),lambda:self.t)
        self.addCleanup(observer.clear)
        def pulse(dt=1.3,**updates):
            row.update(updates)
            self.t+=dt
            return self.room.request(dict(mode='pulse',token=r['token']),observer)
        for i in range(4):
            out=pulse()
        self.assertIn('error',self.q('like',token=r['token'],song=out['song']))
        for item in (pulse(status='stopped'),pulse(status='playing'),pulse(4),pulse(pid=14),pulse(.1)):
            self.assertEqual(item['members'][0]['estimated'],3)
        self.assertEqual(pulse(title='other_fixture')['members'][0]['estimated'],0)
        for i in range(5):
            out=pulse(peak=.1 if i%2 else .5)
        self.assertEqual([m['estimated'] for m in out['members']],[6]*4)
        self.assertEqual(out['members'][0]['seconds'],0)
        self.assertIn('明显变化',out['dynamics'])
        with patch.object(video_feedback,'_local',return_value=dict(enabled=True,character_id='a')) as local:
            like=dict(token=r['token'],song=out['song'])
            self.assertEqual(self.q('like',**like)['delivery'],'已接收')
            self.assertFalse(self.q('like',**like)['reserved'])
            self.assertEqual(local.call_count,2)
            self.assertIn('明显变化',str(local.call_args))
            self.assertNotIn('fixture',str(local.call_args))
            self.assertNotIn(out['song'],str(local.call_args))

    def test_bad_meter_samples(self):
        from core.music_rules import meter_delta
        base=dict(pid=1,id='a',signal=True,sampled=1)
        for v in [dict(signal=False),dict(pid=2),dict(id=''),dict(sampled=1),dict(sampled=8),dict(sampled=float('nan'))]:
            self.assertEqual(meter_delta(base,{**base,'sampled':2,**v}),0)

    def test_independent_decisions(self):
        from core.listening_choices import decide
        self.assertEqual(decide("安静","neutral",50,50,"steady",False),(True,False))
        self.assertEqual(decide("活泼","neutral",50,50,"steady",False),(False,False))
        self.assertEqual(decide("活泼","neutral",72,50,"steady",False),(False,True))
        self.assertEqual(decide("活泼","neutral",72,50,"varied",False),(True,True))
        self.assertEqual(decide("安静","neutral",32,50,"steady",False),(True,True))
        self.assertEqual(decide("活泼","neutral",50,20,"steady",False),(True,True))
        self.assertEqual(decide("","bright",50,50,"varied",False),(True,False))

    def test_auto_no_signal_no_mood(self):
        with patch.object(ls.listening_choices,"reaction") as react:
            self.q("prefs",field="independent",value=True)
            r=self.start()
            for i in range(15):
                self.t+=1
                self.q("pulse",**r,position=i,playing=True)
            react.assert_not_called()

    def test_auto_participant_guards(self):
        for c in 'abcd':
            self.e.storage.set_setting("listen:v1:"+c,dict(join=True,echo=c!="c",independent=True))
        self.e.storage.set_setting("digital:v1:d",dict(enabled=False))
        r=self.start()
        def react(engine,c,*args):
            return c!="b",c!="a"
        with patch.object(ls.listening_choices,"reaction",side_effect=react) as choose,patch.object(ls.digital_echo,"deliver",return_value="已接收") as deliver:
            for i in range(14):
                self.t+=1
                result=self.q("pulse",**r,position=i,playing=True,level=.22)
            self.assertEqual(choose.call_count,3)
            self.assertEqual(deliver.call_count,1)
            self.assertEqual(deliver.call_args.args[1][0],"b")
            self.assertFalse(deliver.call_args.args[1][5])
            labels={x["cid"]:x["opinion"] for x in result["members"]}
            self.assertIn("这次不记",labels["a"])
            self.assertIn("不太喜欢",labels["b"])
            self.assertIn("联动关闭",labels["c"])
            self.assertEqual(labels["d"],"")
            self.assertFalse(self.q("like",**r)["reserved"])
            self.e.storage.set_setting("listen:v1:b",dict(join=False,echo=True,independent=True))
            self.t+=1
            result=self.q("pulse",**r,position=14,playing=True,level=.22)
            self.assertNotIn("b",[x["cid"] for x in result["members"]])

    def test_auto_wrong_character(self):
        from core import video_feedback
        self.e.social_cid="a"
        self.e.emotion_engine_url="http://127.0.0.1:1"
        self.q("prefs",field="echo",value=True)
        self.q("prefs",field="independent",value=True)
        r=self.start()
        with patch.object(video_feedback,"_local",return_value=dict(character_id="b",enabled=True,axes=dict(valence=90,calmness=60))) as local:
            for i in range(10):
                self.t+=1
                result=self.q("pulse",**r,position=i,playing=True,level=.15)
            local.assert_called_once()
            self.assertIn("不可用",result["members"][0]["opinion"])

    def test_all_adapters(self):
        from core.music_sources import APPS,combine
        for source,names in APPS.items():
            with self.subTest(source=source):
                sample=dict(title="Sim",artist="Test",app=names[0],position=1,duration=250,status="playing",stamp=1)
                observer=LiveMusic(lambda player='netease':combine(player,[sample],{9:.3},[]),lambda:self.t)
                self.addCleanup(observer.clear)
                r=self.q('start',source=source,group=True)
                def pulse(**kw):
                    sample.update(kw)
                    self.t+=1
                    out=self.room.request(dict(mode="pulse",token=r["token"]),observer)
                    return [(x["seconds"],x["estimated"])for x in out["members"]]
                for i in range(1,8):result=pulse(position=i,stamp=i)
                self.assertEqual(result,[(6,0)]*4)
                self.assertEqual(pulse(status="paused"),result)
                self.assertEqual(pulse(status="playing",title="New"),[(0,0)]*4)
                self.assertEqual(pulse(),[(0,1)]*4)
                self.q('stop',token=r['token'])
