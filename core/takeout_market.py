"""Local-wallet takeout and reference-only shopping wishes."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from datetime import datetime

from . import daily_life, funds, life_catalog, market_feed, wardrobe

MAX_ORDERS = 30
MAX_WISHLIST = 40
MAX_ACQUIRED = 40
MAX_OWNED = 40


def _key(cid):
    return f"takeout_market:v1:{cid}"


def _read(conn, cid):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (_key(cid),)).fetchone()
    try:
        data = json.loads(row[0]) if row else {}
    except (ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    for name, limit in (("orders", MAX_ORDERS), ("wishlist", MAX_WISHLIST),
                        ("acquired_items", MAX_ACQUIRED), ("owned_items", MAX_OWNED)):
        if not isinstance(data.get(name), list):
            data[name] = []
        data[name] = data[name][-limit:]
    # Migrate any legacy acquired entries out of active wishlist so they never block capacity.
    legacy_acq = [row for row in data["wishlist"] if row.get("status") == "acquired"]
    if legacy_acq:
        data["wishlist"] = [row for row in data["wishlist"] if row.get("status") != "acquired"][-MAX_WISHLIST:]
        seen_ids = {row.get("item_id") for row in data["acquired_items"]}
        for row in legacy_acq:
            if row.get("item_id") not in seen_ids:
                data["acquired_items"].append(row)
        data["acquired_items"] = data["acquired_items"][-MAX_ACQUIRED:]
    return data


def _write(conn, cid, data):
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                 (_key(cid), json.dumps(data, ensure_ascii=False)))


def _balance(conn, cid):
    row = conn.execute("SELECT balance FROM wallets WHERE character_id=?", (cid,)).fetchone()
    return round(float(row[0]), 2) if row else 100.0


def _available(conn, cid, balance=None):
    total = _balance(conn, cid) if balance is None else balance
    return round(max(0.0, total - funds.protected(conn, cid, total)), 2)


def _saving_earmark(data, free_balance):
    """Real earmark for the active market saving wish (never raided by takeout or non-saving spends)."""
    saving = next((row for row in data.get("wishlist", []) if row.get("status") == "saving"), None)
    if not saving:
        return 0.0
    target = round(float(saving.get("ref_price", 0) or 0), 2)
    if target <= 0:
        return 0.0
    return round(min(max(0.0, float(free_balance)), target), 2)


def _spendable_after_wish(conn, cid, data, balance=None):
    free = _available(conn, cid, balance)
    reserved = _saving_earmark(data, free)
    return round(max(0.0, free - reserved), 2), reserved, free


def _stamp(now_iso=""):
    return now_iso or datetime.now().astimezone().isoformat(timespec="seconds")


def list_takeout(engine, cid, now_iso=""):
    shops = life_catalog.nearby_shops(engine, cid, now_iso)
    with engine.storage._connect() as conn:
        data = _read(conn, cid)
        balance = _balance(conn, cid)
        available, saving_reserved, _ = _spendable_after_wish(conn, cid, data, balance)
        today = (now_iso or engine.storage._now())[:10]
    return dict(shops=shops, orders=data["orders"],
                today_orders=[row for row in data["orders"] if row.get("created_at", "")[:10] == today],
                wallet_balance=balance, available_balance=available,
                saving_reserved=saving_reserved)


def order_takeout(engine, cid, shop_id, item_id, *, note="", now_iso=""):
    stamp = _stamp(now_iso)
    shops = life_catalog.nearby_shops(engine, cid, stamp)
    shop, item = life_catalog.find_shop_item(shops, shop_id, item_id)
    total = round(float(item["ref_price"]) + float(item["delivery_fee"]), 2)
    if total <= 0:
        raise ValueError("Invalid reference price")
    order_id = uuid.uuid4().hex
    operation = f"takeout:{cid}:{order_id}"
    with engine.storage._connect(immediate=True) as conn:
        engine.storage._ensure_wallet(conn, cid, stamp)
        data = _read(conn, cid)
        balance = _balance(conn, cid)
        available, saving_reserved, _ = _spendable_after_wish(conn, cid, data, balance)
        if available < total:
            raise ValueError("可用余额不足（已预留保底与储蓄心愿）")
        ok = engine.storage.transact(cid, -total, "takeout", operation,
                                     f"外卖 · {shop['name']} · {item['name']}", at=stamp,
                                     transaction=conn)
        if not ok:
            raise ValueError("余额不足")
        order = dict(order_id=order_id, shop_id=shop_id, shop_name=shop["name"],
                     item_id=item_id, item_name=item["name"], category=item["category"],
                     ref_price=item["ref_price"], delivery_fee=item["delivery_fee"],
                     total_cost=total, fullness=item["fullness"], taste=item["taste"],
                     temp=item.get("temp", "warm"),
                     note=str(note)[:200], created_at=stamp, source_kind=shop["source_kind"])
        data["orders"] = (data["orders"] + [order])[-MAX_ORDERS:]
        _record_daily_meal(conn, cid, order, stamp, operation,
                           health_enabled=bool(getattr(engine, "health_enabled", False)))
        _write(conn, cid, data)
        new_balance = _balance(conn, cid)
        new_available, new_reserved, _ = _spendable_after_wish(conn, cid, data, new_balance)
        result = dict(order=order, wallet_balance=new_balance,
                      available_balance=new_available, saving_reserved=new_reserved)
    if hasattr(engine, "emit_life_emotion"):
        engine.emit_life_emotion(
            cid, "takeout_wish", f"外卖吃了{item['name']}",
            [{"axis": "valence", "dir": "up", "tier": "low"}, {"axis": "energy", "dir": "up", "tier": "low"}],
            memory_note=f"点了{shop['name']}的{item['name']}，吃得暖乎乎的",
            soothing=True, life_tag="takeout_wish",
        )
    return result


def _record_daily_meal(conn, cid, order, stamp, operation_key="", *, health_enabled=False):
    key = daily_life._key(cid)
    state = daily_life._read(conn, cid)
    daily_life._normalize(state, stamp[:10], health_enabled)
    choices = state["choices"]
    choices["meals_today"] = int(choices.get("meals_today", 0) or 0) + 1
    choices["fullness"] = min(100, int(choices.get("fullness", 70) or 0) + int(order.get("fullness", 20)))
    events = state["events"]
    events.append(dict(
        operation_key=operation_key or f"takeout:{cid}:{order['order_id']}",
        source="takeout_market",
        key=order["order_id"],
        day=stamp[:10],
        time=stamp[11:16],
        kind="takeout",
        cost=float(order.get("total_cost", 0.0)),
        joy=0.4,
        text=f"外卖点了{order['item_name']}（{order['shop_name']}）",
        order_id=order["order_id"],
        taste=order.get("taste", ""),
    ))
    state["events"] = events[-100:]
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                 (key, json.dumps(state, ensure_ascii=False)))


def list_market(engine, cid, now_iso=""):
    stamp = _stamp(now_iso)
    with engine.storage._connect() as conn:
        data = _read(conn, cid)
        balance = _balance(conn, cid)
        spendable, saving_reserved, free = _spendable_after_wish(conn, cid, data, balance)
        feed = market_feed.snapshot(conn, cid, now_iso=stamp)
    wishlist = []
    for item in data["wishlist"]:
        target = round(float(item.get("ref_price", 0) or 0), 2)
        item = dict(item)
        item["price_known"] = target > 0
        if target <= 0:
            item["saved_amount"] = 0.0
            item["progress_pct"] = 0
        elif item.get("status") == "saving":
            saved = round(min(free, target), 2)
            item["saved_amount"] = saved
            item["progress_pct"] = min(100, int(saved / target * 100))
        else:
            item["saved_amount"] = round(min(spendable, target), 2)
            item["progress_pct"] = min(100, int(spendable / target * 100))
        wishlist.append(item)
    return dict(wishlist=wishlist, acquired_items=data["acquired_items"],
                owned_items=data["owned_items"], catalog=life_catalog.MARKET_CATALOG,
                fresh_drops=feed["fresh_drops"], discoveries=feed["discoveries"],
                roommate_picks=feed["roommate_picks"], has_roommates=feed["has_roommates"],
                catalog_packs=feed["catalog_packs"], feed_last_refresh_at=feed["feed_last_refresh_at"],
                wallet_balance=balance, available_balance=spendable,
                free_balance=free, saving_reserved=saving_reserved)


def parse_draft(raw_text, *, hint_kind=""):
    return life_catalog.parse_product_text(raw_text, hint_kind=hint_kind)


def _validate_kind(kind):
    if kind not in {"outfit", "item", "food"}:
        raise ValueError("kind must be outfit, item, or food")


def add_wishlist_item(engine, cid, *, name, kind, ref_price, source_label="手动种草",
                      color_material="", prompt_tags="", image_base64="", catalog_id="",
                      feed_item_id="", now_iso=""):
    stamp = _stamp(now_iso)
    if catalog_id:
        catalog = next((entry for entry in life_catalog.MARKET_CATALOG if entry["item_id"] == catalog_id), None)
        if not catalog:
            raise ValueError("未知图鉴商品")
        name, kind = catalog["name"], catalog["kind"]
        ref_price, color_material, prompt_tags = catalog["ref_price"], catalog["color_material"], catalog["prompt_tags"]
    raw_img = base64.b64decode(image_base64, validate=True) if image_base64 else b""
    saved_image = ""
    try:
        with engine.storage._connect(immediate=True) as conn:
            data = _read(conn, cid)
            if feed_item_id:
                existing = next((row for row in data["wishlist"] if row.get("feed_item_id") == feed_item_id), None)
                if existing:
                    return dict(existing)
                found = market_feed.find_feed_item(conn, cid, feed_item_id, now_iso=stamp)
                if not found:
                    raise ValueError("未找到对应的市集货架商品")
                name, kind = found["name"], found["kind"]
                ref_price = found.get("ref_price", 0.0)
                color_material = found.get("color_material", "")
                prompt_tags = found.get("prompt_tags", "")
                if not source_label or source_label == "手动种草":
                    source_label = found.get("source_label") or "市集发现"
            _validate_kind(kind)
            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
                raise ValueError("商品名称无效")
            if isinstance(ref_price, bool) or not isinstance(ref_price, (int, float)) or not 0 <= ref_price <= 1000000:
                raise ValueError("参考价无效")
            if len(data["wishlist"]) >= MAX_WISHLIST:
                raise ValueError("种草清单已满")
            tags = wardrobe.sanitize_outfit_prompt(prompt_tags) if kind == "outfit" else ""
            item_id = uuid.uuid4().hex
            if raw_img:
                saved_image = life_catalog.save_product_image(engine.data_dir, cid, item_id, raw_img)
            item = dict(item_id=item_id, name=name.strip(), kind=kind,
                        ref_price=round(float(ref_price), 2), price_known=float(ref_price) > 0,
                        price_kind="reference",
                        color_material=str(color_material)[:100], prompt_tags=tags,
                        source_label=str(source_label)[:100], status="wishlist",
                        created_at=stamp, image_filename=saved_image)
            if feed_item_id:
                item["feed_item_id"] = str(feed_item_id)[:64]
            data["wishlist"].append(item)
            _write(conn, cid, data)
    except Exception:
        if saved_image:
            try:
                life_catalog.delete_product_images(engine.data_dir, cid, [saved_image])
            except OSError:
                pass
        raise
    return item


def update_wishlist_item(engine, cid, item_id, **fields):
    allowed = {"name", "kind", "ref_price", "color_material", "prompt_tags"}
    if fields.keys() - allowed:
        raise ValueError("Unknown wishlist field")
    with engine.storage._connect(immediate=True) as conn:
        data = _read(conn, cid)
        item = next((row for row in data["wishlist"] if row["item_id"] == item_id), None)
        if not item:
            raise KeyError(item_id)
        if item.get("status") == "acquired" and "ref_price" in fields:
            raise ValueError("已入手项目不可改参考价")
        if "kind" in fields:
            _validate_kind(fields["kind"])
        if "name" in fields and (not isinstance(fields["name"], str) or not fields["name"].strip()):
            raise ValueError("商品名称无效")
        if "ref_price" in fields and (isinstance(fields["ref_price"], bool) or not isinstance(fields["ref_price"], (int, float)) or fields["ref_price"] < 0):
            raise ValueError("参考价无效")
        item.update(fields)
        item["price_kind"] = "reference"
        if item.get("kind") == "outfit":
            item["prompt_tags"] = wardrobe.sanitize_outfit_prompt(item.get("prompt_tags", ""))
        _write(conn, cid, data)
        return dict(item)


def remove_wishlist_item(engine, cid, item_id):
    filename = ""
    with engine.storage._connect(immediate=True) as conn:
        data = _read(conn, cid)
        item = next((row for row in data["wishlist"] if row["item_id"] == item_id), None)
        if item:
            filename = item.get("image_filename", "")
            data["wishlist"].remove(item)
        else:
            acq = next((row for row in data["acquired_items"] if row["item_id"] == item_id), None)
            if not acq:
                raise KeyError(item_id)
            filename = acq.get("image_filename", "")
            data["acquired_items"].remove(acq)
        still_used = bool(filename) and any(
            row.get("image_filename") == filename
            for bucket in ("wishlist", "acquired_items", "owned_items")
            for row in data[bucket]
        )
        _write(conn, cid, data)
    if filename and not still_used:
        try:
            life_catalog.delete_product_images(engine.data_dir, cid, [filename])
        except OSError:
            pass
    return True


def set_saving_wish(engine, cid, item_id, now_iso=""):
    with engine.storage._connect(immediate=True) as conn:
        data = _read(conn, cid)
        item = next((row for row in data["wishlist"] if row["item_id"] == item_id), None)
        if not item:
            if any(row["item_id"] == item_id for row in data["acquired_items"]):
                raise ValueError("项目已入手")
            raise KeyError(item_id)
        if round(float(item.get("ref_price", 0) or 0), 2) <= 0:
            raise ValueError("请先填写大于 0 的参考价再设为攒钱心愿")
        for row in data["wishlist"]:
            if row.get("status") == "saving":
                row["status"] = "wishlist"
        item["status"] = "saving"
        item["saving_since"] = _stamp(now_iso)
        _write(conn, cid, data)
        return dict(item)


def acquire_wishlist_item(engine, cid, item_id, *, now_iso=""):
    stamp = _stamp(now_iso)
    operation = f"market:{cid}:{item_id}"
    with engine.storage._connect(immediate=True) as conn:
        engine.storage._ensure_wallet(conn, cid, stamp)
        data = _read(conn, cid)
        already = next((row for row in data["acquired_items"] if row["item_id"] == item_id), None)
        if already:
            return dict(already)
        item = next((row for row in data["wishlist"] if row["item_id"] == item_id), None)
        if not item:
            raise KeyError(item_id)
        price = round(float(item.get("ref_price", 0) or 0), 2)
        if price <= 0:
            raise ValueError("请先填写大于 0 的参考价再入手")
        balance = _balance(conn, cid)
        spendable, _, free = _spendable_after_wish(conn, cid, data, balance)
        funds_available = free if item.get("status") == "saving" else spendable
        if funds_available < price:
            raise ValueError("攒钱可用余额不足（已保护保底与心愿储蓄）")
        if not engine.storage.transact(cid, -price, "market_purchase", operation,
                                       f"市集 · {item['name']}", at=stamp, transaction=conn):
            raise ValueError("余额不足")
        if item["kind"] == "outfit":
            wardrobe_id = "market_" + re.sub(r"[^a-zA-Z0-9_-]", "_", item_id)[:48]
            clean_prompt = wardrobe.sanitize_outfit_prompt(item.get("prompt_tags") or "") or "casual clothing, simple daily outfit"
            custom = dict(name=item["name"], category="casual", prompt_en=clean_prompt)
            wardrobe.acquire_wardrobe_item(conn, cid, wardrobe_id, "outfit", custom)
            item["wardrobe_item_id"] = wardrobe_id
        elif item["kind"] == "item":
            owned = dict(item)
            owned["acquired_at"] = stamp
            data["owned_items"] = (data["owned_items"] + [owned])[-MAX_OWNED:]
        else:
            order = dict(order_id=uuid.uuid4().hex, shop_id="market_custom", shop_name="市集餐饮参考",
                         item_id=item_id, item_name=item["name"], total_cost=price,
                         fullness=25, taste="新鲜",
                         created_at=stamp, source_kind="wishlist")
            data["orders"] = (data["orders"] + [order])[-MAX_ORDERS:]
            _record_daily_meal(conn, cid, order, stamp, operation,
                               health_enabled=bool(getattr(engine, "health_enabled", False)))
        item["status"] = "acquired"
        item["acquired_at"] = stamp
        data["wishlist"].remove(item)
        data["acquired_items"] = (data["acquired_items"] + [item])[-MAX_ACQUIRED:]
        _write(conn, cid, data)
        if market_feed._profile_count(conn) > 1:
            market_feed.share_acquisition(
                conn, cid, item, event_id=f"acq:{cid}:{item['item_id']}", now_iso=stamp,
            )
        acquired = dict(item)
    if hasattr(engine, "emit_life_emotion"):
        ltag = "wardrobe" if acquired.get("kind") == "outfit" else "takeout_wish"
        engine.emit_life_emotion(
            cid, ltag, f"心愿达成入手{acquired['name']}",
            [{"axis": "valence", "dir": "up", "tier": "mid"}],
            memory_note=f"攒够预算入手了心仪的「{acquired['name']}」",
            life_tag=ltag,
        )
    return acquired


def refresh_market_feed(engine, cid, *, now_iso=""):
    stamp = _stamp(now_iso)
    with engine.storage._connect(immediate=True) as conn:
        return market_feed.refresh_all(conn, cid, now_iso=stamp)


def import_catalog_pack(engine, cid, pack_json, *, now_iso=""):
    stamp = _stamp(now_iso)
    with engine.storage._connect(immediate=True) as conn:
        return market_feed.import_pack(conn, pack_json, now_iso=stamp)


def remove_catalog_pack(engine, cid, pack_id):
    with engine.storage._connect(immediate=True) as conn:
        return market_feed.remove_pack(conn, pack_id)


def share_acquired_item(engine, cid, item_id, *, banter="", now_iso=""):
    stamp = _stamp(now_iso)
    with engine.storage._connect(immediate=True) as conn:
        data = _read(conn, cid)
        item = next((row for row in data["acquired_items"] if row["item_id"] == item_id), None)
        if not item:
            raise KeyError(item_id)
        return market_feed.share_acquisition(
            conn, cid, item, banter=banter,
            event_id=f"share:{cid}:{item_id}", now_iso=stamp,
        )


def image_allowed(conn, cid, filename):
    data = _read(conn, cid)
    for bucket in ("wishlist", "acquired_items", "owned_items"):
        if any(row.get("image_filename") == filename for row in data[bucket]):
            return True
    return False


def auto_takeout_pick(engine, cid, now_iso=""):
    """Budget-safe autonomous takeout pick (strictly respects protected savings, wish earmark + 30 yuan buffer)."""
    stamp = _stamp(now_iso)
    shops = life_catalog.nearby_shops(engine, cid, stamp)
    with engine.storage._connect() as conn:
        data = _read(conn, cid)
        balance = _balance(conn, cid)
        available, _, _ = _spendable_after_wish(conn, cid, data, balance)
    recent_ids = {row.get("item_id") for row in data["orders"][-5:]}
    candidates = []
    for shop in shops:
        for item in shop.get("items", []):
            total = round(float(item["ref_price"]) + float(item["delivery_fee"]), 2)
            if total > 0 and available >= total + 30.0:
                candidates.append((shop, item))
    if not candidates:
        return dict(acted=False, reason="钱包预算偏紧，暂不自主点外卖")
    fresh = [pair for pair in candidates if pair[1]["item_id"] not in recent_ids]
    pool = fresh or candidates
    seed = int(hashlib.sha256(f"{cid}:{stamp[:13]}:takeout".encode("utf-8")).hexdigest()[:8], 16)
    shop, item = pool[seed % len(pool)]
    res = order_takeout(engine, cid, shop["shop_id"], item["item_id"], note="空闲自主加餐", now_iso=stamp)
    return dict(acted=True, kind="takeout", order=res["order"], available_balance=res["available_balance"])


def auto_market_browse(engine, cid, now_iso=""):
    """Autonomous browsing: refreshes shelf feed & ONLY adds a reference wish (never spends money)."""
    stamp = _stamp(now_iso)
    try:
        month = int(stamp[5:7])
    except (ValueError, TypeError):
        month = 1
    season = "spring" if month in (3, 4, 5) else "summer" if month in (6, 7, 8) else "autumn" if month in (9, 10, 11) else "winter"
    with engine.storage._connect(immediate=True) as conn:
        feed_res = market_feed.refresh_all(conn, cid, now_iso=stamp)
        data = _read(conn, cid)
    if len(data["wishlist"]) >= MAX_WISHLIST:
        return dict(acted=False, reason="种草清单已满", feed=feed_res)
    existing_names = (
        {row.get("name") for row in data["wishlist"]}
        | {row.get("name") for row in data["acquired_items"]}
        | {row.get("name") for row in data["owned_items"]}
    )
    candidates = [entry for entry in life_catalog.MARKET_CATALOG
                  if entry["name"] not in existing_names and entry["season"] in (season, "all")]
    if not candidates:
        candidates = [entry for entry in life_catalog.MARKET_CATALOG if entry["name"] not in existing_names]
    if not candidates:
        return dict(acted=False, reason="图鉴商品已全部种草过", feed=feed_res)
    seed = int(hashlib.sha256(f"{cid}:{stamp[:13]}:market".encode("utf-8")).hexdigest()[:8], 16)
    chosen = candidates[seed % len(candidates)]
    added = add_wishlist_item(
        engine, cid,
        name=chosen["name"], kind=chosen["kind"], ref_price=chosen["ref_price"],
        source_label="空闲逛街种草", catalog_id=chosen["item_id"], now_iso=stamp,
    )
    return dict(acted=True, kind="market", item=added, feed=feed_res)


def prompt_summary(engine, cid, today=""):
    day = today or engine.storage._now()[:10]
    with engine.storage._connect() as conn:
        data = _read(conn, cid)
    recent = [row for row in data["orders"] if row.get("created_at", "")[:10] <= day][-3:]
    tastes = []
    for row in recent:
        taste = row.get("taste")
        if taste and taste not in tastes:
            tastes.append(taste)
    wishlist = [row for row in data["wishlist"] if row.get("status") in {"wishlist", "saving"}][-3:]
    acquired = data["acquired_items"][-2:]
    lines = []
    if recent:
        lines.append("近期饮食：" + "、".join(f"{row['item_name']}({row['shop_name']})" for row in recent))
    if tastes:
        lines.append("口味线索：" + "、".join(tastes))
    if wishlist:
        lines.append("市集心愿：" + "、".join(row["name"] + ("（攒钱中）" if row.get("status") == "saving" else "") for row in wishlist))
    if acquired:
        lines.append("最近入手：" + "、".join(row["name"] for row in acquired))
    return "\n".join(lines[:4])[:260]


def clear_all_db(conn, cid):
    conn.execute("DELETE FROM meta WHERE key=?", (_key(cid),))
    market_feed.clear_character_db(conn, cid)


def clear_all_files(data_dir, cid):
    life_catalog.delete_product_images(data_dir, cid)


def clear_all(engine, cid):
    with engine.storage._connect(immediate=True) as conn:
        clear_all_db(conn, cid)
    clear_all_files(engine.data_dir, cid)
    return True
