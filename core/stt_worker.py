"""Isolated CPU recognizer. Only protocol messages go to the original stdout."""
import argparse
import json
import os
import sys
from pathlib import Path


def model_path(directory):
    root = Path(directory)
    nested = root / "snapshots" / "master"
    return nested if nested.is_dir() else root


def main():
    protocol = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    sys.stdin.reconfigure(encoding="utf-8")

    def emit(**data):
        print(json.dumps(data), file=protocol, flush=True)

    parser = argparse.ArgumentParser()
    parser.add_argument("--model-dir", required=True)
    root = model_path(parser.parse_args().model_dir)
    os.environ.update(CUDA_VISIBLE_DEVICES="", HF_HUB_OFFLINE="1", MODELSCOPE_OFFLINE="1")
    if not (root / "model.pt").is_file() or not (root / "config.yaml").is_file():
        emit(ok=False, error="离线模型文件不完整")
        return
    try:
        from funasr import AutoModel
        model = AutoModel(model=str(root.resolve()), device="cpu", disable_update=True,
                          trust_remote_code=False, ncpu=2)
    except Exception:
        import traceback
        traceback.print_exc()
        emit(ok=False, error="离线模型启动失败")
        return
    emit(ready=True)
    for line in sys.stdin:
        try:
            data = json.loads(line)
            if data.get("cmd") == "quit":
                return
            wav = Path(data["wav"])
            if not wav.is_absolute() or not wav.is_file():
                raise ValueError
            result = model.generate(input=str(wav))
            emit(ok=True, text=result[0]["text"].strip())
        except Exception:
            emit(ok=False, error="语音识别失败")


if __name__ == "__main__":
    main()
