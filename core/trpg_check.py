"""Generic hidden trait and mastery checks for everyday city-life events (v2.3.0)."""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Mapping

try:
    from astrbot.api import logger
except ImportError:  # pragma: no cover - standalone tests
    class _NullLogger:
        def __getattr__(self, _name: str):
            return lambda *args, **kwargs: None

    logger = _NullLogger()


TRAITS: dict[str, tuple[str, tuple[str, ...]]] = {
    "careless": ("大大咧咧", ("大大咧咧", "粗心", "随性", "马虎")),
    "disciplined": ("自律", ("自律", "守时", "规律")),
    "meticulous": ("细心", ("细心", "仔细", "谨慎", "琢磨")),
    "social": ("社牛", ("社牛", "外向", "健谈", "热情", "元气")),
    "shy": ("社恐", ("社恐", "害羞", "内向", "安静")),
    "night_owl": ("夜猫子", ("夜猫子", "熬夜", "晚睡")),
    "curious": ("好奇探索", ("好奇", "探索", "爱逛")),
}
MASTERY_TAGS = {
    "commute": ("commute_pro", "通勤老手"),
    "rain": ("rain_pro", "雨天老司机"),
    "food": ("food_pro", "探店行家"),
    "work": ("work_pro", "职场熟手"),
    "craft": ("craft_pro", "专注达人"),
    "budget": ("budget_pro", "省钱能手"),
    "social": ("social_pro", "熟客达人"),
    "explore": ("explore_pro", "街巷向导"),
}
TRAIT_EFFECTS: dict[str, dict[str, int]] = {
    "careless": {"food": -8, "rain": -5, "commute": -3, "craft": -5},
    "disciplined": {"work": 8, "commute": 6, "morning": 7},
    "meticulous": {"rain": 8, "craft": 8, "budget": 4, "work": 4},
    "social": {"social": 9, "food": 4},
    "shy": {"social": -8, "craft": 4},
    "night_owl": {"morning": -9, "work": -3},
    "curious": {"explore": 8, "food": 4},
}


@dataclass
class CheckOutcome:
    tier: str
    domain: str
    causal_text: str
    cost_delta: float = 0.0
    emotion_deltas: list[dict[str, str]] = field(default_factory=list)
    sick_trigger: bool = False
    lost_item: str | None = None
    replan_hint: str | None = None
    unlocked_mastery: str | None = None
    roll: int = 0
    modifier: int = 0

    def to_public_dict(self) -> dict[str, Any]:
        """Public summary without exposing raw probability or roll numbers."""
        return {
            "tier": self.tier,
            "domain": self.domain,
            "causal_text": self.causal_text,
            "cost_delta": round(float(self.cost_delta), 2),
            "sick_trigger": bool(self.sick_trigger),
            "lost_item": self.lost_item,
            "replan_hint": self.replan_hint,
            "unlocked_mastery": self.unlocked_mastery,
        }


@dataclass
class DomainProgress:
    successes: int = 0
    consecutive_failures: int = 0
    lessons: int = 0
    mastery_unlocked: bool = False


@dataclass
class CharacterProgress:
    domains: dict[str, DomainProgress] = field(default_factory=dict)
    last_crit_failure_date: str = ""
    global_consecutive_failures: int = 0
    recent_stories: list[dict[str, Any]] = field(default_factory=list)
    settled_keys: list[str] = field(default_factory=list)


def default_traits_for(character_id: str, persona_text: str = "") -> list[str]:
    """Infer 2–3 generic traits from persona keywords, padding via stable hash (100% character-agnostic)."""
    text = (persona_text or "").casefold()
    inferred = [key for key, (_, words) in TRAITS.items() if any(word.casefold() in text for word in words)]
    result = inferred[:3]
    if len(result) < 2:
        digest = hashlib.sha256(str(character_id).encode("utf-8")).digest()
        keys = list(TRAITS)
        start = int.from_bytes(digest[:4], "big") % len(keys)
        for offset in range(len(keys)):
            cand = keys[(start + offset) % len(keys)]
            if cand not in result:
                result.append(cand)
            if len(result) >= 2:
                break
    return result


def cap_penalty(balance: float, raw_penalty: float, reserve: float = 30.0) -> float:
    """Return a non-negative penalty (cent-exact) that always preserves the living/transport reserve."""
    bal_cents = int(round(float(balance) * 100))
    raw_cents = max(0, int(round(float(raw_penalty) * 100)))
    res_cents = max(0, int(round(float(reserve) * 100)))
    max_deduct = max(0, bal_cents - res_cents)
    return min(raw_cents, max_deduct) / 100.0


def _causal_narrative(tier: str, domain: str, active_traits: list[str], lost_item: str | None, mastered: bool) -> str:
    tset = set(active_traits)
    if tier == "crit_success":
        if mastered:
            return "轻车熟路地把这一程安排得明明白白，还顺手收获了意外的小惊喜。"
        if "social" in tset and domain in {"food", "social"}:
            return "和店里聊得投缘，老板顺手多送了一份刚出炉的小点心。"
        if "disciplined" in tset and domain in {"work", "commute", "morning"}:
            return "卡着刚刚好的节奏提前到场，整段安排顺得像开了绿灯。"
        return "今天状态格外在线，连原本的小插曲都被顺手化解成了惊喜。"
    if tier == "success":
        return "按着平时的节奏稳稳推进，一切都挺顺手。"
    if tier == "setback":
        if "careless" in tset and domain == "food":
            return "大大咧咧拎着饮品小跑，不小心溅到一点袖口，只好先停下擦一擦。"
        if "night_owl" in tset and domain in {"morning", "work", "commute"}:
            return "昨晚睡得有点晚，早上踩着点一路小跑，喘着气才勉强赶上。"
        if "shy" in tset and domain == "social":
            return "临场稍微有点不好意思开口，绕了点小弯才办妥。"
        if domain == "rain":
            return "雨势忽然变大，在路边屋檐下多躲了几分钟才继续走。"
        return "半路被一点琐事绊住脚，节奏比原计划慢了半拍。"
    # crit_failure (hardcore negative feedback with clear causal explanation)
    item_phrase = f"，慌乱中还把{lost_item}弄丢了" if lost_item else ""
    if "careless" in tset and domain == "food":
        return f"端着饮品一不小心绊到台阶洒了大半杯{item_phrase}，心情一下子掉了一截。"
    if "night_owl" in tset and domain in {"morning", "work"}:
        return f"昨晚熬太晚直接睡过头，狂奔过去还是迟到扣了点零花{item_phrase}。"
    if domain == "rain":
        return f"出门没顾上带伞被淋了个透心凉{item_phrase}，感觉有点着凉了。"
    if domain == "commute":
        return f"赶路时碰上堵车加临时绕道，整段行程被迫顺延{item_phrase}。"
    return f"今天运气有点背，赶路处理琐事接连出错{item_phrase}，得缓口气重新调整计划。"


_PUBLIC_STORY_KEYS = frozenset({
    "date", "tier", "domain", "causal_text", "cost_delta",
    "sick_trigger", "lost_item", "replan_hint", "unlocked_tag",
})


def _sanitize_story(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    return {k: v for k, v in item.items() if k in _PUBLIC_STORY_KEYS}


def ensure_settlements_table(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS v230_settlements (
            character_id TEXT NOT NULL,
            settlement_key TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (character_id, settlement_key)
        )"""
    )


def get_settlement(conn, character_id: str, settlement_key: str) -> tuple[bool, Any]:
    ensure_settlements_table(conn)
    row = conn.execute(
        "SELECT payload_json FROM v230_settlements WHERE character_id=? AND settlement_key=?",
        (character_id, settlement_key),
    ).fetchone()
    if not row:
        return False, None
    try:
        return True, json.loads(row[0])
    except Exception:
        return True, None


def record_settlement(conn, character_id: str, settlement_key: str, payload: Any) -> None:
    ensure_settlements_table(conn)
    conn.execute(
        "INSERT OR IGNORE INTO v230_settlements (character_id, settlement_key, payload_json) VALUES (?, ?, ?)",
        (character_id, settlement_key, json.dumps(payload, ensure_ascii=False)),
    )


def load_character_progress(conn, character_id: str) -> CharacterProgress:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (f"trpg_state:{character_id}",)).fetchone()
    if not row:
        return CharacterProgress()
    try:
        raw = json.loads(row[0])
    except Exception:
        logger.warning("trpg_state parse failed for %s; using fresh progress", character_id)
        return CharacterProgress()
    if not isinstance(raw, dict):
        return CharacterProgress()
    domains = {}
    for d_name, d_val in (raw.get("domains") or {}).items():
        if isinstance(d_val, dict):
            try:
                domains[str(d_name)] = DomainProgress(
                    successes=max(0, int(d_val.get("successes", 0))),
                    consecutive_failures=max(0, int(d_val.get("consecutive_failures", 0))),
                    lessons=max(0, int(d_val.get("lessons", 0))),
                    mastery_unlocked=bool(d_val.get("mastery_unlocked", False)),
                )
            except Exception:
                continue
    stories = [s for s in (_sanitize_story(x) for x in (raw.get("recent_stories") or [])) if s]
    try:
        g_fail = max(0, int(raw.get("global_consecutive_failures", 0)))
    except Exception:
        g_fail = 0
    return CharacterProgress(
        domains=domains,
        last_crit_failure_date=str(raw.get("last_crit_failure_date") or ""),
        global_consecutive_failures=g_fail,
        recent_stories=stories[-12:],
        settled_keys=[str(k) for k in (raw.get("settled_keys") or [])][-80:],
    )


def save_character_progress(conn, character_id: str, state: CharacterProgress) -> None:
    payload = {
        "domains": {
            k: {
                "successes": v.successes,
                "consecutive_failures": v.consecutive_failures,
                "lessons": v.lessons,
                "mastery_unlocked": v.mastery_unlocked,
            }
            for k, v in state.domains.items()
        },
        "last_crit_failure_date": state.last_crit_failure_date,
        "global_consecutive_failures": state.global_consecutive_failures,
        "recent_stories": [s for s in (_sanitize_story(x) for x in state.recent_stories[-12:]) if s],
        "settled_keys": state.settled_keys[-80:],
    }
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
        (f"trpg_state:{character_id}", json.dumps(payload, ensure_ascii=False)),
    )


def public_trpg_summary(character_id: str, state: CharacterProgress, active_traits: list[str]) -> dict[str, Any]:
    trait_labels = [TRAITS[t][0] for t in active_traits if t in TRAITS]
    masteries = [
        {"id": MASTERY_TAGS[d][0], "label": MASTERY_TAGS[d][1], "domain": d}
        for d, prog in state.domains.items()
        if prog.mastery_unlocked and d in MASTERY_TAGS
    ]
    stories = [s for s in (_sanitize_story(x) for x in state.recent_stories[-5:]) if s]
    return {
        "character_id": character_id,
        "traits": [{"id": t, "label": TRAITS[t][0]} for t in active_traits if t in TRAITS],
        "trait_labels": trait_labels,
        "masteries": masteries,
        "recent_stories": list(reversed(stories)),
    }


class TRPGCheckEngine:
    def __init__(self, progress: dict[str, CharacterProgress] | None = None,
                 trait_overrides: Mapping[str, list[str]] | None = None,
                 rng: random.Random | None = None, mastery_threshold: int = 5) -> None:
        self.progress = progress if progress is not None else {}
        self.trait_overrides = dict(trait_overrides or {})
        self.rng = rng or random.Random()
        self.mastery_threshold = max(1, int(mastery_threshold))

    def check(self, character_id: str, domain: str, *, persona_text: str = "",
              difficulty: int = 0, balance: float | None = None, raw_penalty: float | None = None,
              today: date | None = None, traits: list[str] | None = None) -> CheckOutcome:
        current_day = (today or date.today()).isoformat()
        state = self.progress.setdefault(character_id, CharacterProgress())
        record = state.domains.setdefault(domain, DomainProgress())
        if traits is not None:
            active_traits = list(traits)
        elif character_id in self.trait_overrides:
            active_traits = list(self.trait_overrides[character_id])
        else:
            active_traits = default_traits_for(character_id, persona_text)

        # System A: Trait base (no double-penalizing the same trait across overlapping keys)
        base = 0
        for trait in set(active_traits):
            eff = TRAIT_EFFECTS.get(trait, {})
            if domain in eff:
                base += eff[domain]
            elif domain == "work" and "morning" in eff:
                base += eff["morning"]

        # System B: Experience/Mastery + Lesson (+15 rebound bonus after prior crit failure, consumed once)
        tag_info = MASTERY_TAGS.get(domain)
        mastery_mod = 8 if tag_info and record.mastery_unlocked else 0
        lesson_mod = 15 if record.lessons > 0 else 0
        if record.lessons > 0:
            record.lessons = max(0, record.lessons - 1)
        modifier = base + mastery_mod + lesson_mod - int(difficulty)

        roll = self.rng.randint(1, 100) + modifier
        tier = "crit_success" if roll >= 93 else "success" if roll >= 52 else "setback" if roll >= 20 else "crit_failure"

        # Hard Guard 1: 2 consecutive failures (per-domain OR global) -> guaranteed success pity
        if (record.consecutive_failures >= 2 or state.global_consecutive_failures >= 2) and tier in {"setback", "crit_failure"}:
            tier = "success"
        # Hard Guard 2: Max 1 crit_failure per calendar day
        if tier == "crit_failure" and state.last_crit_failure_date == current_day:
            tier = "setback"
        if tier == "crit_failure":
            state.last_crit_failure_date = current_day

        cost = 0.0
        sick = False
        lost_item = None
        replan = None
        emotion: list[dict[str, str]] = []
        if tier == "crit_success":
            emotion = [{"axis": "valence", "dir": "up", "tier": "mid"}, {"axis": "energy", "dir": "up", "tier": "low"}]
        elif tier == "success":
            emotion = [{"axis": "valence", "dir": "up", "tier": "low"}]
        elif tier == "setback":
            replan = "预留一点机动时间，再确认下一段安排。"
            if balance is not None and raw_penalty is not None and raw_penalty > 0:
                cost = cap_penalty(balance, min(8.0, raw_penalty * 0.4))
            emotion = [{"axis": "calmness", "dir": "down", "tier": "low"}]
        else:
            # Hard Guard 5: Only recoverable everyday small items (never core assets)
            lost_item = self.rng.choice(["折叠伞", "发卡", "公交卡套", "零钱包挂饰"])
            replan = "先缓口气找找失物或顺延后续安排。"
            sick = domain == "rain"
            if balance is not None:
                eff_pen = 18.0 if raw_penalty is None else max(0.0, float(raw_penalty))
                if eff_pen > 0:
                    cost = cap_penalty(balance, eff_pen)
            emotion = [
                {"axis": "valence", "dir": "down", "tier": "mid"},
                {"axis": "hurt", "dir": "up", "tier": "low"},
                {"axis": "energy", "dir": "down", "tier": "low"},
            ]
            record.lessons += 1

        cause = _causal_narrative(tier, domain, active_traits, lost_item, record.mastery_unlocked)

        if tier in {"crit_success", "success"}:
            record.successes += 1
            record.consecutive_failures = 0
            state.global_consecutive_failures = 0
        else:
            record.consecutive_failures += 1
            state.global_consecutive_failures += 1

        unlocked = None
        if tag_info and record.successes >= self.mastery_threshold and not record.mastery_unlocked:
            record.mastery_unlocked = True
            unlocked = tag_info[0]

        outcome = CheckOutcome(tier, domain, cause, cost, emotion, sick, lost_item, replan, unlocked, roll, modifier)
        if tier != "success":
            state.recent_stories.append({"date": current_day, **outcome.to_public_dict()})
            state.recent_stories = state.recent_stories[-12:]
        return outcome


def run_check(engine: TRPGCheckEngine, character_id: str, domain: str, **kwargs: Any) -> CheckOutcome:
    return engine.check(character_id, domain, **kwargs)
