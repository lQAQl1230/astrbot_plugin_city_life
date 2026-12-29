import re
import sys
from pathlib import Path

from .app_registry import APPS, IGNORE, L1, WEGAME


def steam_name(path):
    path = Path(path)
    if not path.is_absolute() or path.anchor.startswith("\\") or ".." in path.parts:
        return
    for folder in path.parents:
        root = folder.parent.parent
        if folder.parent.name.lower() != "common" or root.name.lower() != "steamapps":
            continue
        for file in root.glob("appmanifest_*.acf"):
            if not re.fullmatch(r"appmanifest_[0-9]+\.acf",file.name,re.I):
                continue
            try:
                if file.is_symlink() or not file.is_file() or file.stat().st_size > 262144:
                    continue
                with file.open("rb") as stream:
                    raw = stream.read(262145)
                if len(raw) > 262144:
                    continue
                pairs = re.findall(r'^\s*"(name|installdir)"\s+"([^"\\\r\n]+)"\s*$',
                                   raw.decode("utf8"), re.M | re.I)
                fields = {k.lower(): v for k, v in pairs}
                if len(pairs) == 2 and fields.get("installdir","").casefold() == folder.name.casefold():
                    name = fields.get("name","").strip()
                    if name and len(name)<=80 and "/" not in name and name.isprintable():
                        return name
            except (OSError, UnicodeError):
                continue
        break


class Desktop:
    def __init__(self):
        import ctypes
        import psutil
        from ctypes import wintypes
        self.c, self.ps, self.w = ctypes, psutil, wintypes
        self.gui = ctypes.windll.user32
        self.gui.GetForegroundWindow.restype = wintypes.HWND
        self.gui.GetWindow.restype = wintypes.HWND
        self.gui.MonitorFromWindow.restype = wintypes.HANDLE

    def locked(self):
        c = self.c
        user = c.windll.user32
        user.OpenInputDesktop.restype = c.c_void_p
        handle = user.OpenInputDesktop(0, False, 1)
        if not handle:
            return True
        try:
            name = c.create_unicode_buffer(256)
            needed = c.c_ulong()
            ok = user.GetUserObjectInformationW(c.c_void_p(handle), 2, name, c.sizeof(name), c.byref(needed))
            return not ok or name.value.lower() != "default"
        finally:
            user.CloseDesktop(c.c_void_p(handle))

    def foreground(self):
        g, c, w = self.gui, self.c, self.w
        h = w.HWND(g.GetForegroundWindow())
        if not h or not g.IsWindowVisible(h) or g.IsIconic(h) or g.GetWindow(h, 4):
            return None, True
        rect = w.RECT()
        if not g.GetWindowRect(h,c.byref(rect)):
            return None, True
        if rect.right-rect.left < 100 or rect.bottom-rect.top < 80 or g.GetWindowLongW(h,-20) & 0x80:
            return None, True
        class Info(c.Structure):
            _fields_ = [("size",w.DWORD),("monitor",w.RECT),("work",w.RECT),("flags",w.DWORD)]
        info = Info()
        info.size = c.sizeof(info)
        monitor = w.HANDLE(g.MonitorFromWindow(h,2))
        full = True
        if monitor and g.GetMonitorInfoW(monitor,c.byref(info)):
            full = any(rect.left <= r.left and rect.top <= r.top and
                       rect.right >= r.right and rect.bottom >= r.bottom
                       for r in (info.monitor,info.work))
        pid = w.DWORD()
        g.GetWindowThreadProcessId(h,c.byref(pid))
        return pid.value, full

    def name(self, pid):
        # Toolhelp returns base names without querying executable paths.
        c = self.c
        class Entry(c.Structure):
            _fields_ = [(k, c.c_ulong) for k in ("size","usage","pid")] + [
                ("heap", c.c_size_t), ("other", c.c_ulong * 5), ("exe", c.c_wchar * 260)]
        k = c.windll.kernel32
        k.CreateToolhelp32Snapshot.restype = c.c_void_p
        h = c.c_void_p(k.CreateToolhelp32Snapshot(2, 0))
        try:
            row = Entry()
            row.size = c.sizeof(row)
            ok = k.Process32FirstW(h, c.byref(row))
            while ok:
                if row.pid == pid:
                    return row.exe
                ok = k.Process32NextW(h, c.byref(row))
            raise OSError()
        finally:
            k.CloseHandle(h)

    def path(self, pid):
        return self.ps.Process(pid).exe()

    def idle(self):
        c = self.c
        data = (c.c_uint * 2)(8, 0)
        if not c.windll.user32.GetLastInputInfo(c.byref(data)):
            raise OSError()
        return ((c.windll.kernel32.GetTickCount()-data[1]) & 0xffffffff) // 1000


def probe_foreground(enabled_apps: set[str], *, platform_override=None, desktop=None):
    fallback = dict(available=False, reason="unsupported_or_missing_deps", active=None,
                    fullscreen=False, locked=False, idle_sec=None)
    try:
        if (platform_override or sys.platform).lower() not in ("win32", "windows"):
            return fallback
        d = desktop or Desktop()
        result = dict(fallback, available=True, reason="", locked=d.locked())
        if result["locked"]:
            return result
        pid, result["fullscreen"] = d.foreground()
        if not pid or not enabled_apps:
            return result
        exe = d.name(pid).lower()
        if exe in L1:
            key = L1[exe]
            if key not in enabled_apps:
                return result
            label = APPS[key]["name"]
            result["idle_sec"] = d.idle()
        elif exe in IGNORE or any(x in exe for x in ("launcher","tenprotect","sguard","anticheat","crash","helper","daemon","bootstrap","easyanti","unins")):
            return result
        elif exe in WEGAME and "wegame" in enabled_apps:
            key, label = "wegame", WEGAME[exe]
        elif "steam" in enabled_apps:
            key, label = "steam", steam_name(d.path(pid))
        else:
            label = None
        if label:
            result["active"] = dict(app_id=key, category=APPS[key]["category"], label=label)
        else:
            result["reason"] = "未识别，可使用手动标记"
        return result
    except Exception:
        return fallback
