"""Activity runners for the 4 isolated P1/P2 sandbox playgrounds (notepad, edge, paint, music)."""

from __future__ import annotations

from datetime import datetime
import time
from typing import Callable

from .config import EDGE_PROFILE_DIR, PET_PROFILES, SANDBOX_DIR, TEMPLATE_DIR
from .overlay import OverlayHUD
from .rotation import PET_STYLE
from .state import ActionIR, BrokerCoordinator
from .vision_locator import plan_canvas_safe_points
from .win_actions import (
    capture_rect_hash,
    click_physical_point,
    launch_sandbox_edge,
    launch_sandbox_notepad,
    scroll_wheel,
    type_unicode_text,
)
from .win_dpi import WindowIdentity, get_foreground_identity, is_desktop_locked

EDGE_PLAYGROUNDS = {
    "notepad": ("pet_notepad.html", "桌宠沙盒便条本"),
    "edge": ("test_page.html", "桌宠沙盒测试页"),
    "paint": ("paint_board.html", "桌宠沙盒画板"),
    "music": ("music_room.html", "桌宠沙盒音乐小站"),
}


def ensure_sandbox_files() -> None:
    """Seed portable sandbox files from presets/couse_sandbox if missing."""
    SANDBOX_DIR.mkdir(parents=True, exist_ok=True)
    if TEMPLATE_DIR.is_dir():
        for name in ("pet_notes.txt", "pet_notepad.html", "test_page.html", "paint_board.html", "music_room.html"):
            src = TEMPLATE_DIR / name
            dst = SANDBOX_DIR / name
            if src.is_file() and (not dst.exists() or name.endswith(".html")):
                dst.write_bytes(src.read_bytes())


def launch_target_window(target_kind: str) -> WindowIdentity | None:
    ensure_sandbox_files()
    fname, hint = EDGE_PLAYGROUNDS.get(target_kind, EDGE_PLAYGROUNDS["notepad"])
    _proc, target = launch_sandbox_edge(SANDBOX_DIR / fname, EDGE_PROFILE_DIR, title_hint=hint, timeout_sec=8.0)
    return target


def _safe_click(
    broker: BrokerCoordinator,
    hud: OverlayHUD,
    *,
    epoch: int,
    pet_id: str,
    target: WindowIdentity,
    x: int,
    y: int,
    label: str,
    locator_kind: str,
    cursor_rgb: tuple[int, int, int],
    cursor_style: str,
    cursor_size: int,
    still_valid: Callable[[], bool],
    on_abort: Callable[[str], None],
) -> bool:
    if not still_valid():
        return False
    hud.move_cursor(x, y, cursor_rgb, style=cursor_style, size=cursor_size)
    time.sleep(0.25)
    ir = ActionIR.new(
        epoch=epoch, pet_id=pet_id, action="click", target=target,
        locator_kind=locator_kind, label=label, x=x, y=y,
    )
    ok, why = broker.authorize_action(ir, current_fg=get_foreground_identity(), desktop_locked=is_desktop_locked())
    if not ok:
        print(f"[Stopped] {why}")
        return False
    if not click_physical_point(x, y, should_continue=still_valid):
        on_abort("click_aborted_or_failed")
        return False
    time.sleep(0.22)
    broker.record_action_result(ir, frame_hash=capture_rect_hash(target.rect), note=label)
    time.sleep(0.55)
    return True


def execute_playground_steps(
    target_kind: str,
    *,
    broker: BrokerCoordinator,
    hud: OverlayHUD,
    epoch: int,
    pet_id: str,
    target: WindowIdentity,
    controls: list[dict],
    cursor_rgb: tuple[int, int, int],
    cursor_style: str,
    cursor_size: int,
    still_valid: Callable[[], bool],
    on_abort: Callable[[str], None],
) -> tuple[bool, str, str]:
    pet_name = PET_PROFILES[pet_id]["name"]
    style = PET_STYLE.get(pet_id, PET_STYLE["hajimi"])

    if target_kind == "paint":
        stamp_pref = {"hajimi": "猫爪", "feiyu": "海浪", "gpt": "星星", "mang": "太阳"}.get(pet_id, "星星")
        btn_stamp = next((c for c in controls if c["type"] == "Button" and stamp_pref in c.get("name", "")), None)
        btn_color = next((c for c in controls if c["type"] == "Button" and "换个" in c.get("name", "")), None)
        if btn_stamp:
            if not _safe_click(
                broker, hud, epoch=epoch, pet_id=pet_id, target=target,
                x=int(btn_stamp["x"]), y=int(btn_stamp["y"]), label=f"切换{stamp_pref}印章",
                locator_kind="uia", cursor_rgb=cursor_rgb, cursor_style=cursor_style,
                cursor_size=cursor_size, still_valid=still_valid, on_abort=on_abort,
            ):
                return False, "", ""
        if btn_color and still_valid():
            _safe_click(
                broker, hud, epoch=epoch, pet_id=pet_id, target=target,
                x=int(btn_color["x"]), y=int(btn_color["y"]), label="切换淡色画笔",
                locator_kind="uia", cursor_rgb=cursor_rgb, cursor_style=cursor_style,
                cursor_size=cursor_size, still_valid=still_valid, on_abort=on_abort,
            )
        # Canvas region is self-drawn (UIA sees no interior stamps) -> safe canvas fallback coordinates.
        for pt in plan_canvas_safe_points(target.rect, count=3):
            if not _safe_click(
                broker, hud, epoch=epoch, pet_id=pet_id, target=target,
                x=pt.x, y=pt.y, label=pt.reason, locator_kind="vision",
                cursor_rgb=cursor_rgb, cursor_style=cursor_style, cursor_size=cursor_size,
                still_valid=still_valid, on_abort=on_abort,
            ):
                return False, "", ""
        return True, f"在沙盒画板盖了 3 个{stamp_pref}涂鸦", style["done_discovery"]

    if target_kind == "music":
        btn_play = next((c for c in controls if c["type"] == "Button" and "播放" in c.get("name", "")), None)
        btn_next = next((c for c in controls if c["type"] == "Button" and "切下" in c.get("name", "")), None)
        btn_fav = next((c for c in controls if c["type"] == "Button" and "收藏" in c.get("name", "")), None)
        if not btn_play:
            on_abort("uia_music_button_not_found")
            return False, "", ""
        for btn, lbl in ((btn_play, "播放音乐小站"), (btn_next, "切下一首"), (btn_fav, "收藏当前小旋律")):
            if btn and not _safe_click(
                broker, hud, epoch=epoch, pet_id=pet_id, target=target,
                x=int(btn["x"]), y=int(btn["y"]), label=lbl, locator_kind="uia",
                cursor_rgb=cursor_rgb, cursor_style=cursor_style, cursor_size=cursor_size,
                still_valid=still_valid, on_abort=on_abort,
            ):
                return False, "", ""
        return True, "在沙盒音乐小站切了一首歌并收藏", style["done_discovery"]

    if target_kind == "edge":
        btn_wave = next((c for c in controls if c["type"] == "Button" and "挥爪" in c.get("name", "")), None)
        btn_note = next((c for c in controls if c["type"] == "Button" and "发现" in c.get("name", "")), None)
        if not btn_wave:
            on_abort("uia_edge_button_not_found")
            return False, "", ""
        for btn, lbl in ((btn_wave, "点选挥爪打招呼"), (btn_note, "点选记一条发现")):
            if btn and not _safe_click(
                broker, hud, epoch=epoch, pet_id=pet_id, target=target,
                x=int(btn["x"]), y=int(btn["y"]), label=lbl, locator_kind="uia",
                cursor_rgb=cursor_rgb, cursor_style=cursor_style, cursor_size=cursor_size,
                still_valid=still_valid, on_abort=on_abort,
            ):
                return False, "", ""
        if still_valid():
            scroll_ir = ActionIR.new(
                epoch=epoch, pet_id=pet_id, action="scroll", target=target,
                locator_kind="uia", label="向下逛一逛测试页", scroll_delta=-360,
            )
            ok, _ = broker.authorize_action(scroll_ir, current_fg=get_foreground_identity(), desktop_locked=is_desktop_locked())
            if ok and scroll_wheel(-360, should_continue=still_valid):
                time.sleep(0.25)
                broker.record_action_result(scroll_ir, frame_hash=capture_rect_hash(target.rect), note="向下滚动沙盒测试页")
        return True, "在独立 Edge 沙盒页挥了爪并向下逛了一圈", style["done_discovery"]

    # Default: isolated HTML sandbox notepad (never touches Windows 11 multi-tab Notepad!)
    edit = next((c for c in controls if c["type"] in {"Edit"} and "编辑" in c.get("name", "")), None) or next(
        (c for c in controls if c["type"] == "Edit"), None
    )
    if not edit:
        on_abort("uia_target_not_found")
        return False, "", ""
    if not _safe_click(
        broker, hud, epoch=epoch, pet_id=pet_id, target=target,
        x=int(edit["x"]), y=int(edit["y"]), label="沙盒便条本编辑区",
        locator_kind="uia", cursor_rgb=cursor_rgb, cursor_style=cursor_style,
        cursor_size=cursor_size, still_valid=still_valid, on_abort=on_abort,
    ):
        return False, "", ""
    stamp = datetime.now().strftime("%H:%M:%S")
    note = f"\n[{stamp}] {pet_name}来串门啦！{style['done_discovery']}\n"
    type_ir = ActionIR.new(
        epoch=epoch, pet_id=pet_id, action="type_sandbox", target=target,
        locator_kind="uia", label="沙盒便条本记录", text=note,
    )
    ok, why = broker.authorize_action(type_ir, current_fg=get_foreground_identity(), desktop_locked=is_desktop_locked())
    if not ok:
        print(f"[Stopped before type] {why}")
        return False, "", ""
    if not type_unicode_text(note, should_continue=still_valid, chunk_chars=8):
        on_abort("type_aborted_or_failed")
        return False, "", ""
    time.sleep(0.25)
    broker.record_action_result(type_ir, frame_hash=capture_rect_hash(target.rect), note="写下一句沙盒便条")
    return True, "打开沙盒便条本留了一句串门小纸条", style["done_discovery"]
