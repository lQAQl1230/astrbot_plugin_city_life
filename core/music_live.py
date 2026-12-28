"""Local panel only. Never opens a stream or issues transport commands."""
import asyncio
import ctypes
import sys
import threading
import time
from urllib.parse import urlsplit
from .music_session import NetEaseSession


from .music_sources import APPS, combine, group_levels, platform, window_track


PLAYERS={key:type(key.title()+'Session',(NetEaseSession,),{'_APP_IDS':frozenset(x.casefold() for x in aliases)})
         for key,aliases in APPS.items()}
PLAYERS['netease']=NetEaseSession
QQSession=PLAYERS['qq']
SodaSession=PLAYERS['soda']


def soda_product(pid):
    # A generic Luna.exe may be unrelated to music.
    try:
        import psutil
        import win32api
        path=psutil.Process(pid).exe()
        pairs=win32api.GetFileVersionInfo(path,r'\VarFileInfo\Translation')
        for lang,cp in pairs:
            name=win32api.GetFileVersionInfo(path,fr'\StringFileInfo\{lang:04x}{cp:04x}\ProductName')
            if name in ('汽水音乐','Soda Music','汽水音乐电脑版'):
                return True
    except Exception:
        pass
    return False


async def media(player="netease"):
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
    manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
    rows = []
    for session in manager.get_sessions():
        app = session.source_app_user_model_id
        if platform(app)!=player:
            continue
        if player=='soda' and app.casefold().endswith('luna.exe'):
            import psutil
            if not any(soda_product(p.pid) for p in psutil.process_iter(['name'])
                       if (p.info.get('name') or '').casefold()=='luna.exe'):
                continue
        props = await session.try_get_media_properties_async()
        status = session.get_playback_info().playback_status.name.lower()
        row = dict(app=app, title=(props.title or '')[:200], artist=(props.artist or '')[:160], status=status)
        try:
            line = session.get_timeline_properties()
            duration = (line.end_time - line.start_time).total_seconds()
            if duration > 0:
                row.update(position=(line.position-line.start_time).total_seconds(),
                           duration=duration, stamp=line.last_updated_time.timestamp())
        except (OSError, ValueError, AttributeError, OverflowError):
            pass
        rows.append(row)
    return rows


def apple_helpers(psutil, pids):
    """Only join Apple's library agent from the active Music package."""
    import ntpath
    if len(pids)!=1:
        return {}
    owner=next(iter(pids))
    try:
        folder=ntpath.dirname(psutil.Process(owner).exe()).casefold()
        package=ntpath.basename(folder)
        if not (package.startswith('appleinc.applemusicwin_') and package.endswith('__nzyj5cx40ttqa')):
            return {}
    except (psutil.Error,OSError):
        return {}
    found={}
    for p in psutil.process_iter(['name']):
        if (p.info.get('name') or '').casefold()!='amplibraryagent.exe':
            continue
        try:
            if ntpath.dirname(p.exe()).casefold()==folder:
                found[p.pid]=owner
        except (psutil.Error,OSError):
            continue
    return found


def kugou_confirm(pid,row,gui,process):
    expected=(row.get('title'),row.get('artist'))
    if not all(expected):
        return False
    tracks=set()
    def visit(hwnd,_):
        if (process.GetWindowThreadProcessId(hwnd)[1]==pid and gui.IsWindowVisible(hwnd)
                and gui.GetClassName(hwnd)=='kugou_ui' and not gui.GetWindow(hwnd,4)):
            pair=window_track('kugou',gui.GetWindowText(hwnd))
            if pair:
                tracks.add(pair)
    gui.EnumWindows(visit,None)
    return tracks=={expected}


def native_player(player, rows):
    """Read just the selected app's process meters, never the mixed output."""
    import psutil
    import win32gui
    import win32process
    from pycaw.pycaw import AudioUtilities, IAudioMeterInformation

    pids={p.pid for p in psutil.process_iter(['name'])
          if platform(p.info.get('name'))==player and
          (p.info['name'].casefold()!='luna.exe' or soda_product(p.pid))}
    if not pids or len(rows)>1:
        return combine(player,rows,{},[])
    # Electron playback helpers can own the output while the parent owns
    # the window. Join only a direct ancestry chain with an identical binary.
    owners={}
    for pid in pids:
        owners[pid]=pid
        try:
            proc=psutil.Process(pid)
            path=proc.exe().casefold()
            for parent in proc.parents():
                if parent.pid not in pids or not path or parent.exe().casefold()!=path:
                    break
                owners[pid]=parent.pid
        except (psutil.Error,OSError):
            pass
    if player=='apple' and rows:
        helpers=apple_helpers(psutil,pids)
        pids.update(helpers)
        owners.update(helpers)
    peaks=[]
    for session in AudioUtilities.GetAllSessions():
        try:
            pid=session.ProcessId
            if pid not in pids:
                continue
            volume=session.SimpleAudioVolume
            if session.State!=1 or volume.GetMute() or volume.GetMasterVolume()<=0:
                peaks.append((pid,0.0))
                continue
            meter=session._ctl.QueryInterface(IAudioMeterInformation)
            samples=[]
            for _ in range(4):
                samples.append(float(meter.GetPeakValue()))
                time.sleep(.025)
            peaks.append((pid,sorted(samples)[-2]))
        except Exception:
            continue
    levels=group_levels(peaks)
    active=[pid for pid,peak in levels.items() if peak>.00001]
    if rows and len(set(owners.values()))>1:
        if player=='kugou' and len(active)==1 and rows[0].get('status')=='playing':
            # Versioned renderer processes can outlive the launcher.
            # Require the sole audible PID's own window to confirm both fields.
            if kugou_confirm(active[0],rows[0],win32gui,win32process):
                return combine(player,rows,{active[0]:levels[active[0]]},[])
        # One metadata session cannot be attributed to multiple independent players.
        return combine(player,rows,{},[])
    if len(active)>1:
        if rows:
            return combine(player,rows,{},[])
        return 'conflict',[]
    if len(active)==1:
        levels={active[0]:levels[active[0]]}
    # Preserve the actual audio PID for interval continuity.
    owners_to_audio={owners[pid]:pid for pid in levels}
    windows=[]
    if levels and not any(row.get('title','').strip() for row in rows):
        def visit(hwnd,_):
            try:
                pid=win32process.GetWindowThreadProcessId(hwnd)[1]
                if pid not in owners_to_audio:
                    return
                if player=='netease':
                    if win32gui.GetClassName(hwnd)!='OrpheusBrowserHost':
                        return
                elif not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindow(hwnd,4):
                    return
                windows.append((owners_to_audio[pid],window_track(player,win32gui.GetWindowText(hwnd))))
            except Exception:
                return
        win32gui.EnumWindows(visit,None)
    return combine(player,rows,levels,windows)


def sample(player="netease"):
    if sys.platform != 'win32':
        return 'unsupported', []
    ole = ctypes.windll.ole32
    initialized = ole.CoInitializeEx(None, 2) in (0, 1)
    rows=[]
    try:
        try:
            rows=asyncio.run(asyncio.wait_for(media(player),timeout=1.6))
        except Exception:
            pass
        try:
            return native_player(player,rows)
        except Exception as exc:
            if rows:
                return combine(player,rows,{},[])
            return ('missing' if isinstance(exc,ImportError) else 'error'),[]
    finally:
        if initialized:
            ole.CoUninitialize()


class LiveMusic:
    """One shared observer. No background polling; forget after idle."""
    def __init__(self, probe=sample, clock=time.monotonic):
        self.lock = threading.Lock()
        self.tracker = NetEaseSession()
        self.probe, self.clock = probe, clock
        self.last = self.snapshot = self.timer = None

    def clear(self):
        with self.lock:
            if self.timer:
                self.timer.cancel()
            self.tracker.reset()
            self.last = self.snapshot = self.timer = None

    def expire(self):
        with self.lock:
            if self.last is not None and self.clock() - self.last >= 7:
                self.snapshot = self.last = self.timer = None
                self.tracker.reset()

    def poll(self, player="netease"):
        with self.lock:
            if type(self.tracker) is not PLAYERS[player]:
                self.tracker = PLAYERS[player]()
                self.last = self.snapshot = None
            now = self.clock()
            if self.last is not None and 0 <= now - self.last < .85:
                return self.snapshot.copy()
            try:
                source, rows = self.probe() if player=="netease" else self.probe(player)
            except Exception:
                source, rows = 'error', []
            if not self.snapshot or self.snapshot['source'] != source or now-self.last > 7:
                self.tracker.reset()
            self.last = self.clock()
            result = self.tracker.update(rows, self.last)
            result['source'] = source
            if source == 'meter' and result['state'] in ('playing', 'stopped'):
                result['state'] = 'signal' if result['state']=='playing' else 'silent'
            if source=='conflict':
                result['state']='ambiguous'
            if source in ('media','meter') and len(rows)==1 and result['state'] in ('signal','silent','playing') and rows[0].get('pid'):
                result.update(hasMeter=True,pid=rows[0].get('pid'),sampled=self.last,peak=rows[0].get('peak',0))
            self.snapshot = result
            if self.timer:
                self.timer.cancel()
            self.timer = threading.Timer(8, self.expire)
            self.timer.daemon = True
            self.timer.start()
            return result.copy()



# Installation hints are for the manual local check only. Never use them
# to infer playback or to attach another application's audio.
_DESKTOP = {
    'qq': ('QQ音乐','QQ 音乐','QQ Music'),
    'soda': ('汽水音乐','Soda Music'),
    'kugou': ('酷狗音乐',),
    'wave': ('酷狗WAVE','酷狗 WAVE','KUGOU WAVE'),
}


def installed(player):
    if player == 'apple':
        count = ctypes.c_uint()
        size = ctypes.c_uint()
        code = ctypes.windll.kernel32.GetPackagesByPackageFamily(
            'AppleInc.AppleMusicWin_nzyj5cx40ttqa', ctypes.byref(count), None,
            ctypes.byref(size), None)
        return count.value > 0 if code in (0,122) else None
    import winreg
    names = _DESKTOP[player]
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for flags in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(root, r'Software\Microsoft\Windows\CurrentVersion\Uninstall',
                                    0, winreg.KEY_READ | flags) as key:
                    for i in range(winreg.QueryInfoKey(key)[0]):
                        try:
                            with winreg.OpenKey(key,winreg.EnumKey(key,i),0,winreg.KEY_READ | flags) as item:
                                if winreg.QueryValueEx(item,'DisplayName')[0] in names:
                                    return True
                        except OSError:
                            continue
            except OSError:
                continue
    return False


def presence(player):
    if sys.platform != 'win32' or player not in (*_DESKTOP,'apple'):
        return {}
    result = dict(installed=None, running=None)
    try:
        result['installed'] = installed(player)
    except (OSError, AttributeError, ImportError):
        pass
    try:
        import psutil
        result['running'] = any(platform(p.info.get('name')) == player and
            (p.info['name'].casefold() != 'luna.exe' or soda_product(p.pid))
            for p in psutil.process_iter(['name']))
    except (OSError, ImportError, AttributeError):
        pass
    return result


def handle(handler, server):
    hosts = ('127.0.0.1', 'localhost', '::1')
    headers = handler.headers
    origin = headers.get('Origin', '')
    try:
        parsed = urlsplit(origin)
        local = parsed.scheme in ('http', 'https') and parsed.hostname in hosts
    except ValueError:
        local = False
    if (not (local or origin == 'null')
            or headers.get('Host') not in tuple(h+':'+str(server.port) for h in ('localhost','127.0.0.1','[::1]'))
            or handler.client_address[0] not in hosts
            or headers.get('X-CityLife-Server-Id') != server.server_id):
        if hasattr(handler, "_discard_small_body"):
            handler._discard_small_body()
        return handler._send_json(403, {'ok': False})
    try:
        if not 0 < int(headers.get('Content-Length', '0')) <= 8192:
            raise ValueError
        data = handler._read_json()
        if not isinstance(data,dict):
            raise ValueError
        if data.get("mode")=="check":
            player=data.get("source")
            if set(data)!={'mode','source'} or player not in PLAYERS:
                raise ValueError
            # Independent one-shot probe, no room, no artist, no title returned.
            try:
                source,rows=server.live_music.probe(player)
                check=PLAYERS[player]().update(rows,time.monotonic())
                result=dict(source=source,identified=bool(check.get('title')),
                            status='ambiguous' if source=='conflict' else check['state'],
                            progress=check.get('position') is not None,
                            output=source=='unidentified' or (len(rows)==1 and bool(check.get('title'))
                                    and rows[0].get('peak',0)>.00001))
            except Exception:
                result=dict(source='error')
            result.update(presence(player))
        elif data.get("mode")=="observe":
            player = data.get("source","netease")
            if set(data)-{"mode","source"} or player not in PLAYERS:
                raise ValueError
            result = server.live_music.poll() if player=="netease" else server.live_music.poll(player)
        else:
            if data.get("mode") not in ("start","pulse","stop","like","prefs"):
                raise ValueError
            result = server.listening.request(data,server.live_music)
    except (ValueError, TypeError, OSError, KeyError, OverflowError):
        return handler._send_json(400, {'ok': False})
    # Process ID and monotonic timestamps are internal evidence only.
    public = result.get('snapshot',result)
    for k in ('pid','sampled','peak'):
        public.pop(k,None)
    return handler._send_json(200, {'ok': True, 'data': result})
