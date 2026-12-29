"""Cloud-only generation routes. No secrets in city state, page responses or errors."""
import asyncio
import base64
import hashlib
import http.client
import ipaddress
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

TEXT_ROLES = ("city_script", "web_read", "video_review", "watch_chat", "leisure")
VISION_ROLES = ("video_vision", "map_vision")


def secret(value):
    value = str(value or "").strip()
    return os.environ.get(value[4:], "").strip() if value.startswith("env:") else value


def endpoint(base):
    if not isinstance(base,str) or not base.isascii() or not base.isprintable() or '\\' in base:
        raise ValueError('invalid cloud endpoint')
    u=urlsplit(base)
    host=(u.hostname or '').lower().rstrip('.')
    if u.scheme!='https' or not host or u.username is not None or u.password is not None or u.fragment or ' ' in base:
        raise ValueError('HTTPS base required')
    try:
        addr=ipaddress.ip_address(host)
    except ValueError:
        if '.' not in host or host.endswith(('.localhost','.local','.internal','.lan')) or not re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}',host):
            raise ValueError('public endpoint required')
    else:
        if not addr.is_global:
            raise ValueError('public endpoint required')
    return host,u.port or 443,u.path.rstrip('/')

def chat(base,key,model,prompt,system,images,tokens):
    host,port,path=endpoint(base)
    if not path.endswith('/chat/completions'):
        path+='/chat/completions'
    if urlsplit(base).query:
        path += "?" + urlsplit(base).query
    messages=[{'role':'system','content':system}] if system else []
    content=prompt
    if images:
        content=[{'type':'text','text':prompt}]+[{'type':'image_url','image_url':{'url':'data:image/jpeg;base64,'+x}} for x in images]
    messages.append({'role':'user','content':content})
    raw=json.dumps(dict(model=model,messages=messages,max_tokens=tokens,stream=False),ensure_ascii=False).encode()
    con=http.client.HTTPSConnection(host,port,timeout=40)
    try:
        con.request('POST',path,raw,{'Content-Type':'application/json','Authorization':'Bearer '+key})
        r=con.getresponse()
        if r.status!=200:
            raise ValueError('cloud request unavailable')
        value=json.loads(r.read(1048576))['choices'][0]['message']['content']
        if not isinstance(value,str):raise ValueError('invalid model reply')
        return value.strip()
    finally:
        con.close()

def parsed(raw):
    def pairs(items):
        result={}
        for k,v in items:
            if k in result:raise ValueError('duplicate')
            result[k]=v
        return result
    o=json.loads(raw.strip().removeprefix('```json').removesuffix('```').strip(),object_pairs_hook=pairs)
    if not isinstance(o,dict) or type(o.get('evidence')) is not int:raise ValueError('invalid evidence')
    return o

class Routes:
    def __init__(self,context,cfg,loop):
        self.context,self.cfg,self.loop=context,cfg,loop
    def option(self,name):
        return str(self.cfg(name,'') or '').strip()
    def pick(self,role):
        # A request must never pair a key from one revision with another origin.
        cfg = getattr(self, "center", None)
        if cfg is None:
            return self._pick(role, self.option, "expert")
        return self._pick(role, lambda k: str(cfg.get(k, "")).strip(), cfg["preset"])

    def _pick(self, role, option, preset):
        if preset == "single_key":
            base, key = option("single_base"), secret(option("single_key"))
            model = (option("single_vision_model") if role in VISION_ROLES else "") or option("single_text_model")
            if not (model and key and key.isascii() and key.isprintable()):
                return
            endpoint(base)
            return "", base, model, key
        if role=="leisure" and not option("leisure_provider_id") and option("leisure_route") in ("", "auto"):
            role="city_script"
        pid=option(role+'_provider_id') if preset == 'expert' else ''
        mode=option(role+'_route') if preset == 'expert' else 'auto'
        mode=mode or 'auto'
        if mode=='off':return
        if mode=='custom':
            family='vision' if role in ('video_vision','map_vision') else 'text'
            base=option('cloud_'+family+'_base')
            model=option('cloud_'+family+'_model')
            key=secret(option('cloud_'+family+'_key'))
            if not (model and key and key.isascii() and key.isprintable()):return
            endpoint(base)
            return '',base,model,key
        if mode!='auto':return
        if not pid and (preset == 'zero_config' or role in ('city_script','watch_chat','map_vision')):
            active=self.context.get_using_provider()
            if active:pid=active.meta().id
        if not pid:return
        prov=self.context.get_provider_by_id(pid)
        if prov is None:return
        cfg=prov.provider_config
        base=cfg.get('api_base') or cfg.get('base_url') or ''
        if preset != 'zero_config':
            endpoint(base)
        model=prov.get_model()
        if isinstance(model,str) and model.strip():return pid,base,model,''
    def identity(self,role):
        try:
            route=self.pick(role)
            if route:
                return hashlib.sha256(json.dumps(route[:3]).encode()).hexdigest()[:20]
        except Exception:
            pass
        return ''
    async def ask(self,role,prompt,system='',images=(),tokens=4096,expected=''):
        try:
            pid,base,model,key=self.pick(role)
            if expected and hashlib.sha256(json.dumps((pid,base,model)).encode()).hexdigest()[:20]!=expected:
                raise ValueError('changed')
            if pid:
                kw=dict(chat_provider_id=pid,prompt=prompt,contexts=[],model=model)
                if system:kw['system_prompt']=system
                if images:
                    import tempfile
                    with tempfile.TemporaryDirectory() as directory:
                        urls=[]
                        for i,img in enumerate(images):
                            path=Path(directory)/f'frame{i}.jpg'
                            path.write_bytes(base64.b64decode(img,validate=True))
                            urls.append(str(path))
                        result=await self.context.llm_generate(**kw,image_urls=urls)
                else:
                    result=await self.context.llm_generate(**kw)
                return (result.completion_text or '').strip()
            return await asyncio.to_thread(chat,base,key,model,prompt,system,images,tokens)
        except Exception:
            raise RuntimeError('所选云端模型未配置或调用失败') from None
    def sync(self,role,prompt,stop,system='',images=(),tokens=512,expected='',timeout=24):
        if not self.loop or not self.loop.is_running() or stop():raise ValueError('unavailable')
        f=asyncio.run_coroutine_threadsafe(self.ask(role,prompt,system,images,tokens,expected),self.loop)
        try:
            until=time.monotonic()+timeout
            while not stop() and time.monotonic()<until:
                try:return f.result(.15)
                except TimeoutError:
                    if f.done():raise
            raise TimeoutError
        finally:f.cancel()
    def reviewer(self):
        from .video_notes import SYSTEM
        identity=self.identity('video_review')
        if not identity:return None
        def ask(prompt,stop):
            return self.sync('video_review',prompt,stop,SYSTEM,expected=identity,timeout=50 if '综合理解' in prompt else 24)
        ask.model='自选云端'
        return ask
    def vision(self,identity):
        def send(images,prompt,stop,tokens):
            return self.sync('video_vision',prompt,stop,images=images,tokens=tokens,expected=identity,timeout=45)
        return send
    async def map(self,prompt,paths):
        import io
        from PIL import Image
        imgs=[]
        for path in paths:
            with Image.open(path) as image:
                image.thumbnail((1600,1600))
                buf=io.BytesIO()
                image.convert('RGB').save(buf,format='JPEG',quality=90)
                imgs.append(base64.b64encode(buf.getvalue()).decode())
        return await self.ask('map_vision',prompt,images=imgs)

