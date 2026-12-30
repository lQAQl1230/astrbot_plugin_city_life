"""Low-level Win32 input hooks, Esc emergency stop, and self-injection tagging."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import secrets
import threading
import time
from typing import Callable

from .win_dpi import IS_WINDOWS

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14

WM_QUIT = 0x0012
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
WM_MOUSEWHEEL = 0x020A
WM_MOUSEHWHEEL = 0x020E

VK_ESCAPE = 0x1B

LLMHF_INJECTED = 0x00000001
LLMHF_LOWER_IL_INJECTED = 0x00000002
LLKHF_INJECTED = 0x00000010
LLKHF_LOWER_IL_INJECTED = 0x00000002

# Runtime-unique marker placed in SendInput.dwExtraInfo so only OUR events pass.
SELF_INJECT_TAG = 0x59C1700000000000 | secrets.randbits(28)

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t


def should_handback_mouse(
    *,
    flags: int,
    extra_info: int,
    self_tag: int = SELF_INJECT_TAG,
    armed: bool = True,
) -> tuple[bool, str]:
    """Pure decision rule for mouse hook events (easy to unit test)."""
    if not armed:
        return False, ""
    injected = bool(flags & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED))
    if injected and int(extra_info) == int(self_tag):
        return False, "self_injected"
    if injected:
        return True, "unknown_injected_mouse"
    return True, "physical_mouse"


def should_handback_keyboard(
    *,
    vk_code: int,
    flags: int,
    extra_info: int,
    self_tag: int = SELF_INJECT_TAG,
    armed: bool = True,
) -> tuple[bool, str]:
    """Pure decision rule for keyboard hook events (Esc ALWAYS cancels!)."""
    if not armed:
        return False, ""
    if int(vk_code) == VK_ESCAPE:
        return True, "esc_hotkey"
    injected = bool(flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED))
    if injected and int(extra_info) == int(self_tag):
        return False, "self_injected"
    if injected:
        return True, "unknown_injected_keyboard"
    return True, "physical_keyboard"


if IS_WINDOWS:
    class _MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", wintypes.POINT),
            ("mouseData", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    _HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class InputGuard:
    """Dedicated Win32 message-thread low-level hook listener. Never swallows user input."""

    def __init__(self, on_handback: Callable[[str], None]):
        self._on_handback = on_handback
        self._armed = threading.Event()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._dispatch_ev = threading.Event()
        self._pending_reason: str = ""
        self._reason_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._dispatch_thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._hook_ok = False
        self._last_heartbeat = 0.0
        self._mouse_cb = None
        self._kbd_cb = None
        self._mouse_hook = None
        self._kbd_hook = None

    @property
    def is_healthy(self) -> bool:
        return self._hook_ok and (time.monotonic() - self._last_heartbeat) < 5.0

    def arm(self) -> None:
        self._armed.set()

    def disarm(self) -> None:
        self._armed.clear()

    def start(self, timeout_sec: float = 2.0) -> bool:
        if not IS_WINDOWS:
            return False
        if self._thread and self._thread.is_alive():
            return self._hook_ok
        self._stop.clear()
        self._ready.clear()
        self._dispatch_ev.clear()
        self._dispatch_thread = threading.Thread(target=self._dispatch_loop, name="broker-handback-worker", daemon=True)
        self._dispatch_thread.start()
        self._thread = threading.Thread(target=self._run, name="broker-input-guard", daemon=True)
        self._thread.start()
        self._ready.wait(timeout_sec)
        return self._hook_ok

    def stop(self) -> None:
        self._armed.clear()
        self._stop.set()
        self._dispatch_ev.set()
        if IS_WINDOWS and self._thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        if self._dispatch_thread and self._dispatch_thread.is_alive():
            self._dispatch_thread.join(timeout=1.0)

    def _trigger(self, reason: str) -> None:
        # Must stay ultra-fast inside WH_*_LL callback: only set atomic state & signal worker.
        self._armed.clear()
        self._pending_reason = reason
        self._dispatch_ev.set()

    def _dispatch_loop(self) -> None:
        while not self._stop.is_set():
            self._dispatch_ev.wait(timeout=0.5)
            if not self._dispatch_ev.is_set():
                continue
            self._dispatch_ev.clear()
            reason = self._pending_reason
            self._pending_reason = ""
            if reason and not self._stop.is_set():
                try:
                    self._on_handback(reason)
                except Exception:
                    pass

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = int(kernel32.GetCurrentThreadId())

        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HANDLE
        user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]

        def _mouse_proc(n_code: int, w_param: int, l_param: int) -> int:
            if n_code >= 0 and self._armed.is_set():
                if w_param in (
                    WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_RBUTTONDOWN,
                    WM_MBUTTONDOWN, WM_MOUSEWHEEL, WM_MOUSEHWHEEL,
                ):
                    info = ctypes.cast(l_param, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                    trip, reason = should_handback_mouse(
                        flags=int(info.flags),
                        extra_info=int(info.dwExtraInfo),
                        self_tag=SELF_INJECT_TAG,
                        armed=True,
                    )
                    if trip:
                        self._trigger(reason)
            return user32.CallNextHookEx(self._mouse_hook, n_code, w_param, l_param)

        def _kbd_proc(n_code: int, w_param: int, l_param: int) -> int:
            if n_code >= 0 and self._armed.is_set():
                if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, WM_SYSKEYUP):
                    info = ctypes.cast(l_param, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                    trip, reason = should_handback_keyboard(
                        vk_code=int(info.vkCode),
                        flags=int(info.flags),
                        extra_info=int(info.dwExtraInfo),
                        self_tag=SELF_INJECT_TAG,
                        armed=True,
                    )
                    if trip:
                        self._trigger(reason)
            return user32.CallNextHookEx(self._kbd_hook, n_code, w_param, l_param)

        self._mouse_cb = _HOOKPROC(_mouse_proc)
        self._kbd_cb = _HOOKPROC(_kbd_proc)
        self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_cb, None, 0)
        self._kbd_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kbd_cb, None, 0)
        self._hook_ok = bool(self._mouse_hook and self._kbd_hook)
        self._last_heartbeat = time.monotonic()
        self._ready.set()

        msg = wintypes.MSG()
        # Use PeekMessage loop with tiny sleep so heartbeat stays fresh even when idle.
        while not self._stop.is_set():
            self._last_heartbeat = time.monotonic()
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == WM_QUIT:
                    self._stop.set()
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            time.sleep(0.01)

        if self._mouse_hook:
            user32.UnhookWindowsHookEx(self._mouse_hook)
            self._mouse_hook = None
        if self._kbd_hook:
            user32.UnhookWindowsHookEx(self._kbd_hook)
            self._kbd_hook = None
        self._hook_ok = False
