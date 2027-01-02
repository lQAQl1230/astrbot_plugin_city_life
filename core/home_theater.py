"""Local household scenes. Call resolve inside the household BEGIN IMMEDIATE."""
import json
from datetime import timedelta
from itertools import combinations
from uuid import uuid4

from .models import parse_iso_dt

KEY = "home_theater_v1"
# Title, opening, response, pose hints. No generated chat or voice calls.
SCRIPTS = {
    "homecoming": ("门口那盏灯", "回来啦，拖鞋给你摆好啦", "一进门就闻到家的味道了", "happy", "happy"),
    "task_done": ("小小的成就", "手头这件事终于收尾啦", "辛苦啦，快把肩膀松一松", "happy", "happy"),
    "screening": ("沙发放映厅", "刚才那段伏笔你发现了吗", "先别剧透，薯片分你一半", "sit", "happy"),
    "music": ("再听一遍", "刚才那段钢琴好像雨点", "把音量调小点再听一遍吧", "sit", "sit"),
    "date": ("留给你的时间", "今天这段时间只留给你", "那就把手机也调成静音吧", "happy", "happy"),
    "hot_soup": ("中岛飘香", "刚出锅的汤，帮我尝尝咸淡", "闻着就香，我去拿两只碗", "cook", "happy"),
    "kitchen": ("中岛茶歇", "水开了，要不要泡一壶茶", "我去把小饼干也拿过来", "idle", "happy"),
    "study": ("书页之间", "这页的批注能借我看看吗", "给你，蓝笔夹在书签旁边", "study", "study"),
    "bathroom": ("镜子两边", "镜子给你腾了一半位置", "好呀，毛巾也帮你挂好了", "wash", "wash"),
    "rain": ("露台听雨", "雨点敲在栏杆上还挺好听", "衣服收好啦，再听一会儿吧", "idle", "happy"),
    "balcony": ("高处的风", "看那边，小小的车排成一串", "从这里看好像一条光河呀", "idle", "idle"),
    "warm_mug": ("杯里的余温", "你的杯子摸起来还暖着呢", "趁热喝完，一起去洗杯子吧", "sit", "happy"),
    "together": ("偷闲片刻", "今天过得好快，歇一会儿吧", "好呀，靠近一点陪你发会儿呆", "idle", "happy"),
}
GROUP_SCRIPTS = {
    "living_room": ("客厅热聊局", (
        ("今天晒过的毯子，快来闻闻", "sit"), ("有太阳的味道！给我留个角", "happy"),
        ("往中间挤挤，刚好盖住脚", "sit"), ("那我负责把橘子剥给大家", "happy"))),
    "kitchen": ("中岛夜宵局", (
        ("面煮好啦，帮我递一下碗", "cook"), ("碗排好啦，每人一颗荷包蛋", "happy"),
        ("我来分汤，小心烫手", "sit"), ("葱花也撒好啦，趁热开动", "happy"))),
    "study": ("书房静音接力", (
        ("嘘，翻页轻一点", "study"), ("好，读完这页就歇一歇", "study"),
        ("茶泡好了，轻轻放在手边啦", "idle"), ("谢谢，杯垫也给你推过去了", "study"))),
    "balcony": ("高空夜风小聚", (
        ("风把云吹开了，快看楼下", "idle"), ("桥上的灯一盏盏亮起来了", "happy"),
        ("倒映在水里，像两条星河", "idle"), ("今晚多吹一会儿风吧", "happy"))),
}
OWNER_WELCOME = ("欢迎回家", (
    ("主人回来啦，拖鞋给你摆好啦", "happy"), ("温水倒好了，先喝一口吧", "happy"),
    ("今天窗台来了只小麻雀，跟着门铃唱歌呢", "happy"), ("我还录下来了，坐下一起听呀", "happy")))

SOLO = {
    "kitchen": ("给主人留一碗热的吧", "cook"),
    "study": ("这段话想读给主人听呢", "study"),
    "bathroom": ("洗把脸，又精神起来啦", "wash"),
    "balcony": ("真想把这阵风装进口袋里", "idle"),
    "rain": ("下雨啦，先把露台衣服收进来", "idle"),
    "away": ("给主人留盏灯，回来就能看见", "idle"),
    "home": ("今天也想挨着主人坐一会儿", "happy"),
}
PREFIX = {"hajimi": "喵，", "dafeiyu": "嗯哼，", "gpt": "唔，", "mang": "嘿嘿，"}
ASIDE = {"hajimi": "我的爪印就当作书签啦", "dafeiyu": "代码先放放，脑袋也要散热",
         "gpt": "把这一刻写进今天的随笔吧", "mang": "把这一刻画成暖橙色吧"}


def _eligible(state):
    return (state.get("is_home") and not state.get("busy") and state.get("door_state") not in ("sleeping", "dnd")
            and not (state.get("zone_id") == "bathroom" and any(
                word in state.get("activity", "") for word in ("泡澡", "泡泡澡", "洗澡", "沐浴", "淋浴"))))


def _candidates(awake, states, event, party, traces, rain, force):
    cid = event.get("character_id")
    kind = event.get("event_type")
    if kind == "owner_homecoming" and awake:
        yield 0, kind, tuple(awake[:4])
    if cid in awake and len(awake) > 1 and not force:
        if kind in ("homecoming", "task_done") or (event.get("payload") or {}).get("completed"):
            for other in awake:
                if other != cid:
                    if kind == "homecoming":
                        yield 0, kind, (other, cid)
                    else:
                        yield 0, "task_done", (cid, other)
    for a, b in combinations(awake, 2):
        zone = states[a]["zone_id"]
        if zone != states[b]["zone_id"]:
            continue
        acts = [states[c].get("activity", "") + " " +
                (states[c].get("active_block") or {}).get("activity", "") for c in (a, b)]
        together = (party.get("status") in ("screening", "active")
                    and all(c in party.get("members", []) for c in (a, b)))
        if together or all("共同观影" in act for act in acts):
            yield 1, "date" if party.get("type") == "date" else "screening", (a, b)
        elif all("约会" in act for act in acts):
            yield 1, "date", (a, b)
        elif zone == "living_room" and any(w in "".join(acts) for w in ("看剧", "追剧", "电视", "电影", "观影")):
            # A bystander in the same room must not displace the actual viewing pair.
            watching = all(any(w in act for w in ("看剧", "追剧", "电视", "电影", "观影")) for act in acts)
            yield 1 if watching else 2, "screening", (a, b)
        elif zone == "living_room" and any(w in "".join(acts) for w in ("音乐", "听歌", "唱片")):
            yield 2, "music", (a, b)
        else:
            props = {t["kind"]: t for t in traces if t.get("zone_id") == zone}
            soup = props.get("hot_soup")
            if zone == "kitchen" and soup and "牛奶" not in soup.get("label", ""):
                yield 2, "hot_soup", (b, a) if soup.get("character_id") == b else (a, b)
            elif zone == "balcony" and rain:
                yield 2, "rain", (a, b)
            elif zone == "living_room" and "warm_mug" in props:
                yield 2, "warm_mug", (a, b)
            else:
                yield 2, zone if zone in SCRIPTS else "together", (a, b)
    # Stable sorting keeps screening and date ahead of groups at the same priority.
    for zone in GROUP_SCRIPTS:
        group = [c for c in awake if states[c]["zone_id"] == zone]
        if len(group) >= 3:
            yield 1, "group:" + zone, tuple(group[:4])
    if len(awake) == 1 or (force and awake):
        yield 3, "solo", (awake[0],)
    elif force and not awake:
        yield 3, "night_whisper", ()


WELCOME = {
    "study": ("翻页的声音", "study", ("主人，给你留了靠灯的位置。", "我轻轻翻页，陪你读。", "热茶放在你手边啦。")),
    "watch": ("沙发上的好位置", "sit", ("主人，快挨着我坐！", "零食递给你。", "我来调暗一点灯。")),
    "supper": ("趁热吃呀", "cook", ("主人，热乎乎的宵夜端上来啦。", "两副碗筷摆好了，慢点吃。")),
    "game": ("豆袋观战席", "happy", ("主人，我窝在豆袋上给你加油！", "这一局我帮你看着身后。")),
}


def resolve(engine, db, *, states, owner, traces, now, members, party_info=None,
            recent_event=None, force=False, session=None, welcome=False):
    """Use the caller's write transaction so a manual timeline entry commits with its scene."""
    stamp = now.timestamp()
    today = now.date().isoformat()
    row = db.execute("SELECT value FROM meta WHERE key=?", (KEY,)).fetchone()
    try:
        data = json.loads(row[0]) if row else {}
    except (TypeError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    awake = [cid for cid, state in states.items() if cid in members and _eligible(state)]
    active = data.get("active")
    if active and active.get("trigger") == "co_presence":
        if (not session or active.get("session_id") != session["id"]
                or any(c not in awake or c not in session["participants"] for c in active["actors"])):
            active = None
    if welcome:
        actors = [c for c in session["participants"][1:] if c in awake]
        scene = None
        if actors:
            title, pose, texts = WELCOME[session["session_type"]]
            lines = [dict(cid=c, name=(members.get(c) or {}).get("name") or c,
                          text=text, pose=pose, ms=3200) for c, text in zip(actors, texts)]
            scene = dict(id=uuid4().hex, trigger="co_presence", session_id=session["id"],
                         title=title, zone_id=session["zone_id"], actors=actors, lines=lines,
                         created_at=now.isoformat(), expires_at=(now + timedelta(seconds=90)).isoformat())
        data.update(active=scene, last_house_at=stamp)
        db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                   (KEY, json.dumps(data, ensure_ascii=False)))
        return scene
    event = recent_event or {}
    if event.get("occurred_at") and not 0 <= stamp - parse_iso_dt(event["occurred_at"]).timestamp() < 90:
        event = {}
    returning = event.get("event_type") == "owner_homecoming" and bool(awake)
    if active and active["trigger"] == "owner_homecoming" and owner.get("is_home") is False:
        active = None
        data["active"] = None
        db.execute("UPDATE meta SET value=? WHERE key=?", (json.dumps(data, ensure_ascii=False), KEY))
    if not force and not returning and active and parse_iso_dt(active["expires_at"]).timestamp() > stamp:
        if all(c in awake for c in active["actors"]):
            return active
    count = data.get("daily_count", 0) if data.get("daily_date") == today else 0
    last = data.get("last_house_at", 0)
    pairs = {k: v for k, v in data.get("pair_last_at", {}).items() if stamp - v < 2700}
    recent = data.get("recent_fingerprints", []) if data.get("daily_date") == today else []
    if not force and (count >= 12 or (not returning and stamp - last < 900)):
        return None
    weather = owner.get("weather") or event.get("weather") or {}
    rain = "雨" in str(weather) or (isinstance(weather, dict) and weather.get("has_rain"))
    candidates = _candidates(awake, states, event, party_info or {}, traces, rain, force)
    for priority, trigger, actors in sorted(candidates, key=lambda x: x[0]):
        key = json.dumps(sorted(actors), ensure_ascii=False)
        zone = states[actors[-1]]["zone_id"] if actors else "living_room"
        source = (event.get("id") or event.get("occurred_at") or trigger) if priority == 0 else (
            key, zone, trigger, int(stamp // 2700))
        fingerprint = json.dumps(source, ensure_ascii=False)
        if returning and trigger != "owner_homecoming":
            break
        if not force and (fingerprint in recent or (not returning and key in pairs)):
            continue
        if returning or trigger.startswith("group:"):
            title, script = OWNER_WELCOME if returning else GROUP_SCRIPTS[zone]
            words = [(c, text, pose) for c, (text, pose) in zip(actors, script)]
        elif not actors:
            title = "夜灯下的悄悄话"
            words = [("", "小窝很安静，留一盏暖灯陪你。", "idle")]
        elif len(actors) == 1:
            title = "一个人的小念头"
            topic = "rain" if rain and zone == "balcony" else zone
            text, pose = SOLO.get(topic, SOLO["home" if owner.get("is_home", True) else "away"])
            words = [(actors[0], text, pose)]
            if actors[0] in ASIDE:
                words.append((actors[0], ASIDE[actors[0]], "idle"))
        else:
            title, first, second, pose, answer = SCRIPTS[trigger]
            words = [(actors[0], first, pose), (actors[1], second, answer)]
        lines = [dict(cid=c, name=(members.get(c) or {}).get("name") or c or "小窝",
                      text=PREFIX.get(c, "") + text, ms=3200, pose=pose)
                 for c, text, pose in words]
        scene = dict(id=uuid4().hex, title=title, zone_id=zone, trigger=trigger,
                     created_at=now.isoformat(), expires_at=(now + timedelta(seconds=90)).isoformat(),
                     actors=list(actors), lines=lines)
        if not force:
            last = stamp
            if not returning:
                pairs[key] = stamp
            count += 1
            recent = (recent + [fingerprint])[-12:]
        data = dict(active=scene, recent_fingerprints=recent, last_house_at=last,
                    pair_last_at=pairs, daily_date=today, daily_count=count)
        db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                   (KEY, json.dumps(data, ensure_ascii=False)))
        return scene
    return None
