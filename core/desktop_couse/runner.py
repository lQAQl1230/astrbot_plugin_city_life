"""Standalone child-process entrypoint for City Life 5.9 Desktop Broker.

Launched via: python -m core.desktop_couse.runner --pet hajimi ...
Zero hardcoded paths; runtime state lives in CITYLIFE_COUSE_DATA_DIR.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
import sys
import threading
import time
import urllib.request

from .ai_decider import request_ai_decision
from .config import (
    BudgetPolicy,
    DEFAULT_CURSOR_COLOR_HEX,
    DEFAULT_CURSOR_SIZE,
    DEFAULT_CURSOR_STYLE,
    PET_PROFILES,
    parse_hex_color,
)
from .input_guard import InputGuard
from .overlay import OverlayHUD
from .rotation import PET_STYLE, advance_rotation
from .session_runner import _safe_click, execute_playground_steps, launch_target_window
from .state import ActionIR, BrokerCoordinator, LeaseState
from .sticky_notes import add_note
from .win_actions import (
    capture_rect_hash,
    close_window_politely,
    probe_uia_controls,
    release_all_modifiers,
    scroll_wheel,
    type_unicode_text,
)
from .win_dpi import (
    get_cursor_pos_phys,
    get_foreground_identity,
    get_system_idle_seconds,
    get_virtual_screen_rect,
    init_per_monitor_dpi_v2,
    is_desktop_locked,
)


def _notify_complete(complete_url: str, token: str, server_id: str, pet_id: str, note_id: str, summary: str) -> None:
    if not complete_url or not token:
        return
    body = json.dumps({"pet_id": pet_id, "note_id": note_id, "summary": summary}, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-Couse-Session-Token": token}
    if server_id:
        headers["X-CityLife-Server-Id"] = server_id
    req = urllib.request.Request(complete_url, method="POST", data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=4.0):
            pass
    except Exception:
        pass


def run_overlay_only(pet_id: str, cursor_style: str, cursor_rgb: tuple[int, int, int], cursor_size: int) -> int:
    init_per_monitor_dpi_v2()
    pet = PET_PROFILES[pet_id]
    hud = OverlayHUD(cursor_style=cursor_style, cursor_size=cursor_size)
    if not hud.start():
        return 1
    try:
        vs = get_virtual_screen_rect()
        cx, cy = (vs.left + min(vs.width, 3840) // 2), max(vs.top + 320, 480)
        hud.show_pill(f"{pet['name']}借用演示（零输入）· 淡蓝箭头", cursor_rgb)
        hud.move_cursor(cx - 240, cy, cursor_rgb, style=cursor_style, size=cursor_size)
        time.sleep(0.85)
        hud.move_cursor(cx + 210, cy + 110, cursor_rgb, style=cursor_style, size=cursor_size)
        time.sleep(0.85)
        hud.show_handback(cx + 210, cy + 110, "演示完成 · 已交还", style=cursor_style, size=cursor_size)
        return 0
    finally:
        hud.stop()


def _run_ai_loop(
    *,
    decision_url: str,
    session_token: str,
    server_id: str,
    target_kind: str,
    broker: BrokerCoordinator,
    hud: OverlayHUD,
    epoch: int,
    pet_id: str,
    target,
    controls: list[dict],
    cursor_rgb: tuple[int, int, int],
    cursor_style: str,
    cursor_size: int,
    still_valid,
    on_abort,
    max_ai_steps: int = 5,
) -> tuple[bool, str, str]:
    pet_name = PET_PROFILES[pet_id]["name"]
    history: list[str] = []
    last_note = ""
    steps_taken = 0

    for step_idx in range(max_ai_steps):
        if not still_valid():
            return False, "", ""
        dec = request_ai_decision(
            decision_url,
            session_token,
            server_id=server_id,
            pet_id=pet_id,
            target_kind=target_kind,
            step_index=step_idx,
            max_steps=max_ai_steps,
            controls=controls,
            history=history,
            window_rect=target.rect,
        )
        if dec is None:
            if steps_taken == 0:
                return False, "", "ai_unavailable"
            break
        if dec.op == "finish":
            last_note = dec.note
            break
        if dec.op == "click" and dec.control_index is not None:
            c = controls[dec.control_index]
            ok = _safe_click(
                broker, hud, epoch=epoch, pet_id=pet_id, target=target,
                x=int(c["x"]), y=int(c["y"]), label=dec.note, locator_kind="uia",
                cursor_rgb=cursor_rgb, cursor_style=cursor_style, cursor_size=cursor_size,
                still_valid=still_valid, on_abort=on_abort,
            )
            if not ok:
                return False, "", ""
            history.append(f"click:{c.get('name','')[:18]}")
            steps_taken += 1
        elif dec.op == "canvas_click" and dec.rx is not None and dec.ry is not None:
            px = int(round(target.rect.left + dec.rx * target.rect.width))
            py = int(round(target.rect.top + dec.ry * target.rect.height))
            ok = _safe_click(
                broker, hud, epoch=epoch, pet_id=pet_id, target=target,
                x=px, y=py, label=dec.note, locator_kind="vision",
                cursor_rgb=cursor_rgb, cursor_style=cursor_style, cursor_size=cursor_size,
                still_valid=still_valid, on_abort=on_abort,
            )
            if not ok:
                return False, "", ""
            history.append("canvas_click")
            steps_taken += 1
        elif dec.op == "scroll":
            ir = ActionIR.new(
                epoch=epoch, pet_id=pet_id, action="scroll", target=target,
                locator_kind="uia", label=dec.note, scroll_delta=dec.delta,
            )
            ok, _ = broker.authorize_action(ir, current_fg=get_foreground_identity(), desktop_locked=is_desktop_locked())
            if not ok or not scroll_wheel(dec.delta, should_continue=still_valid):
                return False, "", ""
            time.sleep(0.25)
            broker.record_action_result(ir, frame_hash=capture_rect_hash(target.rect), note=dec.note)
            history.append("scroll")
            steps_taken += 1
        elif dec.op == "type_sandbox" and dec.text:
            stamp = datetime.now().strftime("%H:%M:%S")
            line = f"\n[{stamp}] {pet_name}：{dec.text}\n"
            ir = ActionIR.new(
                epoch=epoch, pet_id=pet_id, action="type_sandbox", target=target,
                locator_kind="uia", label=dec.note, text=line,
            )
            ok, _ = broker.authorize_action(ir, current_fg=get_foreground_identity(), desktop_locked=is_desktop_locked())
            if not ok or not type_unicode_text(line, should_continue=still_valid, chunk_chars=8):
                return False, "", ""
            time.sleep(0.25)
            broker.record_action_result(ir, frame_hash=capture_rect_hash(target.rect), note=dec.note)
            history.append("type_sandbox")
            steps_taken += 1
        last_note = dec.note

    if steps_taken == 0:
        return False, "", "ai_no_steps"
    return True, f"AI 自主探索了 {target_kind} 沙盒（{steps_taken} 步）", last_note or "探索完毕已交还"


def run_sandbox_session(
    pet_id: str,
    target_kind: str,
    cursor_style: str,
    cursor_rgb: tuple[int, int, int],
    cursor_size: int,
    *,
    ai_mode: bool = False,
    decision_url: str = "",
    complete_url: str = "",
    session_token: str = "",
    server_id: str = "",
    auto_close: bool = False,
) -> int:
    init_per_monitor_dpi_v2()
    if target_kind == "auto":
        target_kind = PET_STYLE.get(pet_id, PET_STYLE["hajimi"])["favorite_target"]
    pet = PET_PROFILES[pet_id]
    policy = BudgetPolicy(max_steps=12, max_duration_sec=120.0, cooldown_sec=5.0)
    broker = BrokerCoordinator(policy=policy)
    hud = OverlayHUD(cursor_style=cursor_style, cursor_size=cursor_size)
    hud.start()
    target = None
    interrupted = threading.Event()

    def _on_handback(reason: str) -> None:
        interrupted.set()
        broker.revoke(reason, handback=True)
        px, py = get_cursor_pos_phys()
        hud.show_handback(
            px, py, "已交还",
            target_rect=target.rect if target is not None else None,
            style=cursor_style, size=cursor_size,
        )
        threading.Thread(target=release_all_modifiers, daemon=True).start()

    guard = InputGuard(on_handback=_on_handback)
    guard.start()
    target = launch_target_window(target_kind)
    if target is None:
        guard.stop()
        hud.stop()
        return 1

    ok, _msg, epoch = broker.begin_borrow(
        pet_id, target, desktop_locked=is_desktop_locked(), ignore_cooldown=True
    )
    if not ok:
        guard.stop()
        hud.stop()
        return 1

    def _still_valid() -> bool:
        return (
            not interrupted.is_set()
            and broker.state == LeaseState.PLAYING
            and broker.epoch == epoch
            and not is_desktop_locked()
        )

    clean_completed = False
    try:
        mode_tag = "AI 自主" if ai_mode else "沙盒"
        hud.show_pill(f"{pet['name']}借用准备中（{mode_tag}）· 3s 内按 Esc 取消", cursor_rgb, target_rect=target.rect)
        guard.arm()
        warmup_end = time.monotonic() + policy.warmup_sec
        while time.monotonic() < warmup_end:
            if broker.state != LeaseState.BORROWING or is_desktop_locked() or interrupted.is_set():
                return 0
            time.sleep(0.05)

        if not broker.activate_lease(epoch, desktop_locked=is_desktop_locked())[0]:
            return 0
        hud.show_pill(f"{pet['name']}借用中（{mode_tag}）· 动鼠标或按 Esc 收回", cursor_rgb, target_rect=target.rect)

        uia = probe_uia_controls(target.hwnd, max_items=40)
        if not uia.get("ok"):
            _on_handback(f"uia_failed:{uia.get('error', 'unknown')}")
            return 0
        if uia.get("password_detected"):
            _on_handback("password_field_detected")
            return 0
        controls = [c for c in uia.get("controls", []) if c.get("enabled")]

        done_ok, summary_text, discovery_text = False, "", ""
        if ai_mode and decision_url and session_token:
            done_ok, summary_text, discovery_text = _run_ai_loop(
                decision_url=decision_url, session_token=session_token, server_id=server_id,
                target_kind=target_kind,
                broker=broker, hud=hud, epoch=epoch, pet_id=pet_id, target=target, controls=controls,
                cursor_rgb=cursor_rgb, cursor_style=cursor_style, cursor_size=cursor_size,
                still_valid=_still_valid, on_abort=_on_handback,
            )
            # Graceful fallback to safe deterministic playground if cloud model unavailable
            if not done_ok and discovery_text in {"ai_unavailable", "ai_no_steps"} and _still_valid():
                done_ok, summary_text, discovery_text = execute_playground_steps(
                    target_kind,
                    broker=broker, hud=hud, epoch=epoch, pet_id=pet_id, target=target,
                    controls=controls, cursor_rgb=cursor_rgb, cursor_style=cursor_style,
                    cursor_size=cursor_size, still_valid=_still_valid, on_abort=_on_handback,
                )
        else:
            done_ok, summary_text, discovery_text = execute_playground_steps(
                target_kind,
                broker=broker, hud=hud, epoch=epoch, pet_id=pet_id, target=target,
                controls=controls, cursor_rgb=cursor_rgb, cursor_style=cursor_style,
                cursor_size=cursor_size, still_valid=_still_valid, on_abort=_on_handback,
            )

        if not done_ok or not _still_valid():
            return 0

        broker.finish("completed")
        clean_completed = True
        note_row = add_note(
            pet_id=pet_id, pet_name=pet["name"], app=target.exe_name,
            summary=summary_text, discovery=discovery_text,
        )
        _notify_complete(complete_url, session_token, server_id, pet_id, note_row["id"], summary_text)
        if auto_close and target_kind in {"edge", "paint", "music"}:
            close_window_politely(target.hwnd)
        hud.show_report_card(
            f"🐾 {pet['name']}已收工（借电脑）",
            summary_text, discovery_text, cursor_rgb,
            duration_sec=4.5, target_rect=target.rect,
        )
        time.sleep(4.8)
        return 0
    finally:
        guard.disarm()
        release_all_modifiers()
        guard.stop()
        if not clean_completed and interrupted.is_set():
            time.sleep(1.6)
        hud.hide_cursor()
        hud.hide_pill()
        hud.stop()
        broker.settle_idle()


def run_idle_watcher(
    pet_id: str,
    target_kind: str,
    cursor_style: str,
    cursor_rgb: tuple[int, int, int],
    cursor_size: int,
    *,
    idle_min: float = 5.0,
    rotate: bool = False,
    ai_mode: bool = False,
    decision_url: str = "",
    complete_url: str = "",
    session_token: str = "",
    server_id: str = "",
    cooldown_sec: float = 300.0,
) -> int:
    init_per_monitor_dpi_v2()
    idle_threshold = max(60.0, float(idle_min) * 60.0)
    next_allowed = 0.0
    try:
        while True:
            now_mono = time.monotonic()
            hour = datetime.now().hour
            quiet = hour >= 23 or hour < 7
            if not quiet and not is_desktop_locked() and now_mono >= next_allowed and get_system_idle_seconds() >= idle_threshold:
                cur_pet = pet_id
                cur_target = target_kind
                if rotate:
                    cur_pet, fav = advance_rotation()
                    if cur_target == "auto":
                        cur_target = fav
                run_sandbox_session(
                    cur_pet, cur_target, cursor_style, cursor_rgb, cursor_size,
                    ai_mode=ai_mode, decision_url=decision_url, complete_url=complete_url,
                    session_token=session_token, server_id=server_id, auto_close=True,
                )
                next_allowed = time.monotonic() + cooldown_sec
            time.sleep(2.0)
    except KeyboardInterrupt:
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="City Life 5.9 Desktop Broker Runner")
    parser.add_argument("--pet", choices=sorted(PET_PROFILES), default="hajimi")
    parser.add_argument("--target", choices=["notepad", "edge", "paint", "music", "auto"], default="auto")
    parser.add_argument("--style", choices=["arrow", "ring", "custom"], default=DEFAULT_CURSOR_STYLE)
    parser.add_argument("--color", default=DEFAULT_CURSOR_COLOR_HEX)
    parser.add_argument("--size", type=int, default=DEFAULT_CURSOR_SIZE)
    parser.add_argument("--overlay-only", action="store_true")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--rotate", action="store_true")
    parser.add_argument("--ai-mode", action="store_true")
    parser.add_argument("--decision-url", default="")
    parser.add_argument("--complete-url", default="")
    parser.add_argument("--idle-min", type=float, default=5.0)
    args = parser.parse_args()

    session_token = os.environ.get("CITYLIFE_COUSE_SESSION_TOKEN", "")
    server_id = os.environ.get("CITYLIFE_COUSE_SERVER_ID", "")
    cursor_rgb = parse_hex_color(args.color)
    cursor_size = max(24, min(56, int(args.size)))

    if args.overlay_only:
        return run_overlay_only(args.pet, args.style, cursor_rgb, cursor_size)
    if args.watch:
        return run_idle_watcher(
            args.pet, args.target, args.style, cursor_rgb, cursor_size,
            idle_min=args.idle_min, rotate=args.rotate, ai_mode=args.ai_mode,
            decision_url=args.decision_url, complete_url=args.complete_url,
            session_token=session_token, server_id=server_id,
        )
    return run_sandbox_session(
        args.pet, args.target, args.style, cursor_rgb, cursor_size,
        ai_mode=args.ai_mode, decision_url=args.decision_url,
        complete_url=args.complete_url, session_token=session_token, server_id=server_id,
    )


if __name__ == "__main__":
    sys.exit(main())
