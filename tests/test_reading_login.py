from unittest import TestCase
from unittest.mock import patch,Mock
from pathlib import Path
from types import SimpleNamespace
import sys,tempfile,threading
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core import reading_login as r


class Login(TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.e=SimpleNamespace(storage=Mock(),_mutation_thread_lock=threading.RLock(),data_dir=self.root)
        self.e.storage.get_setting.return_value={'enabled':True,'online':True}
        self.req=dict(cid='a',site='wx',op='window')

    def test_edge(self):
        with patch.object(r.shutil,'which',return_value='msedge.exe') as lookup:
            self.assertEqual(r.edge(),Path('msedge.exe'))
            lookup.assert_called_once_with('msedge')
        for env in ('ProgramFiles(x86)','ProgramFiles'):
            with patch.object(r.shutil,'which',return_value=None), patch.dict(r.os.environ,{env:str(self.root)},clear=True):
                exe=self.root/'Microsoft/Edge/Application/msedge.exe'
                exe.parent.mkdir(parents=True,exist_ok=True)
                exe.touch()
                self.assertEqual(r.edge(),exe)

    def test_paths(self):
        self.assertEqual(r.root_for(self.e),self.root.resolve()/'browser_profiles'/'reading')
        paths={r.folder(self.root,c,s) for c in ('a','b','c','../x') for s in r.HOME}
        self.assertEqual(len(paths),12)
        self.assertTrue(all(p.is_relative_to(self.root.resolve()) for p in paths))
        with self.assertRaises(ValueError):r.folder(self.root,'a','../wx')

    def test_launch(self):
        with patch.object(r,'edge',return_value='msedge.exe'),patch.object(r.subprocess,'Popen') as start:
            for k in r.HOME:
                self.e._last_book_window=-10
                self.assertTrue(r.open_window(self.e,dict(self.req,site=k))['requested'])
                cmd=start.call_args.args[0]
                profile=r.folder(self.root.resolve()/'browser_profiles'/'reading','a',k)
                self.assertEqual(cmd[1],'--user-data-dir='+str(profile))
                self.assertEqual(cmd[-1],r.HOME[k])
                self.assertFalse(start.call_args.kwargs['shell'])
                self.assertEqual(r.open_window(self.e,self.req)['error'],'busy')
            self.e._last_book_window=-10
            r.open_window(self.e,dict(self.req,url='https://weread.qq.com/web/reader/123456?private=x'))
            self.assertNotIn('private',str(start.call_args))
            self.assertEqual(start.call_args.args[0][1],start.call_args_list[0].args[0][1])

    def test_blocked(self):
        for url in ('https://example.com','https://fanqienovel.com/page/1234567','file:///a','--remote-debugging-port=1'):
            with self.assertRaises(ValueError):r.open_window(self.e,dict(self.req,url=url))
        self.e.storage.get_setting.return_value={}
        self.assertEqual(r.open_window(self.e,self.req)['error'],'offline')
        self.e.storage.load_profile.return_value=None
        with self.assertRaises(ValueError):r.open_window(self.e,self.req)

    def test_origin(self):
        h=SimpleNamespace(headers={'Host':'localhost:8123','X-CityLife-Server-Id':'x'},client_address=('127.0.0.1',0))
        s=SimpleNamespace(port=8123,server_id='x')
        for origin in ('null','http://elsewhere','http://localhost:8000'):
            h.headers['Origin']=origin
            self.assertFalse(r.permitted(h,s))
        h.headers['Origin']='http://localhost:8123'
        self.assertTrue(r.permitted(h,s))
        h.headers['Sec-Fetch-Site']='cross-site'
        self.assertFalse(r.permitted(h,s))
