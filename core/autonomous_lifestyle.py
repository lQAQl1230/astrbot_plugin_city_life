"""One daily discretionary purchase, in the caller's write transaction."""
import hashlib
import json

from .home_lifestyle import place_furniture, suggest_furniture_wish, list_home_furniture
from .wardrobe import list_wardrobe, acquire_wardrobe_item, OUTFIT_CATALOG


def draw(key, size):
    return int(hashlib.sha256(key.encode()).hexdigest()[:12], 16) % size


def habit(conn, cid, peer, label, day):
    if not peer or cid == peer:
        return False
    key = "habit:" + json.dumps([cid, peer, label], ensure_ascii=False)
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    dates = json.loads(row[0]) if row else []
    if day in dates or len(dates) >= 3:
        return False
    dates.append(day)
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)", (key, json.dumps(dates)))
    return len(dates) == 3


def shopping(conn, storage, home, cid, now, persona, shop, peer="", roll=draw):
    day = now.date().isoformat()
    key = f"lifestyle:{day}:{cid}"
    if conn.execute("SELECT 1 FROM ledger_entries WHERE operation_key=?", (key,)).fetchone():
        return
    wallet = conn.execute("SELECT balance FROM wallets WHERE character_id=?", (cid,)).fetchone()
    if not wallet or wallet[0] <= 30:
        return
    from .funds import protected
    floor = protected(conn,cid,wallet[0])
    if wallet[0] <= floor:
        return
    funds = wallet[0] - floor + 30
    if shop and shop.get("starred") and roll(key + ":gift", 4) == 0:
        cost, tag = 12, "shop"
        note = f"从熟客店{shop['name']}给{peer or '主人'}带了一袋曲奇，放在客厅"
        def acquire():
            home._add(conn, "手作曲奇", category="snack", scope="public", zone_id="living_room", note=note)
    else:
        if not persona or roll(key, 5) != 0:
            return
        owned = {v["item_id"] for v in list_wardrobe(conn, cid, day)["outfits"]}
        candidates = [v for v in OUTFIT_CATALOG if v["item_id"] not in owned and
                      v["price"] + 30 < funds and any(t in persona for t in v["style_tags"])]
        if floor > 30:
            candidates = []  # 衣服统一由三项心愿决定，保留自由余额购买家具。
        furniture = suggest_furniture_wish(conn, cid, persona, funds)
        if furniture and any(t in persona for t in furniture["style_tags"]) and furniture["price"] + 30 < funds:
            candidates.append(furniture)
        if not candidates:
            return
        item = candidates[roll(key + ":pick", len(candidates))]
        cost = item["price"]
        tag = "home_ritual" if "zone_id" in item else "wardrobe"
        note = ("给小屋添置了" if tag == "home_ritual" else "给衣柜添了") + item["name"]
        def acquire():
            if tag == "home_ritual":
                place_furniture(conn, item["item_id"], item["zone_id"], cid, acquired_by=cid)
            else:
                acquire_wardrobe_item(conn, cid, item["item_id"])
    if cost <= 0 or funds <= cost + 30:
        return
    acquire()
    storage._post_wallet_entry(conn, cid, -cost, tag, key, now.isoformat(), note)
    return tag, note


def advance(engine, cid, now):
    from .home_service import HomeService
    from .shop_registry import list_character_shops
    day = now.date().isoformat()
    plan, block, _ = engine.get_current_block(cid, now)
    if not plan or not block or block.status == "cancelled":
        return
    profile = engine.storage.load_profile(cid)
    persona = getattr(profile, "persona_summary", "") or ""
    members = {m.character_id: m.display_name for m in engine.storage.list_profiles()}
    members.setdefault(cid, cid)
    city = engine.city_map_for_date(day)
    home = block.poi_id == "home" or any(p.poi_id == block.poi_id and p.category == "home" for p in city.pois)
    from .transit import compute_transit_state
    if compute_transit_state(plan.blocks, city, engine.character_modes(cid), now):
        return
    peers = []
    activities = {}
    if block.meetup_id:
        meet = engine.storage.load_meetup(block.meetup_id)
        if meet and meet.status != "cancelled" and cid in meet.participants:
            for pid in sorted((set(meet.participants) & members.keys()) - {cid}):
                _, other, _ = engine.get_current_block(pid, now)
                if (other and other.status != "cancelled" and other.meetup_id == block.meetup_id
                        and other.poi_id == block.poi_id):
                    peers.append(pid)
                    activities[pid] = other.activity
    events = []
    service = HomeService(engine)
    with engine.storage._connect(immediate=True) as conn:
        shop = next((s for s in list_character_shops(conn,cid) if s["shop_id"] == block.poi_id), None)
        if 10 <= now.hour < 22:
            buy = shopping(conn, engine.storage, service, cid, now, persona, shop,
                           members[peers[0]] if peers else "")
            if buy:
                events.append((cid, *buy, False))
        label = shop["name"] if shop and shop["starred"] else ""
        if home and 18 <= now.hour < 23:
            items = [v for v in list_home_furniture(conn, [cid]) if v["placed"]]
            options = {"projector":"电影夜", "oven":"一起烤曲奇", "record_player":"听黑胶", "casserole":"喝热汤"}
            for v in items:
                if v["item_id"] in options and any(x in block.activity for x in {
                    "projector":("投影","电影"), "oven":("烤","烘焙"), "record_player":("黑胶","唱片"), "casserole":("热汤","砂锅")
                }[v["item_id"]]):
                    label = options[v["item_id"]]
                    break
            k = f"care:{cid}:{day}"
            if items and not conn.execute("SELECT 1 FROM meta WHERE key=?", (k,)).fetchone():
                text = label or "擦了擦" + items[draw(k,len(items))]["name"]
                conn.execute("INSERT INTO meta(key,value) VALUES (?,?)", (k, json.dumps(text)))
                events.append((cid, "home_ritual", text, bool(label)))
        if label:
            for peer in peers:
                if home:
                    terms = {"电影夜":("投影","电影"), "一起烤曲奇":("烤","烘焙"),
                             "听黑胶":("黑胶","唱片"), "喝热汤":("热汤","砂锅")}[label]
                    if not any(term in activities[peer] for term in terms):
                        continue
                # Each participant ticks its own engine and owns its delivery endpoint.
                if habit(conn, cid, peer, label, day):
                    events.append((cid, "home_ritual", f"和{members[peer]}的共同习惯：{label}", False))
    for who,tag,text,soothe in events:
        engine._push_emotion_life_event(who,tag,text,[],memory_note=text,soothing=soothe)

