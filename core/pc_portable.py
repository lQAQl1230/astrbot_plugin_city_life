"""Portable completed game totals only. Rollback stays on the destination."""
KEYS = ("garden", "beacon", "beat")
FIELDS = ("rounds", "wins", "best")


def export(pc):
    return {"schema":"city-pc/1", "favorite":pc.get("favorite", "auto"),
            "saves":{k:{f:pc.get("saves",{}).get(k,{}).get(f,0) for f in FIELDS} for k in KEYS}}


def valid(data):
    if (type(data) is not dict or set(data)!={"schema","favorite","saves"}
            or data["schema"]!="city-pc/1" or data["favorite"] not in ("auto",*KEYS)
            or type(data["saves"]) is not dict or set(data["saves"])!=set(KEYS)):
        return False
    for row in data["saves"].values():
        if type(row) is not dict or set(row)!=set(FIELDS) or any(type(n) is not int for n in row.values()):
            return False
        if not (0<=row["wins"]<=row["rounds"]<=1000000 and 0<=row["best"]<=100):
            return False
    return True


def transfer(pc, action, request, enabled=True):
    if (enabled and pc.get("enabled",True)) or any(s.get("progress") for s in pc.get("saves",{}).values()):
        raise ValueError("finish games and switch off first")
    before = export(pc)
    undo = action=="pc_undo"
    target = pc.get("rollback") if undo else request.get("data") if isinstance(request,dict) else None
    if (not isinstance(request,dict) or not valid(request.get("before")) or before!=request["before"]
            or not valid(target) or before==target):
        raise ValueError("invalid, same or stale game data")
    if undo:
        pc.pop("rollback")
    else:
        pc["rollback"]=before
    pc["favorite"]=target["favorite"]
    for k,row in target["saves"].items():
        pc.setdefault("saves",{}).setdefault(k,{"progress":0}).update(row)
