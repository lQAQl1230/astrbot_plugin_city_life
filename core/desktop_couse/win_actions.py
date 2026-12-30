"""Safe Win32 SendInput actions, local frame hashing, and sandbox window launching."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import subprocess
import time

from .input_guard import SELF_INJECT_TAG
from .win_dpi import (
    IS_WINDOWS,
    Rect,
    WindowIdentity,
    get_virtual_screen_rect,
    normalize_to_sendinput_abs,
    wait_for_window_by_pid,
)

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_RETURN = 0x0D

ULONG_PTR = ctypes.c_size_t
BI_RGB = 0
DIB_RGB_COLORS = 0
SRCCOPY = 0x00CC0020

if IS_WINDOWS:
    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [
            ("type", wintypes.DWORD),
            ("u", _INPUT_UNION),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [
            ("bmiHeader", _BITMAPINFOHEADER),
            ("bmiColors", wintypes.DWORD * 3),
        ]


def _bind_gdi_signatures() -> None:
    if not IS_WINDOWS:
        return
    u = ctypes.windll.user32
    g = ctypes.windll.gdi32
    u.GetDC.argtypes = [wintypes.HWND]
    u.GetDC.restype = wintypes.HDC
    u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u.ReleaseDC.restype = ctypes.c_int
    u.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
    u.SendInput.restype = wintypes.UINT
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    u.SetForegroundWindow.restype = wintypes.BOOL
    g.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g.CreateCompatibleDC.restype = wintypes.HDC
    g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    g.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g.SelectObject.restype = wintypes.HGDIOBJ
    g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g.DeleteObject.restype = wintypes.BOOL
    g.DeleteDC.argtypes = [wintypes.HDC]
    g.DeleteDC.restype = wintypes.BOOL
    g.BitBlt.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
    ]
    g.BitBlt.restype = wintypes.BOOL
    g.GetDIBits.argtypes = [
        wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
        ctypes.c_void_p, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
    ]
    g.GetDIBits.restype = ctypes.c_int


_bind_gdi_signatures()


def _send_inputs(items: list) -> int:
    if not IS_WINDOWS or not items:
        return 0
    arr = (_INPUT * len(items))(*items)
    sent = ctypes.windll.user32.SendInput(len(items), arr, ctypes.sizeof(_INPUT))
    return int(sent)


def release_all_modifiers() -> None:
    """Best-effort release of Ctrl/Shift/Alt/LMB to avoid stuck keys on abort."""
    if not IS_WINDOWS:
        return
    items = [
        _INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTUP, 0, SELF_INJECT_TAG)),
    ]
    for vk in (VK_SHIFT, VK_CONTROL, VK_MENU):
        items.append(_INPUT(type=INPUT_KEYBOARD, ki=_KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP, 0, SELF_INJECT_TAG)))
    _send_inputs(items)


def click_physical_point(x: int, y: int, *, should_continue=None) -> bool:
    """Move mouse via SendInput using virtual-desktop normalization and left-click once."""
    if not IS_WINDOWS:
        return False
    if should_continue and not should_continue():
        return False
    vs = get_virtual_screen_rect()
    nx, ny = normalize_to_sendinput_abs(x, y, vs)
    move_flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    move = _INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(nx, ny, 0, move_flags, 0, SELF_INJECT_TAG))
    if _send_inputs([move]) != 1:
        return False
    if should_continue and not should_continue():
        return False
    click_pair = [
        _INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(nx, ny, 0, MOUSEEVENTF_LEFTDOWN | move_flags, 0, SELF_INJECT_TAG)),
        _INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(nx, ny, 0, MOUSEEVENTF_LEFTUP | move_flags, 0, SELF_INJECT_TAG)),
    ]
    return _send_inputs(click_pair) == len(click_pair)


def scroll_wheel(delta: int, *, should_continue=None) -> bool:
    """Send vertical mouse wheel delta (e.g. -120 down, +120 up)."""
    if not IS_WINDOWS:
        return False
    if should_continue and not should_continue():
        return False
    clamped = max(-600, min(600, int(delta)))
    item = _INPUT(
        type=INPUT_MOUSE,
        mi=_MOUSEINPUT(0, 0, clamped & 0xFFFFFFFF, MOUSEEVENTF_WHEEL, 0, SELF_INJECT_TAG),
    )
    return _send_inputs([item]) == 1


def type_unicode_text(text: str, *, should_continue=None, chunk_chars: int = 8) -> bool:
    """Type bounded sandbox text in small interruptible chunks using KEYEVENTF_UNICODE."""
    if not IS_WINDOWS:
        return False
    if not text:
        return True
    step = max(1, int(chunk_chars))
    for i in range(0, len(text), step):
        if should_continue and not should_continue():
            return False
        chunk = text[i:i + step]
        items = []
        for ch in chunk:
            if ch == "\r":
                continue
            if ch == "\n":
                items.append(_INPUT(type=INPUT_KEYBOARD, ki=_KEYBDINPUT(VK_RETURN, 0, 0, 0, SELF_INJECT_TAG)))
                items.append(_INPUT(type=INPUT_KEYBOARD, ki=_KEYBDINPUT(VK_RETURN, 0, KEYEVENTF_KEYUP, 0, SELF_INJECT_TAG)))
                continue
            code = ord(ch)
            if code > 0xFFFF:
                continue
            items.append(_INPUT(type=INPUT_KEYBOARD, ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, SELF_INJECT_TAG)))
            items.append(_INPUT(type=INPUT_KEYBOARD, ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, SELF_INJECT_TAG)))
        if items and _send_inputs(items) != len(items):
            return False
    return True


def capture_rect_hash(rect: Rect) -> str:
    """Fast local BitBlt capture of a window rect, returning a SHA-256 hash (no disk write)."""
    if not IS_WINDOWS or rect.width <= 0 or rect.height <= 0:
        return ""
    w = min(rect.width, 4096)
    h = min(rect.height, 2560)
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    hdc_screen = user32.GetDC(None)
    if not hdc_screen:
        return ""
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    if not hdc_mem:
        user32.ReleaseDC(None, hdc_screen)
        return ""
    hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
    if not hbmp:
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)
        return ""
    old_obj = gdi32.SelectObject(hdc_mem, hbmp)
    try:
        if not gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, rect.left, rect.top, SRCCOPY):
            return ""
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        buf_size = w * h * 4
        buf = ctypes.create_string_buffer(buf_size)
        got = gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if not got:
            return ""
        # Subsample every 64th byte for blazing-fast change detection hash.
        return hashlib.sha256(buf.raw[::64]).hexdigest()[:16]
    finally:
        gdi32.SelectObject(hdc_mem, old_obj)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)


def launch_sandbox_notepad(sandbox_file: Path, timeout_sec: float = 6.0) -> tuple[subprocess.Popen, WindowIdentity | None]:
    """Launch a Notepad window strictly for the dedicated sandbox file (handles Win11 Store Notepad PID handoff)."""
    sandbox_file = Path(sandbox_file).resolve()
    sandbox_file.parent.mkdir(parents=True, exist_ok=True)
    if not sandbox_file.exists():
        sandbox_file.write_text("# 桌宠沙盒便条本\n", encoding="utf-8")
    proc = subprocess.Popen(["notepad.exe", str(sandbox_file)])
    win = wait_for_window_by_pid(proc.pid, timeout_sec=min(1.8, timeout_sec))
    if win is None and IS_WINDOWS:
        # Windows 11 Store Notepad hands off to another PID; match strictly by sandbox filename + notepad.exe.
        win = _wait_for_window_by_title(sandbox_file.stem, exe_name="notepad.exe", timeout_sec=timeout_sec)
    if win is not None and IS_WINDOWS:
        try:
            ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(win.hwnd))
            time.sleep(0.25)
        except Exception:
            pass
    return proc, win


def find_msedge_exe() -> Path | None:
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def launch_sandbox_edge(
    html_file: Path,
    profile_dir: Path,
    *,
    title_hint: str = "桌宠沙盒",
    timeout_sec: float = 8.0,
) -> tuple[subprocess.Popen, WindowIdentity | None]:
    """Launch an isolated Edge window with a dedicated user-data-dir (zero user cookies/tabs)."""
    edge = find_msedge_exe()
    if edge is None:
        raise FileNotFoundError("msedge.exe not found")
    html_file = Path(html_file).resolve()
    profile_dir = Path(profile_dir).resolve()
    profile_dir.mkdir(parents=True, exist_ok=True)
    url = html_file.as_uri()
    cmd = [
        str(edge),
        f"--user-data-dir={profile_dir}",
        "--force-renderer-accessibility",
        "--disable-background-mode",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--window-size=920,760",
        f"--app={url}",
    ]
    proc = subprocess.Popen(cmd)
    win = wait_for_window_by_pid(proc.pid, timeout_sec=min(3.0, timeout_sec))
    if win is None and IS_WINDOWS:
        win = _wait_for_window_by_title(title_hint, exe_name="msedge.exe", timeout_sec=timeout_sec)
    if win is not None and IS_WINDOWS:
        try:
            ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(win.hwnd))
            time.sleep(0.6)
        except Exception:
            pass
    return proc, win


def _wait_for_window_by_title(substr: str, *, exe_name: str, timeout_sec: float = 6.0) -> WindowIdentity | None:
    if not IS_WINDOWS:
        return None
    from .win_dpi import get_window_identity
    user32 = ctypes.windll.user32
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    deadline = time.monotonic() + timeout_sec
    found: list[WindowIdentity] = []

    def _cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        ident = get_window_identity(int(hwnd))
        if ident and ident.exe_name == exe_name and substr in ident.title:
            found.append(ident)
            return False
        return True

    cb = enum_proc(_cb)
    while time.monotonic() < deadline:
        found.clear()
        user32.EnumWindows(cb, 0)
        if found:
            return found[0]
        time.sleep(0.15)
    return None


def close_window_politely(hwnd: int) -> bool:
    """Ask a sandbox window we created to close cleanly (WM_CLOSE)."""
    if not IS_WINDOWS or not hwnd:
        return False
    WM_CLOSE = 0x0010
    try:
        return bool(ctypes.windll.user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0))
    except Exception:
        return False


def probe_uia_controls(hwnd: int, max_items: int = 30, timeout_sec: float = 5.0, *, retries: int = 3) -> dict:
    """Invoke read-only PowerShell UIA helper scoped strictly to an authorized HWND.

    Retries briefly while Chromium/Edge renderer hydrates its DOM accessibility tree.
    """
    helper = Path(__file__).resolve().parent / "uia_helper.ps1"
    if not helper.exists():
        return {"ok": False, "error": "uia_helper_missing", "controls": []}
    last: dict = {"ok": False, "error": "uia_empty", "controls": []}
    for attempt in range(max(1, int(retries))):
        try:
            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(helper),
                    "-TargetHwnd",
                    str(int(hwnd)),
                    "-MaxItems",
                    str(int(max_items)),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=timeout_sec,
            )
            raw = (proc.stdout or "").strip()
            if not raw:
                last = {"ok": False, "error": (proc.stderr or "empty_uia_output")[:200], "controls": []}
            else:
                last = json.loads(raw)
                if last.get("password_detected"):
                    return last
                ctrls = last.get("controls") or []
                has_content = any(
                    c.get("type") in {"Edit", "Document"} or (c.get("type") == "Button" and c.get("name") not in {"最小化", "最大化", "还原", "关闭"})
                    for c in ctrls
                )
                if last.get("ok") and has_content:
                    return last
        except subprocess.TimeoutExpired:
            last = {"ok": False, "error": "uia_timeout", "controls": []}
        except Exception as exc:
            last = {"ok": False, "error": str(exc)[:200], "controls": []}
        if attempt + 1 < retries:
            time.sleep(0.75)
    return last
