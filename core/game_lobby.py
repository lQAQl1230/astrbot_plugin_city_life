"""Virtual PC family game sharing (license-only) & WeGame-style online co-op lobby."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from datetime import datetime, timedelta

from . import game_store, pc_games

SHARES_KEY = "game_shares:v1"
ROOMS_KEY = "game_lobby_rooms:v1"
MAX_SHARES = 30
MAX_ROOMS = 20
MAX_HISTORY = 20
DEFAULT_LEND_DAYS = 7
MAX_LEND_DAYS = 14


def _lobby_key(cid):
    return f"game_lobby:v1:{cid}"


def _stamp(now_iso=""):
    return now_iso or datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_dt(iso_str):
    if not iso_str:
        return None
    try:
        return datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _og(game_id, title, genre, max_squad, roles, summary):
    return {
        "game_id": game_id,
        "title": title,
        "genre": genre,
        "price": 0.0,
        "free_to_play": True,
        "max_squad": int(max_squad),
        "roles": list(roles),
        "summary": summary,
    }


ONLINE_CATALOG = [
    _og("star_rift", "星海峡谷", "MOBA 竞技", 4, ("打野带节奏", "中单法核", "辅助护航", "边路抗压"),
        "5v5 轻竞技峡谷开黑，免费入库，拼配合与团战反打。"),
    _og("mist_survival", "雾港生存战", "合作生存", 4, ("基地建筑师", "物资搜集手", "灶台大厨", "探路侦察"),
        "四人在雨雾海岛分工建营地、扛过涨潮夜的欢乐合作生存。"),
    _og("neon_rhythm", "霓虹音律房", "联机音游", 4, ("高难全连手", "节奏领唱", "合奏拍档", "气氛担当"),
        "组队合奏打歌、比拼连击率与默契分的休闲联机音游。"),
    _og("cloud_detective", "云端推理局", "桌游推理", 4, ("逻辑主理人", "细节捕手", "演技担当", "直觉派"),
        "短局语音风格推理桌游，找出潜伏在飞艇里的捣蛋鬼。"),
    _og("sky_kart", "浮空竞速赛", "派对赛车", 4, ("弯道漂移王", "道具捣蛋鬼", "冲刺手", "稳健领跑"),
        "丢香蕉皮与加速带的欢乐空中赛道竞速，三分钟一局。"),
    _og("star_tower", "星塔副本团", "合作闯关", 4, ("前排盾卫", "远程输出", "奶妈支援", "机制指挥"),
        "组队攻略十层星塔机关与 Boss，掉称号不氪金。"),
]

_ONLINE_BY_ID = {g["game_id"]: g for g in ONLINE_CATALOG}
DEFAULT_INSTALLED = ["star_rift", "mist_survival", "neon_rhythm"]

_NPC_POOL = (
    ("npc_zhou", "街角路人·小舟（本地NPC）"),
    ("npc_lin", "夜班店员·阿林（本地NPC）"),
    ("npc_qing", "咖啡馆常客·清澄（本地NPC）"),
    ("npc_tang", "网吧邻座·小棠（本地NPC）"),
)


def _read_json(conn, key, default):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    try:
        parsed = json.loads(row[0]) if row else None
    except (ValueError, TypeError):
        parsed = None
    return parsed if isinstance(parsed, type(default)) else default


def _write_json(conn, key, payload):
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                 (key, json.dumps(payload, ensure_ascii=False)))


def _active_profiles(conn):
    rows = conn.execute("SELECT character_id, payload_json FROM character_profiles").fetchall()
    out = {}
    for cid, raw in rows:
        if not cid:
            continue
        name = str(cid)
        try:
            data = json.loads(raw)
            dn = str(data.get("display_name") or "").strip()
            if dn:
                name = dn
        except (ValueError, TypeError):
            pass
        out[str(cid)] = name
    return out


def _read_lobby(conn, cid):
    raw = _read_json(conn, _lobby_key(cid), {})
    inst = raw.get("installed") if isinstance(raw.get("installed"), list) else list(DEFAULT_INSTALLED)
    inst = [gid for gid in inst if gid in _ONLINE_BY_ID]
    stats = raw.get("stats") if isinstance(raw.get("stats"), dict) else {}
    hist = raw.get("match_history") if isinstance(raw.get("match_history"), list) else []
    bsaves = raw.get("borrowed_saves") if isinstance(raw.get("borrowed_saves"), dict) else {}
    return {
        "installed": inst,
        "stats": stats,
        "match_history": hist[-MAX_HISTORY:],
        "borrowed_saves": bsaves,
    }


def _write_lobby(conn, cid, state):
    state["match_history"] = state.get("match_history", [])[-MAX_HISTORY:]
    _write_json(conn, _lobby_key(cid), state)


def _prune_shares(shares, active_profiles, now_iso):
    now_dt = _parse_dt(now_iso) or datetime.now().astimezone()
    alive = []
    for row in (shares or []):
        if not isinstance(row, dict):
            continue
        if row.get("owner_cid") not in active_profiles or row.get("borrower_cid") not in active_profiles:
            continue
        if row.get("owner_cid") == row.get("borrower_cid"):
            continue
        exp_dt = _parse_dt(row.get("expires_at"))
        if exp_dt is not None and exp_dt <= now_dt:
            continue
        item = dict(row)
        item["owner_name"] = active_profiles[row["owner_cid"]]
        item["borrower_name"] = active_profiles[row["borrower_cid"]]
        if exp_dt is not None:
            secs = max(0.0, (exp_dt - now_dt).total_seconds())
            item["days_left"] = max(1, math.ceil(secs / 86400.0))
        else:
            item["days_left"] = DEFAULT_LEND_DAYS
        alive.append(item)
    return alive[-MAX_SHARES:]


def lend_game(engine, owner_cid, game_id, to_cid, *, days=DEFAULT_LEND_DAYS, now_iso=""):
    """Lend a timed license for a paid single-player game (NEVER shares saves, wallet, or ownership)."""
    if type(days) is not int or not 1 <= days <= MAX_LEND_DAYS:
        raise ValueError(f"借玩天数需在 1 到 {MAX_LEND_DAYS} 天之间")
    if owner_cid == to_cid:
        raise ValueError("不能把游戏借给自己")
    stamp = _stamp(now_iso)
    now_dt = _parse_dt(stamp) or datetime.now().astimezone()
    exp_iso = (now_dt + timedelta(days=days)).isoformat(timespec="seconds")
    with engine.storage._connect(immediate=True) as conn:
        active = _active_profiles(conn)
        if owner_cid not in active or to_cid not in active:
            raise ValueError("目标室友不存在")
        owner_store = game_store._read_state(conn, owner_cid)
        owned_rec = owner_store["owned"].get(game_id)
        if not isinstance(owned_rec, dict):
            raise ValueError("仅可借出自己已买断的单机游戏（内置免费或借来的游戏不可转借）")
        if any(g["game_id"] == game_id and g.get("free_builtin") for g in game_store.STORE_CATALOG):
            raise ValueError("内置免费经典全员自带，无需借玩")
        borrower_store = game_store._read_state(conn, to_cid)
        if game_id in borrower_store["owned"]:
            raise ValueError("对方游戏库里已经拥有这款游戏啦")
        shares = _prune_shares(_read_json(conn, SHARES_KEY, []), active, stamp)
        for sh in shares:
            if sh["owner_cid"] == owner_cid and sh["game_id"] == game_id:
                if sh["borrower_cid"] == to_cid:
                    return dict(sh)
                raise ValueError(f"这款游戏正在借给「{sh['borrower_name']}」，归还后才能再借给别人")
        if len(shares) >= MAX_SHARES:
            raise ValueError(f"当前家庭共享许可已达上限（{MAX_SHARES} 份），请先归还旧许可")
        entry = {
            "share_id": uuid.uuid4().hex,
            "owner_cid": owner_cid,
            "owner_name": active[owner_cid],
            "borrower_cid": to_cid,
            "borrower_name": active[to_cid],
            "game_id": game_id,
            "title": str(owned_rec.get("title") or game_id)[:80],
            "genre": str(owned_rec.get("genre") or "单机")[:24],
            "created_at": stamp,
            "expires_at": exp_iso,
            "days_left": days,
            "banter": "",
        }
        shares.append(entry)
        _write_json(conn, SHARES_KEY, shares)
        return dict(entry)


def return_share(engine, cid, share_id, *, now_iso=""):
    """Owner revokes or borrower returns a timed family share license."""
    stamp = _stamp(now_iso)
    with engine.storage._connect(immediate=True) as conn:
        active = _active_profiles(conn)
        shares = _prune_shares(_read_json(conn, SHARES_KEY, []), active, stamp)
        target = next((s for s in shares if s.get("share_id") == share_id), None)
        if not target:
            raise KeyError(share_id)
        if cid not in (target["owner_cid"], target["borrower_cid"]):
            raise ValueError("无权操作他人的借玩许可")
        kept = [s for s in shares if s.get("share_id") != share_id]
        _write_json(conn, SHARES_KEY, kept)
        return True


def play_borrowed(engine, cid, share_id, *, minutes=30, banter="", now_iso=""):
    """Play a borrowed single-player game using borrower's OWN isolated save slot."""
    if type(minutes) is not int or not 10 <= minutes <= 180:
        raise ValueError("试玩时长需在 10 到 180 分钟之间")
    stamp = _stamp(now_iso)
    with engine.storage._connect(immediate=True) as conn:
        active = _active_profiles(conn)
        shares = _prune_shares(_read_json(conn, SHARES_KEY, []), active, stamp)
        share = next((s for s in shares if s.get("share_id") == share_id), None)
        if not share:
            raise ValueError("借玩许可不存在或已过期")
        if share["borrower_cid"] != cid:
            raise ValueError("只有借用方可以使用该借玩许可")
        # Re-verify owner still owns the game
        owner_store = game_store._read_state(conn, share["owner_cid"])
        if share["game_id"] not in owner_store["owned"]:
            raise ValueError("出借方已不持有该游戏许可")
        lobby = _read_lobby(conn, cid)
        gid = share["game_id"]
        save = dict(lobby["borrowed_saves"].get(gid) or {
            "game_id": gid, "title": share["title"], "playtime_min": 0,
            "sessions": 0, "wins": 0, "best_score": 0, "progress_pct": 0, "last_played_at": "",
        })
        seed = f"borrow_play:{cid}:{gid}:{save['sessions']}:{stamp}"
        won, score = pc_games.outcome(seed, min(20.0, float(save["sessions"]) * 1.5))
        gain = max(4, min(22, round(minutes / 180.0 * 30) + (4 if won else 2)))
        save["playtime_min"] = int(save["playtime_min"]) + minutes
        save["sessions"] = int(save["sessions"]) + 1
        save["wins"] = int(save["wins"]) + int(won)
        save["best_score"] = max(int(save["best_score"]), int(score))
        save["progress_pct"] = min(100, int(save["progress_pct"]) + gain)
        save["last_played_at"] = stamp
        note = str(banter or "").strip()[:120]
        if note:
            save["banter"] = note
            share["banter"] = note
            _write_json(conn, SHARES_KEY, shares)
        lobby["borrowed_saves"][gid] = save
        _write_lobby(conn, cid, lobby)
        result = dict(share=dict(share), save=dict(save), won=bool(won), score=int(score))
    if hasattr(engine, "emit_life_emotion"):
        engine.emit_life_emotion(
            cid, "coop_game", f"借玩《{share['title']}》",
            [{"axis": "valence", "dir": "up", "tier": "low"}, {"axis": "social_drive", "dir": "up", "tier": "low"}],
            memory_note=f"试玩了{share['owner_name']}借来的《{share['title']}》",
            life_tag="coop_game",
        )
    return result


def toggle_install(engine, cid, game_id, *, now_iso=""):
    if game_id not in _ONLINE_BY_ID:
        raise KeyError(game_id)
    with engine.storage._connect(immediate=True) as conn:
        lobby = _read_lobby(conn, cid)
        if game_id in lobby["installed"]:
            lobby["installed"] = [g for g in lobby["installed"] if g != game_id]
            installed = False
        else:
            lobby["installed"].append(game_id)
            installed = True
        _write_lobby(conn, cid, lobby)
        return dict(game_id=game_id, title=_ONLINE_BY_ID[game_id]["title"], installed=installed)


def _pick_npcs(seed_str, count):
    h = int(hashlib.sha256(seed_str.encode("utf-8")).hexdigest()[:8], 16)
    chosen = []
    for i in range(max(1, min(count, len(_NPC_POOL)))):
        nid, nname = _NPC_POOL[(h + i) % len(_NPC_POOL)]
        chosen.append({"id": nid, "name": nname, "is_npc": True})
    return chosen


def _prune_invites(invites, active_profiles, now_iso):
    now_dt = _parse_dt(now_iso) or datetime.now().astimezone()
    alive = []
    for row in (invites or []):
        if not isinstance(row, dict):
            continue
        if row.get("from_cid") not in active_profiles or row.get("to_cid") not in active_profiles:
            continue
        if row.get("game_id") not in _ONLINE_BY_ID:
            continue
        exp_dt = _parse_dt(row.get("expires_at"))
        if exp_dt is not None and exp_dt <= now_dt:
            continue
        item = dict(row)
        item["from_name"] = active_profiles[row["from_cid"]]
        item["to_name"] = active_profiles[row["to_cid"]]
        alive.append(item)
    return alive[-MAX_ROOMS:]


def send_invite(engine, from_cid, game_id, to_cid, *, now_iso=""):
    """Send a roommate co-op invite (must be accepted before real roommate squad match)."""
    if game_id not in _ONLINE_BY_ID:
        raise KeyError(game_id)
    if from_cid == to_cid:
        raise ValueError("不能向自己发送开黑邀约")
    stamp = _stamp(now_iso)
    now_dt = _parse_dt(stamp) or datetime.now().astimezone()
    exp_iso = (now_dt + timedelta(hours=12)).isoformat(timespec="seconds")
    with engine.storage._connect(immediate=True) as conn:
        active = _active_profiles(conn)
        if from_cid not in active or to_cid not in active:
            raise ValueError("目标室友不存在")
        invites = _prune_invites(_read_json(conn, ROOMS_KEY, []), active, stamp)
        for inv in invites:
            if inv["from_cid"] == from_cid and inv["to_cid"] == to_cid and inv["game_id"] == game_id and inv["status"] in ("pending", "accepted"):
                return dict(inv)
        entry = {
            "invite_id": uuid.uuid4().hex,
            "from_cid": from_cid,
            "from_name": active[from_cid],
            "to_cid": to_cid,
            "to_name": active[to_cid],
            "game_id": game_id,
            "title": _ONLINE_BY_ID[game_id]["title"],
            "status": "pending",
            "created_at": stamp,
            "expires_at": exp_iso,
        }
        invites.append(entry)
        _write_json(conn, ROOMS_KEY, invites[-MAX_ROOMS:])
        return dict(entry)


def respond_invite(engine, cid, invite_id, *, accept=True, now_iso=""):
    stamp = _stamp(now_iso)
    with engine.storage._connect(immediate=True) as conn:
        active = _active_profiles(conn)
        invites = _prune_invites(_read_json(conn, ROOMS_KEY, []), active, stamp)
        inv = next((r for r in invites if r.get("invite_id") == invite_id), None)
        if not inv:
            raise KeyError(invite_id)
        if inv["to_cid"] != cid:
            raise ValueError("只有受邀室友可以回应该开黑邀约")
        inv["status"] = "accepted" if accept else "declined"
        inv["responded_at"] = stamp
        _write_json(conn, ROOMS_KEY, invites)
        return dict(inv)


def play_match(engine, cid, game_id, *, squad_cids=None, now_iso=""):
    """Run a free WeGame-style online match: confirmed roommates (accepted invite) or clearly labeled local NPCs."""
    game = _ONLINE_BY_ID.get(game_id)
    if not game:
        raise KeyError(game_id)
    stamp = _stamp(now_iso)
    requested = [str(x) for x in (squad_cids or []) if isinstance(x, str) and x != cid]
    with engine.storage._connect(immediate=True) as conn:
        active = _active_profiles(conn)
        if cid not in active:
            raise ValueError("角色不存在")
        invites = _prune_invites(_read_json(conn, ROOMS_KEY, []), active, stamp)
        accepted_partners = {
            (inv["to_cid"] if inv["from_cid"] == cid else inv["from_cid"])
            for inv in invites
            if inv["game_id"] == game_id and inv["status"] == "accepted" and cid in (inv["from_cid"], inv["to_cid"])
        }
        real_mates = []
        seen_m = set()
        for mid in requested:
            if mid not in active or mid in seen_m:
                continue
            if mid not in accepted_partners:
                raise ValueError(f"需先发送邀约并待「{active[mid]}」接受后才可组队开黑")
            seen_m.add(mid)
            real_mates.append({"id": mid, "name": active[mid], "is_npc": False})
            if len(real_mates) >= game["max_squad"] - 1:
                break
        npc_fill = len(real_mates) == 0
        teammates = real_mates if real_mates else _pick_npcs(f"npc:{cid}:{game_id}:{stamp}", 2)
        lobby = _read_lobby(conn, cid)
        if game_id not in lobby["installed"]:
            lobby["installed"].append(game_id)
        st = dict(lobby["stats"].get(game_id) or {"matches": 0, "wins": 0, "streak": 0, "best_streak": 0})
        seed = f"online_match:{cid}:{game_id}:{st['matches']}:{stamp}"
        won, score = pc_games.outcome(seed, min(20.0, float(st["matches"]) * 1.2 + len(real_mates) * 2.0))
        st["matches"] = int(st["matches"]) + 1
        if won:
            st["wins"] = int(st["wins"]) + 1
            st["streak"] = max(1, int(st["streak"]) + 1) if int(st["streak"]) >= 0 else 1
            st["best_streak"] = max(int(st["best_streak"]), st["streak"])
        else:
            st["streak"] = min(-1, int(st["streak"]) - 1) if int(st["streak"]) <= 0 else -1
        roles = game["roles"]
        my_role = roles[st["matches"] % len(roles)]
        st["role_tag"] = my_role
        st["last_played_at"] = stamp
        lobby["stats"][game_id] = st
        mvp = bool(won and score >= 75)
        mate_names = "、".join(t["name"] for t in teammates)
        if won:
            summary = f"和{mate_names}打了一局《{game['title']}》（{my_role}），拿下胜利" + ("并斩获本场 MVP！" if mvp else "！")
            banter = "这把配合太丝滑了，下局还一起开黑！" if not npc_fill else "路人队友居然很靠谱，手感火热～"
        else:
            summary = f"和{mate_names}打了一局《{game['title']}》（{my_role}），惜败收场（{score} 分）。"
            banter = "差一点翻盘，都怪最后那波团战手滑了，下把赢回来！"
        match = {
            "match_id": uuid.uuid4().hex,
            "game_id": game_id,
            "title": game["title"],
            "genre": game["genre"],
            "role": my_role,
            "mode": "室友开黑" if not npc_fill else "单人匹配（本地NPC补位）",
            "teammates": teammates,
            "npc_fill": npc_fill,
            "won": bool(won),
            "mvp": mvp,
            "score": int(score),
            "summary": summary,
            "banter": banter,
            "played_at": stamp,
        }
        lobby["match_history"] = (lobby["match_history"] + [match])[-MAX_HISTORY:]
        _write_lobby(conn, cid, lobby)
        # Share per-member battle report to confirmed roommates (NEVER reinstalls games or copies host score/MVP!)
        for idx, mate in enumerate(real_mates):
            mid = mate["id"]
            mlobby = _read_lobby(conn, mid)
            mst = dict(mlobby["stats"].get(game_id) or {"matches": 0, "wins": 0, "streak": 0, "best_streak": 0})
            _, m_score = pc_games.outcome(f"online_mate:{mid}:{game_id}:{mst['matches']}:{stamp}", min(20.0, float(mst["matches"]) * 1.2 + 2.0))
            m_role = roles[(st["matches"] + idx + 1) % len(roles)]
            m_mvp = bool(won and m_score >= 78 and not mvp)
            partner_list = [{"id": cid, "name": active[cid], "is_npc": False}] + [
                t for t in real_mates if t["id"] != mid
            ]
            mate_rec = {
                "match_id": match["match_id"],
                "game_id": game_id,
                "title": game["title"],
                "genre": game["genre"],
                "role": m_role,
                "mode": "室友开黑",
                "teammates": partner_list,
                "npc_fill": False,
                "won": bool(won),
                "mvp": m_mvp,
                "score": int(m_score),
                "summary": f"应「{active[cid]}」邀约同局《{game['title']}》（担任 {m_role}），团队" + ("拿下胜利！" if won else "惜败一局。"),
                "banter": banter,
                "played_at": stamp,
            }
            mlobby["match_history"] = (mlobby["match_history"] + [mate_rec])[-MAX_HISTORY:]
            _write_lobby(conn, mid, mlobby)
        result = dict(match=match, stats=dict(st))
    if hasattr(engine, "emit_life_emotion"):
        if match["won"]:
            tier = "mid" if (not match["npc_fill"] or match["mvp"]) else "low"
            deltas = [{"axis": "valence", "dir": "up", "tier": tier}]
            if not match["npc_fill"]:
                deltas.append({"axis": "social_drive", "dir": "up", "tier": "low"})
        else:
            deltas = [{"axis": "calmness", "dir": "down", "tier": "low"}]
        engine.emit_life_emotion(
            cid, "coop_game", f"联机《{game['title']}》{'胜利' if match['won'] else '惜败'}",
            deltas, memory_note=match["summary"][:120], life_tag="coop_game",
        )
        for mate in real_mates:
            engine.emit_life_emotion(
                mate["id"], "coop_game", f"和室友开黑《{game['title']}》",
                [{"axis": "valence" if match["won"] else "calmness", "dir": "up" if match["won"] else "down", "tier": "low"},
                 {"axis": "social_drive", "dir": "up", "tier": "low"}],
                memory_note=f"和室友一起打了一局《{game['title']}》", life_tag="coop_game",
            )
    return result


def snapshot(engine, cid, now_iso=""):
    stamp = _stamp(now_iso)
    with engine.storage._connect() as conn:
        active = _active_profiles(conn)
        lobby = _read_lobby(conn, cid)
        my_store = game_store._read_state(conn, cid)
        shares = _prune_shares(_read_json(conn, SHARES_KEY, []), active, stamp)
        invites = _prune_invites(_read_json(conn, ROOMS_KEY, []), active, stamp)
    has_roommates = len(active) > 1
    roommates = [{"character_id": k, "display_name": v} for k, v in active.items() if k != cid] if has_roommates else []
    squad_invites = [i for i in invites if cid in (i["from_cid"], i["to_cid"])] if has_roommates else []
    free_ids = {g["game_id"] for g in game_store.STORE_CATALOG if g.get("free_builtin")}
    outgoing = [s for s in shares if s["owner_cid"] == cid] if has_roommates else []
    lent_ids = {s["game_id"] for s in outgoing}
    lendable = []
    if has_roommates:
        for gid, rec in my_store["owned"].items():
            if gid in free_ids or not isinstance(rec, dict):
                continue
            lendable.append({
                "game_id": gid,
                "title": rec.get("title", gid),
                "genre": rec.get("genre", "单机"),
                "currently_lent": gid in lent_ids,
            })
    incoming = []
    if has_roommates:
        for s in shares:
            if s["borrower_cid"] == cid:
                item = dict(s)
                item["my_save"] = dict(lobby["borrowed_saves"].get(s["game_id"]) or {
                    "playtime_min": 0, "sessions": 0, "progress_pct": 0, "best_score": 0,
                })
                incoming.append(item)
    catalog = []
    for g in ONLINE_CATALOG:
        st = lobby["stats"].get(g["game_id"], {})
        catalog.append(dict(
            g,
            installed=(g["game_id"] in lobby["installed"]),
            matches=int(st.get("matches", 0) or 0),
            wins=int(st.get("wins", 0) or 0),
            streak=int(st.get("streak", 0) or 0),
            role_tag=str(st.get("role_tag") or ""),
        ))
    return {
        "online_catalog": catalog,
        "installed": list(lobby["installed"]),
        "match_history": list(lobby["match_history"]),
        "has_roommates": has_roommates,
        "roommates": roommates,
        "lendable_games": lendable,
        "outgoing_shares": outgoing,
        "incoming_shares": incoming,
        "squad_invites": squad_invites,
    }


def clear_lobby_db(conn, cid):
    """On forget: clear lobby history/borrowed saves and revoke BOTH outgoing & incoming shares/invites."""
    conn.execute("DELETE FROM meta WHERE key=?", (_lobby_key(cid),))
    shares = _read_json(conn, SHARES_KEY, [])
    kept = [s for s in shares if isinstance(s, dict) and s.get("owner_cid") != cid and s.get("borrower_cid") != cid]
    if len(kept) != len(shares):
        _write_json(conn, SHARES_KEY, kept)
    invites = _read_json(conn, ROOMS_KEY, [])
    kept_inv = [i for i in invites if isinstance(i, dict) and i.get("from_cid") != cid and i.get("to_cid") != cid]
    if len(kept_inv) != len(invites):
        _write_json(conn, ROOMS_KEY, kept_inv)
