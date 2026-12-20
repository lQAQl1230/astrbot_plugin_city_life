"""Loud-failure crash & incident notifier (SQLite log + Windows Toast + AstrBot callback)."""

from __future__ import annotations

import platform
import subprocess
from collections.abc import Awaitable, Callable
from typing import Any

from .storage import CityLifeStorage

try:
    from astrbot.api import logger
except ImportError:
    class _NullLogger:
        def debug(self, *args, **kwargs): pass
        def info(self, *args, **kwargs): pass
        def warning(self, *args, **kwargs): pass
        def error(self, *args, **kwargs): pass
        def exception(self, *args, **kwargs): pass
    logger = _NullLogger()

AlertCallback = Callable[[str, str], Awaitable[None]]


class IncidentNotifier:
    """Never allow silent failures: logs incidents, triggers Windows Toast, and pushes chat alerts."""

    def __init__(self, storage: CityLifeStorage, enable_desktop_toast: bool = True) -> None:
        self.storage = storage
        self.enable_desktop_toast = enable_desktop_toast
        self._callbacks: list[AlertCallback] = []

    def register_callback(self, cb: AlertCallback) -> None:
        if cb not in self._callbacks:
            self._callbacks.append(cb)

    async def report_error(
        self,
        component: str,
        message: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """Record incident and dispatch loud alerts (desktop toast + async chat callbacks)."""
        self.storage.log_incident("ERROR", component, message, detail)
        logger.error("[%s] %s", component, message)
        if self.enable_desktop_toast:
            self._send_desktop_toast(f"CityLife 异常告警 ({component})", message)
        for cb in list(self._callbacks):
            try:
                await cb(component, message)
            except Exception as exc:  # pragma: no cover
                logger.warning("Alert callback failed: %s", exc)

    def _send_desktop_toast(self, title: str, message: str) -> None:
        """Show a non-blocking Windows balloon/toast notification when running on Windows."""
        if platform.system() != "Windows":
            return
        safe_title = title.replace("'", "''")[:80]
        safe_msg = message.replace("'", "''").replace("\n", " ")[:180]
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$n = New-Object System.Windows.Forms.NotifyIcon; "
            "$n.Icon = [System.Drawing.SystemIcons]::Warning; "
            "$n.Visible = $true; "
            f"$n.ShowBalloonTip(5000, '{safe_title}', '{safe_msg}', "
            "[System.Windows.Forms.ToolTipIcon]::Warning); "
            "Start-Sleep -Seconds 2; $n.Dispose()"
        )
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except Exception as exc:  # pragma: no cover
            logger.debug("Desktop toast skipped: %s", exc)
