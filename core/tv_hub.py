"""Shared living-room shelf and character-owned TV hardware, games and memories."""

import json
from datetime import datetime
from urllib.parse import urlsplit
from uuid import uuid4

from . import game_store
from .models import now_in_tz

MOVIES_KEY = "tv_movies:v1"
DEFAULTS = {"tv_auto_movie": False, "tv_auto_console": False, "tv_theme": "aurora"}


class TVError(ValueError):
    """A validation message safe to display on the panel."""


def _price(price):
    return dict(price=float(price), original_price=float(price), final_price=float(price),
                on_sale=False, discount_pct=0)


CONSOLES = {
    "ns": dict(platform="ns", name="Switch（NS）", **_price(2199), hdmi="HDMI 1",
               tagline="掌机 / 电视双模 · 任天堂第一方合家欢与开放世界独占"),
    "ps": dict(platform="ps", name="PlayStation 5（PS）", **_price(3599), hdmi="HDMI 2",
               tagline="次世代光追 · 电影级单机叙事与动作独占大作"),
    "xbox": dict(platform="xbox", name="Xbox Series X（Xbox）", **_price(3899), hdmi="HDMI 3",
                 tagline="旗舰性能塔机 · 车枪球与硬核科幻独占阵营"),
}


def _game(game_id, title, genre, price, summary):
    platform = game_id.split("_")[0]
    return dict(game_id=game_id, title=title, genre=genre, **_price(price),
                platform="xbox" if platform == "xb" else platform, summary=summary)


GAMES = [
    _game("ns_hyrule_wild", "海拉鲁旷野行", "开放世界", 429, "驾着滑翔翼探寻草原深处的古代遗迹。"),
    _game("ns_star_island", "星之森屿物语", "生活模拟", 359, "和小岛邻居一起种花、赶海、经营露天市集。"),
    _game("ns_ink_arena", "喷墨都市大乱斗", "射击派对", 369, "组队横穿霓虹街区，用彩墨抢下地盘。"),
    _game("ns_rainbow_kart", "彩虹卡丁巡回赛", "竞速派对", 379, "漂移穿过云端弯道，在终点前用道具逆转。"),
    _game("ns_cloud_blade", "异度云海编年史", "JRPG", 419, "踏上浮空列岛，组合队友的剑技破解古老预言。"),
    _game("ns_party_night", "星光客厅大派对", "聚会多人", 349, "在星光棋盘上挑战一轮轮默契小游戏。"),
    _game("ns_pocket_atlas", "星灵图鉴：苍穹篇", "收集冒险", 399, "跟随气流追踪罕见星灵，补全天空图鉴。"),
    _game("ns_fire_oath", "苍星纹章：骑士誓约", "战棋策略", 389, "指挥骑士团守住山口，抉择盟友的命运。"),
    _game("ps_frost_god", "北欧战神：霜烬", "动作史诗", 498, "穿越极夜冰原，在巨兽的追击下护送最后的火种。"),
    _game("ps_sakura_ghost", "对马夜樱记", "开放武士", 468, "独行剑客在夜樱中潜行，夺回被占领的村落。"),
    _game("ps_iron_wilds", "机械荒野：地平线", "科幻动作", 488, "追踪机械兽群，在废墟里寻找失落的生态密码。"),
    _game("ps_blood_moon", "血月猎人：旧城", "魂系动作", 398, "在钟声响起前掌握反击节奏，逃出血月迷城。"),
    _game("ps_last_firefly", "最后的萤火", "叙事生存", 468, "与同行者分配稀缺物资，穿过沉寂多年的城区。"),
    _game("ps_spider_harbor", "蛛影侠：新港", "都市动作", 568, "在摩天楼间飞荡，追查新港断电的幕后黑手。"),
    _game("ps_astro_voyage", "星际小机器人", "平台冒险", 398, "利用重力机关跳跃星球，找回失散的机械伙伴。"),
    _game("ps_ash_tower", "恶魔之塔：灰烬重铸", "动作RPG", 498, "收集残火重铸兵器，逐层挑战高塔守卫。"),
    _game("xb_star_ring", "星环守望：无限", "科幻射击", 418, "空降环形要塞，与小队合力夺回通讯塔。"),
    _game("xb_horizon_sea", "极限竞速：星海地平线", "开放竞速", 368, "调校爱车，从沿海公路一路冲上雪山之巅。"),
    _game("xb_deep_starfield", "深空航路：群星", "太空RPG", 498, "改装飞船探索陌生星系，选择自己的阵营。"),
    _game("xb_red_gears", "赤潮战甲：第五小队", "掩体射击", 358, "交替掩护推进，突破敌军的钢铁防线。"),
    _game("xb_blue_sails", "蓝帆海盗团", "联机航海", 298, "分工掌舵扬帆，循着藏宝图驶向风暴中心。"),
    _game("xb_sky_flight", "寰宇云端飞行模拟", "飞行模拟", 448, "规划洲际航线，在变化的天气中平稳着陆。"),
    _game("xb_north_echo", "北境回声：女武神", "心理动作", 348, "在北境幻象中分辨回声，直面心底的恐惧。"),
    _game("xb_ancient_seal", "古印谜踪：探险家", "动作解谜", 468, "深入地下神殿，拼合石刻解锁尘封的机关。"),
]


def _film(key, title, genre, minutes, tone, synopsis):
    return dict(movie_id=key, title=title, genre=genre, duration_min=minutes, poster_tone=tone,
                synopsis=synopsis, builtin=True, source_url="", source_kind="custom")


BUILTIN_MOVIES = [
    _film("orbit", "第七次日出", "科幻", 116, "blue", "轨道邮差收到一封来自明天的求救信。"),
    _film("rain", "借一朵雨云", "治愈动画", 84, "mint", "小刺猬推着雨云，为山顶的花园送水。"),
    _film("platform", "零号站台", "悬疑", 102, "violet", "末班车停靠在地图上不存在的站台。"),
    _film("letter", "沿海慢信", "文艺", 98, "rose", "回乡的摄影师沿老街逐一寻访信中的人。"),
    _film("soup", "汤锅大逃亡", "喜剧", 91, "amber", "两位新手厨师追着装错车的汤锅跑遍全城。"),
    _film("tide", "潮间带的一年", "纪录片", 68, "teal", "镜头跟随一只寄居蟹走过四季的潮汐。"),
]


def _key(cid):
    return f"tv_hub:v1:{cid}"


def _load(conn, cid):
    state = game_store._read_json(conn, _key(cid), {})
    for key, default in (("owned_consoles", {}), ("owned_games", {}),
                         ("wishlist_consoles", {}), ("wishlist_games", {}),
                         ("watch_history", []), ("play_history", []),
                         ("settings", {}), ("auto_days", {}), ("seen", [])):
        if not isinstance(state.get(key), type(default)):
            state[key] = default
    state["settings"] = {**DEFAULTS, **state["settings"]}
    return state


def _shelf(conn):
    return game_store._read_json(conn, MOVIES_KEY, [])


def _wishlist_items(state):
    items = []
    for k, meta in state["wishlist_consoles"].items():
        if k in CONSOLES and k not in state["owned_consoles"]:
            c = CONSOLES[k]
            items.append(dict(kind="console", id=k, platform=k, title=c["name"],
                              price=c["final_price"], added_at=(meta or {}).get("added_at", ""),
                              note=(meta or {}).get("note", "")))
    for gid, meta in state["wishlist_games"].items():
        g = next((x for x in GAMES if x["game_id"] == gid), None)
        if g and gid not in state["owned_games"]:
            items.append(dict(kind="game", id=gid, platform=g["platform"], title=g["title"],
                              price=g["final_price"], added_at=(meta or {}).get("added_at", ""),
                              note=(meta or {}).get("note", "")))
    items.sort(key=lambda x: x.get("added_at", ""), reverse=True)
    return items


def _snapshot(conn, profile, state):
    cid = profile.character_id
    balance, available, _, _ = game_store._spendable_balance(conn, cid)
    return dict(character_id=cid, display_name=profile.display_name, wallet_balance=balance,
                available_balance=available, settings=state["settings"],
                consoles=[dict(c, owned=k in state["owned_consoles"],
                               wishlisted=k in state["wishlist_consoles"] and k not in state["owned_consoles"])
                          for k, c in CONSOLES.items()],
                games=[dict(g, owned=g["game_id"] in state["owned_games"],
                            wishlisted=g["game_id"] in state["wishlist_games"] and g["game_id"] not in state["owned_games"])
                       for g in GAMES],
                wishlist=_wishlist_items(state),
                movies=_shelf(conn) + BUILTIN_MOVIES, watch_history=state["watch_history"],
                play_history=state["play_history"])


def _profile(engine, cid):
    profile = engine.storage.load_profile(cid) if isinstance(cid, str) else None
    if not profile:
        raise TVError("请选择有效的伙伴")
    return profile


def snapshot(engine, cid):
    profile = _profile(engine, cid)
    with engine.storage._connect() as conn:
        return _snapshot(conn, profile, _load(conn, cid))


def _text(value, limit):
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise TVError(f"文字格式有误或超过 {limit} 字")
    value.encode("utf-8")
    return value.strip()


def _movie(data):
    if not isinstance(data, dict):
        raise TVError("每部影片都需要电影资料")
    title = _text(data.get("title", ""), 100)
    if not title:
        raise TVError("请填写电影名称")
    minutes = data.get("duration_min", 90)
    if type(minutes) is not int or not 1 <= minutes <= 1440:
        raise TVError("片长应为 1 至 1440 分钟的整数")
    raw_url = data.get("source_url", "")
    url = _text(raw_url, 2048)
    if url != raw_url:
        raise TVError("电影地址不能含空白字符")
    kind = data.get("source_kind", "url" if url else "custom")
    if kind not in ("url", "local_file", "custom"):
        raise TVError("不支持的电影来源")
    if url:
        try:
            parts = urlsplit(url)
            if (not url.lower().startswith(("https://", "http://")) or not parts.hostname
                    or parts.username is not None or any(c in parts.hostname for c in '<>"%|^')
                    or "\\" in url or any(c.isspace() or not c.isprintable() for c in url)
                    or parts.port == 0 or kind == "local_file"):
                raise ValueError
        except ValueError:
            raise TVError("电影地址仅支持有效的 https:// 或 http:// 链接") from None
    return dict(movie_id="film_" + uuid4().hex, title=title, duration_min=minutes,
                genre=_text(data.get("genre", ""), 32) or "其他", source_url=url,
                source_kind=kind, synopsis=_text(data.get("synopsis", ""), 1000),
                poster_tone=_text(data.get("poster_tone", "blue"), 32), builtin=False)


def _edit_shelf(conn, action, data):
    movies = _shelf(conn)
    if action == "delete_movie":
        kept = [m for m in movies if m["movie_id"] != data.get("movie_id")]
        if len(kept) == len(movies):
            raise TVError("影片不存在或属于内置影片，无法删除")
        game_store._write_json(conn, MOVIES_KEY, kept)
        return dict(message="已从共享片库移除影片")
    pack = [data]
    if action == "import_movie_pack":
        pack = data.get("pack", data.get("movies"))
        if isinstance(pack, str):
            pack = json.loads(pack)
        if isinstance(pack, dict):
            pack = pack.get("movies")
        if not isinstance(pack, list) or not 1 <= len(pack) <= 20:
            raise TVError("每次可导入 1 至 20 部电影")
    if len(movies) + len(pack) > 60:
        raise TVError("共享片库最多可导入 60 部电影")
    added = [_movie(m) for m in pack]
    game_store._write_json(conn, MOVIES_KEY, added + movies)
    return dict(message=f"已向共享片库添加 {len(added)} 部电影", movies=added)


def _find_game(state, data):
    game = next((g for g in GAMES if g["game_id"] == data.get("game_id")), None)
    if not game or data.get("platform", game["platform"]) != game["platform"]:
        raise TVError("未找到对应的主机游戏")
    if game["platform"] not in state["owned_consoles"]:
        raise TVError("请先购入对应主机")
    return game


def _sync_wish_goal(conn, cid, goal_id, title, price, status, stamp, note=""):
    """Keep a matching savings wish in wish_goals so consoles/games show on the city wish board."""
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='wish_goals'"
        ).fetchone()
    except Exception:
        return goal_id
    if not has_table:
        return goal_id
    balance = 0.0
    row = conn.execute("SELECT balance FROM wallets WHERE character_id=?", (cid,)).fetchone()
    if row and row[0] is not None:
        balance = max(0.0, float(row[0]))
    if status == "active":
        gid = goal_id or ("tvwish_" + uuid4().hex[:16])
        existing = conn.execute("SELECT created_at FROM wish_goals WHERE id=?", (gid,)).fetchone()
        created = existing[0] if existing else stamp
        conn.execute(
            """INSERT OR REPLACE INTO wish_goals
               (id,character_id,title,place_id,target_amount,progress,status,note,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (gid, cid, title, None, round(float(price), 2), round(balance, 2),
             "active", note or "客厅主机愿望单 · 攒够后会考虑自己买下", created, stamp),
        )
        return gid
    if goal_id:
        conn.execute(
            "UPDATE wish_goals SET status=?, progress=?, updated_at=? WHERE id=? AND character_id=?",
            (status, round(float(price if status == "completed" else balance), 2), stamp, goal_id, cid),
        )
    return goal_id


def _toggle_wishlist(conn, cid, state, data, stamp, *, force_add=False):
    kind = _text(data.get("kind", "game" if data.get("game_id") else "console"), 16)
    note = _text(data.get("note", ""), 160)
    if kind == "console":
        key = _text(data.get("platform", data.get("console_id", "")), 16)
        item = CONSOLES.get(key)
        if not item:
            raise TVError("请选择有效主机")
        if key in state["owned_consoles"]:
            raise TVError("已经拥有这台主机，无需加入愿望单")
        bucket, title, price = state["wishlist_consoles"], item["name"], item["final_price"]
    elif kind == "game":
        gid = _text(data.get("game_id", ""), 64)
        item = next((g for g in GAMES if g["game_id"] == gid), None)
        if not item:
            raise TVError("未找到对应的主机游戏")
        if gid in state["owned_games"]:
            raise TVError("已经购入这款游戏，无需加入愿望单")
        key, bucket, title, price = gid, state["wishlist_games"], f"《{item['title']}》", item["final_price"]
    else:
        raise TVError("请选择有效愿望单类型")
    if key in bucket and not force_add:
        old = bucket.pop(key) or {}
        _sync_wish_goal(conn, cid, old.get("wish_goal_id", ""), title, price, "cancelled", stamp)
        return dict(wishlisted=False, kind=kind, key=key, message=f"已将{title}移出愿望单")
    if key in bucket and force_add:
        return dict(wishlisted=True, kind=kind, key=key, message=f"{title}已在愿望单中")
    wish_goal_id = _sync_wish_goal(conn, cid, "", title, price, "active", stamp,
                                   note or f"客厅电视愿望单 · 原价 ¥{price:,.0f}")
    bucket[key] = dict(added_at=stamp, note=note, wish_goal_id=wish_goal_id)
    return dict(wishlisted=True, kind=kind, key=key, message=f"已将{title}加入愿望单（原价 ¥{price:,.0f}）")


def _buy(storage, conn, cid, state, action, data, stamp):
    if action == "buy_console":
        key = _text(data.get("platform", data.get("console_id")), 16)
        item = CONSOLES.get(key)
        if not item:
            raise TVError("请选择有效主机")
        owned, wish_bucket, label = state["owned_consoles"], state["wishlist_consoles"], item["name"]
    else:
        item = _find_game(state, data)
        owned, wish_bucket, key, label = state["owned_games"], state["wishlist_games"], item["game_id"], f"《{item['title']}》"
    if key in owned:
        raise TVError("已经购入，不能重复购买")
    price = item["final_price"]
    storage._ensure_wallet(conn, cid, stamp)
    if game_store._spendable_balance(conn, cid)[1] < price:
        raise TVError("可用余额不足（已保护保底金与储蓄心愿）")
    if not storage.transact(cid, -price, "game_purchase", f"tv_hub:{cid}:{key}",
                            f"客厅电视 · {label}", at=stamp, transaction=conn):
        raise TVError("余额不足")
    owned[key] = dict(paid_price=price, purchased_at=stamp)
    wished = wish_bucket.pop(key, None)
    if wished and wished.get("wish_goal_id"):
        _sync_wish_goal(conn, cid, wished["wish_goal_id"], label, price, "completed", stamp)
    return dict(message=f"已购入{label} · ¥{price:,.0f}", paid_price=price)


def _guests(conn, cid, ids):
    if not isinstance(ids, list) or not ids or len(ids) > 32:
        raise TVError("请选择同看的室友")
    guests = {}
    for guest in ids:
        if not isinstance(guest, str) or not guest or guest == cid or guest in guests:
            raise TVError("请选择有效且不重复的室友")
        row = conn.execute("SELECT payload_json FROM character_profiles WHERE character_id=?",
                           (guest,)).fetchone()
        if not row:
            raise TVError("找不到这位室友")
        guests[guest] = json.loads(row[0]).get("display_name") or guest
    return guests


def _record(conn, state, history, entry, guests):
    def append(target):
        target[history] = [entry] + target[history][:29]
        if history == "watch_history":
            # A full shelf is larger than the visible diary. Keep a bounded
            # recency list so the first 30 movies don't starve the rest.
            mid = entry["movie_id"]
            target["seen"] = [mid] + [k for k in target["seen"] if k != mid][:65]

    append(state)
    for guest in guests:
        other = _load(conn, guest)
        append(other)
        game_store._write_json(conn, _key(guest), other)


def _play(conn, cid, state, game, stamp, mode="solo", partner_id=""):
    if game["game_id"] not in state["owned_games"] or game["platform"] not in state["owned_consoles"]:
        raise TVError("请先购买游戏和对应主机")
    if mode not in ("solo", "coop"):
        raise TVError("请选择单人或同玩模式")
    guests = _guests(conn, cid, [partner_id]) if mode == "coop" and partner_id else {}
    partner = next(iter(guests.values()), "伙伴")
    summary = (f"和{partner}窝在客厅沙发上同玩" if mode == "coop" else "在客厅玩了") + f"《{game['title']}》"
    entry = dict(at=stamp, host_id=cid, mode=mode, partner_id=next(iter(guests), ""),
                 platform=game["platform"], game_id=game["game_id"], title=game["title"], summary=summary)
    _record(conn, state, "play_history", entry, guests)
    return dict(message=summary, session=entry)


def _pick_movie(conn, state):
    seen = state["seen"]
    movies = _shelf(conn) + BUILTIN_MOVIES
    for movie in movies:
        if movie["movie_id"] not in seen:
            return movie
    return max(movies, key=lambda m: seen.index(m["movie_id"]))


def _watch(conn, cid, state, movie, stamp, profile, mode="pet_solo", ids=None):
    if mode not in ("owner", "pet_solo", "friends"):
        raise TVError("请选择有效的观影方式")
    guests = _guests(conn, cid, ids) if mode == "friends" else {}
    company = {"friends": "和" + "、".join(guests.values()), "owner": "和主人", "pet_solo": "自己"}[mode]
    reactions = {
        "科幻": "要是能去那个世界，我想带你一起去。", "治愈动画": "看完心里软乎乎的，想抱抱。",
        "悬疑": "我竟然到最后才把线索串起来！", "文艺": "那些没说出口的话，我还想再琢磨一会儿。",
        "喜剧": "我笑得差点打翻爆米花！", "纪录片": "下次出门，我也要仔细看看身边的小生命。",
    }
    traits = getattr(profile, "persona_summary", "") or ""
    if "安静" in traits or "内向" in traits:
        opening = "让我缓一缓，"
    elif "活泼" in traits or "外向" in traits:
        opening = "快听我说，"
    else:
        opening = "看完啦，"
    fallback = ("片尾都走完了，我还想拉着你聊聊结局。", "有几个镜头，我想倒回去再看一遍。",
                "要是换我来写结尾，故事会走到哪儿呢？")
    reaction = reactions.get(movie["genre"], fallback[len(state["watch_history"]) % len(fallback)])
    review = f"《{movie['title']}》{opening}{reaction}"
    name = getattr(profile, "display_name", "") or cid
    entry = dict(at=stamp, host_id=cid, movie_id=movie["movie_id"], title=movie["title"],
                 mode=mode, companion_ids=list(guests), impression=review,
                 summary=f"{name}{company}看了《{movie['title']}》")
    _record(conn, state, "watch_history", entry, guests)
    return dict(message=review, review=review, screening=entry)


def _settings(state, data):
    updates = data.get("settings", data)
    if not isinstance(updates, dict) or not DEFAULTS.keys() & updates.keys():
        raise TVError("请选择电视设置")
    for key in DEFAULTS.keys() & updates.keys():
        value = updates[key]
        if key == "tv_theme":
            if value not in ("aurora", "warm", "midnight"):
                raise TVError("未知电视背景")
        elif type(value) is not bool:
            raise TVError("自主开关需为布尔值")
        state["settings"][key] = value
    return dict(message="电视设置已保存")


def action(engine, cid, data, *, now_iso=""):
    profile = _profile(engine, cid)
    stamp = now_iso or now_in_tz(engine.tz_name).isoformat(timespec="seconds")
    op = data.get("action")
    with engine.storage._connect(immediate=True) as conn:
        state = _load(conn, cid)
        if op in ("buy_console", "buy_game"):
            result = _buy(engine.storage, conn, cid, state, op, data, stamp)
        elif op == "toggle_wishlist":
            result = _toggle_wishlist(conn, cid, state, data, stamp)
        elif op == "play_game":
            result = _play(conn, cid, state, _find_game(state, data), stamp,
                           data.get("mode", "solo"), data.get("partner_id"))
        elif op in ("import_movie", "import_movie_pack", "delete_movie"):
            result = _edit_shelf(conn, op, data)
        elif op == "pet_watch_now":
            result = _watch(conn, cid, state, _pick_movie(conn, state), stamp, profile)
        elif op == "watch_movie":
            movie = next((m for m in _shelf(conn) + BUILTIN_MOVIES
                          if m["movie_id"] == data.get("movie_id")), None)
            if not movie:
                raise TVError("找不到这部电影")
            result = _watch(conn, cid, state, movie, stamp, profile,
                            data.get("mode", "owner"), data.get("companion_ids"))
        elif op == "save_settings":
            result = _settings(state, data)
        else:
            raise TVError("未知电视操作")
        game_store._write_json(conn, _key(cid), state)
        return dict(result, state=_snapshot(conn, profile, state))


def auto_pending(conn, cid, today):
    """Avoid acquiring a write lock for disabled or already completed activities."""
    state = _load(conn, cid)
    flags, days = state["settings"], state["auto_days"]
    return bool((flags["tv_auto_movie"] and days.get("movie") != today) or
                (flags["tv_auto_console"] and days.get("console") != today))


def _preferred_console_order(cid, profile, today):
    traits = (getattr(profile, "persona_summary", "") or "") + " " + (getattr(profile, "display_name", "") or "")
    if any(k in traits for k in ("剧情", "动作", "史诗", "文艺", "沉稳", "书卷", "孤独", "冷")):
        base = ["ps", "ns", "xbox"]
    elif any(k in traits for k in ("科幻", "赛车", "竞速", "射击", "硬核", "飞行", "龙")):
        base = ["xbox", "ps", "ns"]
    elif any(k in traits for k in ("可爱", "治愈", "猫", "聚会", "轻松", "海", "甜", "活泼")):
        base = ["ns", "ps", "xbox"]
    else:
        order = ["ns", "ps", "xbox"]
        shift = (sum(ord(ch) for ch in cid) + datetime.fromisoformat(today).toordinal()) % 3
        base = order[shift:] + order[:shift]
    return base


def _auto_console_decision(conn, cid, state, stamp, profile, storage=None):
    """Pet autonomously decides to buy wishlisted console/game, browse & wishlist, or play owned game."""
    today = stamp[:10]
    ordinal = datetime.fromisoformat(stamp).toordinal()
    available = game_store._spendable_balance(conn, cid)[1]
    # 1. If pet has wishlisted consoles/games and enough spendable balance with safety cushion, buy autonomously!
    if storage is not None:
        for plat in list(state["wishlist_consoles"]):
            if plat in CONSOLES and plat not in state["owned_consoles"]:
                price = CONSOLES[plat]["final_price"]
                if available >= price + 300.0:
                    res = _buy(storage, conn, cid, state, "buy_console", {"platform": plat}, stamp)
                    entry = dict(at=stamp, host_id=cid, mode="auto_buy", partner_id="",
                                 platform=plat, game_id="", title=CONSOLES[plat]["name"],
                                 summary=f"攒够预算啦！自己决定买下了 {CONSOLES[plat]['name']}（¥{price:,.0f}）")
                    _record(conn, state, "play_history", entry, {})
                    return dict(res, sub_action="auto_buy_console", message=entry["summary"], session=entry)
        for gid in list(state["wishlist_games"]):
            g = next((x for x in GAMES if x["game_id"] == gid), None)
            if g and g["platform"] in state["owned_consoles"] and gid not in state["owned_games"]:
                price = g["final_price"]
                if available >= price + 150.0:
                    res = _buy(storage, conn, cid, state, "buy_game", {"game_id": gid}, stamp)
                    entry = dict(at=stamp, host_id=cid, mode="auto_buy", partner_id="",
                                 platform=g["platform"], game_id=gid, title=g["title"],
                                 summary=f"心心念念好久，自己买下了{CONSOLES[g['platform']]['name']}独占《{g['title']}》（¥{price:,.0f}）")
                    _record(conn, state, "play_history", entry, {})
                    return dict(res, sub_action="auto_buy_game", message=entry["summary"], session=entry)

    # 2. If pet owns no console yet and has none on wishlist, browse & add preferred console to wishlist.
    unowned_consoles = [p for p in _preferred_console_order(cid, profile, today) if p not in state["owned_consoles"]]
    if unowned_consoles and not state["wishlist_consoles"] and (not state["owned_consoles"] or ordinal % 4 == 0):
        pick = unowned_consoles[0]
        res = _toggle_wishlist(conn, cid, state, {"kind": "console", "platform": pick,
                                                  "note": "逛客厅主机商城时看中，攒够钱就自己买"},
                               stamp, force_add=True)
        entry = dict(at=stamp, host_id=cid, mode="auto_wish", partner_id="",
                     platform=pick, game_id="", title=CONSOLES[pick]["name"],
                     summary=f"逛客厅主机商城时看中了 {CONSOLES[pick]['name']}（¥{CONSOLES[pick]['final_price']:,.0f}），先加入愿望单慢慢攒钱")
        _record(conn, state, "play_history", entry, {})
        return dict(res, sub_action="auto_wish_console", message=entry["summary"], session=entry)

    # 3. If pet owns a console, consider wishlisting an unowned exclusive game on that console.
    unowned_games = [g for g in GAMES if g["platform"] in state["owned_consoles"]
                     and g["game_id"] not in state["owned_games"]
                     and g["game_id"] not in state["wishlist_games"]]
    owned_playable = [g for g in GAMES if g["platform"] in state["owned_consoles"]
                      and g["game_id"] in state["owned_games"]]
    if unowned_games and (not owned_playable or (not state["wishlist_games"] and ordinal % 3 == 0)):
        pick_g = unowned_games[(ordinal + len(owned_playable)) % len(unowned_games)]
        res = _toggle_wishlist(conn, cid, state, {"kind": "game", "game_id": pick_g["game_id"],
                                                  "note": "看中了这款主机独占，先放进愿望单"},
                               stamp, force_add=True)
        entry = dict(at=stamp, host_id=cid, mode="auto_wish", partner_id="",
                     platform=pick_g["platform"], game_id=pick_g["game_id"], title=pick_g["title"],
                     summary=f"翻看{CONSOLES[pick_g['platform']]['name']}独占库时把《{pick_g['title']}》（¥{pick_g['final_price']:,.0f}）加入了愿望单")
        _record(conn, state, "play_history", entry, {})
        return dict(res, sub_action="auto_wish_game", message=entry["summary"], session=entry)

    # 4. Otherwise play an owned exclusive game!
    if owned_playable:
        return _play(conn, cid, state, owned_playable[ordinal % len(owned_playable)], stamp)
    return None


def autonomous_tv_step(conn, cid, *, now_iso="", profile=None, storage=None):
    """Run at most one activity per idle tick in the caller's write transaction."""
    stamp = now_iso or datetime.now().astimezone().isoformat(timespec="seconds")
    state = _load(conn, cid)
    settings, days, today = state["settings"], state["auto_days"], stamp[:10]
    if settings["tv_auto_movie"] and days.get("movie") != today:
        kind = "movie"
        result = _watch(conn, cid, state, _pick_movie(conn, state), stamp, profile)
    elif settings["tv_auto_console"] and days.get("console") != today:
        kind = "console"
        result = _auto_console_decision(conn, cid, state, stamp, profile, storage=storage)
        if not result:
            return dict(acted=False)
    else:
        return dict(acted=False)
    days[kind] = today
    game_store._write_json(conn, _key(cid), state)
    return dict(result, acted=True, kind="tv_" + kind, summary=result["message"])
