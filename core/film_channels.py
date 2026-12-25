"""Fixed read-only routes. Private account requests only via an explicit admin DM."""
import json
import http.client
import re
import time
from pathlib import Path
from .video import canonical

PUBLIC = ('search','home','popular','related')
FILES = {'dafeiyu':'bili_cookie.json','hajimi':'bili_cookie_hajimi.json',
         'gpt':'bili_cookie_gpt.json','mang':'bili_cookie_mang.json'}

def session(cid,root=None):
    if cid not in FILES or root is None:
        return ''
    root=Path(root)
    try:
        data=json.loads((root/FILES[cid]).read_text(encoding='utf-8-sig'))
        v=data.get('SESSDATA') or ''
        for part in str(data.get('cookie') or '').split(';'):
            if part.strip().startswith('SESSDATA='):
                v=part.strip()
        v=str(v).strip().removeprefix('SESSDATA=').rstrip(';')
        if re.fullmatch(r'[!-~]{1,2048}',v) and ';' not in v:
            return 'SESSDATA='+v
    except (ValueError,OSError,AttributeError):
        pass
    return ''

def fetch(path,auth=''):
    con=http.client.HTTPSConnection('api.bilibili.com',timeout=5)
    try:
        headers={'User-Agent':'Mozilla/5.0','Referer':'https://www.bilibili.com/'}
        if auth:
            if path not in (NAV,FOLLOW):
                raise ValueError('private route')
            headers['Cookie']=auth
        con.request('GET',path,headers=headers)
        response=con.getresponse()
        if response.status!=200:
            raise ValueError('unavailable')
        body=json.loads(response.read(1500001))
        if body.get('code')!=0:
            raise ValueError('unavailable')
        return body['data']
    finally:
        con.close()

NAV='/x/web-interface/nav'
FOLLOW='/x/polymer/web-interface/dynamic/feed/all?type=video'
def feed(mode,last):
    if mode=='home':
        rows=fetch('/x/web-interface/index/top/feed/rcmd?ps=15&feed_version=V3&fresh_type=4&fresh_idx=1')['item']
    elif mode=='popular':
        rows=fetch('/x/web-interface/popular?ps=20&pn=1')['list']
    elif mode=='related':
        rows=fetch('/x/web-interface/archive/related?bvid='+canonical(last)[:12])
    else:
        raise ValueError('source')
    out=[]
    for v in rows[:30]:
        if not isinstance(v,dict) or v.get('ad_info') or v.get('goto','av')!='av':
            continue
        dur=v.get('duration')
        if type(dur) is int and 0<dur<6000 and isinstance(v.get('title'),str):
            out.append(dict(bvid=v.get('bvid'),title=v['title'],duration=f'{dur//60}:{dur%60:02}'))
    return out

def clean(text):
    if not isinstance(text,str) or not text.isprintable() or re.search(r'https?[:：]|www\.|b23\.|@|＠|://|[\w-]+\.[a-z]{2,}|\[CQ:|加群|私信',text,re.I):
        return ''
    return ' '.join(text.split())[:80]

def comment_summary(data):
    out=[]
    for row in data.get('replies') or []:
        content=row.get('content') if isinstance(row,dict) else None
        msg=clean(content.get('message')) if isinstance(content,dict) else ''
        if msg and msg not in out:
            out.append(msg)
            if len(out)==3:
                break
    return out

def private_read(cid,mode,last,credential_dir=None):
    if mode in ('登录','关注'):
        auth=session(cid,credential_dir)
        if not auth:
            return '此伙伴暂无独立登录，未借用其他账号。请在插件数据目录 credentials/ 下配置凭证文件或使用独立 Edge 登录。'
        if not fetch(NAV,auth).get('isLogin'):
            return '登录已失效，请在插件数据目录更新凭证或重新登录。'
        if mode=='登录':
            return '此伙伴的刷站账号已登录。'
        items=[]
        for row in fetch(FOLLOW,auth).get('items') or []:
            v=row.get('modules',{}).get('module_dynamic',{}).get('major',{}).get('archive') or {}
            if clean(v.get('title')) and re.fullmatch(r'BV[a-zA-Z0-9]{10}',str(v.get('bvid',''))):
                items.append(v['bvid']+' · '+clean(v['title']))
        return '\n'.join(items[:5]) or '没有可显示的关注更新。'
    if mode!='热评' or not last:
        return '暂无近期实播视频。'
    bv=canonical(last)[:12]
    meta=fetch('/x/web-interface/view?bvid='+bv)
    if meta.get('bvid')!=bv or type(meta.get('aid')) is not int:
        raise ValueError('video mismatch')
    rows=comment_summary(fetch('/x/v2/reply/main?type=1&oid='+str(meta['aid'])+'&mode=3&ps=5'))
    return '公开评论节选（非伙伴发言）\n'+'\n'.join('· '+x for x in rows) if rows else '暂无可显示的热评。'

def snapshot(gateway,cid):
    if gateway.engine is not None:
        d=gateway.engine.storage.get_setting('digital:v1:'+cid,{})
        return d.get('enabled') and d.get('online'),d.get('film_enabled'),d.get('film_entries') or [],d.get('video_record') or {}
    from .video_feedback import _local
    base=gateway.remote_url
    sid=_local(base,'/api/v2/health/diagnose')['data']['server_id']
    d=_local(base,'/api/v2/digital',{'action':'read','character_id':cid},{'X-CityLife-Server-Id':sid})['data']
    if d['character_id']!=cid:
        raise ValueError('character')
    f=d.get('film') or {}
    return d.get('enabled') and d.get('online_access'),f.get('enabled'),f.get('entries') or [],d.get('video_record') or {}

def recommendation(rows,since):
    for row in rows:
        if row.get('at',0)<=since or row.get('seconds',0)<6 or row.get('group'):
            continue
        if (row.get('score') or 0)>=8 or row.get('favorite'):
            return '这段视频想和你分享一下～\nhttps://www.bilibili.com/video/'+canonical(row['key']).replace('?','/?')
    return ''

