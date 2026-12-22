"""Offline child process. No media files or model downloads."""
import base64
import json
import sys


def main():
    import numpy as np
    from faster_whisper import WhisperModel
    inputs=json.loads(sys.stdin.buffer.read(700000))
    assert isinstance(inputs,list) and len(inputs)<=3
    model=WhisperModel("small",device="cpu",compute_type="int8",cpu_threads=4,
                       local_files_only=True)
    lines=[]
    for raw in inputs:
        pcm=np.frombuffer(base64.b64decode(raw,validate=True),dtype="<i2")
        if len(pcm)!=81920 or np.max(np.abs(pcm.astype("int32")))<300:
            lines.append("")
            continue
        segments,_=model.transcribe(pcm.astype("float32")/32768,language="zh",beam_size=2,
            vad_filter=True,condition_on_previous_text=False,temperature=0)
        lines.append(" ".join(s.text.strip() for s in segments
                      if s.no_speech_prob<.4 and s.avg_logprob>-.85 and s.compression_ratio<2))
    print(json.dumps(lines))


if __name__=="__main__":
    main()
