import http.client
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from core import app_presence as hub, app_probe_win as win, digital_echo
from core.home_service import _owner_scene
from core.engine import CityLifeEngine
from core.owner_observer import OwnerObserverService
from core.server import CityLifeHTTPServer


def sample(key=None, idle=0, full=False, locked=False):
    return dict(available=True,active=dict(app_id=key,label="测试游戏") if key else None,
                idle_sec=idle,fullscreen=full,locked=locked)


class Probe(unittest.TestCase):
    def setUp(self):
        self.d = Mock(spec=win.Desktop)
        self.d.foreground.return_value = (1,False)
        self.d.locked.return_value = False
        self.d.idle.return_value = 7

    def run_probe(self, exe, keys=None):
        self.d.name.return_value=exe
        return win.probe_foreground(set(hub.APPS) if keys is None else keys,
                                    platform_override="win32",desktop=self.d)

    def test_isolation(self):
        for exe,k in win.L1.items():
            self.assertEqual(self.run_probe(exe.upper())["active"]["app_id"],k)
            self.assertIsNone(self.run_probe(exe,{"steam"})["active"])
        self.d.path.assert_not_called()
        self.assertEqual(self.d.idle.call_count,len(win.L1))
        self.d.foreground.return_value=(None,True)
        self.assertIsNone(self.run_probe("code.exe")["active"])

    def test_game_filters(self):
        for exe in (*win.IGNORE,"tenprotect.exe","launcher.exe"):
            self.assertIsNone(self.run_probe(exe)["active"])
        for exe,label in win.WEGAME.items():
            self.assertEqual(self.run_probe(exe)["active"]["label"],label)
        self.assertIn("手动",self.run_probe("unknown.exe",{"wegame"})["reason"])
        self.d.path.assert_not_called()
        self.d.idle.assert_not_called()
        self.d.locked.return_value=True
        self.assertIsNone(self.run_probe("dnf.exe")["active"])

    def test_steam(self):
        with tempfile.TemporaryDirectory(dir=".") as folder:
            root=Path(folder).resolve()/"steamapps"
            root.mkdir()
            self.d.path.return_value=root/"common"/"GameDir"/"bin"/"game.exe"
            f=root/"appmanifest_12.acf"
            for value in ['"installdir" "other"\n"name" "Wrong"', 'x'*262145, '"name" "Only"']:
                f.write_text(value)
                self.assertIsNone(self.run_probe("game.exe")["active"])
            f.write_text('"AppState"\n{\n "installdir" "gamedir"\n"name" "官方名"\n}',encoding="utf8")
            self.assertEqual(self.run_probe("game.exe")["active"]["label"],"官方名")
            self.d.idle.assert_not_called()

    def test_window_geometry(self):
        import ctypes
        from ctypes import wintypes
        d=win.Desktop.__new__(win.Desktop)
        d.gui,d.c,d.w=Mock(),ctypes,wintypes
        g=d.gui
        g.GetForegroundWindow.return_value=7
        g.IsWindowVisible.return_value=True
        g.IsIconic.return_value=False
        g.GetWindow.return_value=0
        g.GetWindowLongW.return_value=0
        g.MonitorFromWindow.return_value=4
        def rect(h,p):
            p._obj.right,p._obj.bottom=1200,800
            return True
        def info(h,p):
            p._obj.monitor=wintypes.RECT(0,0,1920,1080)
            p._obj.work=wintypes.RECT(0,0,1920,1040)
            return True
        g.GetWindowRect.side_effect=rect
        g.GetMonitorInfoW.side_effect=info
        self.assertFalse(d.foreground()[1])
        g.GetMonitorInfoW.side_effect=None
        g.GetMonitorInfoW.return_value=False
        self.assertTrue(d.foreground()[1])
        g.IsIconic.return_value=True
        self.assertIsNone(d.foreground()[0])
        g.GetWindowTextW.assert_not_called()

    def test_unavailable(self):
        self.assertFalse(win.probe_foreground(set(),platform_override="linux")["available"])
        self.d.locked.side_effect=ImportError()
        self.assertFalse(self.run_probe("code.exe")["available"])


class Presence(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.e=CityLifeEngine(data_dir=Path(tmp.name)/"data",backup_dir=Path(tmp.name)/"bak",enable_desktop_toast=False)
        self.n=datetime.fromisoformat(self.e.storage._now()).replace(hour=12,minute=0,second=0,microsecond=0)
        self.assertFalse(hub.config(self.e)["enabled"])
        hub.update_config(self.e,dict(enabled=True,apps=dict(jianying=True,steam=True),min_receipt_min=5),self.n)

    def step(self,t,key=None,**kw):
        def probe():
            self.assertFalse(self.e._mutation_thread_lock._is_owned())
            return sample(key,**kw)
        return hub.tick(self.e,now=self.n+timedelta(seconds=t),probe_fn=probe)["status"]

    def view(self):
        return hub.state(self.e,self.n)

    def test_peek_default_off(self):
        self.assertFalse(hub.config(self.e)["auto_peek"])
        with self.assertRaises(ValueError):
            hub.update_config(self.e,dict(auto_peek=1),self.n)
        with patch.object(hub,"_pets") as roster:
            for t in range(0,313,12):
                self.step(t,"jianying")
            roster.assert_not_called()
        self.assertEqual(self.view()["current"]["active_sec"],300)
        self.assertIsNone(self.view()["current"]["peek"])

    def test_peek_live_and_audit(self):
        hub.update_config(self.e,dict(auto_peek=True),self.n)
        for name in ("大肥鱼","芒","龙娘","哈基米"):
            self.e.get_or_create_profile(name,name)
        self.e.storage.set_setting("digital:v1:芒",dict(enabled=False))
        self.e.storage.set_setting("digital:v1:大肥鱼",dict(task={"busy":True}))
        with patch.object(hub.digital,"window",return_value=({"key":"idle"},"")) as window:
            for t in range(0,192,12):
                self.step(t,"jianying")
            window.assert_not_called()
            self.step(192,"jianying")
            self.assertTrue(window.called)
            window.reset_mock()
            self.step(204,"jianying")
            window.assert_not_called()
        now=self.n+timedelta(seconds=204)
        state=hub.state(self.e,now)
        peek=state["current"]["peek"]
        self.assertEqual(set(peek),{"at","cid","name","line"})
        self.assertEqual(peek["name"],"龙娘")
        self.assertIn("剪映",peek["line"])
        self.assertEqual(peek["at"],(self.n+timedelta(seconds=192)).isoformat())
        self.assertEqual(state["peeks"],[dict(peek,label="剪映",category="creative")])
        self.assertEqual(state["presence_live"]["peek"],peek)
        self.assertEqual(hub.presence_owner_live(self.e,now)["peek"],peek)
        data=hub.export_privacy_audit(self.e,hub.request_audit_token(self.e))
        self.assertEqual(data[hub.PREFIX+str(now.date())]["sessions"][0]["peek"],peek)
        hub.clear_all_data(self.e)
        self.assertEqual(self.view()["peeks"],[])

    def test_peek_cooldown_and_daily_cap(self):
        hub.update_config(self.e,dict(auto_peek=True),self.n)
        with patch.object(hub,"_pets",return_value=[dict(cid="a",name="哈基米",free=True)]) as roster:
            self.start("game")
            self.step(180)
            hub.manual_stop(self.e,now=self.n+timedelta(seconds=181),probe_fn=sample)
            self.n+=timedelta(minutes=40)
            self.start()
            roster.reset_mock()
            self.step(479)
            roster.assert_not_called()
            self.step(480)
            roster.assert_called_once()
            self.step(900)
            self.n+=timedelta(minutes=60)
            self.start()
            self.step(180)
            state=self.view()
            self.assertIsNone(state["current"]["peek"])
            self.assertEqual([p["category"] for p in state["peeks"]],["study","game"])
            self.assertNotIn("自习",state["peeks"][1]["line"])
            self.step(900)
            self.n+=timedelta(days=1)
            self.start()
            self.step(180)
            self.assertEqual(len(self.view()["peeks"]),3)

    def test_peek_midnight(self):
        self.n=self.n.replace(hour=23,minute=55)
        hub.update_config(self.e,dict(auto_peek=True,quiet_start_hour=1),self.n)
        with patch.object(hub,"_pets",return_value=[dict(cid="a",name="芒",free=True)]):
            self.start()
            self.step(180)
            self.step(900)
            self.n+=timedelta(minutes=15)
            self.start()
            self.step(180)
            self.assertEqual(len(self.view()["peeks"]),1)
            self.assertEqual(hub.state(self.e,self.n+timedelta(days=6))["peeks"],[])

    def test_peek_rotation(self):
        hub.update_config(self.e,dict(auto_peek=True),self.n)
        pets=[dict(cid=n,name=n,free=True) for n in ("龙娘","芒","哈基米","大肥鱼")]
        with patch.object(hub,"_pets",return_value=pets):
            for _ in pets:
                self.start("game")
                self.step(180)
                self.step(900)
                self.n+=timedelta(hours=1)
            rows=self.view()["peeks"]
            self.assertEqual({p["cid"] for p in rows},{p["cid"] for p in pets})
            self.assertEqual({p["name"] for p in rows[-2:]},{"哈基米","大肥鱼"})

    def test_peek_silent_and_paused(self):
        hub.update_config(self.e,dict(auto_peek=True),self.n)
        with patch.object(hub,"_pets") as roster:
            for t in range(0,193,12):
                self.step(t,"jianying",full=True)
            self.step(204,"jianying",idle=300)
            self.step(216,"jianying",locked=True)
            self.n+=timedelta(minutes=4)
            self.start("media")
            self.step(180,locked=True)
            self.step(192,full=True)
            self.step(900,full=True)
            self.n=self.n.replace(hour=23)
            self.start()
            self.step(180)
            roster.assert_not_called()
        self.assertFalse(self.view()["peeks"])

    def test_focus(self):
        self.assertEqual(self.step(0,"jianying"),"pending_hit")
        self.step(12)
        self.assertIsNone(self.view()["current"])
        for t in (24,36,48):
            self.step(t,"jianying")
        self.assertEqual(self.step(60,"jianying",idle=300),"paused_idle")
        self.step(72,"jianying")
        self.step(84,"jianying")
        s=self.view()["current"]
        self.assertEqual((s["active_sec"],s["label"]),(24,"剪映"))
        self.step(96)
        self.assertIsNone(self.view()["current"])
        self.assertEqual(self.view()["buckets"][48]["sec"],24)

    def test_controller(self):
        for t in (0,12,24):
            self.step(t,"steam",idle=900)
        self.assertEqual(self.view()["current"]["active_sec"],12)
        self.assertEqual(self.step(36,"steam",locked=True),"locked")
        self.assertIsNone(self.view()["current"])

    def start(self,category="study"):
        hub.manual_start(self.e,category,"自习",15,now=self.n)

    def test_owner(self):
        self.start()
        owner=OwnerObserverService(self.e.storage)
        self.assertEqual(owner.get_owner_state(now=self.n)["activity"],"正在专注学习")
        self.e.storage.set_setting("owner_live_state",dict(activity="散步",updated_at=self.n.isoformat()))
        self.assertEqual(owner.get_owner_state(now=self.n)["activity"],"散步")
        self.assertEqual(owner.get_owner_state(now=self.n,stale_hours=-1)["activity"],"正在专注学习")

    def test_live_manual_projection(self):
        owner = OwnerObserverService(self.e.storage)
        self.assertIsNone(hub.presence_owner_live(owner, self.n))
        self.start("media")
        state = owner.get_owner_state(now=self.n)
        self.assertEqual(state["presence_live"], dict(
            active=True, app_id="manual", label="自习", category="media", activity="正在看教程",
            mood="放松", active_sec=0, started_at=self.n.isoformat(), manual=True, peek=None))
        self.assertEqual((state["source"], state["activity"], state["mood"]),
                         ("presence", "正在看教程", "放松"))
        self.assertIsNone(self.e.storage.get_setting("owner_live_state", None))
        self.assertTrue(hub.presence_owner_live(owner, self.n+timedelta(seconds=899)))
        expired = self.n+timedelta(minutes=15)
        self.assertNotIn("presence_live", owner.get_owner_state(now=expired))
        self.assertEqual(hub.presence_owner_hint(owner, expired), "")
        hub.update_config(self.e, {"enabled":False}, self.n)
        self.assertIsNone(hub.presence_owner_live(owner, self.n))

    def test_live_owner_priority(self):
        self.start("game")
        owner = OwnerObserverService(self.e.storage)
        for offset, home, source, expected in [
                (-25200, True, "chat", "presence"), (-1, True, "manual", "presence"),
                (0, True, "manual", "manual"), (1, True, "chat", "chat"),
                (1, True, "manual", "manual"), (-1, False, "manual", "manual")]:
            with self.subTest(offset=offset, home=home, source=source):
                raw = dict(source=source, updated_at=(self.n+timedelta(seconds=offset)).isoformat(),
                           is_home=home, activity="散步", mood="开心")
                self.e.storage.set_setting("owner_live_state", raw)
                now = self.n+timedelta(seconds=2)
                state = owner.get_owner_state(now=now)
                self.assertEqual(state["source"], expected)
                self.assertEqual(state["is_home"], home)
                self.assertTrue(state["presence_live"]["active"])
                self.assertEqual((state["activity"], state["mood"], state["updated_at"]),
                    ("正在玩《自习》", "放松", now.isoformat()) if expected=="presence"
                    else ("散步", "开心", raw["updated_at"]))
                self.assertEqual(self.e.storage.get_setting("owner_live_state", {}), raw)

    def test_live_sampling_window(self):
        owner = OwnerObserverService(self.e.storage)
        hub.update_config(self.e, {"apps":{"vscode":True}}, self.n)
        for t in (0, 12, 24):
            self.step(t, "vscode")
        live = hub.presence_owner_live(owner, self.n+timedelta(seconds=44))
        self.assertEqual((live["activity"], live["manual"], live["active_sec"]),
                         ("正在用VS Code学习", False, 12))
        for t in (23, 45):
            self.assertIsNone(hub.presence_owner_live(owner, self.n+timedelta(seconds=t)))
        self.step(36, "vscode", idle=300)
        self.assertIsNone(hub.presence_owner_live(owner, self.n+timedelta(seconds=36)))
        self.step(48, "jianying")
        self.step(60, "jianying")
        self.assertEqual(hub.presence_owner_hint(owner, self.n+timedelta(seconds=60)), "正在用剪映创作")
        self.step(72, locked=True)
        self.assertIsNone(hub.presence_owner_live(owner, self.n+timedelta(seconds=72)))

    @patch("core.home_service.crc32", return_value=0)
    def test_cast_scenes(self, _roll):
        owner = dict(source="presence", updated_at=self.n.isoformat(), is_home=True, activity="投屏")
        for category, cid, zone, action in [
                ("game", "mang", "living_room", "捧着手机围观主人投屏打游戏，在客厅沙发边加油"),
                ("creative", "mang", "bedroom:mang", "在台灯下安静看着手机投屏陪主人"),
                ("study", "gpt", "bedroom:gpt", "看着手机投屏，在书桌旁给主人递来一杯热饮"),
                ("media", "gpt", "living_room", "看着手机投屏，在沙发旁陪主人聊今天的小事")]:
            owner["presence_live"] = dict(category=category)
            self.assertEqual(_owner_scene(owner, self.n, [cid])[:3], (cid, zone, action))

    def test_manual(self):
        self.start()
        self.step(900)
        self.step(912)
        v=self.view()
        self.assertIsNone(v["manual"])
        self.assertEqual(len(v["receipts"]),1)
        self.assertEqual(sum(c["sec"] for c in v["buckets"] if c),900)
        for cat,n in (("bad",20),("study",14),("study",121)):
            with self.assertRaises(ValueError):
                hub.manual_start(self.e,cat,"x",n)

    def test_quiet(self):
        self.start()
        self.step(900,full=True)
        self.n=self.n.replace(hour=23)
        self.start()
        self.step(900)
        self.assertFalse(self.view()["receipts"])

    def test_echo(self):
        for c in ("龙娘","大肥鱼"):
            self.e.get_or_create_profile(c,c)
            self.e.storage.set_setting("digital:v1:"+c,dict(enabled=True,digital_echo=True))
        hub.update_config(self.e,dict(emotion_link=True),self.n)
        with patch.object(hub.digital,"window",return_value=({"key":"idle"},"")), patch.object(digital_echo,"deliver") as send:
            self.start("game")
            self.step(900)
            self.step(912)
            send.assert_called_once()
            job=send.call_args.args[1]
            self.assertEqual(job[:2],("大肥鱼","game_companion"))
            self.assertTrue(hub.authorized(self.e,job))
            hub.update_config(self.e,dict(emotion_link=False),self.n)
            self.assertFalse(hub.authorized(self.e,job))
            with self.e.storage._connect(immediate=True) as db:
                def reserve(kind):
                    return digital_echo.reserve(db,"大肥鱼",dict(enabled=True),kind,"other",self.n)
                self.assertIsNone(reserve("game_companion"))
                self.assertTrue(reserve("focus_companion"))
                self.assertIsNone(reserve("listening"))

    def test_audit(self):
        self.start()
        token=hub.request_audit_token(self.e)
        self.assertEqual(len(hub.export_privacy_audit(self.e,token)),2)
        with self.assertRaises(ValueError):
            hub.export_privacy_audit(self.e,token)
        token=hub.request_audit_token(self.e)
        with patch.object(hub.time,"monotonic",return_value=10**15),self.assertRaises(ValueError):
            hub.export_privacy_audit(self.e,token)
        hub.update_config(self.e,{},self.n+timedelta(days=7))
        self.assertFalse(self.view()["current"])
        self.start()
        hub.clear_all_data(self.e)
        self.assertEqual(list(hub.export_privacy_audit(self.e,hub.request_audit_token(self.e))),[hub.CFG])

    def test_config_and_stop(self):
        for patch_data in (dict(enabled=1),dict(apps={"unknown":True}),dict(idle_timeout_min=True),
                           dict(min_receipt_min=61),dict(quiet_end_hour=24)):
            with self.assertRaises(ValueError):
                hub.update_config(self.e,patch_data)
        self.start()
        hub.manual_stop(self.e,now=self.n+timedelta(minutes=6),probe_fn=sample)
        self.assertEqual(self.view()["receipts"][0]["active_sec"],360)
        hub.update_config(self.e,dict(enabled=False))
        with patch.object(hub,"probe_foreground") as probe:
            hub.tick(self.e)
            probe.assert_not_called()

    def test_race(self):
        self.step(0,"steam")
        def probe():
            hub.clear_all_data(self.e)
            return sample("steam")
        self.assertEqual(hub.tick(self.e,probe_fn=probe)["status"],"superseded")
        self.assertIsNone(self.view()["current"])

    def test_http(self):
        server=CityLifeHTTPServer(self.e,port=0)
        server.start()
        self.addCleanup(server.stop)
        def call(endpoint="state",body=None,code=200,**headers):
            conn=http.client.HTTPConnection("127.0.0.1",server.port,timeout=5)
            h={"Origin":"null","X-CityLife-Server-Id":server.server_id,"Content-Type":"application/json"}
            conn.request("POST" if body else "GET","/api/v2/presence/"+endpoint,json.dumps(body) if body else None,h|headers)
            r=conn.getresponse()
            data=json.loads(r.read())
            conn.close()
            self.assertEqual(r.status,code,data)
            return data["data"]
        self.assertEqual(len(call()["buckets"]),96)
        call(code=403,Origin="https://example.org")
        call(code=403,Host="example.org")
        call(code=409,**{"X-CityLife-Server-Id":"bad"})
        with patch.object(hub,"probe_foreground",return_value=sample()):
            self.assertTrue(call("probe")["available"])
            call("action",dict(action="manual_start",category="study",label="学习"))
            call("action",dict(action="tick"))
            call("action",dict(action="manual_stop"))
        token=call("action",dict(action="export_audit_request"))["token"]
        self.assertIn(hub.CFG,call("action",dict(action="export_audit_confirm",token=token)))
        call("action",dict(action="clear_data"))
        call("action",dict(action="update_config",config=dict(idle_timeout_min=1)),400)


    def test_midnight(self):
        self.n=self.n.replace(hour=23,minute=55)
        self.start()
        self.step(400)
        self.step(900)
        self.assertEqual(self.view()["buckets"][-1]["sec"],300)
        next_day=hub.state(self.e,self.n+timedelta(minutes=15))
        self.assertEqual(next_day["buckets"][0]["sec"],600)
        self.assertFalse(next_day["receipts"])

    def test_auto_receipt_and_switch(self):
        for i in range(27):
            self.step(i*12,"jianying")
        self.step(324)
        self.step(336)
        self.assertEqual(len(self.view()["receipts"]),1)
        self.assertEqual(self.view()["receipts"][0]["active_sec"],300)
        self.step(348,"steam")
        self.step(360,"steam")
        self.assertEqual(self.step(372,"jianying"),"pending_hit")
        self.assertIsNone(self.view()["current"])

    def test_counts_read_only(self):
        from core.listening import Listening
        room=Listening(self.e)
        room.lease={"seconds":{"a":30}}
        day=str(self.n.date())
        self.e.storage.set_setting("phone_auto:v1:a",dict(daily_day=day,music_today=2,novel_today=1))
        self.e.storage.set_setting("city:echo:v1:a",dict(day=day,rows=[dict(kind="listening")]))
        data=hub.state(self.e,self.n,listening=room)
        self.assertEqual(data["counts"],dict(live=True,music=2,reading=1,listening=1))
        self.assertEqual(data["buckets"][47]["category"],"music")
        self.assertFalse(any(self.view()["buckets"]))

    def test_revoke_during_delivery(self):
        cid="龙娘"
        self.e.get_or_create_profile(cid,cid)
        self.e.social_cid=cid
        self.e.emotion_engine_url="http://127.0.0.1"
        self.e.storage.set_setting("digital:v1:"+cid,dict(enabled=True,digital_echo=True))
        hub.update_config(self.e,dict(emotion_link=True),self.n)
        def revoke(*args):
            hub.update_config(self.e,dict(emotion_link=False),self.n)
            return dict(enabled=True,character_id=cid)
        with patch.object(hub.digital,"window",return_value=({"key":"idle"},"")), patch.object(digital_echo.video_feedback,"_local",side_effect=revoke) as send:
            self.start()
            self.step(900)
            send.assert_called_once()
        ledger=self.e.storage.get_setting(digital_echo.KEY+cid)
        self.assertEqual(ledger["rows"][0]["status"],"已取消")
