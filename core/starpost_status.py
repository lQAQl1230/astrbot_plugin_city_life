"""Local status only. Never issue a wake, read events, or post to a channel."""
from pathlib import Path
import http.client
import json
import os

ROLES={"hajimi":"hajimi","dafeiyu":"feiyu","gpt":"gpt","mang":"mang"}
STATE_FILES={"hajimi":"bili_browse_hajimi_state.json","dafeiyu":"bili_browse_state.json",
             "gpt":"bili_browse_gpt_state.json","mang":"bili_browse_mang_state.json"}


def directory(engine):
    return getattr(getattr(engine,"_digital_host",engine),"starpost_directory","")


def turn(path):
    # event_bus uses a one-byte Windows lock even when the file length is zero.
    # Never create a lock file or hold a lock across the scheduler transaction.
    if os.name!="nt":
        return "unsupported"
    import msvcrt
    try:
        with path.open("rb",buffering=0) as f:
            try:
                msvcrt.locking(f.fileno(),msvcrt.LK_NBRLCK,1)
            except OSError as exc:
                return "busy" if exc.errno in (13,36) else "unknown"
            msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
            return "idle"
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unknown"


def video(path):
    try:
        with path.open("rb") as f:
            raw=f.read(2000001)
        if len(raw)>2000000:
            return "unknown"
        data=json.loads(raw.decode("utf-8-sig"))
        if isinstance(data,dict) and type(data.get("running")) is bool:
            return "busy" if data["running"] else "idle"
    except (ValueError,OSError,RecursionError):
        pass
    return "unknown"


def snapshot(engine,cid):
    root=directory(engine)
    role=ROLES.get(cid)
    if not role or not root:
        return dict(mapped=bool(role),configured=False,turn="unchecked",video="unchecked")
    base=Path(root)
    return dict(mapped=True,configured=True,turn=turn(base/"bus"/(role+".turn.lock")),
                video=video(base/STATE_FILES[cid]))


def blocked(status):
    return status["turn"]=="busy" or status["video"]=="busy"


def health(cid):
    role=ROLES.get(cid)
    if not role:
        return "unmapped"
    client=http.client.HTTPConnection("127.0.0.1",8105,timeout=0.6)
    try:
        client.request("GET","/health")
        response=client.getresponse()
        if response.status!=200:
            return "unavailable"
        raw=response.read(65537)
        if len(raw)>65536:
            return "unknown"
        data=json.loads(raw)
        if not isinstance(data,dict) or data.get("ok") is not True or not isinstance(data.get("bots"),dict):
            return "unknown"
        bot=data["bots"].get(role)
        if not isinstance(bot,dict):
            return "unmapped"
        if data.get("paused") is True or bot.get("suspended") is True:
            return "paused"
        if type(bot.get("connected")) is not bool:
            return "unknown"
        return "online" if bot["connected"] else "offline"
    except (OSError,http.client.HTTPException,ValueError,RecursionError):
        return "unavailable"
    finally:
        client.close()

