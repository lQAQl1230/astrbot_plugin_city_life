"""Private Owner StarPost Listening Board (星邮树洞留言板).

100% local & private to the owner: the owner writes thoughts, moods, wishes, or shares
four-panel comics, and their companions act as dedicated, warm, in-character listeners.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

_BOARD_LOCK = threading.RLock()

LISTENER_META: dict[str, dict[str, str]] = {
    "hajimi": {
        "name": "哈基米",
        "persona": "活泼元气、爱贴贴、真诚热烈、会第一时间给主人打气抱抱的蓝紫猫耳少女",
        "default_sticker": "🤗 抱抱",
    },
    "dafeiyu": {
        "name": "澜",
        "persona": "温柔淡定、理性实在、偶尔带点小幽默但永远稳稳兜底的蓝发细框眼镜少女",
        "default_sticker": "🍵 倒杯热茶",
    },
    "gpt": {
        "name": "龙娘",
        "persona": "优雅聪明、嘴上有点傲娇但心里最护短、认真倾听主人每句话的白紫龙角少女",
        "default_sticker": "✨ 听见啦",
    },
    "mang": {
        "name": "芒",
        "persona": "安静细腻、暖橙长发、像午后暖光一样温柔接住主人所有情绪的文艺少女",
        "default_sticker": "❤️ 陪着你",
    },
}

MOOD_TAGS = ("碎碎念", "有点累", "开心事", "小心愿", "漫画留念", "悄悄话")
STICKERS = ("🤗 抱抱", "❤️ 陪着你", "✨ 听见啦", "🍵 倒杯热茶", "😂 笑死")


def _board_path(engine) -> Path:
    return Path(engine.data_dir) / "starpost_board.json"


def _load_posts(engine) -> list[dict[str, Any]]:
    p = _board_path(engine)
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError("星邮留言板存档 JSON 损坏，已中止写入以保护原文件") from exc
    if not isinstance(raw, list):
        raise RuntimeError("星邮留言板存档格式异常")
    return raw


def _save_posts(engine, rows: list[dict[str, Any]]) -> None:
    p = _board_path(engine)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(rows[-200:], ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def list_posts(engine, *, mood_tag: str = "", pinned_only: bool = False, limit: int = 50) -> list[dict[str, Any]]:
    with _BOARD_LOCK:
        rows = _load_posts(engine)
    items = list(reversed(rows))
    if mood_tag and mood_tag != "全部":
        items = [r for r in items if r.get("mood_tag") == mood_tag]
    if pinned_only:
        items = [r for r in items if r.get("pinned")]
    items.sort(key=lambda r: (not bool(r.get("pinned")), ""), reverse=False)
    return items[:max(1, min(100, int(limit)))]


def _validate_date(raw: str) -> str:
    val = str(raw or "").strip()[:10]
    if not val:
        return ""
    datetime.strptime(val, "%Y-%m-%d")
    return val


def _is_sealed(post: dict[str, Any], today_str: str) -> bool:
    unlock = str(post.get("unlock_date") or "").strip()[:10]
    if not unlock or post.get("unsealed"):
        return False
    return today_str < unlock


def _serialize_post(post: dict[str, Any], today_str: str) -> dict[str, Any]:
    out = dict(post)
    sealed = _is_sealed(post, today_str)
    out["is_sealed"] = sealed
    if sealed:
        # Never spoil future capsule letter content before unlock_date!
        out["content_hidden"] = True
        out["content"] = ""
    else:
        out["content_hidden"] = False
    return out


def list_board(engine, *, mood_tag: str = "", pinned_only: bool = False, limit: int = 50) -> dict[str, Any]:
    today = engine._career_now(None).date().isoformat()
    raw_items = list_posts(engine, mood_tag=mood_tag, pinned_only=pinned_only, limit=limit)
    posts = [_serialize_post(p, today) for p in raw_items]
    due_capsules = sum(
        1 for p in raw_items
        if p.get("unlock_date") and not p.get("unsealed") and today >= str(p.get("unlock_date"))[:10]
    )
    return {
        "posts": posts,
        "today": today,
        "due_capsules": due_capsules,
        "mood_tags": list(MOOD_TAGS),
        "listeners": [
            {"character_id": cid, "name": meta["name"], "default_sticker": meta["default_sticker"]}
            for cid, meta in LISTENER_META.items()
        ],
    }


def create_post(
    engine,
    *,
    content: str,
    mood_tag: str = "碎碎念",
    lamp_mode: bool = False,
    allow_idle_check: bool = True,
    unlock_date: str = "",
    unlock_listener: str = "",
    comic_ref: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Owner-only note: companions can browse & leave a single short sentence when idle (unless quiet-only)."""
    text = str(content or "").strip()
    if not text and not comic_ref:
        raise ValueError("写点什么再封口投递吧")
    if len(text) > 1500:
        raise ValueError("单条树洞便签最多 1500 字")
    tag = str(mood_tag or "碎碎念").strip()
    if tag not in MOOD_TAGS:
        tag = "碎碎念"
    unlock = _validate_date(unlock_date)
    today = engine._career_now(None).date().isoformat()
    if unlock and unlock <= today:
        raise ValueError("未来信件的拆封日期须晚于今天")
    ul = str(unlock_listener or "").strip()
    if ul and ul not in LISTENER_META:
        ul = ""

    clean_comic: dict[str, str] | None = None
    if isinstance(comic_ref, dict) and comic_ref.get("comic_id") and comic_ref.get("character_id"):
        clean_comic = {
            "character_id": str(comic_ref["character_id"])[:32],
            "comic_id": str(comic_ref["comic_id"])[:64],
            "title": str(comic_ref.get("title") or "四格回忆漫画")[:40],
            "file": str(comic_ref.get("file") or "")[:96],
        }
        if not text:
            text = f"贴了一篇四格回忆漫画《{clean_comic['title']}》~"

    now_iso = datetime.now().isoformat(timespec="seconds")
    is_lamp = bool(lamp_mode or tag in ("有点累", "悄悄话"))
    allow_idle = bool(allow_idle_check) and tag != "悄悄话"
    status_note = (
        "已收到，伙伴空闲时会来看看"
        if allow_idle
        else ("已收到，今晚为你留灯（不打扰）" if is_lamp else "已收到，只留给自己")
    )
    post: dict[str, Any] = {
        "post_id": f"sp_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}",
        "content": text,
        "mood_tag": tag,
        "lamp_mode": is_lamp,
        "allow_idle_check": allow_idle,
        "status_note": status_note,
        "unlock_date": unlock,
        "unlock_listener": ul,
        "unsealed": False,
        "pinned": False,
        "saved_to_memory": False,
        "comic_ref": clean_comic,
        "replies": [],
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    with _BOARD_LOCK:
        rows = _load_posts(engine)
        rows.append(post)
        _save_posts(engine, rows)
    return _serialize_post(post, today)


def _find_post(rows: list[dict[str, Any]], post_id: str) -> dict[str, Any]:
    pid = str(post_id or "").strip()
    for row in rows:
        if row.get("post_id") == pid:
            return row
    raise ValueError("未找到这条星邮便签")


def toggle_pin(engine, post_id: str) -> dict[str, Any]:
    today = engine._career_now(None).date().isoformat()
    with _BOARD_LOCK:
        rows = _load_posts(engine)
        post = _find_post(rows, post_id)
        post["pinned"] = not bool(post.get("pinned"))
        post["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _save_posts(engine, rows)
    return _serialize_post(post, today)


def unseal_capsule(engine, post_id: str) -> dict[str, Any]:
    today = engine._career_now(None).date().isoformat()
    with _BOARD_LOCK:
        rows = _load_posts(engine)
        post = _find_post(rows, post_id)
        unlock = str(post.get("unlock_date") or "").strip()[:10]
        if unlock and today < unlock:
            raise ValueError(f"这封未来信件要到 {unlock} 才能拆封哦")
        post["unsealed"] = True
        post["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _save_posts(engine, rows)
    return _serialize_post(post, today)


def delete_post(engine, post_id: str) -> bool:
    pid = str(post_id or "").strip()
    with _BOARD_LOCK:
        rows = _load_posts(engine)
        kept = [r for r in rows if r.get("post_id") != pid]
        if len(kept) == len(rows):
            return False
        _save_posts(engine, kept)
    return True


def add_owner_followup(engine, post_id: str, text: str) -> dict[str, Any]:
    clean = str(text or "").strip()
    if not clean:
        raise ValueError("补充内容不能为空")
    today = engine._career_now(None).date().isoformat()
    with _BOARD_LOCK:
        rows = _load_posts(engine)
        post = _find_post(rows, post_id)
        if _is_sealed(post, today):
            raise ValueError("火漆封存中的未来信件暂不可追加")
        post.setdefault("replies", []).append({
            "reply_id": uuid.uuid4().hex[:10],
            "speaker": "owner",
            "speaker_name": "我",
            "text": clean[:600],
            "sticker": "",
            "at": datetime.now().isoformat(timespec="seconds"),
        })
        post["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _save_posts(engine, rows)
    return _serialize_post(post, today)


def save_post_to_memory(engine, post_id: str, character_id: str) -> dict[str, Any]:
    """Explicit owner opt-in: ONLY writes to local companion memory when owner clicks '请她记进心里'."""
    cid = str(character_id or "").strip()
    if cid not in LISTENER_META:
        raise ValueError("未知伙伴标识")
    today = engine._career_now(None).date().isoformat()
    with _BOARD_LOCK:
        rows = _load_posts(engine)
        post = _find_post(rows, post_id)
        if _is_sealed(post, today):
            raise ValueError("未到拆封日期的未来信件不会写入记忆")
        snippet = str(post.get("content") or "")[:90]
        engine.memory.record_long_term_memory(
            character_id=cid,
            category="relation",
            event_type="owner_interaction",
            summary=f"主人在星邮树洞里和我分享了心事：「{snippet}」",
            poi_id="",
            dedup_key=f"starpost_mem:{post['post_id']}:{cid}",
        )
        first_save = not post.get("saved_to_memory")
        post["saved_to_memory"] = True
        post["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _save_posts(engine, rows)
    # Reserve under the board lock above. Never replay an uncertain delivery.
    if first_save:
        try:
            view = getattr(engine, "_local_peer_views", {}).get(cid, engine)
            state = view.storage.get_setting("digital:v1:" + cid, {})
            if (getattr(view, "social_cid", "") in ("", cid)
                    and state.get("digital_echo", True) is True):
                note = "在星邮树洞收到主人分享的心事，认真记在了心里。"
                engine.emit_life_emotion(cid, "starpost", note,
                    [{"axis": "valence", "dir": "up", "tier": "low"}],
                    memory_note=note, life_tag="starpost")
        except Exception:
            pass
    return _serialize_post(post, today)


def _fallback_listener_reply(cid: str, content: str, mood_tag: str, comic_ref: dict[str, Any] | None, prior_reply: dict[str, Any] | None) -> str:
    quote = str(content or "").strip().replace("\n", " ")[:18]
    if comic_ref:
        title = comic_ref.get("title") or "这组四格"
        if prior_reply:
            return {
                "hajimi": f"我接着看了一遍《{title}》，那个小表情越看越好笑，已经偷偷收藏啦！",
                "dafeiyu": f"画风挺干净的，不过《{title}》里那句台词吐槽太真实了。",
                "gpt": f"哼，也就比平时可爱那么一点点吧——《{title}》我收进相框了。",
                "mang": f"翻完《{title}》嘴角一直弯着，把这样的小日子画下来真好。",
            }.get(cid, f"《{title}》画得好有意思，我收下这份回忆啦。")
        return {
            "hajimi": f"哇《{title}》贴上来啦！第一眼就被那格的表情戳中笑点~",
            "dafeiyu": f"《{title}》这四格节奏挺稳的，画面里的小细节很生活化。",
            "gpt": f"《{title}》的构图倒是挺讲究，这回算你画得很有灵气。",
            "mang": f"《{title}》暖暖的，像把今天的一小块阳光夹进了手账本里。",
        }.get(cid, f"收到《{title}》啦，真好看。")

    if mood_tag == "有点累":
        return {
            "hajimi": f"看到你写「{quote}」就想先冲过去抱一下！今晚先别硬撑了，窝着发会儿呆吧。",
            "dafeiyu": f"「{quote}」这事确实磨人。先喝口温水，剩下的明天再说，我蹲旁边陪你。",
            "gpt": f"连「{quote}」都扛着不说，真拿你没办法……这会儿先歇着，桌子我替你守着。",
            "mang": f"读到「{quote}」的时候心里软了一下。什么都不用急着想通，今晚留盏灯慢慢缓口气。",
        }.get(cid, f"看到「{quote}」了，先歇一会儿，我陪着你。")

    return {
        "hajimi": f"「{quote}」我都认真读完啦！以后不管大事小事都往这儿丢，我随时来接住~",
        "dafeiyu": f"「{quote}」记下来了。你念叨一句，我就听一句，不催你也不说教。",
        "gpt": f"关于「{quote}」，我认真看完了——你随时写，我随时在这儿留着位置听。",
        "mang": f"把「{quote}」轻手轻脚收进信箱里啦，很开心你愿意跟我说起这些。",
    }.get(cid, f"「{quote}」我都认真听见了。")


async def invite_listener_reply(
    engine,
    post_id: str,
    character_id: str,
    *,
    llm_fn: Any = None,
) -> dict[str, Any]:
    """Invite one specific companion to listen & reply (max 2 companion replies per post; never chorus-repeats)."""
    cid = str(character_id or "").strip()
    if cid not in LISTENER_META:
        raise ValueError("未知伙伴标识")
    today = engine._career_now(None).date().isoformat()
    with _BOARD_LOCK:
        rows = _load_posts(engine)
        post = _find_post(rows, post_id)
        if _is_sealed(post, today):
            raise ValueError("这封未来信件还没到拆封日期，到点再请伙伴一起读吧")
        pet_replies = [r for r in (post.get("replies") or []) if r.get("speaker") != "owner"]
        if any(r.get("speaker") == cid for r in pet_replies):
            raise ValueError(f"{LISTENER_META[cid]['name']} 已经回复过这条便签啦")
        if len(pet_replies) >= 2:
            raise ValueError("每条树洞最多邀请 2 位伙伴回应，留一点安静空间吧")
        content = str(post.get("content") or "")
        mood_tag = str(post.get("mood_tag") or "碎碎念")
        comic_ref = post.get("comic_ref")
        prior = pet_replies[-1] if pet_replies else None

    meta = LISTENER_META[cid]
    reply_text = ""
    if callable(llm_fn):
        prior_hint = ""
        if prior:
            prior_hint = f"\n刚才另一位伙伴「{prior.get('speaker_name')}」已经回复了：「{prior.get('text')}」。请你自然接住或从另一个角度回应，绝不要重复她的话。"
        comic_hint = f"\n主人还附上了四格回忆漫画《{comic_ref.get('title')}》。" if isinstance(comic_ref, dict) else ""
        prompt = (
            f"你是「{meta['name']}」（人设：{meta['persona']}）。\n"
            f"这是主人只写给自己的私密「星邮树洞留言板」，她主动点了你的名字，希望你做她的专属听众。\n"
            f"情绪标签：{mood_tag}{comic_hint}\n"
            f"主人写下的原话：\n「{content[:500]}」{prior_hint}\n\n"
            "回复硬规则：\n"
            "1. 严禁客服腔和空泛套话（绝对禁止说“我理解你的感受”“加油会好起来的”“你已经很棒了”这类模板句）。\n"
            "2. 必须自然提到或呼应主人原话里的某一个具体细节，让她真切感到你认真读完了。\n"
            "3. **只回短短的一句话**（20–55 个汉字以内），像贴在留言板下的一张小纸条，绝不追问、不开启多轮聊天（想深聊主人会去 QQ 找你）。不要输出任何前缀或引号包裹。"
        )
        try:
            if inspect.iscoroutinefunction(llm_fn):
                raw = await asyncio.wait_for(llm_fn(prompt), timeout=22)
            else:
                res = await asyncio.wait_for(asyncio.to_thread(llm_fn, prompt), timeout=22)
                raw = await res if inspect.isawaitable(res) else res
            if isinstance(raw, str) and raw.strip():
                cleaned = raw.strip().strip("「」\"' ").splitlines()[0].strip()
                if cleaned:
                    reply_text = cleaned[:80]
        except Exception:
            reply_text = ""

    if not reply_text:
        reply_text = _fallback_listener_reply(cid, content, mood_tag, comic_ref, prior)

    reply_entry = {
        "reply_id": uuid.uuid4().hex[:10],
        "speaker": cid,
        "speaker_name": meta["name"],
        "text": reply_text,
        "sticker": meta["default_sticker"],
        "at": datetime.now().isoformat(timespec="seconds"),
    }
    with _BOARD_LOCK:
        rows = _load_posts(engine)
        post = _find_post(rows, post_id)
        pet_replies = [r for r in (post.get("replies") or []) if r.get("speaker") != "owner"]
        if any(r.get("speaker") == cid for r in pet_replies) or len(pet_replies) >= 2:
            return _serialize_post(post, today)
        post.setdefault("replies", []).append(reply_entry)
        post["status_note"] = f"{meta['name']} 认真读完并回信了"
        post["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _save_posts(engine, rows)
    return _serialize_post(post, today)


async def idle_check_owner_posts(engine, character_id: str, *, llm_fn: Any = None) -> dict[str, Any] | None:
    """When a companion is awake & idle, silently glance at owner's StarPost notes and leave ONE short line (max 1/day)."""
    cid = str(character_id or "").strip()
    if cid not in LISTENER_META:
        return None
    today = engine._career_now(None).date().isoformat()
    # Daily autonomous check cap: 1 reply per companion per day so it stays natural & gentle
    cap_key = f"starpost_idle_checked:{cid}"
    if engine.storage.get_setting(cap_key, "") == today:
        return None

    target_post_id = ""
    with _BOARD_LOCK:
        rows = _load_posts(engine)
        for post in reversed(rows[-15:]):
            if not post.get("allow_idle_check", True):
                continue
            if _is_sealed(post, today):
                continue
            pet_replies = [r for r in (post.get("replies") or []) if r.get("speaker") != "owner"]
            if len(pet_replies) >= 2 or any(r.get("speaker") == cid for r in pet_replies):
                continue
            target_post_id = str(post.get("post_id") or "")
            break

    if not target_post_id:
        return None
    updated = await invite_listener_reply(engine, target_post_id, cid, llm_fn=llm_fn)
    engine.storage.set_setting(cap_key, today)
    return updated
