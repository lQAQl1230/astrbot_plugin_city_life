
import math


def resolve(app, registry):
    """按 Windows 媒体来源标识大小写不敏感地精确匹配平台 key。"""
    if not isinstance(app, str) or not app:
        return ""

    target = app.casefold()
    matches = []

    if not isinstance(registry, dict):
        return ""

    for platform, identifiers in registry.items():
        if not isinstance(platform, str) or not isinstance(identifiers, tuple):
            continue

        if any(
            isinstance(identifier, str)
            and identifier
            and identifier.casefold() == target
            for identifier in identifiers
        ):
            matches.append(platform)

    return matches[0] if len(matches) == 1 else ""


def group_levels(rows):
    """返回每个正整数 pid 对应的最高有效峰值。"""
    levels = {}

    for row in rows:
        try:
            pid, peak = row
        except (TypeError, ValueError):
            continue

        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            continue

        if isinstance(peak, bool) or not isinstance(peak, (int, float)):
            continue

        if not 0 <= peak <= 1 or not math.isfinite(peak):
            continue

        if pid not in levels or peak > levels[pid]:
            levels[pid] = peak

    return levels

# Identifiers are candidates, not promises about a particular desktop release.
# An unrecognised session never falls back to the system-wide "current" player.
APPS = {
    'netease': ('cloudmusic.exe','网易云音乐','neteasecloudmusic','neteasecloudmusic.exe'),
    'qq': ('qqmusic.exe','qqmusic','QQ音乐','Tencent.QQMusic','QQ Music'),
    'soda': ('luna.exe','sodamusic.exe','汽水音乐','汽水音乐.exe','com.bytedance.luna','com.bytedance.sodamusic','com.soda.music'),
    'kugou': ('kugou.exe','kugoumusic.exe','酷狗音乐','kugoumusic','kugou'),
    'wave': ('KUGOU WAVE.exe','酷狗WAVE'),
    'kuwo': ('kwmusic.exe','kuwomusic.exe','酷我音乐','kuwomusic'),
    'spotify': ('spotify.exe','spotify','SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify'),
    'apple': ('applemusic.exe','Apple Music','AppleInc.AppleMusicWin_nzyj5cx40ttqa!App'),
    'foobar': ('foobar2000.exe','foobar2000'),
    'vlc': ('vlc.exe','VLC media player','VideoLAN.VLC'),
    'potplayer': ('potplayermini64.exe','potplayermini.exe','PotPlayer'),
}
BRANDS = {
    'netease':('网易云音乐',), 'qq':('QQ音乐','QQ 音乐','QQ Music'),
    'soda':('汽水音乐','Soda Music'), 'kugou':('酷狗音乐',), 'wave':('酷狗WAVE','酷狗 WAVE','KUGOU WAVE'), 'kuwo':('酷我音乐',),
    'spotify':('Spotify','Spotify Premium','Spotify Free'), 'apple':('Apple Music',),
    'foobar':('foobar2000',), 'vlc':('VLC media player',), 'potplayer':('PotPlayer',)
}


def platform(app):
    import ntpath
    if not isinstance(app,str):
        return ''
    if ntpath.isabs(app) and app.lower().endswith('.exe'):
        app=ntpath.basename(app)
    return resolve(app,APPS)


def window_track(player,text):
    """Only accept a track/artist pair. Never expose a full path or a URL."""
    if not isinstance(text,str) or len(text)>360 or any(ch in text for ch in ('/','\\','\n','\r','\x00')):
        return None
    text=text.strip()
    brands=BRANDS[player]
    for brand in brands:
        for sep in (' - ',' | ',' — '):
            text=text.removesuffix(sep+brand).removeprefix(brand+sep).strip()
    if player in ('vlc','foobar','potplayer') and text.lower().endswith(('.mkv','.webm','.mp4','.avi','.mov','.wmv','.flv','.mpeg')):
        return None
    for sep in (' - ',' — ',' – '):
        first,mark,last=text.rpartition(sep)
        if mark:
            first,last=first.strip(),last.strip()
            if not first or not last or first in brands or last in brands:
                return None
            if first in ('首页','搜索','登录','设置','歌单','未登录','正在加载'):
                return None
            if player in ('spotify','kuwo','kugou'):
                first,last=last,first
            return first[:200],last[:160]
    return None


def combine(player, media, levels, windows):
    """Keep metadata and meter evidence separate when attribution is uncertain."""
    import ntpath
    media=[r.copy() for r in media if platform(r.get('app'))==player]
    for r in media:
        if ntpath.isabs(r['app']):
            r['app']=ntpath.basename(r['app'])
    if len(media)>1:
        return 'media',media
    if media and media[0].get('title','').strip():
        if len(levels)==1 and media[0].get('status')=='playing':
            pid,peak=next(iter(levels.items()))
            media[0].update(pid=pid,peak=peak)
        return 'media',media
    if media and media[0].get('status')!='playing':
        return 'media',media
    audible={pid for pid,value in levels.items() if value>.00001}
    if len(audible)>1:
        return 'conflict',[]
    if not levels:
        return 'media',[]
    candidates=audible or set(levels)
    alltracks={(pid,track) for pid,track in windows if track and pid in candidates}
    if len(alltracks)>1:
        return 'conflict',[]
    if not alltracks:
        return ('unidentified' if audible else 'quiet'),[]
    pid,(title,artist)=next(iter(alltracks))
    return 'meter',[dict(app=APPS[player][0],pid=pid,title=title,artist=artist,peak=levels[pid],
                         status='playing' if pid in audible else 'stopped')]
