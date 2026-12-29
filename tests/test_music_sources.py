import sys,unittest,math
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.music_live import LiveMusic,handle,PLAYERS,native_player
from core.music_sources import APPS,platform,resolve,combine,group_levels,window_track


# Synthetic process names only. Keep absolute Windows path matching on every host.
PLAYER_ROOT = PureWindowsPath(Path(__file__).resolve().parent) / "players"
if not PLAYER_ROOT.drive:
    PLAYER_ROOT = PureWindowsPath("//example.invalid/players")


class TestMusicSources(unittest.TestCase):
    def test_identity(self):
        for k,names in APPS.items():
            for name in names:
                self.assertEqual(platform(name.upper()),k)
                self.assertFalse(platform('other.'+name))
                self.assertFalse(platform(name+'.bak'))
            self.assertEqual(platform(str(PLAYER_ROOT / names[0])),k)
        self.assertFalse(resolve('abc',dict(x=('abc',),y=('ABC',))))
        for key in (None,[],1,'msedge.exe','QQ.exe','chrome.exe','luna.exe.tmp'):
            self.assertFalse(platform(key))

    def test_isolation(self):
        rows=[dict(app=a[0],title=k,status='playing')for k,a in APPS.items()]
        live=LiveMusic(lambda player='netease':combine(player,rows,{35:.4},[]))
        self.addCleanup(live.clear)
        for key in PLAYERS:
            view=live.poll(key)
            self.assertEqual(view['title'],key)
            self.assertTrue(view['hasMeter'])
            self.assertEqual(view['elapsed'],0)

    def test_levels(self):
        self.assertEqual(group_levels([(1,.5),(1,.8),(True,1),(3,2),(0,0),(-1,1),(2,math.nan),(4,math.inf)]),{1:.8})

    def test_titles(self):
        self.assertEqual(window_track('qq','测试A - 测试B - QQ音乐'),('测试A','测试B'))
        self.assertEqual(window_track('soda','汽水音乐 | 测试A — 测试B'),('测试A','测试B'))
        for name in ('QQ音乐','登录 - QQ音乐','设置 - test',str(PLAYER_ROOT / 'private - test'),'https://private - title'):
            self.assertIsNone(window_track('qq',name))
        self.assertIsNone(window_track('vlc','A - B.mp4 - VLC media player'))

    def test_missing_and_conflict(self):
        for key in APPS:
            self.assertEqual(combine(key,[],{1:.1},[]),('unidentified',[]))
            self.assertEqual(combine(key,[],{1:0},[]),('quiet',[]))
            self.assertEqual(combine(key,[],{1:.2,2:.3},[]),('conflict',[]))
            self.assertEqual(combine(key,[],{1:.2},[(1,('A','B')),(1,('B','C'))]),('conflict',[]))
            self.assertEqual(combine(key,[],{1:.2},[(2,('A','B'))]),('unidentified',[]))
            rows=[dict(app=APPS[key][0],title='a',status='paused')]
            self.assertNotIn('peak',combine(key,rows,{1:.2},[])[1][0])

    def test_check_is_private(self):
        def fixture(k):
            return 'meter',[dict(app=APPS[k][0],pid=22,title='SECRET',artist='SENSITIVE',peak=.4,status='playing')]
        live=LiveMusic(fixture)
        h=SimpleNamespace(headers={'Content-Length':'31','Host':'localhost:8888','X-CityLife-Server-Id':'s','Origin':'http://localhost:8888'},
            client_address=('127.0.0.1',0),_send_json=lambda code,data:(code,data))
        srv=SimpleNamespace(live_music=live,port=8888,server_id='s')
        for k in APPS:
            h._read_json=lambda:dict(mode='check',source=k)
            code,res=handle(h,srv)
            self.assertEqual(code,200)
            self.assertTrue(res['data']['identified'] and res['data']['output'])
            self.assertNotIn('SECRET',str(res))
            self.assertNotIn('SENSITIVE',str(res))
            self.assertIsNone(live.snapshot)
        h._read_json=lambda:dict(mode='check',source='chrome')
        self.assertEqual(handle(h,srv)[0],400)
        h.headers['Origin']='https://example.com'
        self.assertEqual(handle(h,srv)[0],403)

    def test_native_clients_offline(self):
        from types import ModuleType
        import contextlib
        for key,binary,caption in [('qq','QQMusic.exe','测试A - 测试B - QQ音乐'),('soda','Luna.exe','汽水音乐 | 测试A — 测试B')]:
            class Proc:
                def __init__(self,pid):
                    self.pid=pid
                    self.info={'name':binary}
                def exe(self):return (PLAYER_ROOT / "Music" / binary).as_posix()
                def parents(self):return [Proc(10)] if self.pid==11 else []
            class Audio:
                @staticmethod
                def GetAllSessions():
                    vol=SimpleNamespace(GetMute=lambda:muted,GetMasterVolume=lambda:1)
                    meter=SimpleNamespace(GetPeakValue=lambda:.4)
                    return [SimpleNamespace(ProcessId=pid,State=1,SimpleAudioVolume=vol,
                            _ctl=SimpleNamespace(QueryInterface=lambda _:meter)) for pid in (11,99)]
            gui=SimpleNamespace(GetWindow=lambda *_:0,IsWindowVisible=lambda _:True,
                EnumWindows=lambda cb,_:[cb(i,None) for i in (99,10)],
                GetWindowText=lambda i:caption if i==10 else self.fail('unrelated window'))
            audio=SimpleNamespace(AudioUtilities=Audio,IAudioMeterInformation=object)
            mocks={'win32gui':gui,'win32process':SimpleNamespace(GetWindowThreadProcessId=lambda i:(0,i)),
                'psutil':SimpleNamespace(process_iter=lambda args:[Proc(10),Proc(11)],Process=Proc),
                'pycaw':ModuleType('pycaw'),'pycaw.pycaw':audio}
            with patch.dict(sys.modules,mocks),patch('core.music_live.soda_product',return_value=True),patch('core.music_live.time.sleep'):
                muted=False
                kind,rows=native_player(key,[])
                self.assertEqual((kind,rows[0]['pid'],rows[0]['title'],rows[0]['status']),('meter',11,'测试A','playing'))
                muted=True
                self.assertEqual(native_player(key,[])[1][0]['status'],'stopped')
                if key=='soda':
                    with patch('core.music_live.soda_product',return_value=False):
                        self.assertEqual(native_player(key,[]),('media',[]))

    def test_windows_launchers(self):
        for label,key in [('Tencent.QQMusic','qq'),('com.soda.music','soda'),
                          ('AppleInc.AppleMusicWin_nzyj5cx40ttqa!App','apple'),
                          (str(PLAYER_ROOT / 'KUGOU WAVE' / 'KUGOU WAVE.exe'),'wave')]:
            self.assertEqual(platform(label),key)
            self.assertFalse(platform(label+'.old'))
        self.assertEqual(window_track('wave','A - B - 酷狗WAVE'),('A','B'))
        self.assertIsNone(window_track('wave','A - KUGOU WAVE'))

    def test_check_does_not_claim_audio(self):
        from core.music_live import presence
        procs=SimpleNamespace(process_iter=lambda _:[SimpleNamespace(info=dict(name='KUGOU WAVE.exe'))])
        with patch('core.music_live.sys.platform','win32'),patch.dict(sys.modules,{'psutil':procs}),patch('core.music_live.installed',return_value=True):
            self.assertEqual(presence('wave'),dict(installed=True,running=True))
            self.assertEqual(presence('kugou'),dict(installed=True,running=False))
            self.assertEqual(presence('apple'),dict(installed=True,running=False))
            self.assertEqual(presence('invalid'),{})

    def test_kugou_desktops_isolated(self):
        rows=[dict(app='kugou',title='A',status='playing'),
              dict(app='KUGOU WAVE.exe',title='B',status='playing')]
        self.assertEqual(platform('KuGou.exe'),'kugou')
        for key,expected in [('kugou','A'),('wave','B')]:
            source,filtered=combine(key,rows,{},[])
            self.assertEqual(source,'media')
            self.assertEqual([r['title'] for r in filtered],[expected])
            self.assertEqual(PLAYERS[key]().update(filtered,1)['title'],expected)
            self.assertFalse(combine(key,[r for r in rows if r['title']!=expected],{},[])[1])

    def test_apple_package_boundary(self):
        from core.music_live import apple_helpers
        folder=(PLAYER_ROOT / 'AppleInc.AppleMusicWin_1.0_x64__nzyj5cx40ttqa').as_posix() + '/'
        other=(PLAYER_ROOT / 'Other').as_posix() + '/'
        def proc(pid,base):
            return SimpleNamespace(pid=pid,info=dict(name='AMPLibraryAgent.exe'),exe=lambda:base+'AMPLibraryAgent.exe')
        mock=SimpleNamespace(Process=lambda pid:SimpleNamespace(exe=lambda:folder+'AppleMusic.exe'),
            process_iter=lambda _:[proc(2,folder),proc(3,other),proc(4,folder.replace('1.0','2.0'))])
        self.assertEqual(apple_helpers(mock,{1}),{2:1})
        self.assertEqual(apple_helpers(mock,{1,5}),{})
        folder=other
        self.assertEqual(apple_helpers(mock,{1}),{})

    def test_kugou_confirm(self):
        from core.music_live import kugou_confirm
        captions=['B - A - 酷狗音乐']
        gui=SimpleNamespace(GetWindow=lambda *_:0,IsWindowVisible=lambda _:True,
            EnumWindows=lambda cb,_:[cb(i,None) for i in range(len(captions))],
            GetClassName=lambda i:'kugou_ui',GetWindowText=lambda i:captions[i])
        process=SimpleNamespace(GetWindowThreadProcessId=lambda i:(0,5))
        r=dict(title='A',artist='B')
        self.assertTrue(kugou_confirm(5,r,gui,process))
        self.assertFalse(kugou_confirm(6,r,gui,process))
        self.assertFalse(kugou_confirm(5,dict(title='A',artist='Z'),gui,process))
        captions.append('D - C - 酷狗音乐')
        self.assertFalse(kugou_confirm(5,r,gui,process))
