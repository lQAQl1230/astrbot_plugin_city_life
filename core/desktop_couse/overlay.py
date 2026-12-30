"""Native Win32 multi-window layered Overlay HUD (zero third-party deps, zero focus steal).

Window layout (inspired by Skydive's multi-window layered architecture, without its 364MB cost):
  1. cursor_win (92x92): translucent anti-aliased pet-colored ring + handback grey dot.
  2. pill_win (dynamic width x 46): top-center status capsule ("XX 借用中 · 动鼠标或按 Esc 收回").

Strict Win32 flags: WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
(Intentionally NOT mixed with WS_EX_NOREDIRECTIONBITMAP to avoid black-screen compositing glitches.)
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import queue
import threading
import time

from .custom_cursor import load_custom_cursor
from .win_dpi import IS_WINDOWS, enum_monitors, get_virtual_screen_rect

WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

OVERLAY_EX_STYLE = WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE

SW_SHOWNOACTIVATE = 4
SW_HIDE = 0
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
HWND_TOPMOST = ctypes.c_void_p(-1)

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
BI_RGB = 0
DIB_RGB_COLORS = 0

DT_CENTER = 0x00000001
DT_VCENTER = 0x00000004
DT_SINGLELINE = 0x00000020
TRANSPARENT_BK = 1

CURSOR_WIN_SIZE = 72
DEFAULT_ARROW_SIZE = 32

LRESULT = ctypes.c_ssize_t

if IS_WINDOWS:
    class _BLENDFUNCTION(ctypes.Structure):
        _fields_ = [
            ("BlendOp", ctypes.c_ubyte),
            ("BlendFlags", ctypes.c_ubyte),
            ("SourceConstantAlpha", ctypes.c_ubyte),
            ("AlphaFormat", ctypes.c_ubyte),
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

    _WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]


def _point_in_poly(px: float, py: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-9) + xi):
            inside = not inside
        j = i
    return inside


def _dist_to_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom <= 1e-9:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / denom))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def build_arrow_bgra(
    win_size: int,
    rgb: tuple[int, int, int],
    *,
    arrow_height: float = 32.0,
    hotspot: tuple[int, int] = (4, 3),
    alpha_scale: float = 1.0,
    grey_mode: bool = False,
) -> bytes:
    """Render a crisp anti-aliased Windows-style pointer arrow (premultiplied BGRA).

    Tip (hotspot) sits at `hotspot` inside the `win_size x win_size` bitmap so the
    pointer lands accurately on the target coordinate like a real cursor.
    """
    fill_rgb = (148, 163, 184) if grey_mode else rgb
    outline_rgb = (15, 23, 42)
    h = max(18.0, min(float(win_size) - 12.0, float(arrow_height)))
    s = h / 24.0
    hx, hy = hotspot
    # Classic clean OS pointer polygon (normalized to height=24, tip at 0,0)
    raw_poly = [
        (0.0, 0.0),
        (0.0, 20.5),
        (5.0, 16.0),
        (8.6, 23.6),
        (11.6, 22.1),
        (8.1, 14.6),
        (14.5, 14.6),
    ]
    poly = [(hx + px * s, hy + py * s) for px, py in raw_poly]
    outline_w = max(1.15, 1.3 * (s / 1.25))
    buf = bytearray(win_size * win_size * 4)

    for y in range(win_size):
        row_off = y * win_size * 4
        py = y + 0.5
        for x in range(win_size):
            px = x + 0.5
            inside = _point_in_poly(px, py, poly)
            min_d = 999.0
            n = len(poly)
            for i in range(n):
                ax, ay = poly[i]
                bx, by = poly[(i + 1) % n]
                d = _dist_to_segment(px, py, ax, ay, bx, by)
                if d < min_d:
                    min_d = d
            if not inside and min_d > outline_w + 1.8:
                continue

            # Subtle soft drop shadow below-right for crisp readability over light/dark backgrounds
            r = g = b = 0.0
            a = 0.0
            if inside:
                # Tiny top-left sheen gives the pale-blue pointer a clean glass feel
                sheen = max(0.0, min(1.0, 1.0 - (py - hy) / (h * 1.1))) * 0.22
                fr = fill_rgb[0] + (255 - fill_rgb[0]) * sheen
                fg = fill_rgb[1] + (255 - fill_rgb[1]) * sheen
                fb = fill_rgb[2] + (255 - fill_rgb[2]) * sheen
                if min_d <= outline_w * 0.55:
                    r, g, b = outline_rgb
                    a = 0.96
                elif min_d <= outline_w * 0.55 + 1.0:
                    mix = min_d - outline_w * 0.55
                    r = outline_rgb[0] * (1.0 - mix) + fr * mix
                    g = outline_rgb[1] * (1.0 - mix) + fg * mix
                    b = outline_rgb[2] * (1.0 - mix) + fb * mix
                    a = 0.96
                else:
                    r, g, b = fr, fg, fb
                    a = 0.94
            else:
                if min_d <= outline_w + 0.5:
                    cov = max(0.0, min(1.0, outline_w + 0.5 - min_d))
                    r, g, b = outline_rgb
                    a = 0.92 * cov
                else:
                    glow = max(0.0, 1.0 - (min_d - (outline_w + 0.5)) / 1.3)
                    r, g, b = fill_rgb
                    a = glow * 0.24
            a *= max(0.0, min(1.0, alpha_scale))
            if a <= 0.004:
                continue
            idx = row_off + x * 4
            buf[idx] = int(round(b * a))
            buf[idx + 1] = int(round(g * a))
            buf[idx + 2] = int(round(r * a))
            buf[idx + 3] = int(round(a * 255))
    return bytes(buf)


def _blit_custom_into_canvas(
    win_size: int,
    src_w: int,
    src_h: int,
    src_bgra: bytes,
    *,
    grey_mode: bool = False,
) -> bytes:
    """Blit a user-supplied premultiplied BGRA sprite into a win_size x win_size canvas."""
    buf = bytearray(win_size * win_size * 4)
    ox = 4
    oy = 4
    for y in range(min(src_h, win_size - oy)):
        for x in range(min(src_w, win_size - ox)):
            si = (y * src_w + x) * 4
            di = ((y + oy) * win_size + (x + ox)) * 4
            b, g, r, a = src_bgra[si], src_bgra[si + 1], src_bgra[si + 2], src_bgra[si + 3]
            if grey_mode and a > 0:
                lum = int((0.299 * r + 0.587 * g + 0.114 * b) * 0.75)
                buf[di] = lum
                buf[di + 1] = lum
                buf[di + 2] = lum
                buf[di + 3] = int(a * 0.75)
            else:
                buf[di] = b
                buf[di + 1] = g
                buf[di + 2] = r
                buf[di + 3] = a
    return bytes(buf)


def build_cursor_bgra(
    win_size: int,
    rgb: tuple[int, int, int],
    *,
    style: str = "arrow",
    cursor_size: int = DEFAULT_ARROW_SIZE,
    grey_mode: bool = False,
) -> tuple[bytes, tuple[int, int]]:
    """Unified cursor skin builder (supports arrow, ring, and user custom RGBA sprite).

    Returns (bgra_bytes, (hotspot_x, hotspot_y)).
    """
    if style == "custom":
        loaded = load_custom_cursor()
        if loaded is not None:
            cw, ch, (hx, hy), raw = loaded
            canvas = _blit_custom_into_canvas(win_size, cw, ch, raw, grey_mode=grey_mode)
            return canvas, (hx + 4, hy + 4)
    if style == "ring":
        rad = max(12.0, min(26.0, cursor_size * 0.55))
        data = build_ring_bgra(
            win_size, rgb, radius=rad, thickness=3.0, dot_radius=4.0, grey_dot_only=grey_mode
        )
        return data, (win_size // 2, win_size // 2)
    # Default "arrow" (and fallback when "custom" skin slot has no user image yet).
    hotspot = (6, 5)
    arrow_h = cursor_size * 0.85 if grey_mode else cursor_size
    data = build_arrow_bgra(win_size, rgb, arrow_height=arrow_h, hotspot=hotspot, grey_mode=grey_mode)
    return data, hotspot


def build_ring_bgra(
    size: int,
    rgb: tuple[int, int, int],
    *,
    radius: float = 24.0,
    thickness: float = 4.0,
    dot_radius: float = 5.0,
    alpha_scale: float = 1.0,
    grey_dot_only: bool = False,
) -> bytes:
    """Render an anti-aliased premultiplied BGRA cursor ring bitmap."""
    r_c, g_c, b_c = (148, 163, 184) if grey_dot_only else rgb
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    buf = bytearray(size * size * 4)
    half_t = thickness / 2.0

    for y in range(size):
        dy = y - cy
        row_off = y * size * 4
        for x in range(size):
            dx = x - cx
            dist = math.sqrt(dx * dx + dy * dy)
            a = 0.0
            if grey_dot_only:
                edge = dot_radius - dist
                if edge > -1.0:
                    a = max(0.0, min(1.0, edge + 0.5)) * 0.9
            else:
                # Crisp outer glowing ring + soft halo + subtle center dot.
                ring_dist = abs(dist - radius)
                if ring_dist < half_t + 1.2:
                    ring_a = max(0.0, min(1.0, (half_t + 0.6 - ring_dist)))
                    a = max(a, ring_a * 0.92)
                if ring_dist < half_t + 9.0:
                    halo = max(0.0, 1.0 - ring_dist / (half_t + 9.0))
                    a = max(a, (halo * halo) * 0.28)
                dot_edge = dot_radius - dist
                if dot_edge > -1.0:
                    a = max(a, max(0.0, min(1.0, dot_edge + 0.5)) * 0.85)
            a *= max(0.0, min(1.0, alpha_scale))
            if a <= 0.002:
                continue
            ai = int(round(a * 255))
            idx = row_off + x * 4
            buf[idx] = int(round(b_c * a))      # B premul
            buf[idx + 1] = int(round(g_c * a))  # G premul
            buf[idx + 2] = int(round(r_c * a))  # R premul
            buf[idx + 3] = ai                   # A
    return bytes(buf)


def build_rounded_pill_bgra(
    width: int,
    height: int,
    border_rgb: tuple[int, int, int],
    *,
    bg_rgb: tuple[int, int, int] = (15, 23, 42),
    bg_alpha: float = 0.90,
    border_width: float = 2.0,
) -> bytearray:
    """Create a crisp anti-aliased rounded capsule bitmap (premultiplied BGRA)."""
    buf = bytearray(width * height * 4)
    rad = height / 2.0
    for y in range(height):
        row_off = y * width * 4
        for x in range(width):
            # Signed distance to rounded pill capsule
            px = min(max(x + 0.5, rad), width - rad)
            py = rad
            dx = (x + 0.5) - px
            dy = (y + 0.5) - py
            dist = math.sqrt(dx * dx + dy * dy) - rad
            if dist > 1.0:
                continue
            cov = max(0.0, min(1.0, 0.5 - dist))
            # Border zone: inner distance from edge in [0, border_width]
            in_edge = -dist
            if in_edge <= border_width + 0.6:
                b_mix = max(0.0, min(1.0, border_width + 0.3 - in_edge))
                r = bg_rgb[0] * (1.0 - b_mix) + border_rgb[0] * b_mix
                g = bg_rgb[1] * (1.0 - b_mix) + border_rgb[1] * b_mix
                b = bg_rgb[2] * (1.0 - b_mix) + border_rgb[2] * b_mix
                a = (bg_alpha * (1.0 - b_mix) + 0.98 * b_mix) * cov
            else:
                r, g, b = bg_rgb
                a = bg_alpha * cov
            idx = row_off + x * 4
            buf[idx] = int(round(b * a))
            buf[idx + 1] = int(round(g * a))
            buf[idx + 2] = int(round(r * a))
            buf[idx + 3] = int(round(a * 255))
    return buf


def _monitor_work_area(target_rect=None) -> tuple[int, int, int, int, int]:
    """Return (left, top, right, bottom, dpi) of the monitor work area for target_rect or primary."""
    monitors = enum_monitors()
    if target_rect is not None:
        tcx, tcy = target_rect.center
        for m in monitors:
            if m.bounds.contains(tcx, tcy):
                w = m.work_area
                return w.left, w.top, w.right, w.bottom, m.dpi
    for m in monitors:
        if m.primary:
            w = m.work_area
            return w.left, w.top, w.right, w.bottom, m.dpi
    vs = get_virtual_screen_rect()
    return vs.left, vs.top, vs.right, vs.bottom, 96


def _monitor_work_top_center(target_rect=None) -> tuple[int, int, int]:
    """Return (center_x, top_y, dpi) of the monitor containing target_rect (or primary)."""
    l, t, r, _b, dpi = _monitor_work_area(target_rect)
    return (l + r) // 2, t, dpi


class OverlayHUD:
    """Thread-safe controller for the two lightweight Win32 layered overlay windows."""

    def __init__(self, *, cursor_style: str = "arrow", cursor_size: int = DEFAULT_ARROW_SIZE):
        self._q: queue.Queue[tuple] = queue.Queue()
        self._stop = threading.Event()
        self._interrupt = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._wndproc_ref = None
        self._ok = False
        self._cursor_style = cursor_style if cursor_style in {"arrow", "ring", "custom"} else "arrow"
        self._cursor_size = max(18, min(56, int(cursor_size)))

    def start(self, timeout_sec: float = 2.0) -> bool:
        if not IS_WINDOWS:
            return False
        if self._thread and self._thread.is_alive():
            return self._ok
        self._stop.clear()
        self._interrupt.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="broker-overlay-hud", daemon=True)
        self._thread.start()
        self._ready.wait(timeout_sec)
        return self._ok

    def stop(self) -> None:
        self._stop.set()
        self._interrupt.set()
        self._q.put(("quit",))
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def show_pill(self, text: str, rgb: tuple[int, int, int], *, target_rect=None) -> None:
        self._q.put(("pill_show", text, rgb, target_rect))

    def hide_pill(self) -> None:
        self._q.put(("pill_hide",))

    def move_cursor(
        self,
        x: int,
        y: int,
        rgb: tuple[int, int, int],
        *,
        animate_sec: float = 0.32,
        style: str | None = None,
        size: int | None = None,
    ) -> None:
        self._q.put((
            "cursor_move",
            int(x),
            int(y),
            rgb,
            float(animate_sec),
            style or self._cursor_style,
            int(size or self._cursor_size),
        ))

    def show_handback(
        self,
        x: int,
        y: int,
        text: str = "已交还",
        *,
        target_rect=None,
        style: str | None = None,
        size: int | None = None,
    ) -> None:
        self._interrupt.set()
        self._q.put((
            "handback",
            int(x),
            int(y),
            text,
            target_rect,
            style or self._cursor_style,
            int(size or self._cursor_size),
        ))

    def show_report_card(
        self,
        title: str,
        line1: str,
        line2: str,
        rgb: tuple[int, int, int],
        *,
        duration_sec: float = 5.0,
        target_rect=None,
    ) -> None:
        """Show a bottom-right non-focus-stealing light report card (only after normal completion)."""
        self._q.put(("report_card", title, line1, line2, rgb, float(duration_sec), target_rect))

    def hide_cursor(self) -> None:
        self._q.put(("cursor_hide",))

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.UpdateLayeredWindow.argtypes = [
            wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
            wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
            ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
        ]
        user32.UpdateLayeredWindow.restype = wintypes.BOOL
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT]
        user32.DrawTextW.restype = ctypes.c_int
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.CreateFontW.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR,
        ]
        gdi32.CreateFontW.restype = wintypes.HFONT
        gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.SetBkMode.restype = ctypes.c_int
        gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
        gdi32.SetTextColor.restype = wintypes.COLORREF
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL

        def _wndproc(hwnd, msg, wp, lp):
            return user32.DefWindowProcW(hwnd, msg, wp, lp)

        self._wndproc_ref = _WNDPROC(_wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"CityLife59Overlay_{threading.get_ident()}"

        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassExW(ctypes.byref(wc))

        cursor_hwnd = user32.CreateWindowExW(
            OVERLAY_EX_STYLE, cls_name, "CityLife59Cursor", WS_POPUP,
            0, 0, CURSOR_WIN_SIZE, CURSOR_WIN_SIZE, None, None, hinst, None,
        )
        pill_hwnd = user32.CreateWindowExW(
            OVERLAY_EX_STYLE, cls_name, "CityLife59Pill", WS_POPUP,
            0, 0, 320, 48, None, None, hinst, None,
        )
        self._ok = bool(cursor_hwnd and pill_hwnd)
        self._ready.set()
        if not self._ok:
            return

        def _push_bgra(hwnd, x: int, y: int, w: int, h: int, bgra: bytes) -> None:
            hdc_screen = user32.GetDC(None)
            hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            bits = ctypes.c_void_p()
            hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
            if not hbmp:
                gdi32.DeleteDC(hdc_mem)
                user32.ReleaseDC(None, hdc_screen)
                return
            ctypes.memmove(bits, bgra, len(bgra))
            old = gdi32.SelectObject(hdc_mem, hbmp)
            pt_dst = wintypes.POINT(int(x), int(y))
            pt_src = wintypes.POINT(0, 0)
            sz = wintypes.SIZE(int(w), int(h))
            bf = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            user32.UpdateLayeredWindow(
                hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz),
                hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(bf), ULW_ALPHA,
            )
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
            gdi32.SelectObject(hdc_mem, old)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None, hdc_screen)

        def _render_pill(text: str, rgb: tuple[int, int, int], target_rect=None) -> None:
            cx, top_y, dpi = _monitor_work_top_center(target_rect)
            scale = dpi / 96.0
            h = max(36, round(36 * scale))
            font_h = -max(14, round(13.5 * scale))
            # Estimate width cleanly (CJK chars ≈ 1.0x height, ASCII ≈ 0.52x).
            est_chars = sum(1.0 if ord(ch) > 127 else 0.52 for ch in text)
            w = max(round(120 * scale), min(round(760 * scale), round((est_chars * 14.5 + 42) * scale)))
            x = int(cx - w // 2)
            y = int(top_y + round(10 * scale))

            bgra = build_rounded_pill_bgra(w, h, rgb, border_width=max(1.5, 1.8 * scale))
            hdc_screen = user32.GetDC(None)
            hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            bits = ctypes.c_void_p()
            hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
            ctypes.memmove(bits, bytes(bgra), len(bgra))
            old_bmp = gdi32.SelectObject(hdc_mem, hbmp)

            hfont = gdi32.CreateFontW(
                font_h, 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI"
            )
            old_font = gdi32.SelectObject(hdc_mem, hfont)
            gdi32.SetBkMode(hdc_mem, TRANSPARENT_BK)
            gdi32.SetTextColor(hdc_mem, 0x00F9FAFB)  # BGR white-ish
            rc = wintypes.RECT(0, 0, w, h)
            user32.DrawTextW(hdc_mem, text, -1, ctypes.byref(rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)

            # GDI DrawText leaves alpha=0 on written glyph pixels; restore alpha=255 where luminance increased.
            raw = ctypes.string_at(bits, w * h * 4)
            fixed = bytearray(raw)
            for i in range(0, len(fixed), 4):
                if fixed[i + 3] == 0 and (fixed[i] or fixed[i + 1] or fixed[i + 2]):
                    fixed[i + 3] = 255
                elif fixed[i + 3] < 245 and (fixed[i] > 210 and fixed[i + 1] > 210 and fixed[i + 2] > 210):
                    fixed[i + 3] = 255
            ctypes.memmove(bits, bytes(fixed), len(fixed))

            pt_dst = wintypes.POINT(x, y)
            pt_src = wintypes.POINT(0, 0)
            sz = wintypes.SIZE(w, h)
            bf = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            user32.UpdateLayeredWindow(
                pill_hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz),
                hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(bf), ULW_ALPHA,
            )
            user32.SetWindowPos(pill_hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
            gdi32.SelectObject(hdc_mem, old_font)
            gdi32.DeleteObject(hfont)
            gdi32.SelectObject(hdc_mem, old_bmp)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None, hdc_screen)

        def _render_report_card(title: str, line1: str, line2: str, rgb: tuple[int, int, int], target_rect=None) -> None:
            _l, _t, r_edge, b_edge, dpi = _monitor_work_area(target_rect)
            scale = dpi / 96.0
            w = round(310 * scale)
            h = round(92 * scale)
            x = int(r_edge - w - round(18 * scale))
            y = int(b_edge - h - round(18 * scale))

            bgra = build_rounded_pill_bgra(w, h, rgb, bg_alpha=0.92, border_width=max(1.5, 1.6 * scale))
            hdc_screen = user32.GetDC(None)
            hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            bits = ctypes.c_void_p()
            hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
            ctypes.memmove(bits, bytes(bgra), len(bgra))
            old_bmp = gdi32.SelectObject(hdc_mem, hbmp)

            hfont_b = gdi32.CreateFontW(-max(13, round(13 * scale)), 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
            hfont_s = gdi32.CreateFontW(-max(11, round(11.5 * scale)), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
            gdi32.SetBkMode(hdc_mem, TRANSPARENT_BK)
            pad = round(20 * scale)
            old_font = gdi32.SelectObject(hdc_mem, hfont_b)
            gdi32.SetTextColor(hdc_mem, 0x00F8FAFC)
            rc0 = wintypes.RECT(pad, round(10 * scale), w - pad, round(34 * scale))
            user32.DrawTextW(hdc_mem, title, -1, ctypes.byref(rc0), DT_VCENTER | DT_SINGLELINE)
            gdi32.SelectObject(hdc_mem, hfont_s)
            gdi32.SetTextColor(hdc_mem, 0x00E2E8F0)
            rc1 = wintypes.RECT(pad, round(36 * scale), w - pad, round(58 * scale))
            user32.DrawTextW(hdc_mem, line1, -1, ctypes.byref(rc1), DT_VCENTER | DT_SINGLELINE)
            gdi32.SetTextColor(hdc_mem, 0x00CBD5E1)
            rc2 = wintypes.RECT(pad, round(58 * scale), w - pad, round(80 * scale))
            user32.DrawTextW(hdc_mem, line2, -1, ctypes.byref(rc2), DT_VCENTER | DT_SINGLELINE)

            raw = ctypes.string_at(bits, w * h * 4)
            fixed = bytearray(raw)
            for i in range(0, len(fixed), 4):
                if fixed[i + 3] == 0 and (fixed[i] or fixed[i + 1] or fixed[i + 2]):
                    fixed[i + 3] = 255
                elif fixed[i + 3] < 245 and (fixed[i] > 190 and fixed[i + 1] > 190 and fixed[i + 2] > 190):
                    fixed[i + 3] = 255
            ctypes.memmove(bits, bytes(fixed), len(fixed))

            pt_dst = wintypes.POINT(x, y)
            pt_src = wintypes.POINT(0, 0)
            sz = wintypes.SIZE(w, h)
            bf = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            user32.UpdateLayeredWindow(
                pill_hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz),
                hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(bf), ULW_ALPHA,
            )
            user32.SetWindowPos(pill_hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
            gdi32.SelectObject(hdc_mem, old_font)
            gdi32.DeleteObject(hfont_b)
            gdi32.DeleteObject(hfont_s)
            gdi32.SelectObject(hdc_mem, old_bmp)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None, hdc_screen)

        cur_x, cur_y = _monitor_work_top_center()[:2]
        cur_y += 220
        msg = wintypes.MSG()
        while not self._stop.is_set():
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            try:
                cmd = self._q.get(timeout=0.03)
            except queue.Empty:
                continue
            kind = cmd[0]
            if kind == "quit":
                break
            elif kind == "pill_show":
                _render_pill(cmd[1], cmd[2], cmd[3] if len(cmd) > 3 else None)
            elif kind == "pill_hide":
                user32.ShowWindow(pill_hwnd, SW_HIDE)
            elif kind == "cursor_hide":
                user32.ShowWindow(cursor_hwnd, SW_HIDE)
            elif kind == "cursor_move":
                self._interrupt.clear()
                _, tx, ty, rgb, dur, c_style, c_size = cmd
                bitmap, (hx, hy) = build_cursor_bgra(
                    CURSOR_WIN_SIZE, rgb, style=c_style, cursor_size=c_size, grey_mode=False
                )
                steps = max(1, int(dur / 0.016))
                sx, sy = cur_x, cur_y
                for i in range(1, steps + 1):
                    if self._interrupt.is_set() or not self._q.empty() or self._stop.is_set():
                        break
                    t = i / steps
                    ease = 1.0 - (1.0 - t) ** 3
                    nx = round(sx + (tx - sx) * ease)
                    ny = round(sy + (ty - sy) * ease)
                    _push_bgra(cursor_hwnd, nx - hx, ny - hy, CURSOR_WIN_SIZE, CURSOR_WIN_SIZE, bitmap)
                    cur_x, cur_y = nx, ny
                    time.sleep(0.016)
            elif kind == "report_card":
                self._interrupt.clear()
                _, title, l1, l2, rgb, dur, t_rect = cmd
                user32.ShowWindow(cursor_hwnd, SW_HIDE)
                _render_report_card(title, l1, l2, rgb, t_rect)
                end_t = time.monotonic() + max(1.0, min(8.0, dur))
                while time.monotonic() < end_t and not self._interrupt.is_set() and not self._stop.is_set() and self._q.empty():
                    time.sleep(0.05)
                user32.ShowWindow(pill_hwnd, SW_HIDE)
            elif kind == "handback":
                self._interrupt.clear()
                _, hx_pos, hy_pos, text, t_rect, c_style, c_size = cmd
                dot, (hx, hy) = build_cursor_bgra(
                    CURSOR_WIN_SIZE, (148, 163, 184), style=c_style, cursor_size=c_size, grey_mode=True
                )
                _push_bgra(cursor_hwnd, hx_pos - hx, hy_pos - hy, CURSOR_WIN_SIZE, CURSOR_WIN_SIZE, dot)
                _render_pill(text, (148, 163, 184), t_rect)
                time.sleep(1.5)
                user32.ShowWindow(cursor_hwnd, SW_HIDE)
                user32.ShowWindow(pill_hwnd, SW_HIDE)

        user32.DestroyWindow(cursor_hwnd)
        user32.DestroyWindow(pill_hwnd)
        user32.UnregisterClassW(cls_name, hinst)
