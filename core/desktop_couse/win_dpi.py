"""Per-Monitor DPI v2 helpers, virtual desktop coordinates, and Win32 window identity."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
import sys
import time

IS_WINDOWS = sys.platform == "win32"

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DESKTOP_READOBJECTS = 0x0001
UOI_NAME = 2


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


@dataclass(frozen=True)
class MonitorInfo:
    device: str
    bounds: Rect
    work_area: Rect
    primary: bool
    dpi: int


@dataclass(frozen=True)
class WindowIdentity:
    hwnd: int
    pid: int
    proc_start_filetime: int
    exe_path: str
    exe_name: str
    title: str
    class_name: str
    rect: Rect
    dpi: int


def init_per_monitor_dpi_v2() -> str:
    """Declare Per-Monitor DPI Awareness V2; returns actual level ('v2', 'v1', or 'unaware')."""
    if not IS_WINDOWS:
        return "unaware"
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return "v2"
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        if shcore.SetProcessDpiAwareness(2) == 0:
            return "v1"
    except Exception:
        pass
    return "unaware"


def get_virtual_screen_rect() -> Rect:
    """Return full virtual desktop rectangle in physical pixels (may have negative origin)."""
    if not IS_WINDOWS:
        return Rect(0, 0, 1920, 1080)
    u = ctypes.windll.user32
    u.GetSystemMetrics.argtypes = [ctypes.c_int]
    u.GetSystemMetrics.restype = ctypes.c_int
    x = u.GetSystemMetrics(SM_XVIRTUALSCREEN)
    y = u.GetSystemMetrics(SM_YVIRTUALSCREEN)
    w = u.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    h = u.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return Rect(x, y, x + w, y + h)


def normalize_to_sendinput_abs(x: int, y: int, vscreen: Rect) -> tuple[int, int]:
    """Convert virtual-desktop physical pixel (x, y) to SendInput ABSOLUTE [0..65535]."""
    if vscreen.width <= 1 or vscreen.height <= 1:
        raise ValueError("Invalid virtual screen dimensions")
    clamped_x = min(max(int(x), vscreen.left), vscreen.right - 1)
    clamped_y = min(max(int(y), vscreen.top), vscreen.bottom - 1)
    nx = round((clamped_x - vscreen.left) * 65535 / (vscreen.width - 1))
    ny = round((clamped_y - vscreen.top) * 65535 / (vscreen.height - 1))
    return int(nx), int(ny)


def is_point_inside_virtual_screen(x: int, y: int, vscreen: Rect) -> bool:
    return vscreen.contains(int(x), int(y))


def scale_logical_to_physical(value: float, dpi: int) -> int:
    if dpi <= 0:
        raise ValueError("DPI must be positive")
    return round(value * (dpi / 96.0))


def scale_physical_to_logical(value: float, dpi: int) -> float:
    if dpi <= 0:
        raise ValueError("DPI must be positive")
    return value * (96.0 / dpi)


if IS_WINDOWS:
    class _MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    class _LASTINPUTINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("dwTime", wintypes.DWORD),
        ]

    _MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
    )


def enum_monitors() -> list[MonitorInfo]:
    """Enumerate all monitors with physical bounds and per-monitor DPI."""
    if not IS_WINDOWS:
        return []
    user32 = ctypes.windll.user32
    shcore = getattr(ctypes.windll, "shcore", None)
    results: list[MonitorInfo] = []

    def _cb(hmon, _hdc, _lprect, _lparam):
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return True
        dpi_x = wintypes.UINT(96)
        dpi_y = wintypes.UINT(96)
        if shcore is not None:
            try:
                shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
            except Exception:
                pass
        r = info.rcMonitor
        w = info.rcWork
        results.append(MonitorInfo(
            device=info.szDevice,
            bounds=Rect(r.left, r.top, r.right, r.bottom),
            work_area=Rect(w.left, w.top, w.right, w.bottom),
            primary=bool(info.dwFlags & 1),
            dpi=int(dpi_x.value or 96),
        ))
        return True

    user32.EnumDisplayMonitors(None, None, _MONITORENUMPROC(_cb), 0)
    return results


def is_desktop_locked() -> bool:
    """Return True if desktop is locked, on UAC secure desktop, or non-default input desktop."""
    if not IS_WINDOWS:
        return False
    user32 = ctypes.windll.user32
    user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    handle = user32.OpenInputDesktop(0, False, DESKTOP_READOBJECTS)
    if not handle:
        return True
    try:
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        ok = user32.GetUserObjectInformationW(
            handle, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)
        )
        return (not ok) or (buf.value.lower() != "default")
    finally:
        user32.CloseDesktop(handle)


def get_system_idle_seconds() -> float:
    """Seconds since last user input according to GetLastInputInfo."""
    if not IS_WINDOWS:
        return 0.0
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
    user32.GetLastInputInfo.restype = wintypes.BOOL
    kernel32.GetTickCount.argtypes = []
    kernel32.GetTickCount.restype = wintypes.DWORD
    lii = _LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    tick = kernel32.GetTickCount()
    elapsed_ms = (tick - lii.dwTime) & 0xFFFFFFFF
    return elapsed_ms / 1000.0


def _query_process_identity(pid: int) -> tuple[str, int]:
    """Return (canonical_exe_path, creation_filetime) for pid using limited query rights."""
    if not IS_WINDOWS or pid <= 0:
        return "", 0
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return "", 0
    try:
        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        exe_path = ""
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            exe_path = buf.value
        ct = wintypes.FILETIME()
        et = wintypes.FILETIME()
        kt = wintypes.FILETIME()
        ut = wintypes.FILETIME()
        start_ft = 0
        if kernel32.GetProcessTimes(handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
            start_ft = (ct.dwHighDateTime << 32) | ct.dwLowDateTime
        return exe_path, start_ft
    finally:
        kernel32.CloseHandle(handle)


def get_window_identity(hwnd: int) -> WindowIdentity | None:
    """Capture full verifiable window identity (HWND, PID, start time, exe path, rect, DPI)."""
    if not IS_WINDOWS or not hwnd:
        return None
    user32 = ctypes.windll.user32
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetDpiForWindow.argtypes = [wintypes.HWND]
    user32.GetDpiForWindow.restype = wintypes.UINT
    if not user32.IsWindow(wintypes.HWND(hwnd)):
        return None
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    exe_path, start_ft = _query_process_identity(int(pid.value))
    title_buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(wintypes.HWND(hwnd), title_buf, len(title_buf))
    cls_buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(wintypes.HWND(hwnd), cls_buf, len(cls_buf))
    rc = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rc))
    dpi = 96
    try:
        dpi = int(user32.GetDpiForWindow(wintypes.HWND(hwnd)) or 96)
    except Exception:
        pass
    exe_name = Path(exe_path).name.casefold() if exe_path else ""
    return WindowIdentity(
        hwnd=int(hwnd),
        pid=int(pid.value),
        proc_start_filetime=start_ft,
        exe_path=exe_path,
        exe_name=exe_name,
        title=title_buf.value,
        class_name=cls_buf.value,
        rect=Rect(rc.left, rc.top, rc.right, rc.bottom),
        dpi=dpi,
    )


def get_foreground_identity() -> WindowIdentity | None:
    if not IS_WINDOWS:
        return None
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = wintypes.HWND
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    return get_window_identity(int(hwnd))


def get_cursor_pos_phys() -> tuple[int, int]:
    if not IS_WINDOWS:
        return (0, 0)
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def wait_for_window_by_pid(pid: int, timeout_sec: float = 5.0) -> WindowIdentity | None:
    """Wait until a visible top-level window belonging to pid appears."""
    if not IS_WINDOWS:
        return None
    user32 = ctypes.windll.user32
    deadline = time.monotonic() + timeout_sec
    found: list[int] = []

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        wpid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if int(wpid.value) == int(pid):
            rc = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rc))
            if (rc.right - rc.left) >= 120 and (rc.bottom - rc.top) >= 80:
                found.append(int(hwnd))
                return False
        return True

    cb = enum_proc(_cb)
    while time.monotonic() < deadline:
        found.clear()
        user32.EnumWindows(cb, 0)
        if found:
            return get_window_identity(found[0])
        time.sleep(0.1)
    return None
