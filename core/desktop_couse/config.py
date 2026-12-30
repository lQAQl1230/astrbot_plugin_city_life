"""Safety constants, Day 1 budget limits, and hard-forbidden boundaries."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = PKG_DIR.parent.parent
TEMPLATE_DIR = PLUGIN_ROOT / "presets" / "couse_sandbox"

# Portable data directory: defaults to plugin-adjacent runtime data or env override from engine.data_dir.
LAB_ROOT = Path(os.environ.get("CITYLIFE_COUSE_DATA_DIR") or (PLUGIN_ROOT / "data" / "idle_couse")).resolve()
SANDBOX_DIR = LAB_ROOT / "sandbox"
EDGE_PROFILE_DIR = SANDBOX_DIR / "edge_profile"
CUSTOM_CURSOR_PATH = SANDBOX_DIR / "custom_cursor.rgba"
STICKY_NOTES_PATH = SANDBOX_DIR / "pet_sticky_notes.jsonl"
LOGS_DIR = LAB_ROOT / "logs"
TOKEN_FILE = LAB_ROOT / ".broker_token"
MAX_CUSTOM_CURSOR_BYTES = 512 * 1024

# Default virtual cursor appearance (pale sky-blue compact real arrow, user-customizable later).
DEFAULT_CURSOR_STYLE = "arrow"          # "arrow" | "ring" | "custom"
DEFAULT_CURSOR_COLOR_HEX = "#7DD3FC"    # soft pale sky-blue
DEFAULT_CURSOR_COLOR = (125, 211, 252)
DEFAULT_CURSOR_SIZE = 32                # compact base pointer height (scales cleanly with DPI)
MIN_CURSOR_SIZE = 24
MAX_CURSOR_SIZE = 56

# Four pet accent colors (RGB tuples) matching the workroom spec.
# Note: cursor defaults to pale sky-blue unless caller explicitly chooses a pet accent.
PET_PROFILES = {
    "hajimi": {"name": "哈基米", "color": (125, 211, 252), "accent": (167, 139, 250)},
    "feiyu": {"name": "澜", "color": (125, 211, 252), "accent": (79, 195, 247)},
    "gpt": {"name": "龙娘GPT", "color": (125, 211, 252), "accent": (192, 132, 252)},
    "mang": {"name": "芒", "color": (125, 211, 252), "accent": (249, 115, 22)},
}


def parse_hex_color(value: str, fallback: tuple[int, int, int] = DEFAULT_CURSOR_COLOR) -> tuple[int, int, int]:
    s = (value or "").strip()
    if len(s) == 7 and s.startswith("#"):
        try:
            return (int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16))
        except ValueError:
            pass
    return fallback

# Allowed P1 executable basenames (always verified with full system/official path + owned PID/HWND).
DEFAULT_ALLOWED_EXES = frozenset({
    "notepad.exe",
    "msedge.exe",
})

# Permanently forbidden executable basenames — never allowed even with user confirmation.
FORBIDDEN_EXES = frozenset({
    "qq.exe",
    "wechat.exe",
    "weixin.exe",
    "wxwork.exe",
    "telegram.exe",
    "discord.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "windowsterminal.exe",
    "wt.exe",
    "systemsettings.exe",
    "control.exe",
    "regedit.exe",
    "taskmgr.exe",
    "mmc.exe",
    "explorer.exe",
    "keepass.exe",
    "keepassxc.exe",
    "1password.exe",
    "bitwarden.exe",
    "consent.exe",
})

# Hard-forbidden semantic tokens for action targets/labels/window titles.
FORBIDDEN_KEYWORDS = (
    "password",
    "passwd",
    "密码",
    "验证码",
    "captcha",
    "login",
    "log in",
    "sign in",
    "登录",
    "登陆",
    "支付",
    "付款",
    "转账",
    "下单",
    "checkout",
    "payment",
    "删除",
    "delete",
    "remove",
    "卸载",
    "发送",
    "send",
    "格式",
    "uac",
    "管理员",
)

# Allowed low-risk action primitives in Day 1.
ALLOWED_ACTIONS = frozenset({
    "point",
    "click",
    "scroll",
    "type_sandbox",
})


@dataclass(frozen=True)
class BudgetPolicy:
    warmup_sec: float = 3.0
    max_steps: int = 15
    max_duration_sec: float = 180.0
    max_no_change_steps: int = 2
    cooldown_sec: float = 300.0
    min_action_interval_sec: float = 0.5
    max_type_chars: int = 120
    snapshot_max_age_sec: float = 10.0
    allowed_exes: frozenset[str] = field(default_factory=lambda: DEFAULT_ALLOWED_EXES)


def contains_forbidden_keyword(text: str) -> str | None:
    if not text:
        return None
    low = text.casefold()
    for kw in FORBIDDEN_KEYWORDS:
        if kw in low:
            return kw
    return None
