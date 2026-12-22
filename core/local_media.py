"""Opt-in, bounded samples from the current HTML video only."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time


SAMPLE_MEDIA = """({wantFrame,frameOnly}) => {
 const s=window.__cityTrial,v=s?.v;
 if(!v || !v.isConnected || s.src!==v.currentSrc || v.paused || v.seeking ||
    v.ended || v.readyState<3 || !v.muted || v.playbackRate!==1)return null;
 const pos=v.currentTime, result={pos};
 if(wantFrame){
   try{
    const c=document.createElement('canvas');
    const scale=Math.min(512/v.videoWidth,384/v.videoHeight);
    c.width=Math.round(v.videoWidth*scale); c.height=Math.round(v.videoHeight*scale);
    c.getContext('2d').drawImage(v,0,0,c.width,c.height);
    result.frame=c.toDataURL('image/jpeg',.78).split(',')[1];
   }catch{}
 }
 if(frameOnly)return result;
 if(!s.tap){
  s.tap={chunks:[],blocks:[],count:0};
  try{
   const stream=v.captureStream();
   const track=stream.getAudioTracks()[0];
   if(!track)return result;
   const ctx=new AudioContext({sampleRate:16000});
   const src=ctx.createMediaStreamSource(new MediaStream([track]));
   const node=ctx.createScriptProcessor(4096,1,1), t=s.tap;
   Object.assign(t,{ctx,src,node,stream});
   node.onaudioprocess=e=>{
    const end=v.currentTime;
    if(t.count>=6){node.disconnect();return;}
    if(s.epoch!==t.epoch || !v.muted || v.paused || v.seeking || v.readyState<3 ||
       v.playbackRate!==1 || v.currentSrc!==s.src || Math.abs(end-t.last-.256)>.09){
        t.blocks=[];t.epoch=s.epoch;t.last=end;return;
    }
    t.last=end;
    if(!t.blocks.length)t.start=end-.256;
    const data=e.inputBuffer.getChannelData(0);
    const buf=new Int16Array(data.length);
    for(let i=0;i<data.length;i++)buf[i]=Math.max(-32768,Math.min(32767,data[i]*32767));
    t.blocks.push(String.fromCharCode(...new Uint8Array(buf.buffer)));
    if(t.blocks.length===20){
      if(Math.abs(end-t.start-5.12)<.15){
        t.chunks.push([Math.min(t.start,end-5.12),end,btoa(t.blocks.join(''))]);t.count++;
      }
      t.blocks=[];
    }
   };
   src.connect(node);node.connect(ctx.destination);ctx.resume().catch(()=>{});
  }catch{}
 }
 result.audio=s.tap.chunks.splice(0,2);
 return result;
}"""


def capture_media(page, data, pos):
    try:
        want = len(data["frames"]) < 12 and pos >= data["next"]
        item = page.evaluate(SAMPLE_MEDIA, {"wantFrame":want,"frameOnly":data.get("frame_only",False)})
        if not item or abs(item["pos"]-pos) > .45:
            return
        if want:
            data["next"] = pos+5
            image = item.get("frame")
            t = item["pos"]
            if isinstance(image, str) and len(image)<300000:
                data["frames"].append((t-.05,t+.05,image))
        for a,b,raw in item.get("audio",[])[:2]:
            if (len(data["audio"]) < 6 and isinstance(raw,str) and len(raw)==218456
                    and 5.11 <= b-a <= 5.28 and 0 <= pos-b < 1.6):
                data["audio"].append((a,b,raw))
    except Exception:
        return


def transcribe(samples, stop):
    if not samples or stop():
        return []
    env = {k:v for k,v in os.environ.items() if k.upper() in
           {"SYSTEMROOT","WINDIR","TEMP","TMP","USERPROFILE","HOME","LANG","PATH"}}
    env.update(HF_HUB_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1")
    root=Path(__file__).resolve().parents[3]
    isolated=root/"plugin_data"/"astrbot_plugin_city_life"/"asr-1.2.1"/"Scripts"/"python.exe"
    executable=str(isolated) if isolated.is_file() else sys.executable
    proc = subprocess.Popen([executable,"-I",str(Path(__file__).with_name("local_voice.py"))],
          env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    try:
        deadline = time.monotonic()+35
        raw = json.dumps([s[2] for s in samples]).encode()
        while not stop() and time.monotonic()<deadline:
            try:
                out,_ = proc.communicate(raw,timeout=.4)
                lines = json.loads(out)
                return [dict(content=line, to=b, **{"from":a})
                        for (a,b,_),line in zip(samples,lines) if line]
            except subprocess.TimeoutExpired:
                raw = None
        return []
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def supplemental(media, ranges, stop):
    from .video_notes import clean
    def enough(rows):
        return sum(len(r["content"]) for r in clean(rows,ranges)) >= 8
    try:
        audio=valid_samples(media["audio"],ranges,3)
        lines=transcribe(audio,stop)
        if not stop() and enough(lines):
            return "语音转写",lines
    except Exception:
        pass
    try:
        frames=valid_samples(media["frames"],ranges,1)
        if frames and not stop():
            if "cloud_dir" in media:
                from .cloud_frame import describe as cloud_describe
                lines=cloud_describe(frames[0],stop,media["cloud_dir"])
                if not stop() and enough(lines):
                    return "云端画面描述",lines
                return "",[]
            return "",[]
    except Exception:
        pass
    return "",[]


def valid_samples(rows, ranges, limit=4):
    import math

    if not isinstance(limit, int) or limit <= 0:
        return []

    intervals = []
    for item in ranges:
        try:
            start, end = item
            start, end = float(start), float(end)
        except (TypeError, ValueError):
            continue
        if math.isfinite(start) and math.isfinite(end) and 0 <= start < end:
            intervals.append((start, end))

    candidates = []
    for row in rows:
        try:
            start, end, payload = row
            start, end = float(start), float(end)
        except (TypeError, ValueError):
            continue

        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
            continue
        if not any(left <= start and end <= right for left, right in intervals):
            continue

        candidates.append((start, end, payload))

    candidates.sort(key=lambda sample: (sample[0], sample[1]))
    unique = []
    seen = set()
    for sample in candidates:
        identity = (sample[0], sample[1])
        if identity in seen:
            continue
        seen.add(identity)
        if unique and sample[0] < unique[-1][1]:
            continue
        unique.append(sample)

    if len(unique) <= limit:
        return unique

    if limit == 1:
        return [unique[len(unique) // 2]]

    indices = [
        round(index * (len(unique) - 1) / (limit - 1))
        for index in range(limit)
    ]
    return [unique[index] for index in indices]
