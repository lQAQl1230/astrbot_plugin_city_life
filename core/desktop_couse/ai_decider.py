"""AI autonomous step planner for Idle Co-use (reuses 5.8.0 API Center via authenticated local proxy).

Strict security design:
- Child Broker NEVER sees API keys. It posts sanitized UIA control summaries to the parent
  city_life loopback endpoint with a per-session ephemeral token.
- Model outputs are untrusted proposals strictly validated against allowed indices, bounds,
  forbidden keywords, and text length before reaching BrokerCoordinator.authorize_action().
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any
import urllib.request

from .config import PET_PROFILES, contains_forbidden_keyword
from .win_dpi import Rect

AI_SYSTEM_PROMPT = (
    "你是一只正在主人空闲时借用专属沙盒活动区的 AI 桌宠。每次只能提议 1 个安全动作或结束收工。\n"
    "严格只输出一个 JSON 对象，不要输出任何额外解释或代码块：\n"
    "{\"op\":\"click\"|\"canvas_click\"|\"scroll\"|\"type_sandbox\"|\"finish\","
    "\"control_index\":0,\"rx\":0.5,\"ry\":0.5,\"delta\":-300,\"text\":\"\",\"note\":\"简短中文15字内\"}\n"
    "规则：\n"
    "1. 只能从给定 controls 列表里选 control_index，绝不点击删除/清空/密码/登录/支付/发送类控件。\n"
    "2. 在画板(paint)中可用 canvas_click（rx/ry 须在 0.20~0.80 之间）在画布留印记。\n"
    "3. 在记事本(notepad)中可先 click 编辑区，再 type_sandbox 写一句不超过 40 字的可爱串门便条。\n"
    "4. 玩够 2-4 步后主动输出 op=\"finish\"，在 note 里写一句给主人看的收工小发现。"
)


@dataclass(frozen=True)
class AIDecision:
    op: str  # "click" | "canvas_click" | "scroll" | "type_sandbox" | "finish"
    control_index: int | None = None
    rx: float | None = None
    ry: float | None = None
    delta: int = -300
    text: str = ""
    note: str = ""


_CHROME_BUTTONS = frozenset({"最小化", "最大化", "还原", "关闭", "Minimize", "Maximize", "Restore", "Close"})


def sanitize_controls_for_ai(controls: list[dict[str, Any]], max_items: int = 20) -> list[dict[str, Any]]:
    """Strip coordinates, window-chrome buttons, and any control matching a forbidden keyword."""
    safe: list[dict[str, Any]] = []
    for idx, c in enumerate(controls):
        if len(safe) >= max_items:
            break
        name = str(c.get("name") or "")[:40]
        if name in _CHROME_BUTTONS or contains_forbidden_keyword(name):
            continue
        safe.append({
            "index": idx,
            "type": str(c.get("type") or "")[:20],
            "name": name,
        })
    return safe


def build_decision_prompt(
    *,
    pet_id: str,
    target_kind: str,
    step_index: int,
    max_steps: int,
    controls: list[dict[str, Any]],
    history: list[str],
) -> str:
    pet_name = PET_PROFILES.get(pet_id, {}).get("name", pet_id)
    payload = {
        "pet": pet_name,
        "pet_id": pet_id,
        "playground": target_kind,
        "step": f"{step_index + 1}/{max_steps}",
        "recent_actions": history[-4:],
        "controls": sanitize_controls_for_ai(controls),
    }
    return json.dumps(payload, ensure_ascii=False)


def parse_ai_decision(
    raw_reply: str,
    *,
    controls_count: int,
    target_kind: str,
    window_rect: Rect | None = None,
) -> AIDecision | None:
    """Strictly parse and validate an untrusted LLM JSON proposal (fail-closed)."""
    if not raw_reply or not isinstance(raw_reply, str):
        return None
    cleaned = raw_reply.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    m = re.search(r"\{[^{}]*\}", cleaned, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    op = str(obj.get("op") or "").strip()
    note = str(obj.get("note") or "")[:50].strip()

    if op == "finish":
        return AIDecision(op="finish", note=note or "玩得挺开心，已收工")

    if op == "click":
        try:
            idx = int(obj["control_index"])
        except (KeyError, TypeError, ValueError):
            return None
        if not (0 <= idx < controls_count):
            return None
        return AIDecision(op="click", control_index=idx, note=note or "点击沙盒控件")

    if op == "canvas_click":
        if target_kind != "paint":
            return None
        try:
            rx = float(obj["rx"])
            ry = float(obj["ry"])
        except (KeyError, TypeError, ValueError):
            return None
        if not (0.18 <= rx <= 0.82 and 0.38 <= ry <= 0.82):
            return None
        if window_rect is not None:
            px = int(round(window_rect.left + rx * window_rect.width))
            py = int(round(window_rect.top + ry * window_rect.height))
            if not window_rect.contains(px, py):
                return None
        return AIDecision(op="canvas_click", rx=rx, ry=ry, note=note or "画板留印记")

    if op == "scroll":
        try:
            delta = int(obj.get("delta", -300))
        except (TypeError, ValueError):
            delta = -300
        delta = max(-480, min(480, delta)) or -240
        return AIDecision(op="scroll", delta=delta, note=note or "滚动浏览")

    if op == "type_sandbox":
        if target_kind != "notepad":
            return None
        text = str(obj.get("text") or "").strip()
        if not text or len(text) > 80 or contains_forbidden_keyword(text):
            return None
        return AIDecision(op="type_sandbox", text=text, note=note or "写下一句沙盒便条")

    return None


def request_ai_decision(
    decision_url: str,
    session_token: str,
    *,
    server_id: str = "",
    pet_id: str,
    target_kind: str,
    step_index: int,
    max_steps: int,
    controls: list[dict[str, Any]],
    history: list[str],
    window_rect: Rect,
    timeout_sec: float = 16.0,
) -> AIDecision | None:
    """Call local parent city_life decision proxy (no API key ever enters Broker)."""
    if not decision_url or not session_token:
        return None
    body = json.dumps({
        "pet_id": pet_id,
        "target_kind": target_kind,
        "step_index": step_index,
        "max_steps": max_steps,
        "controls": sanitize_controls_for_ai(controls),
        "history": history[-4:],
    }, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Couse-Session-Token": session_token,
    }
    if server_id:
        headers["X-CityLife-Server-Id"] = server_id
    req = urllib.request.Request(decision_url, method="POST", data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            envelope = json.loads(resp.read().decode("utf-8"))
        if not envelope.get("ok"):
            return None
        inner = envelope.get("data") if isinstance(envelope.get("data"), dict) else envelope
        return parse_ai_decision(
            str(inner.get("reply") or ""),
            controls_count=len(controls),
            target_kind=target_kind,
            window_rect=window_rect,
        )
    except Exception:
        return None
