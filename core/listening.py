"""One short-lived listening lease per city. No filenames or media in storage."""
import hashlib
import re
import secrets
import threading
import time
from . import listening_choices, digital, digital_echo, music_rules, douyin_browse
from .models import now_in_tz
from .music_sources import APPS


def available(engine, cid, now):
    state = engine.storage.get_setting("digital:v1:" + cid, {})
    if not state.get("enabled"):
        return "数字生活关闭"
    if state.get("task") or state.get("video_queue") or douyin_browse.video_busy(engine, cid):
        return "设备忙"
    slot, reason = digital.window(engine, cid, now)
    if slot:
        return ""
    from .side_activity import extra
    return "" if extra(engine,cid,now,'music') else reason or "当前不适合同听"


class Listening:
    def __init__(self, engine, clock=time.monotonic):
        self.engine = engine
        self.clock = clock
        self.lock = threading.Lock()
        self.lease = None
        self.timer = None

    def expire(self):
        with self.lock:
            self.timer = None
            if self.lease and self.clock()-self.lease['tick'] >= 8:
                self.lease = None
            if self.lease:
                self.schedule()

    def schedule(self):
        if not self.timer:
            self.timer = threading.Timer(8, self.expire)
            self.timer.daemon = True
            self.timer.start()

    def clear(self):
        with self.lock:
            self.lease = None
            if self.timer:
                self.timer.cancel()
                self.timer = None

    def request(self, data, observer):
        with self.lock:
            result, job = self._act(data, observer)
            if self.lease:
                self.schedule()
        pending=result.pop('_pending',None)
        if pending:
            response=self._react(*pending)
            for item in result['members']:
                if item['cid']==pending[2]:
                    item['opinion']=response
        if job:
            result['delivery'] = digital_echo.deliver(self.engine, job)
        return result

    def _react(self, room, marker, member, kind, now):
        engine=self.engine
        store=engine.storage
        key='listen:v1:'+member
        song=room['song']
        try:
            prefs=store.get_setting(key,{})
            liked,remember=listening_choices.reaction(engine,member,store.load_profile(member),prefs,song,kind)
            label='喜欢' if liked else '不太喜欢'
            job=None
            with self.lock:
                if self.lease is not room or room.get('opinions') is not marker or room['song']!=song:
                    return ''
                fresh=store.get_setting(key,{})
                if (self.clock()-room['tick']>8 or not fresh.get('independent') or (member!=room['owner'] and not fresh.get('join'))
                        or member not in room['present'] or available(engine,member,now_in_tz(engine.tz_name))):
                    return ''
                result=label+' · 这次不记'
                if remember:
                    result=label+' · 想记住（联动关闭）'
                    state=store.get_setting('digital:v1:'+member,{})
                    if fresh.get('echo') and digital_echo.eligible(state,'listening'):
                        with engine._mutation_thread_lock,store._connect(immediate=True) as db:
                            job=digital_echo.reserve(db,member,state,'listening',str(now.date())+song,now)
                        result=label+' · 想记住（今日额度已用）'
            if job:
                status=digital_echo.deliver(engine,(*job,kind,liked,room['owner']))
                result=label+' · '+('已记住' if status=='已接收' else '想记住（'+status+'）')
        except Exception:
            result='心情服务暂不可用，未确认写入'
        with self.lock:
            if self.lease is room and room.get('opinions') is marker:
                marker[member]=result
        return result

    def _act(self, data, observer):
        engine = self.engine
        store = engine.storage
        mode = data['mode']
        tick = self.clock()
        room = self.lease
        if room and tick - room['tick'] > 8:
            room = self.lease = None
        if mode in ('stop', 'pulse', 'like'):
            if not room or room['token'] != data.get('token'):
                return dict(error='同听已结束，请重新开启'), None
            if mode == 'stop':
                self.lease = None
                return {}, None
            cid = room['owner']
        else:
            cid = data.get('cid')
        if not isinstance(cid, str) or not cid or not store.load_profile(cid):
            raise ValueError
        key = 'listen:v1:' + cid
        prefs = store.get_setting(key, {})
        now = now_in_tz(engine.tz_name)
        if mode == 'prefs':
            field = data.get('field')
            if field in ('join', 'echo', 'independent'):
                if type(data.get('value')) is not bool:
                    raise ValueError
                prefs[field] = data['value']
                if room and field in ('independent','join') and not data['value']:
                    room.get('heard',{}).pop(cid,None)
                    room.get('opinions',{}).pop(cid,None)
            elif field == 'taste':
                if data['value'] not in ('calm','bright','neutral'):
                    raise ValueError
                prefs[field] = data['value']
                if room and field in ('independent','join') and not data['value']:
                    room.get('heard',{}).pop(cid,None)
                    room.get('opinions',{}).pop(cid,None)
            elif field == 'forget':
                prefs = {}
                if room and cid in room['members']:
                    self.lease = None
            elif field == 'wish':
                song = data['value']
                if not isinstance(song, str) or not re.fullmatch('[0-9a-f]{64}', song):
                    raise ValueError
                wishes = prefs.setdefault('wishes', [])
                prefs['wishes'] = ([s for s in wishes if s != song] if song in wishes else (wishes+[song])[-60:])
            elif field is not None:
                raise ValueError
            if field is not None:
                store.set_setting(key, prefs)
            return dict(prefs=prefs), None

        if mode == 'start':
            if room:
                return dict(error='已有同听窗口，请先结束'), None
            source = data['source']
            if source!='file' and source not in APPS:
                raise ValueError
            members = {cid:store.load_profile(cid).display_name}
            if data.get('group') is True:
                for p in store.list_profiles():
                    if len(members) >= 4:
                        break
                    if store.get_setting('listen:v1:'+p.character_id,{}).get('join'):
                        members[p.character_id] = p.display_name
            reason = available(engine, cid, now)
            if reason:
                return dict(error=reason), None
            queue = data.get('queue', [])
            if not isinstance(queue, list) or len(queue)>60 or any(
                    not isinstance(k,str) or not re.fullmatch('[0-9a-f]{64}',k) for k in queue):
                raise ValueError
            song = ''
            if source == 'file':
                if not queue:
                    raise ValueError
                scores = {k:4 for k in prefs.get('wishes',[])}
                for k in prefs.get('liked',[]):
                    scores.setdefault(k, 1)
                _, block, _ = engine.get_current_block(cid, now)
                mood = getattr(block, "mood", "")
                target = prefs.get("taste","neutral")
                if target == "neutral":
                    if any(word in mood for word in ("疲惫","安静","低落","平静")):
                        target = "calm"
                    elif any(word in mood for word in ("兴奋","高兴","愉快","开心")):
                        target = "bright"
                song = music_rules.choose([dict(id=k,energy=prefs.get('energy',{}).get(k,.5)) for k in queue],
                                          scores,target,now.hour,prefs.get('last')) if data.get('auto') is True else queue[0]
            self.lease = dict(owner=cid, token=secrets.token_urlsafe(24), tick=tick, members=members,
                              source=source, previous={}, seconds={}, song=song)
            return dict(token=self.lease['token'], song=song), None

        if mode == 'like':
            song = room['song']
            if available(engine,cid,now):
                return dict(error='当前已不在空闲时段'), None
            measured = room.get('estimates',{}).get(cid,0)
            if not song or song != data.get('song') or room['seconds'].get(cid,0)+measured<5:
                return dict(error='需要连续播放证据，至少累计 5 秒'), None
            prefs['liked'] = list(dict.fromkeys(prefs.get('liked',[])+[song]))[-60:]
            prefs['last'] = song
            job = None
            state = store.get_setting('digital:v1:'+cid,{})
            with engine._mutation_thread_lock, store._connect(immediate=True) as db:
                store.set_setting(key,prefs,transaction=db)
                if prefs.get('echo') and not prefs.get('independent'):
                    job = digital_echo.reserve(db,cid,state,'listening',str(now.date())+song,now)
                    if job and measured>=5:
                        levels=room.get('levels',[])
                        job=(*job, 'varied' if len(levels)>=4 and min(levels)>0 and max(levels)>min(levels)*2
                             else 'steady' if len(levels)>=4 and min(levels)>0 else 'signal')
            return dict(saved=True, independent=bool(prefs.get('independent')),reserved=bool(job)), job

        if mode != 'pulse':
            raise ValueError
        source = room['source']
        if source == 'file':
            if data.get('song') != room['song']:
                raise ValueError
            snapshot = {}
            frame = dict(id=room['song'],playing=data.get('playing') is True,position=data.get('position'))
        else:
            snapshot = observer.poll(source)
            uid = [source,snapshot.get('title'),snapshot.get('artist')]
            song = hashlib.sha256(str(uid).encode()).hexdigest() if uid[1] else ''
            if song != room['song']:
                room.update(song=song,seconds={},estimates={},previous={},levels=[],elapsed=0,heard={},opinions={})
            frame = dict(id=song,playing=snapshot['state']=='playing',position=snapshot.get('position'))
        if source in APPS and snapshot.get('source') in ('meter','media'):
            frame.update(signal=snapshot.get('state') in ('playing','signal') and snapshot.get('peak',0)>.00001,pid=snapshot.get('pid'),
                         sampled=snapshot.get('sampled'))
        estimate = music_rules.meter_delta(room['previous'],frame)
        if estimate:
            levels = room.setdefault('levels',[])
            levels.append(snapshot.get('peak',0))
            del levels[:-24]
        delta = music_rules.increment(tick-room['tick'],room['previous'],frame)
        if source != 'file':
            elapsed = snapshot.get('elapsed',0)
            delta = max(0,min(delta,elapsed-room.get('elapsed',0)))
            room['elapsed'] = elapsed
        # A time interval has at most one basis for counting. Keep peak evidence
        # for reactions even when a media timeline supplies the exact delta.
        output_span=estimate
        if delta:
            estimate=0
        estimates = room.setdefault('estimates',{})
        rows = []
        pending=None
        opinions=room.setdefault('opinions',{})
        heard=room.setdefault('heard',{})
        level=snapshot.get('peak') if output_span else data.get('level') if source=='file' and delta else None
        for member,name in room['members'].items():
            personal=prefs if member==cid else store.get_setting('listen:v1:'+member,{})
            if member != cid and not personal.get('join'):
                continue
            reason = available(engine,member,now)
            if reason:
                heard.pop(member,None)
            if member == cid and reason:
                self.lease = None
                return dict(error=reason), None
            if not reason and member in room.get('present',()):
                estimates[member] = estimates.get(member,0)+estimate
                room['seconds'][member] = room['seconds'].get(member,0)+delta
                if (personal.get('independent') and member not in opinions and type(level) in (float,int)
                        and .00001<level<=1):
                    samples=heard.setdefault(member,[])
                    samples.append((level,estimate or delta))
                    del samples[:-30]
                    if pending is None and len(samples)>=5 and sum(span for _,span in samples)>=6:
                        peaks=sorted(x for x,_ in samples)
                        kind='varied' if peaks[-2]>2*peaks[1] else 'steady'
                        opinions[member]='正在感受'
                        pending=(room,opinions,member,kind,now)
            rows.append(dict(cid=member,opinion=opinions.get(member,'') if personal.get('independent') else '',name=name,reason=reason,estimated=int(estimates.get(member,0)),seconds=int(room['seconds'].get(member,0))))
        room.update(present={r['cid'] for r in rows if not r['reason']},previous=frame,tick=tick)
        energy = data.get('energy')
        if source=='file' and delta and room['seconds'].get(cid,0)>=5 and type(energy) in (int,float) and 0<=energy<=1 and not room.get('saved'):
            values = prefs.setdefault('energy',{})
            values[room['song']] = round(energy,2)
            prefs.update(energy=dict(list(values.items())[-60:]),last=room['song'])
            store.set_setting(key,prefs)
            room['saved'] = True
        levels=room.get('levels',[])
        dynamics=''
        if len(levels)>=4 and min(levels)>0:
            dynamics = '输出强弱有明显变化' if max(levels)>min(levels)*2 else '输出强弱较平稳'
        return dict(members=rows, _pending=pending, song=room['song'], snapshot=snapshot,dynamics=dynamics), None
