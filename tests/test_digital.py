from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from concurrent.futures import ThreadPoolExecutor
import unittest, json
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError
from zoneinfo import ZoneInfo
from unittest.mock import patch
from core.digital import device
from core.engine import CityLifeEngine
from core.models import DailyPlan, PlanBlock
from core.server import CityLifeHTTPServer
from core.local_peers import _peer_view


class Offline(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.now = datetime(2026,12,20,16,tzinfo=ZoneInfo('Asia/Shanghai'))
        self.e = self.make()
        for cid in ('a','b'):
            self.e.get_or_create_profile(cid)
            self.plan(cid)

    def make(self):
        e = CityLifeEngine(data_dir=self.path, enable_desktop_toast=False)
        e.daily_enabled = e.social_autonomy_enabled = True
        return e

    def plan(self, cid='a', activity='自由休息', **kw):
        b = PlanBlock('one', self.now.isoformat(), (self.now+timedelta(minutes=30)).isoformat(),
                      'home','小窝',True,activity,**kw)
        self.e.storage.save_plan(DailyPlan(character_id=cid,date=self.now.date().isoformat(),weather_summary='晴',blocks=[b]))

    def call(self, action='read', delta=0):
        return device(self.e,'a',self.now+timedelta(seconds=delta),action)

    def test_default_and_stop(self):
        self.assertFalse(self.call()['enabled'])
        self.call('tick')
        self.assertIsNone(self.e.storage.get_setting('digital:v1:a'))
        self.call('enable')
        self.assertFalse(self.call()['active'])
        self.assertEqual(self.call('tick')['remaining'],600)
        self.assertEqual(self.call('read',90)['remaining'],510)
        self.assertFalse(self.call('stop',100)['active'])
        self.assertFalse(self.call('tick',120)['active'])
        self.assertFalse(self.call('disable')['enabled'])
        self.call('enable')
        self.assertFalse(self.call('tick')['active'])

    def test_duplicate_and_isolation(self):
        self.call('enable')
        with ThreadPoolExecutor(8) as pool:
            results=list(pool.map(lambda _:self.call('tick'),range(32)))
        self.assertEqual({x['version'] for x in results},{2})
        self.assertFalse(device(self.e,'b',self.now)['enabled'])
        self.assertFalse(self.call('tick',601)['active'])
        self.assertFalse(self.call('tick',1810)['active'])

    def test_reboot(self):
        self.call('enable')
        self.call('tick')
        self.e = self.make()
        self.assertFalse(self.call()['active'])
        self.assertFalse(self.call('tick')['active'])

    def test_busy(self):
        self.call('enable')
        for kw in [dict(block_kind='work'),dict(meetup_id='abc'),dict(activity='睡觉休息'),dict(activity='读书'),dict(status='cancelled')]:
            self.plan(**kw)
            self.assertFalse(self.call('tick')['active'])
        self.plan()
        self.assertTrue(self.call('tick')['active'])
        self.plan(activity='自由活动')
        self.assertFalse(self.call()['active'])
        self.assertFalse(self.call('tick')['active'])

    def test_temporary_shop(self):
        e = self.e
        e.ensure_default_city_map()
        plan = e.storage.load_plan("a", self.now.date().isoformat())
        plan.blocks.insert(0, PlanBlock("before", (self.now-timedelta(hours=1)).isoformat(),
                                      self.now.isoformat(), "popup_unknown", "快闪店", True, "逛店"))
        e.storage.save_plan(plan)
        self.call("enable")
        with patch.object(e,"get_daily_shops", side_effect=AssertionError("no shop generation")):
            self.assertFalse(self.call("tick")["active"])
            self.assertTrue(self.call("tick",1501)["active"])

    def test_peer(self):
        self.e.social_cid='b'
        view=_peer_view(self.e,'a')
        view.social_cid='a'
        self.call('enable')
        view.daily_enabled=False
        self.assertFalse(self.call('tick')['active'])
        view.daily_enabled=True
        self.assertTrue(device(view,'a',self.now,'tick')['active'])
        self.assertTrue(self.call()['active'])
        self.assertFalse(device(self.e,'b',self.now)['active'])

    def test_scheduler(self):
        self.call('enable')
        with patch('core.daily_life.tick', return_value=[]), patch('core.daily_life.adapt', return_value=False), patch.object(self.e,'settle_plan'):
            self.e.run_daily_life_tick('a', self.now)
        self.assertTrue(self.call()['active'])
        self.assertFalse(self.call('disable')['active'])
        self.assertFalse(self.call('enable')['active'])
        self.assertFalse(self.call('tick')['active'])

    def test_end_limit(self):
        self.call('enable')
        self.assertEqual(self.call('tick',1795)['remaining'],5)
        self.assertFalse(self.call('read',1800)['active'])

    def test_fault(self):
        self.e.daily_enabled=False
        with patch('core.digital.device',side_effect=RuntimeError):
            self.assertEqual(self.e.run_daily_life_tick('a',self.now),[])

    def test_api(self):
        s=CityLifeHTTPServer(self.e,port=0)
        s.start()
        self.addCleanup(s.stop)
        def post(action,version=None,identity=None):
            req=Request(f'http://127.0.0.1:{s.port}/api/v2/digital',
                json.dumps(dict(character_id='a',action=action,version=version)).encode(),
                {'Content-Type':'application/json','X-CityLife-Server-Id':identity or s.server_id})
            with build_opener(ProxyHandler({})).open(req,timeout=4) as r:
                return json.load(r)['data']
        self.assertFalse(post('read')['enabled'])
        self.assertTrue(post('enable',0)['enabled'])
        for args in [('tick',1),('disable',0),('disable',1,'other'),('network',1)]:
            with self.assertRaises(HTTPError):post(*args)
        self.assertFalse(post('disable',1)['enabled'])
