"""Kingdom: Two Crowns. Read-only save hints, local P2 vision and bounded input."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as wt
from collections import deque
from copy import deepcopy
import base64
import tempfile
from uuid import UUID
import gzip
import json
import logging
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import threading
import time

from dataclasses import asdict, dataclass, field
from hashlib import blake2s
from uuid import uuid4

FAIL_REASONS = ("TARGET_NOT_VISIBLE", "NO_PROGRESS", "BLOCKED", "BUDGET_EXCEEDED",
                "MODEL_UNAVAILABLE", "UNCERTAIN")


@dataclass
class Observation:
    version: str = "1.0"
    frame_id: int = 0
    ts: float = 0.
    scene: str = ""
    facts: dict = field(default_factory=dict)
    anchors: dict = field(default_factory=dict)
    confidence: float = 0.


@dataclass
class Directive:
    version: str = "1.0"
    goal_id: str = ""
    goal: str = ""
    focus: str = "patrol"
    target_dir: str = "auto"
    avoid: tuple = ()
    success_if: str = ""
    budget_steps: int = 8
    budget_sec: float = 22.
    max_spend: int = 0
    epoch: int = 0


@dataclass
class ActionResult:
    version: str = "1.0"
    action_id: str = ""
    goal_id: str = ""
    status: str = "confirmed"
    reason: str = ""
    evidence: dict = field(default_factory=dict)
    cost: int = 0


@dataclass
class LedgerEntry:
    version: str = "1.0"
    seq: int = 0
    ts: float = 0.
    goal_id: str = ""
    action_id: str = ""
    before: dict = field(default_factory=dict)
    action: dict = field(default_factory=dict)
    result: dict = field(default_factory=dict)
    after: dict = field(default_factory=dict)
    frame_hash: str = ""


_LOG = logging.getLogger(__name__)
_EXE = Path("steamapps/common/Kingdom Two Crowns/KingdomTwoCrowns.exe")
_SAVE = "AppData/LocalLow/noio/KingdomTwoCrowns/Release/global-v35"
W, H = 640, 180
VW, VH = 960, 216
_PRECISION_FOCUS = ("buy_bow", "buy_hammer", "upgrade_camp", "pay_merchant", "upgrade_wall", "recruit")
P2 = {"left": (0x4B, True), "right": (0x4D, True), "down": (0x50, True),
      "up": (0x48, True), "rshift": (0x36, False)}
P2_HJK = {"h": (0x23, False), "k": (0x25, False), "j": (0x24, False),
          "u": (0x16, False), "rshift": (0x36, False)}
P1 = {"a": (0x1E, False), "d": (0x20, False), "s": (0x1F, False),
      "w": (0x11, False), "lshift": (0x2A, False)}
_ALL_KEYS = {**P1, **P2, **P2_HJK}


def _steam_root():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            return Path(winreg.QueryValueEx(key, "SteamPath")[0])
    except (ImportError, OSError, TypeError, ValueError):
        return None


def _steam_libraries():
    for root in (_steam_root(), Path(os.getenv("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam"):
        if not root:
            continue
        yield root
        try:
            vdf = (root / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        # Modern "path" fields and legacy numbered entries. Ignore numeric app sizes.
        for value in re.findall(r'"(?:path|\d+)"\s*"([^"]+)"', vdf, re.I):
            library = Path(value.replace("\\\\", "\\"))
            if library.is_absolute():
                yield library
    for drive in "CDEFGHIJK":
        yield Path(f"{drive}:/SteamLibrary")
        yield Path(f"{drive}:/Program Files (x86)/Steam")


def find_exe(override=""):
    path = str(override or os.getenv("CITY_KINGDOM_EXE") or os.getenv("CITYLIFE_KINGDOM_EXE", "")).strip().strip('"')
    if path and Path(path).is_file():
        return Path(path)
    return next((root / _EXE for root in _steam_libraries() if (root / _EXE).is_file()),
                Path("E:/SteamLibrary") / _EXE)


def _get(obj, *keys):
    if isinstance(obj, dict):
        for key in keys:
            if key in obj:
                return obj[key]
        normalized = {k.lstrip("_").lower(): v for k, v in obj.items()}
        for key in keys:
            if key.lower() in normalized:
                return normalized[key.lower()]


def _num(value):
    if type(value) in (float, int) and abs(value) < 1e8:
        return value


def _x(obj):
    if isinstance(obj, dict):
        obj = _get(obj, "x", "positionX", "posX", "position", "pos", "transform")
        return _x(obj)
    if isinstance(obj, list):
        obj = obj[0] if obj else None
    return _num(obj)


def _player(data):
    wallet = _get(data, "coins", "gold", "wallet", "money", "coinCount")
    if isinstance(wallet, dict):
        wallet = _get(wallet, "coins", "gold", "amount", "count", "money")
    crown = _get(data, "crown", "hasCrown", "crowned")
    return dict(x=_x(data), coins=_num(wallet), crown=crown if isinstance(crown, (bool, int, str)) else None)


def _items(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        if _x(value) is not None:
            return [value]
        return [item for v in value.values() for item in (v if isinstance(v, list) else [v])]
    return []


def _parse_campaign_save(root, out):
    camps = root.get("campaigns")
    if not isinstance(camps, list) or not camps:
        return False
    idx = root.get("_currentCampaign", 0)
    camp = camps[idx] if isinstance(idx, int) and 0 <= idx < len(camps) else camps[0]
    if not isinstance(camp, dict):
        return False
    islands = camp.get("_islands")
    if not isinstance(islands, list) or not islands:
        return False
    land = camp.get("currentLand", 0)
    isl = next((m for m in islands if isinstance(m, dict) and m.get("land") == land),
               islands[land] if isinstance(land, int) and 0 <= land < len(islands) else islands[0])
    if not isinstance(isl, dict):
        return False
    edges = isl.get("_levelEdges") if isinstance(isl.get("_levelEdges"), dict) else {}
    day = _num(isl.get("playTimeDays"))
    if day is None:
        day = _num(camp.get("totalGameDaysOnIsland")) or _num(camp.get("totalGameDays"))
    out.update(
        land=_num(isl.get("land")) if _num(isl.get("land")) is not None else _num(land),
        day=round(day, 2) if day is not None else None,
        biome=_num(isl.get("biome")) if _num(isl.get("biome")) is not None else _num(camp.get("biomeIndex")),
        edges=dict(min=_num(edges.get("min")), max=_num(edges.get("max"))),
    )
    castle = boat = None
    portals, walls, beggar_camps, beggars, shops = [], [], [], [], {}
    for obj in isl.get("objects") or ():
        if not isinstance(obj, dict):
            continue
        name = str(obj.get("name") or "")
        pos = obj.get("localPosition") if isinstance(obj.get("localPosition"), dict) else {}
        ox = _num(pos.get("x"))
        if ox is None:
            continue
        low = name.lower()
        if name in ("Player 1", "Player 2"):
            coins = crown = None
            for comp in obj.get("componentData2") or ():
                if isinstance(comp, dict) and comp.get("name") == "Wallet":
                    try:
                        w = json.loads(comp.get("data") or "{}")
                        coins = _num(w.get("coins"))
                        cur = w.get("currency") if isinstance(w.get("currency"), dict) else {}
                        if coins is None:
                            coins = _num(cur.get("Coins"))
                        if "Crown" in cur:
                            crown = cur.get("Crown")
                    except Exception:
                        pass
            out["p1" if name == "Player 1" else "p2"] = dict(x=round(ox, 2), coins=coins, crown=crown)
        elif low.startswith("castle"):
            castle = round(ox, 2)
        elif "boatsailposition" in low or low.startswith("boat"):
            if boat is None:
                boat = round(ox, 2)
        elif "portal" in low:
            portals.append(round(ox, 2))
        elif low.startswith("wall") and "tutorial" not in low:
            walls.append(round(ox, 2))
        elif "beggar camp" in low or "vagrant" in low:
            beggar_camps.append(round(ox, 2))
        elif low.startswith("beggar") and "camp" not in low:
            beggars.append(round(ox, 2))
        elif "placeholder" not in low:
            if low.startswith("shophammer"):
                shops["hammer"] = round(ox, 2)
            elif low.startswith("shopbow"):
                shops["bow"] = round(ox, 2)
            elif low.startswith("shopscythe"):
                shops["scythe"] = round(ox, 2)
            elif low.startswith("merchant"):
                shops["merchant"] = round(ox, 2)
    ref = castle if castle is not None else 0.0
    left_p = sorted(x for x in portals if x < ref)
    right_p = sorted(x for x in portals if x > ref)
    left_w = [x for x in walls if x < ref]
    right_w = [x for x in walls if x > ref]
    out.update(
        castle_x=castle,
        boat_x=boat,
        portals=dict(left=left_p, right=right_p),
        walls=dict(left=min(left_w, default=None), right=max(right_w, default=None)),
        camps=sorted(beggar_camps),
        beggars=sorted(beggars),
        shops=shops,
    )
    return True


def _parse_save(root, out):
    if isinstance(root, dict) and _parse_campaign_save(root, out):
        return
    data = _get(root, "gameData", "globalData", "saveData") or root
    land = _get(data, "currentLand", "land", "landIndex", "currentIsland", "island")
    maps = _get(data, "lands", "islands", "landStates")
    world = _get(data, "map", "landData", "world") or data
    if isinstance(land, dict):
        world, land = land, _get(land, "id", "index")
    elif isinstance(maps, dict):
        world = maps.get(str(land), world)
    elif isinstance(maps, list):
        world = next((m for m in maps if land is not None and _get(m, "id", "index", "land") == land),
                     maps[land] if type(land) is int and 0 <= land < len(maps) else world)

    def field(*keys):
        value = _get(world, *keys)
        return _get(data, *keys) if value is None else value

    biome = field("biome", "biomeId")
    edges = field("edges", "bounds", "boundaries") or world
    castle = _x(field("castle_x", "castleX", "castle", "keep", "townCenter"))
    out.update(land=_num(land), day=_num(field("day", "days", "currentDay", "dayCount")),
               biome=biome if isinstance(biome, str) else _num(biome), castle_x=castle,
               boat_x=_x(field("boat_x", "boatX", "boat", "ship")),
               edges=dict(min=_x(_get(edges, "min", "left", "minX", "leftEdge")),
                          max=_x(_get(edges, "max", "right", "maxX", "rightEdge"))))
    players = _items(field("players", "monarchs", "playerData", "kings"))
    for i, name in enumerate(("p1", "p2")):
        obj = field(name, "player" + str(i + 1)) or (players[i] if i < len(players) else None)
        out[name] = _player(obj)
    for name, aliases in (("portals", ("gates",)), ("walls", ("wallPositions",)),
                          ("camps", ("vagrantCamps", "beggarCamps"))):
        xs = sorted(x for x in map(_x, _items(field(name, *aliases))) if x is not None)
        if name == "camps":
            out[name] = xs
        elif castle is not None:
            left = [x for x in xs if x < castle]
            right = [x for x in xs if x > castle]
            out[name] = (dict(left=left, right=right) if name == "portals" else
                         dict(left=min(left, default=None), right=max(right, default=None)))


def read_save_snapshot(save_path=None):
    out = dict(land=None, day=None, biome=None, edges=dict(min=None, max=None), castle_x=None,
               p1=_player(None), p2=_player(None), portals=dict(left=[], right=[]),
               walls=dict(left=None, right=None), camps=[], beggars=[], shops={}, boat_x=None, mtime=None, age_sec=None)
    try:
        path = Path(save_path) if save_path else Path(os.getenv("USERPROFILE") or Path.home()) / _SAVE
        before = path.stat()
        with gzip.open(path, "rb") as stream:
            raw = stream.read(32 * 1024 * 1024 + 1)
        if len(raw) > 32 * 1024 * 1024 or path.stat().st_mtime_ns != before.st_mtime_ns:
            return out
        parsed = {}
        _parse_save(json.loads(raw), parsed)
        out.update(parsed, mtime=before.st_mtime, age_sec=max(0, time.time() - before.st_mtime))
    except Exception:
        _LOG.debug("Kingdom save unavailable or incomplete", exc_info=True)
    return out


_TASK_COMMANDS = {
    "task_buy_hammer": dict(focus="buy_hammer", goal="去工匠铺买一把锤子", max_spend=1, avoid=["弓箭铺", "镰刀铺"], reply="好，我去工匠铺买锤！"),
    "task_buy_bow": dict(focus="buy_bow", goal="去弓箭铺买一把弓", max_spend=1, avoid=["工匠铺", "镰刀铺"], reply="好，我去弓箭铺买弓！"),
    "task_recruit": dict(focus="recruit", goal="去最近流民营地招募游民", max_spend=1, avoid=[], reply="好，我去找游民招募！"),
    "task_collect_coins": dict(focus="collect_coins", goal="巡逻草地向弓箭手和长矛手收金币", max_spend=0, avoid=[], reply="好，我去巡逻收金币！"),
    "task_upgrade_wall": dict(focus="upgrade_wall", goal="去城墙或箭塔投币升级防御", max_spend=1, avoid=["弓箭铺", "工匠铺"], reply="好，我去修墙升级！"),
    "task_upgrade_camp": dict(focus="upgrade_camp", goal="回城堡营火投币升级主城", max_spend=1, avoid=["弓箭铺", "工匠铺"], reply="好，我回城堡升营火！"),
    "task_pay_merchant": dict(focus="pay_merchant", goal="去驴车商人处投币进货", max_spend=1, avoid=["弓箭铺", "工匠铺"], reply="好，我去给商人投币！"),
}
_REPLIES = dict(hold="好，我停下。", retreat="收到，回城。", pay_coins="停稳了投币建造。", drop_coin="试着投一枚。", mount_ability="试试坐骑技能。",
                sprint_left="向西冲！", sprint_right="向东冲！", patrol_left="我去左边。", patrol_right="我去右边。",
                resume_patrol="我继续巡逻。", **{k: v["reply"] for k, v in _TASK_COMMANDS.items()})
_PATTERNS = (
    ("hold", r"停下|停步|^停[！。！!]*$|别动|站住|原地|等一下|停止|不要动|别跑|\b(stop|hold|wait|stay)\b"),
    ("retreat", r"回城|^撤$|回防|回家|回来|撤退|\b(retreat|return|go home|fall back)\b"),
    ("resume_patrol", r"继续巡逻|自由行动|\b(resume|free roam|continue patrol)\b"),
    ("pay_coins", r"投币建造|长按投币|建墙|pay coins|build wall"),
    ("drop_coin", r"投币|撒币|给钱|扔钱|投一枚|招人|\b(drop coin|drop a coin|pay|give money|recruit)\b"),
    ("mount_ability", r"放技能|坐骑技能|^技能$|\b(ability|skill)\b"),
)


def _sight_question(text):
    return bool(re.search("有没有|在哪|什么|啥|哪里|多少|能看到|看见|看到", text))


def parse_fast_command(text):
    raw_key = str(text).strip().lower()
    if raw_key in _TASK_COMMANDS:
        return {"action": raw_key}
    s = re.sub(r"[_\s]+", " ", raw_key)
    if not re.search(_PATTERNS[0][1], s) and re.search(r"买.{0,5}[弓锤]|捡.{0,4}[钱币]|招游民|收税", s):
        return None
    if re.search(r"不要|别|不用|取消|don't|do not", s):
        return {"action": "hold"}
    if re.search(r"[?？]|有没有|在哪|什么|啥|吗|哪里|多少|能看到|看见|看到|怎么样", s):
        return None
    for action, pattern in _PATTERNS:
        if re.search(pattern, s):
            return {"action": action}
    sprint = re.search(r"冲刺|左冲|右冲|快跑|冲锋|\b(sprint|run|dash)\b", s)
    left = re.search(r"左|向西|巡西|往西|\b(left|west)\b", s)
    right = re.search(r"右|向东|巡东|往东|\b(right|east)\b", s)
    if left and right:
        return {"action": "hold"}
    if left or right or sprint:
        return {"action": ("sprint_" if sprint else "patrol_") + ("left" if left else "right")}
    return None


def _disabled():
    return os.getenv("CITYLIFE_DISABLE_REAL_INPUT") == "1"


def _window():
    state = dict(hwnd=0, foreground=False, iconic=False, width=0, height=0)
    if os.name != "nt":
        return state
    from .desktop_couse.win_dpi import _query_process_identity
    user = c.WinDLL("user32")
    user.GetForegroundWindow.restype = wt.HWND
    old = None
    if hasattr(user, "SetThreadDpiAwarenessContext"):
        user.SetThreadDpiAwarenessContext.restype = c.c_void_p
        old = user.SetThreadDpiAwarenessContext(c.c_void_p(-4))

    @c.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        h = wt.HWND(hwnd)
        if not user.IsWindowVisible(h) or user.GetWindow(h, 4):
            return True
        pid, rect = wt.DWORD(), wt.RECT()
        user.GetWindowThreadProcessId(h, c.byref(pid))
        if Path(_query_process_identity(pid.value)[0]).name.lower() != _EXE.name.lower():
            return True
        user.GetClientRect(h, c.byref(rect))
        if rect.right * rect.bottom >= state["width"] * state["height"]:
            state.update(hwnd=hwnd, foreground=hwnd == user.GetForegroundWindow(),
                         iconic=bool(user.IsIconic(h)), width=rect.right, height=rect.bottom)
        return True

    try:
        user.EnumWindows(visit, 0)
    finally:
        if old:
            user.SetThreadDpiAwarenessContext(c.c_void_p(old))
    return state


class Capture:
    """Reuse two top-down DIBs. Both views share one rendered client frame."""
    def __init__(self):
        self.user, self.gdi = c.WinDLL("user32"), c.WinDLL("gdi32")
        self.gdi.CreateCompatibleDC.restype = wt.HANDLE
        self.gdi.CreateDIBSection.restype = self.gdi.SelectObject.restype = wt.HANDLE
        self.old_dpi = self.full = self.target = self.vision_target = None
        if hasattr(self.user, "SetThreadDpiAwarenessContext"):
            self.user.SetThreadDpiAwarenessContext.restype = c.c_void_p
            self.old_dpi = self.user.SetThreadDpiAwarenessContext(c.c_void_p(-4))
        try:
            self.target = self._surface(W, H)
            self.dc, _, _, self.bits = self.target
            if not (self.gdi.SetStretchBltMode(self.dc, 4) and
                    self.gdi.SetBrushOrgEx(self.dc, 0, 0, None)):
                raise OSError("无法设置高质量缩放")
        except Exception:
            self.close()
            raise

    def _surface(self, width, height):
        dc = wt.HANDLE(self.gdi.CreateCompatibleDC(None))
        if not dc:
            raise OSError("无法创建截图 DC")
        header = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = c.c_void_p()
        bmp = wt.HANDLE(self.gdi.CreateDIBSection(dc, header, 0, c.byref(bits), None, 0))
        old = wt.HANDLE(self.gdi.SelectObject(dc, bmp)) if bmp and bits else None
        if not old:
            if bmp:
                self.gdi.DeleteObject(bmp)
            self.gdi.DeleteDC(dc)
            raise OSError("无法创建截图缓冲区")
        return dc, bmp, old, bits

    def _free(self, surface):
        if surface:
            dc, bmp, old, _ = surface
            self.gdi.SelectObject(dc, old)
            self.gdi.DeleteObject(bmp)
            self.gdi.DeleteDC(dc)

    def _render(self, window):
        size = window["width"], window["height"]
        if not self.full or self.size != size:
            surface = self._surface(*size)
            self._free(self.full)
            self.full, self.size = surface, size
        if not self.user.PrintWindow(wt.HWND(window["hwnd"]), self.full[0], 3):
            raise OSError("无法读取游戏窗口")

    def _crop(self, slot):
        width, height = self.size
        half = height // 2
        y = 0 if slot == "top" else height - half
        if not self.gdi.StretchBlt(self.dc, 0, 0, W, H, self.full[0], 0, y, width, half, 0xCC0020):
            raise OSError("游戏画面缩放失败")
        self.gdi.GdiFlush()
        return c.string_at(self.bits, W * H * 4)

    def __call__(self, window, half_slot="bottom"):
        self._render(window)
        return self._crop(half_slot)

    def capture_pair(self, window):
        self._render(window)
        return self._crop("top"), self._crop("bottom")

    def capture_vision(self, slot="bottom"):
        """High-res gameplay strip (top 65% of half-screen) for cloud VL without water reflection/HUD pouch."""
        if not self.full:
            return None
        if not self.vision_target:
            self.vision_target = self._surface(VW, VH)
            vdc = self.vision_target[0]
            if not (self.gdi.SetStretchBltMode(vdc, 4) and self.gdi.SetBrushOrgEx(vdc, 0, 0, None)):
                self._free(self.vision_target)
                self.vision_target = None
                return None
        width, height = self.size
        half = height // 2
        y = 0 if slot == "top" else height - half
        src_h = max(1, int(half * 0.65))
        vdc, _, _, vbits = self.vision_target
        if not self.gdi.StretchBlt(vdc, 0, 0, VW, VH, self.full[0], 0, y, width, src_h, 0xCC0020):
            return None
        self.gdi.GdiFlush()
        return c.string_at(vbits, VW * VH * 4)

    def close(self):
        self._free(self.full)
        self._free(self.target)
        self._free(self.vision_target)
        self.full = self.target = self.vision_target = None
        if self.old_dpi:
            self.user.SetThreadDpiAwarenessContext(c.c_void_p(self.old_dpi))
            self.old_dpi = None


def analyze_frame(frame, previous=None, half_slot="bottom"):
    if len(frame) != W * H * 4:
        raise ValueError(f"需要 {W}×{H} BGRA 画面")
    def roi(x1, y1, x2, y2, step=3):
        for y in range(y1, y2, step):
            for x in range(x1, x2, step):
                i = (y * W + x) * 4
                yield frame[i+2], frame[i+1], frame[i]

    sample = frame[1::68]
    mean = sum(sample) / len(sample)
    black = mean < 9 and max(sample) < 32 and sum((v-mean)**2 for v in sample)/len(sample) < 22
    r, g, b = (sum(channel) / len(channel) for channel in zip(*roi(int(.15*W), int(.033*H), int(.85*W), int(.256*H))))
    sky = ("blood_moon" if r > 75 and r > 1.8 * max(g, b) else
           "dusk" if r > 65 and r > 1.25 * b and r > 1.08 * g else
           "night" if max(r, g, b) < 72 else "day")
    wy1, wy2 = (int(.03*H), int(.35*H)) if half_slot == "top" else (int(.717*H), H)
    wallet = roi(int(.766*W), wy1, W, wy2, 2)
    gold = total = 0
    for r, g, b in wallet:
        gold += r > 155 and r > g and g > 90 and g > b * 1.45
        total += 1
    if half_slot == "top" and gold / max(1, total) < 9 / 988:
        b_gold = b_total = 0
        for r, g, b in roi(int(.766*W), int(.717*H), W, H, 2):
            b_gold += r > 155 and r > g and g > 90 and g > b * 1.45
            b_total += 1
        if b_gold / max(1, b_total) > gold / max(1, total):
            gold, total = b_gold, b_total

    # A compact bright cluster above P2, with dark space between opposite arcs.
    bright = set()
    for y in range(int(.22*H), int(.56*H)):
        for x in range(int(.40*W), int(.60*W)):
            i = (y*W + x)*4
            if frame[i+2] >= 215 and frame[i+1] >= 165 and (
                    frame[i] < .7*frame[i+1] or min(frame[i], frame[i+1]) >= 210):
                bright.add(y*W + x)
    coin_prompt = False
    while bright:
        stack = [bright.pop()]
        cluster = set(stack)
        while stack:
            point = stack.pop()
            for offset in (-W-1, -W, -W+1, -1, 1, W-1, W, W+1):
                neighbor = point + offset
                if neighbor in bright:
                    bright.remove(neighbor)
                    cluster.add(neighbor)
                    stack.append(neighbor)
        if not 6 <= len(cluster) <= 120:
            continue
        xs = [i % W for i in cluster]
        width = max(xs) - min(xs) + 1
        height = max(cluster)//W - min(cluster)//W + 1
        if (3 <= width <= 16 and 3 <= height <= 16 and
                .5 <= width / height <= 2 and .15 <= len(cluster)/(width*height) < .95):
            coin_prompt = True
            break

    # Look for a short horizontal highlight against a darker menu background.
    x1, x2 = int(.016*W), int(.297*W)
    rows = [sum(r > 175 and g > 145 and b < g * 1.1 for r, g, b in roi(x1, y, x2, y+1, 2))
            for y in range(int(.044*H), int(.917*H))]
    span = (x2 - x1 + 1)//2
    paused = any(min(rows[i:i+4]) >= .53*span and max(rows[i-6], rows[i+9]) < .36*span
                 for i in range(6, len(rows)-9))
    delta = None if previous is None else sum(abs(a-b) for a, b in zip(sample, previous[1::68])) / len(sample)
    pixels = {i//4 for i in range(int(.46*H)*W*4, int(.62*H)*W*4, 4)
              if frame[i+2] >= 220 and 155 <= frame[i+1] <= 235 and frame[i] < 105}
    centers = []
    while pixels:
        stack = [pixels.pop()]
        points = []
        while stack:
            pos = stack.pop()
            points.append(pos)
            for n in (pos-1, pos+1, pos-W, pos+W):
                if n in pixels:
                    pixels.remove(n)
                    stack.append(n)
        if 4 <= len(points) <= 80:
            xs = [p % W for p in points]
            if 1 <= max(xs)-min(xs) <= 12 and 1 <= max(points)//W-min(points)//W <= 12:
                centers.append(sum(xs)/len(xs)-W/2)
    direction = None
    if centers:
        dx = min(centers, key=abs)
        direction = "center" if abs(dx) <= 12 else "left" if dx < 0 else "right"
    # Detect Castle campfire flame on ground band (y ~ 0.467..0.545*H, strictly below wall torches at 0.435*H).
    hot = set()
    for y in range(int(.467*H), int(.545*H)):
        for x in range(10, W - 10):
            i = (y*W + x)*4
            if frame[i+2] >= 230 and frame[i+1] >= 165 and (frame[i+2] - frame[i]) >= 110:
                hot.add(y*W + x)
    campfire_x = campfire_dark = None
    camp_fire_x = None
    best_fire = best_camp_fire = 0
    while hot:
        stack = [hot.pop()]
        pts = []
        while stack:
            pos = stack.pop()
            pts.append(pos)
            for n in (pos-1, pos+1, pos-W, pos+W, pos-W-1, pos-W+1, pos+W-1, pos+W+1):
                if n in hot:
                    hot.remove(n)
                    stack.append(n)
        if not 6 <= len(pts) <= 140:
            continue
        xs = [p % W for p in pts]
        ys = [p // W for p in pts]
        w_f, h_f = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
        if not (2 <= w_f <= 16 and 3 <= h_f <= 16):
            continue
        cx_f = sum(xs) / len(xs)
        top_y = min(ys)
        dark = tot = 0
        for dy in range(max(0, top_y - 10), top_y):
            for dx in range(max(0, int(cx_f) - 8), min(W, int(cx_f) + 9)):
                j = (dy*W + dx)*4
                tot += 1
                if max(frame[j], frame[j+1], frame[j+2]) < 85:
                    dark += 1
        ratio = dark / max(1, tot)
        if ratio >= 0.45 and len(pts) >= 8 and w_f >= 3 and h_f >= 4 and len(pts) > best_fire:
            best_fire = len(pts)
            campfire_x = round(cx_f, 1)
            campfire_dark = round(ratio, 2)
        if ratio < 0.75 and len(pts) > best_camp_fire:
            best_camp_fire = len(pts)
            camp_fire_x = round(cx_f, 1)
    return dict(ground_coin_dir=direction, campfire_x=campfire_x, campfire_dark=campfire_dark,
                camp_fire_x=camp_fire_x, frame_hash=blake2s(frame, digest_size=4).hexdigest(),
                black=black, paused=paused, sky=sky, gold_ratio=gold/total, has_coins=gold/total >= 9/988,
                coin_prompt=coin_prompt, delta=delta)


def _send(key, down):
    from .desktop_couse import win_actions as win
    scan, extended = _ALL_KEYS[key]
    flags = 8 | int(extended) | (0 if down else 2)
    ki = win._KEYBDINPUT(0, scan, flags, 0, win.SELF_INJECT_TAG)
    if win._send_inputs([win._INPUT(type=win.INPUT_KEYBOARD, ki=ki)]) != 1:
        raise OSError("SendInput 失败")


_SEATS = ("bottom_hjk", "top_wasd", "top_arrows", "bottom_arrows", "bottom_wasd")


class Keyboard:
    def __init__(self, sender=None, mode="human_vs_pet", pet_seat="bottom_hjk"):
        self.send = sender or _send
        if mode == "pet_vs_pet":
            self.allowed = set(P2) | set(P1) | set(P2_HJK)
        elif pet_seat.endswith("_hjk"):
            self.allowed = set(P2_HJK)
        elif pet_seat.endswith("_wasd"):
            self.allowed = set(P1)
        else:
            self.allowed = set(P2)
        self.held_keys = set()
        self.lock = threading.RLock()

    def set_keys(self, keys):
        with self.lock:
            keys = set(keys)
            if not keys <= self.allowed:
                raise ValueError("不允许的按键")
            if self.send is _send and _disabled():
                keys.clear()
            failed = []
            for key in self.held_keys - keys:
                try:
                    self.send(key, False)
                    self.held_keys.remove(key)
                except Exception as exc:
                    failed.append(exc)
            if failed:
                raise failed[0]
            try:
                for key in sorted(keys - self.held_keys):
                    self.send(key, True)
                    self.held_keys.add(key)
            except Exception:
                self.release()
                raise

    def release(self):
        self.set_keys(())


class _Physical:
    """Observe only ESC and the pet's own keys so owner's separate keys never trigger manual pause."""
    def __init__(self, dual=False, pet_seat="bottom_hjk"):
        self.user = u = c.WinDLL("user32")
        self.until = 0
        self.escape = False
        arrows = set(range(37, 41)) | {0xA1}
        wasd = set(map(ord, "WASD")) | {0xA0}
        hjk = set(map(ord, "HJKU"))
        if dual:
            self.watched = arrows | wasd | hjk
        elif pet_seat.endswith("_hjk"):
            self.watched = hjk
        elif pet_seat.endswith("_wasd"):
            self.watched = wasd
        else:
            self.watched = arrows
        self.partner_keys = (arrows | wasd | hjk) - self.watched
        self.partner_at = -math.inf
        self.down = {k for k in self.watched if u.GetAsyncKeyState(k) & 0x8000}
        u.SetWindowsHookExW.restype = wt.HANDLE
        u.CallNextHookEx.restype = c.c_ssize_t
        callback = c.WINFUNCTYPE(c.c_ssize_t, c.c_int, wt.WPARAM, wt.LPARAM)
        self.callback = callback(self._event)
        self.hook = wt.HANDLE(u.SetWindowsHookExW(13, self.callback, None, 0))
        if not self.hook:
            raise OSError("无法监测手动接管")

    def _event(self, code, msg, ptr):
        if code == 0:
            vk, _, flags = (wt.DWORD * 3).from_address(ptr)
            if not flags & 0x10:
                if vk == 27 and not flags & 128:
                    self.escape = True
                if vk in self.partner_keys:
                    self.partner_at = time.monotonic()
                if vk in self.watched:
                    (self.down.discard if flags & 128 else self.down.add)(vk)
                    self.until = time.monotonic() + 3
        return self.user.CallNextHookEx(None, code, wt.WPARAM(msg), wt.LPARAM(ptr))

    def __call__(self):
        msg = wt.MSG()
        self.user.PeekMessageW(c.byref(msg), None, 0, 0, 0)
        if any(self.user.GetAsyncKeyState(k) & 0x8000 for k in self.partner_keys):
            self.partner_at = time.monotonic()
        if self.escape or self.user.GetAsyncKeyState(27) & 0x8000:
            return "esc"
        if self.down or time.monotonic() < self.until:
            return "manual"

    def close(self):
        self.user.UnhookWindowsHookEx(self.hook)


@dataclass
class Position:
    x: float | None
    uncertainty: float = 1.0
    portal_safe_left: float | None = None
    portal_safe_right: float | None = None


def bgra_to_jpeg_b64(frame, w, h):
    if os.name != "nt" or not frame or w <= 0 or h <= 0 or len(frame) != w * h * 4:
        return None

    class Startup(c.Structure):
        _fields_ = [("version", c.c_uint32), ("callback", c.c_void_p),
                    ("no_thread", c.c_int), ("no_codecs", c.c_int)]

    token, bitmap = c.c_size_t(), c.c_void_p()
    try:
        gdip = c.WinDLL("gdiplus.dll")
        pixels = bytearray(frame)
        pixels[3::4] = b"\xff" * (w * h)  # BI_RGB leaves alpha undefined.
        data = (c.c_ubyte * len(pixels)).from_buffer(pixels)
        codec = (c.c_ubyte * 16).from_buffer_copy(UUID("557CF401-1A04-11D3-9A73-0000F81EF32E").bytes_le)
        if gdip.GdiplusStartup(c.byref(token), c.byref(Startup(1)), None):
            return None
        try:
            if gdip.GdipCreateBitmapFromScan0(w, h, w * 4, 0x0026200A, data, c.byref(bitmap)):
                return None
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "p2.jpg"
                    if gdip.GdipSaveImageToFile(bitmap, str(path), codec, None):
                        return None
                    return base64.b64encode(path.read_bytes()).decode("ascii")
            finally:
                gdip.GdipDisposeImage(bitmap)
        finally:
            gdip.GdiplusShutdown(token)
    except Exception:
        _LOG.debug("Kingdom JPEG unavailable", exc_info=True)
        return None


_EVENTS = {
    "buy_bow": ("bows", "买了弓", "弓箭铺"),
    "buy_hammer": ("hammers", "买了锤", "工匠铺"),
    "upgrade_wall": ("walls", "修了墙", "城墙"),
    "upgrade_camp": ("camps", "升了营火", "营火"),
    "recruit": ("recruits", "招了游民", "游民"),
    "pay_merchant": ("merchant", "给商人投币", "商人"),
    "collect_coins": ("coins_runs", "捡了金币", "金币"),
}
_FOCUS = (*_EVENTS, "defend", "follow_owner", "explore")
_STRATEGY_SYSTEM = """你是《王国：两位君主》的统筹君主。只返回JSON，thought为给搭档看的简短局势判断，goal为下一阶段具体任务，success_if为可见达成信号，last_failure非空时结合recent_events调整行动，
focus只能是""" + "|".join(_FOCUS) + """，target_dir为left/right/stay/auto，avoid为至多4项禁买设施名称，
budget_steps填8到10，budget_sec填22到28（别填小于18），max_spend为本目标最多完成几次购买/建造/招人，0禁止花钱。speech平时为空，仅紧急或新鲜事提醒，有owner_message必用角色口吻自然回答≤20字。
【画面常识】你操控的君主永远在画面水平正中央（骑马戴皇冠）；城内商店固定紧挨城堡大木屋：工匠铺（锤子白旗）在城堡紧左侧，弓箭铺（弓箭白旗+木架）在城堡紧右侧，镰刀铺在更右侧别误买。
【白天经营循环】开局先保证2锤和2~3弓（别堆满弓架，把多余设施放进avoid）；若merchant_available为true且白天有钱，可顺路先pay_merchant给驴车商人投1币进货（每天最多1次，暴利回本）；只要是白天且有钱，有流民营地(camps)时主动安排recruit去最近的安全营地招游民扩军；平时或刚花完钱后主动安排collect_coins，指定left或right去左右城墙内外草地/河边巡逻，向打猎弓箭手、叉鱼长矛手和农夫收金币；钱充足且工具齐全时安排upgrade_wall修城墙或upgrade_camp升营火！
pouch_ui=visible_gold或has_coins=true代表钱袋有钱；钱袋隐藏不代表没钱。夜晚留在城内补缺、修墙或守墙，别出城招游民。遵守主人要求，复盘已完成的任务，别重复购买。"""

_SYSTEM_TEMPLATE = """你是《王国：两位君主》{screen_label}，和{partner_label}合作。你是视觉执行者，只看眼前画面执行directive.goal，按target_dir走，严禁触碰avoid设施。
【重要画面与核对规则】
1.你操控的君主永远在画面水平正中央（骑马戴皇冠），绝不把左右边缘村民认成自己！
2.建筑地标：大木屋+营火=城堡(upgrade_camp)；紧挨城堡左侧的白底竖旗(锤子图)=工匠铺(buy_hammer)；紧挨城堡右侧的白底竖旗(弓箭图+木架)=弓箭铺(buy_bow)；再往右的白底竖旗(镰刀图)=镰刀铺(勿误买)；木栅栏/石堆/箭塔=城墙(upgrade_wall)；森林帐篷火堆=流民营地(recruit)。
3.步长纪律：城内找铺/对准建筑时每步只能走0.35~0.75秒，严禁冲过头！出城去流民营地或巡逻收税时可用0.8~1.4秒。
4.投币前必须核对正上方旗帜与圆圈数：
  - buy_bow：必须站在【弓箭白旗正下方】且头顶仅【2个投币圈】再pay_coins 0.9秒！若头顶是4~6个圈那是木墙/塔，绝不误投，继续小步对准弓箭白旗！
  - buy_hammer：必须站在【锤子白旗正下方】且头顶【3个投币圈】再pay_coins 1.3秒！
  - upgrade_wall/upgrade_camp：正对城墙/箭塔/城堡营火且头顶出现投币圈，停步pay_coins 2.0秒（高级石墙和主城需4~6枚金币，按满2秒别中途松手！）。
  - pay_merchant：正对驴车商人且头顶出现1个投币圈，停步pay_coins 0.6秒！
  - recruit：【严禁在城堡/家里/城墙内或离营地很远的地方扔币！】必须先离开城堡和商店，一直走到树林深处的【流民营地】（只有简陋小木棚/帐篷和地面小火堆，旁边绝没有城堡大木屋和商店旗），贴近帐篷/火堆正前方再停步drop_coin 1次引诱招募；如果画面里还能看到城堡大木屋/锤子旗/弓箭旗，说明还在家里，继续往营地方向走，绝不drop_coin！只有已到森林里却既没营地帐篷也没游民时才返回TARGET_NOT_VISIBLE！
5.collect_coins：主动往草地、城墙内外、河边走动，骑马经过打猎弓箭手、叉鱼长矛手、宝箱和地面金币就会自动收钱，不要原地发呆，禁止花钱。
钱袋静止3秒隐藏不代表空。每次只投一处，预算用尽立即停止。
只返回单步JSON {{"status":"ok","see":"简述城堡/营地、目标旗帜或游民相对你的左右位置及头顶圆圈数","step":{{"action":"walk_left","sec":0.5}}}}。
无法执行返回status=failed和fail_reason，限TARGET_NOT_VISIBLE、NO_PROGRESS、BLOCKED、BUDGET_EXCEEDED、MODEL_UNAVAILABLE、UNCERTAIN。
禁止修改任务、发言或自行确认消费。walk_left/walk_right/sprint_left/sprint_right/wait/hold用sec 0.3到4，pay_coins用sec 0.4到2.2，drop_coin用count 1到4，mount_ability一次。"""
_SYSTEM = _SYSTEM_TEMPLATE.format(screen_label="下屏（方向键）", partner_label="上屏主人")
_MISSIONS = ("patrol_kingdom", "explore_east", "explore_west", "retreat", "hold")
_COMMAND_MISSION = dict(patrol_left="explore_west", sprint_left="explore_west",
                        patrol_right="explore_east", sprint_right="explore_east",
                        resume_patrol="patrol_kingdom", retreat="retreat", hold="hold")
_OBSERVING = "正在观察下屏…"
_MOVES = ("walk_left", "walk_right", "sprint_left", "sprint_right")


def _json_object(raw):
    decoder = json.JSONDecoder()
    for match in re.finditer("{", raw[:4096]):
        try:
            obj, _ = decoder.raw_decode(raw, match.start())
            break
        except ValueError:
            continue
    else:
        raise ValueError("missing JSON")
    return obj


def _decision(raw, *, report=False):
    obj = _json_object(raw)
    status = obj.get("status", "ok")
    if status not in ("ok", "failed"):
        raise ValueError("invalid status")
    reason = obj.get("fail_reason")
    if reason not in FAIL_REASONS:
        reason = "UNCERTAIN"
    def line(key, limit):
        value = obj.get(key)
        return " ".join(value.split())[:limit] if isinstance(value, str) else ""

    steps = []
    plan = [obj["step"]] if "step" in obj else obj.get("plan")
    for step in plan[:1] if isinstance(plan, list) else ():
        if not isinstance(step, dict):
            continue
        action = step.get("action")
        if action in (*_MOVES, "wait", "hold"):
            sec = _num(step.get("sec", 1))
            if sec is not None:
                steps.append((action, max(.3, min(4., sec))))
        elif action == "pay_coins":
            sec = _num(step.get("sec", 1.2))
            if sec is not None:
                steps.append((action, max(.4, min(2.2, sec))))
        elif action == "drop_coin":
            count = _num(step.get("count", 1))
            if count is not None:
                steps.append((action, max(1, min(4, int(count)))))
        elif action == "mount_ability":
            steps.append((action, 1))
    if status == "failed" or not steps:
        return line("see", 100), [], "failed", reason
    return line("see", 100), steps, "ok", ""


def _directive(obj):
    focus = obj.get("focus")
    goal = obj.get("goal")
    if focus not in _FOCUS or not isinstance(goal, str) or not goal.strip():
        raise ValueError("invalid directive")
    direction = obj.get("target_dir")
    avoid = obj.get("avoid")
    limit = int(_num(obj.get("max_spend")) or 0)
    steps = _num(obj.get("budget_steps"))
    seconds = _num(obj.get("budget_sec"))
    max_steps = 14 if focus == "recruit" else 12
    max_sec = 38. if focus == "recruit" else 30.
    def_steps = 14 if focus == "recruit" else 10
    def_sec = 36. if focus == "recruit" else 26.
    return dict(budget_steps=def_steps if steps is None else max(0, min(max_steps, int(steps))),
                budget_sec=def_sec if seconds is None else max(0., min(max_sec, seconds)),
                success_if=str(obj.get("success_if") or "")[:100], goal=goal.strip()[:100], focus=focus,
                target_dir=direction if direction in ("left", "right", "stay") else "auto",
                avoid=[a.strip()[:24] for a in avoid if isinstance(a, str) and a.strip()][:4]
                if isinstance(avoid, list) else [],
                max_spend=max(0, min(10, limit)) if focus in _EVENTS and focus != "collect_coins" else 0,
                spent_on_goal=0)


def _balanced(ctx):
    ledger, message = ctx["ledger"], ctx["owner_message"]
    bows, hammers = ledger["bows"], ledger["hammers"]
    night = ctx["sky"] in ("night", "dusk", "blood_moon")
    avoid = ["弓箭铺"] if bows >= 2 or re.search("别.*弓|不要.*弓", message) else []
    if night:
        focus, goal = "defend", "留在城内守墙"
    elif (ctx["pouch_ui"] == "empty" or re.search("捡|收税", message)
          or re.search("没钱|钱袋空|金币不足|没金币", " ".join(ctx["history"][-1:]))):
        focus, goal = "collect_coins", "去草地和弓手身边捡金币"
    elif ("锤" in message and not re.search("别买锤|不要买锤", message)
          or bows > hammers + 1 or (hammers < 2 and (bows > hammers or avoid))):
        focus, goal, avoid = "buy_hammer", "去工匠铺买锤", ["弓箭铺"]
    elif bows < 2 and not avoid:
        focus, goal = "buy_bow", "去弓箭铺补一把弓"
    elif ctx.get("merchant_available") and ctx["pouch_ui"] != "empty":
        focus, goal = "pay_merchant", "顺路给驴车商人投1币进货"
    elif ledger["recruits"] < bows + hammers and ctx.get("camps"):
        focus, goal = "recruit", "去营地招游民"
    else:
        focus, goal = "collect_coins", "沿草地找弓手收金币"
    return dict(goal=goal, thought=goal, focus=focus, avoid=avoid, max_spend=1,
                speech="好呀，我先" + goal + "。" if message else "")


class StrategyBrain:
    """One text request at a time. All state changes run under Session.lock."""
    def __init__(self, session):
        self.session = session
        self.worker = None
        self.next_at = 0.
        self.epoch = 0
        self.messages = deque()
        self.completed = self.failed = self.replace = False
        self.role_cooldown = {}

    def install(self, directive):
        s = self.session
        s.goal_start = time.monotonic()
        s.steps = s.no_progress = s.reserved_spend = 0
        s.blocked_actions.clear()
        s.last_stuck = ""
        s.directive = dict(asdict(Directive(goal_id=uuid4().hex, epoch=self.epoch)), **directive)
        s.brain.epoch += 1
        s.brain.next_at = 0.
        s.brain.local_streak = 0
        s.brain.anchor_streak = 0
        s.brain.patrol_streak = 0
        if s.visual_plan:
            s.plan_steps.clear()
            s.settling = False

    def request(self, message=""):
        if message:
            self.messages.append(message)
        self.epoch += 1
        self.next_at = 0.
        self.session.wake.set()

    def tick(self, now):
        s = self.session
        if (s.pending_action or s.stalled or s.reason or s.done.is_set() or (self.worker and self.worker.is_alive())
                or (not self.messages and (not s.autonomous or s.holding or now < self.next_at
                                           or s.brain.messages))):
            return
        message = self.messages[0] if self.messages else ""
        ctx = s.context()
        ctx.update(history=list(s.brain.history), owner_message=message, goal_done=self.completed)
        if not s.directive:
            self.install(_directive(_balanced(ctx)))
        def _brief(e):
            def _obs(d):
                return {k: d[k] for k in ("sky", "has_coins", "coin_prompt", "ground_coin_dir") if k in d}
            return dict(seq=e.seq, action=e.action, status=e.result.get("status"),
                        reason=e.result.get("reason", ""),
                        event=(e.result.get("evidence") or {}).get("event", ""),
                        before=_obs(e.before), after=_obs(e.after))

        ctx.update(last_failure=s.last_fail_reason if self.failed else "",
                   recent_events=[_brief(e) for e in list(s.event_ledger)[-3:]])
        image = None
        s.keyframe_due |= _sight_question(message)
        if s.keyframe_due and now-s.last_image >= 12 and (s.vision_frame or s.frame):
            image = (s.vision_frame, VW, VH) if s.vision_frame else (s.frame, W, H)
            s.last_image = now
            s.keyframe_due = False
        self.next_at = now + 16
        self.worker = threading.Thread(target=self._run, args=(self.epoch, ctx, image),
                                       name="kingdom-strategy", daemon=True)
        self.worker.start()

    def _run(self, epoch, ctx, image=None):
        from . import real_game
        s = self.session

        def stopped():
            return s.done.is_set() or epoch != self.epoch

        obj = _balanced(ctx)
        hit = "local"
        jpg = bgra_to_jpeg_b64(*image) if image else None
        cloud = getattr(s.engine, "cloud_models", None)
        if cloud:
            try:
                cid = s.config["dealer_cid"]
                system = _STRATEGY_SYSTEM + f"\n名字：{real_game.CHARACTERS[cid]}。人设：{real_game._character_profile(s.engine, cid)}"
                prompt = json.dumps(ctx, ensure_ascii=False)
                roles = (("video_vision", "map_vision", "leisure", "city_script") if jpg
                         else ("leisure", "city_script", "watch_chat", "video_vision"))
                now_m = time.monotonic()
                for role in roles:
                    if stopped():
                        return
                    if now_m < self.role_cooldown.get(role, 0.):
                        continue
                    try:
                        kw = ({"images": [jpg], "no_thinking": True} if jpg
                              else {"no_thinking": True} if role == "video_vision" else {})
                        raw = cloud.sync(role, prompt, stopped, system=system, tokens=260, timeout=9, **kw)
                        candidate = _json_object(raw)
                        _directive(candidate)
                        obj = candidate
                        hit = role
                        self.role_cooldown.pop(role, None)
                        break
                    except Exception as exc:
                        # Never ban primary video_vision for 5 minutes on a transient hiccup; only cool down dead text roles.
                        cooldown = 12. if role == "video_vision" else (300. if isinstance(exc, TimeoutError) else 120.)
                        self.role_cooldown[role] = time.monotonic() + cooldown
                        _LOG.debug("Kingdom strategy unavailable: %s", role)
            except Exception:
                _LOG.debug("Kingdom strategy fallback", exc_info=True)
        directive = _directive(obj)
        with s.lock:
            if stopped() or s.reason:
                return
            owner = bool(ctx["owner_message"])
            s.last_brain_role = hit
            if s.pending_action:
                self.next_at = 0.
                return
            if (owner or self.completed or self.replace or directive["focus"] != s.directive.get("focus")
                    or not s.budget()["sec"] or not s.budget()["steps"] or s.reserved_spend):
                self.install(directive)
            else:
                directive["spent_on_goal"] = s.directive["spent_on_goal"]
                s.directive.update(directive)
                s.brain.epoch += 1
                if s.visual_plan:
                    s.plan_steps.clear()
                    s.settling = False
            self.completed = self.failed = self.replace = False
            thought, speech = obj.get("thought"), obj.get("speech")
            s.thought = thought[:140] if isinstance(thought, str) else ""
            if owner:
                self.messages.popleft()
                s.say(speech if isinstance(speech, str) and speech.strip() else "好，我在呢！", "reply")
            elif isinstance(speech, str) and speech.strip():
                s.say(speech, "vision")
            s.wake.set()


class VisionBrain:
    """One in-flight snapshot. Only the control loop may issue key presses."""
    def __init__(self, session):
        self.session = session
        self.worker = None
        self.epoch = 0
        self.next_at = 0.
        self.history = deque(maxlen=5)
        self.messages = deque()
        self.focus_epoch = 0
        self.local_streak = 0
        self.anchor_streak = 0
        self.patrol_streak = 0
        self.patrol_dir = 1

    def _shop_target(self, focus):
        s = self.session
        shops = s.save.get("shops") or {}
        if focus == "recruit":
            if s.vision.get("sky") != "day":
                return None, ""
            pos = s.trackers[0].position
            now_m = time.monotonic()
            camps = [x for x in (s.save.get("camps") or ()) if isinstance(x, (int, float))]
            safe = [
                x for x in camps
                if now_m >= s.empty_camps.get(round(x, 1), 0.)
                and (pos.portal_safe_left is None or x > pos.portal_safe_left + 4.0)
                and (pos.portal_safe_right is None or x < pos.portal_safe_right - 4.0)
            ]
            if not safe:
                return None, ""
            ref = pos.x if pos.x is not None else (s.save.get("castle_x") or 0.0)
            beggars = [x for x in (s.save.get("beggars") or ()) if isinstance(x, (int, float))]
            with_beggars = [cx for cx in safe if any(abs(bx - cx) <= 12.0 for bx in beggars)]
            pool = with_beggars or safe
            nearest = min(pool, key=lambda x: abs(x - ref))
            nearby = [bx for bx in beggars if abs(bx - nearest) <= 8.0]
            if nearby:
                nearest = min(nearby, key=lambda bx: abs(bx - ref))
            return nearest, "流民营地"
        if focus == "upgrade_wall":
            walls = s.save.get("walls") or {}
            pos = s.trackers[0].position
            tdir = (s.directive or {}).get("target_dir")
            candidates = []
            if tdir == "left" and isinstance(walls.get("left"), (int, float)):
                candidates = [walls["left"]]
            elif tdir == "right" and isinstance(walls.get("right"), (int, float)):
                candidates = [walls["right"]]
            else:
                candidates = [v for v in (walls.get("left"), walls.get("right")) if isinstance(v, (int, float))]
            if not candidates:
                return None, ""
            ref = pos.x if pos.x is not None else (s.save.get("castle_x") or 0.0)
            nearest = min(candidates, key=lambda x: abs(x - ref))
            return nearest, "城墙"
        mapping = {
            "buy_bow": (shops.get("bow"), "弓箭铺"),
            "buy_hammer": (shops.get("hammer"), "工匠铺"),
            "upgrade_camp": (s.save.get("castle_x"), "城堡营火"),
            "pay_merchant": (shops.get("merchant"), "商人"),
        }
        return mapping.get(focus, (None, ""))

    def tick(self, now, frame):
        s = self.session
        if (frame is None or s.reason or s.done.is_set() or s.pending_action or s.stalled
                or s.strategy.messages or s.strategy.completed or s.strategy.failed
                or not s.autonomous or s.holding or not s.directive or s.plan_steps
                or s.commands or s.pending_command or s.step_until or s.tap_until):
            return
        d = s.directive
        budget = s.budget()
        if not budget["steps"] or not budget["sec"]:
            s.resolve("BUDGET_EXCEEDED")
            return
        direction = s.vision.get("ground_coin_dir")
        pos = s.trackers[0].position
        walls = s.save.get("walls") or {}
        # Safety priority: at dusk/night/blood_moon, if monarch is outside the outer walls, immediately retreat inside!
        sky = s.vision.get("sky")
        cx_safe = s.save.get("castle_x")
        if sky in ("dusk", "night", "blood_moon") and pos.x is not None and cx_safe is not None and pos.uncertainty <= 12.0:
            left_w, right_w = walls.get("left"), walls.get("right")
            outside_left = (pos.x < left_w + 1.5) if isinstance(left_w, (int, float)) else (pos.x < cx_safe - 12.0)
            outside_right = (pos.x > right_w - 1.5) if isinstance(right_w, (int, float)) else (pos.x > cx_safe + 12.0)
            if outside_left or outside_right:
                action = "walk_right" if pos.x < cx_safe else "walk_left"
                if action not in s.blocked_actions:
                    self.epoch += 1
                    s.visual_plan = True
                    s.last_hand_role = "retreat_safe"
                    s.observation = f"天黑危险，当前在城墙外(x={pos.x:.1f})，立刻撤回城内保护王冠！"
                    s.plan_steps.append((action, 1.2))
                    return
        if (d["focus"] == "collect_coins" and direction in ("left", "right")
                and not s.danger and self.local_streak < 2):
            action = "walk_" + direction
            if action not in s.blocked_actions:
                self.epoch += 1
                self.local_streak += 1
                s.visual_plan = True
                s.last_hand_role = "local"
                s.observation = "地面金币在" + ("左侧" if direction == "left" else "右侧")
                s.plan_steps.append((action, .45))
                return
        # Daytime hunter/pikeman coin-sweep patrol across inner town & outer hunting fields.
        if (d["focus"] == "collect_coins" and direction is None and s.vision.get("sky") == "day"
                and not s.danger and self.patrol_streak < 3
                and (walls.get("left") is not None or walls.get("right") is not None)):
            cx = s.save.get("castle_x")
            ref_cx = cx if cx is not None else 0.0
            left_bound = (walls["left"] - 6.0) if walls.get("left") is not None else (ref_cx - 24.0)
            right_bound = (walls["right"] + 6.0) if walls.get("right") is not None else (ref_cx + 24.0)
            if pos.portal_safe_left is not None:
                left_bound = max(left_bound, pos.portal_safe_left + 6.0)
            if pos.portal_safe_right is not None:
                right_bound = min(right_bound, pos.portal_safe_right - 6.0)
            tdir = d.get("target_dir")
            if tdir == "left":
                sign = -1
            elif tdir == "right":
                sign = 1
            else:
                if pos.x is not None:
                    if pos.x >= right_bound - 1.5:
                        self.patrol_dir = -1
                    elif pos.x <= left_bound + 1.5:
                        self.patrol_dir = 1
                sign = self.patrol_dir
            action = "walk_right" if sign > 0 else "walk_left"
            if action in s.blocked_actions:
                sign = -sign
                self.patrol_dir = sign
                action = "walk_right" if sign > 0 else "walk_left"
            if action not in s.blocked_actions:
                self.epoch += 1
                self.patrol_streak += 1
                s.visual_plan = True
                s.last_hand_role = "patrol"
                s.observation = f"白天向{'东' if sign > 0 else '西'}侧草地与猎区巡逻，接弓箭手/长矛手收金币"
                s.plan_steps.append((action, 1.25))
                return
        # Forest Beggar Camp fire pixel lock during recruit: align directly onto camp fire & drop 1 coin (zero drift).
        if (d["focus"] == "recruit" and s.vision.get("sky") == "day" and not s.danger
                and s.vision.get("campfire_x") is None and s.vision.get("camp_fire_x") is not None
                and budget["spend"] > 0):
            cx_home = s.save.get("castle_x")
            outside_home = (pos.x is None or cx_home is None or abs(pos.x - cx_home) > 9.0)
            if outside_home:
                cfx = s.vision["camp_fire_x"]
                diff_px = cfx - (W / 2.0)
                if abs(diff_px) <= 42.0:
                    self.epoch += 1
                    s.visual_plan = True
                    s.last_hand_role = "camp_lock"
                    s.observation = f"像素锁定森林流民营地火堆(cx={cfx:.0f})，直接停步抛1枚金币招募"
                    s.plan_steps.append(("drop_coin", 1))
                    return
                action = "walk_right" if diff_px > 0 else "walk_left"
                if action not in s.blocked_actions:
                    sec = round(max(0.3, min(0.7, abs(diff_px) / 85.0)), 2)
                    self.epoch += 1
                    s.visual_plan = True
                    s.last_hand_role = "camp_lock"
                    s.observation = f"发现森林流民营地火堆在{'右' if diff_px > 0 else '左'}侧，微步{sec}s对准火堆"
                    s.plan_steps.append((action, sec))
                    return
        # Precision pixel-anchored navigation to known shop/castle/wall/camp coordinates (zero tokens, zero overshooting).
        target_x, target_label = self._shop_target(d["focus"])
        is_camp = d["focus"] == "recruit"
        is_wall = d["focus"] == "upgrade_wall"
        max_unc = 8.5 if is_camp else (4.5 if is_wall else 2.0)
        max_streak = 8 if is_camp else (6 if is_wall else 4)
        arrive_r = 2.2 if is_camp else (1.4 if is_wall else 0.9)
        if (target_x is not None and pos.x is not None and pos.uncertainty <= max_unc
                and not s.danger and self.anchor_streak < max_streak):
            dx = target_x - pos.x
            if abs(dx) > arrive_r:
                action = "walk_right" if dx > 0 else "walk_left"
                if action not in s.blocked_actions:
                    max_sec = ((1.8 if abs(dx) > 6.0 else 0.8) if is_camp
                               else (1.1 if abs(dx) > 4.0 else 0.65) if is_wall else 0.75)
                    sec = round(max(0.3, min(max_sec, abs(dx) / 4.2)), 2)
                    self.epoch += 1
                    self.anchor_streak += 1
                    s.visual_plan = True
                    s.last_hand_role = "anchor"
                    s.observation = (f"坐标锚点定位(x={pos.x:.1f})：向{'右' if dx > 0 else '左'}"
                                     f"走{sec}s前往{target_label}({target_x:.1f})")
                    s.plan_steps.append((action, sec))
                    return
            elif self.anchor_streak > 0:
                self.next_at = 0.
        if now < self.next_at or (self.worker and self.worker.is_alive()):
            return
        self.local_streak = 0
        self.anchor_streak = 0
        self.patrol_streak = 0
        quiet = (s.vision.get("delta") or 0) < 1.2 and (
            not s.keyboard.held_keys or s.mission == "hold" or d["focus"] == "defend")
        self.next_at = now + (6. if quiet else 2.5)
        task = {k: d[k] for k in ("goal_id", "goal", "focus", "target_dir", "avoid", "success_if")}
        task.update(remaining_steps=budget["steps"], remaining_spend=budget["spend"])
        context = dict(directive=task)
        img = (s.vision_frame, VW, VH) if s.vision_frame else (frame, W, H)
        self.worker = threading.Thread(target=self._run, args=(self.epoch, self.focus_epoch, img, context),
                                       daemon=True, name="kingdom-vision")
        self.worker.start()

    def _run(self, epoch, focus_epoch, frame, context):
        from . import real_game
        s = self.session
        def stopped():
            return s.done.is_set() or epoch != self.epoch

        result = None
        try:
            cloud = getattr(s.engine, "cloud_models", None)
            jpg = bgra_to_jpeg_b64(*(frame if isinstance(frame, tuple) else (frame, W, H))) if cloud else None
            if jpg and not stopped():
                cid = s.config["dealer_cid"]
                layout_label = {"hjk": "（H/K/J）", "arrows": "（方向键）", "wasd": "（WASD）"}.get(s.binding, "")
                sys_prompt = _SYSTEM_TEMPLATE.format(
                    screen_label=s.screen_name + layout_label,
                    partner_label="上屏主人" if s.half_slot == "bottom" else "下屏主人",
                )
                shops = s.save.get("shops") or {}
                cx = s.save.get("castle_x")
                if shops and cx is not None:
                    parts = []
                    for key, label in (("hammer", "工匠铺"), ("bow", "弓箭铺"), ("scythe", "镰刀铺")):
                        if key in shops:
                            diff = round(shops[key] - cx, 1)
                            parts.append(f"{label}在城堡{'右侧' if diff > 0 else '左侧'}{abs(diff)}格")
                    if parts:
                        sys_prompt += "\n本岛布局：" + "，".join(parts) + "。"
                tx, tlabel = self._shop_target(context["directive"]["focus"])
                pos = s.trackers[0].position
                if tx is not None and pos.x is not None and pos.uncertainty <= (8.5 if context["directive"]["focus"] == "recruit" else 2.5):
                    tdx = round(tx - pos.x, 1)
                    if context["directive"]["focus"] == "recruit" and abs(tdx) <= 2.5:
                        sys_prompt += f"\n实时坐标锚点：你已到达{tlabel}附近(偏差{tdx}格)，只要画面看到森林简陋帐篷/小火堆（确认不是城堡大木屋），立刻停步drop_coin 1次抛币招募！"
                    elif context["directive"]["focus"] == "recruit":
                        sys_prompt += f"\n实时坐标锚点：你当前x={pos.x:.1f}，离{tlabel}还有{abs(tdx)}格（尚未到达！禁止现在drop_coin，请继续向{'右' if tdx > 0 else '左'}赶路）。"
                    elif abs(tdx) <= 1.0:
                        sys_prompt += f"\n实时坐标锚点：你已站在{tlabel}正下方附近(偏差{tdx}格)，请核对头顶目标旗帜和投币圈后直接停步pay_coins！"
                    else:
                        sys_prompt += f"\n实时坐标锚点：你当前x={pos.x:.1f}，{tlabel}在你{'右侧' if tdx > 0 else '左侧'}{abs(tdx)}格。"
                system = sys_prompt
                prompt = json.dumps(context, ensure_ascii=False)
                for role in ("video_vision", "map_vision", "city_script"):
                    if stopped():
                        break
                    try:
                        raw = cloud.sync(role, prompt, stopped, system=system, images=[jpg],
                                         tokens=200, timeout=8, no_thinking=True)
                        result = _decision(raw, report=True)
                        break
                    except Exception:
                        _LOG.debug("Kingdom vision unavailable: %s", role)
        except Exception:
            _LOG.debug("Kingdom vision fallback", exc_info=True)
        with s.lock:
            if stopped():
                return
            if s.reason or focus_epoch != self.focus_epoch or s.holding or s.strategy.messages:
                return
            if not result:
                s.last_hand_role = ""
                s.resolve("MODEL_UNAVAILABLE")
                return
            s.last_hand_role = role
            see, steps, status, reason = result
            s.observation = see
            if see:
                self.history.append(see)
            if status == "failed":
                s.resolve(reason)
                return
            steps = s.allowed_steps(steps)
            if not steps or steps[0][0] in s.blocked_actions:
                s.resolve("BLOCKED")
                return
            action, amount = steps[0]
            sky = s.vision.get("sky")
            focus = s.directive.get("focus")
            if focus == "recruit" and action in ("wait", "hold"):
                s.resolve("TARGET_NOT_VISIBLE")
                return
            if focus == "recruit" and action == "drop_coin":
                tx, _ = self._shop_target("recruit")
                pos = s.trackers[0].position
                cx = s.save.get("castle_x")
                spots = [x for x in (*(s.save.get("camps") or ()), *(s.save.get("beggars") or ()))
                         if isinstance(x, (int, float))]
                near_spot = (pos.x is not None and spots and min(abs(pos.x - x) for x in spots) <= 5.5)
                at_home = (s.vision.get("campfire_x") is not None
                           or (pos.x is not None and cx is not None and abs(pos.x - cx) <= 9.0 and not near_spot))
                too_far = (pos.x is not None and pos.uncertainty <= 12.0 and spots and not near_spot)
                if at_home or too_far:
                    if tx is not None and pos.x is not None:
                        dx = tx - pos.x
                        action = "walk_right" if dx > 0 else "walk_left"
                        amount = round(max(0.45, min(1.5, abs(dx) / 4.2)), 2)
                    else:
                        s.resolve("BLOCKED")
                        return
            if action in _MOVES and (s.danger or (sky in ("dusk", "night") and action.startswith("sprint"))):
                s.resolve("BLOCKED")
                return
            if action == "pay_coins":
                if focus in ("upgrade_wall", "upgrade_camp"):
                    amount = max(amount, 2.0)
                elif focus == "pay_merchant":
                    amount = min(amount, 0.75)
            if focus in _PRECISION_FOCUS and action in _MOVES:
                if action.startswith("sprint_"):
                    action = action.replace("sprint_", "walk_")
                tx, _ = self._shop_target(focus)
                pos = s.trackers[0].position
                far_camp = focus == "recruit" and (tx is None or pos.x is None or abs(tx - pos.x) > 4.0)
                amount = min(amount, 1.4 if far_camp else 0.8)
            elif action in _MOVES and sky in ("dusk", "night"):
                amount = min(amount, 1.5)
            s.visual_plan = True
            s.plan_steps.append((action, amount))
            s.wake.set()


class Tracker:
    # World units. Conservative starting estimates, not measured mount speeds.
    WALK, SPRINT, BUFFER, MAX_ERROR = 4., 8., 10., 24.

    def __init__(self, save, seat="p2", keys=None):
        self.castle = _num(save.get("castle_x"))
        edges, portals = save.get("edges") or {}, save.get("portals") or {}
        left = [_num(edges.get("min")), *portals.get("left", [])]
        right = [_num(edges.get("max")), *portals.get("right", [])]
        low = max((v for v in left if _num(v) is not None), default=None)
        high = min((v for v in right if _num(v) is not None), default=None)
        self.position = Position(_num((save.get(seat) or {}).get("x")),
                                 portal_safe_left=None if low is None else low + self.BUFFER,
                                 portal_safe_right=None if high is None else high - self.BUFFER)
        self.portals = portals
        self.intent = "hold"
        self.direction = 1 if seat == "p2" else -1
        self.keys = keys or (("left", "right", "rshift") if seat == "p2" else ("a", "d", "lshift"))
        self.burst_until = 0.

    def integrate(self, held, dt):
        left, right, shift = self.keys
        sign = int(right in held) - int(left in held)
        p = self.position
        if sign and p.x is not None:
            distance = max(0., dt) * (self.SPRINT if shift in held else self.WALK)
            p.x += sign * distance
            p.uncertainty += distance * (.35 if shift in held else .20)
            if dt > .4:
                p.uncertainty = self.MAX_ERROR

    def plan(self, now=None):
        p = self.position
        if self.intent == "hold":
            self.burst_until = 0.
            return set(), False
        now = time.monotonic() if now is None else now
        if self.burst_until and now >= self.burst_until:
            self.burst_until = 0.
            self.intent = "hold"
            return set(), False
        home = self.castle - p.x if p.x is not None and self.castle is not None else None
        if self.intent == "retreat":
            if home is None or p.uncertainty >= self.MAX_ERROR or abs(home) <= p.uncertainty + 1:
                self.intent = "hold"
                return set(), False
            sign = 1 if home > 0 else -1
        else:
            sign = self.direction
        sprint = self.intent.startswith("sprint")
        lookahead = p.uncertainty + .4 * (self.SPRINT if sprint else self.WALK)
        bound = p.portal_safe_right if sign > 0 else p.portal_safe_left
        if bound is not None and p.x is not None and sign * (bound - p.x) <= lookahead:
            self.intent = "retreat" if home is not None and home * sign < 0 else "hold"
            self.burst_until = 0.
            portals = self.portals.get("right" if sign > 0 else "left", [])
            return set(), any(sign * (x - p.x) <= self.BUFFER + lookahead for x in portals)
        if not self.burst_until and (bound is None or p.x is None or p.uncertainty >= self.MAX_ERROR):
            self.intent = "hold"
            return set(), False
        keys = {self.keys[int(sign > 0)]}
        if sprint:
            keys.add(self.keys[2])
        return keys, False


class Session:
    def __init__(self, engine, config, snapshot):
        self.engine, self.config, self.save = engine, config, snapshot
        self.autonomous = config.get("autonomous", True)
        self.observation = self.last_command = ""
        self.event_ledger = deque(maxlen=120)
        self.failed_goals = deque(maxlen=3)
        self.seq = self.frame_id = self.steps = self.no_progress = 0
        self.reserved_spend = 0
        self.pending_action = None
        self.frame_ts = self.goal_start = 0.
        self.last_hand_role = self.last_brain_role = self.last_fail_reason = ""
        self.stalled = False
        self.keyframe_due = True
        self.last_image = -math.inf
        self.blocked_actions = set()
        self.last_stuck = ""
        self.directive = {}
        self.thought = ""
        self.visual_plan = False
        self.strategy = StrategyBrain(self)
        self.brain = VisionBrain(self)
        self.plan_steps = deque()
        self.step_until = self.next_step = 0.
        self.frame = self.vision_frame = None
        self.holding = False
        self.mission = "patrol_kingdom"
        self.settling = False
        self.last_speech = -math.inf
        self.mode = config["match_mode"]
        self.dual = self.mode == "pet_vs_pet"
        seat = config.get("kingdom_seat", "bottom_hjk")
        self.pet_seat = "bottom_hjk" if self.dual else seat if seat in _SEATS else "bottom_hjk"
        self.half_slot, self.binding = self.pet_seat.split("_")
        self.screen_name = "上屏" if self.half_slot == "top" else "下屏"
        self.save_seat = "p1" if self.half_slot == "top" else "p2"
        self.calibrated = self.dual or self.binding == "hjk"
        self.probe_start = self.probe_key = self.probe_pair = None
        self.votes = 0
        if self.binding == "hjk":
            self.tap_down, self.tap_up = "j", "u"
            primary_keys = ("h", "k", "rshift")
        elif self.binding == "arrows":
            self.tap_down, self.tap_up = "down", "up"
            primary_keys = ("left", "right", "rshift")
        else:
            self.tap_down, self.tap_up = "s", "w"
            primary_keys = ("a", "d", "lshift")
        self.keyboard = Keyboard(mode=self.mode, pet_seat=self.pet_seat)
        self.trackers = [Tracker(snapshot, self.save_seat, keys=primary_keys)]
        self.trackers[0].direction = 1
        if self.dual:
            t2 = Tracker(snapshot, "p1", keys=("a", "d", "lshift"))
            t2.direction = -1
            self.trackers.append(t2)
        self.lock = threading.RLock()
        self.done, self.wake = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self.run, name="kingdom-control", daemon=True)
        self.chat = deque(maxlen=64)
        self.commands = deque(maxlen=1)  # Replace stale movement, never replay a backlog.
        self.pending_command = None
        self.last_alert = self.last_tap = -math.inf
        self.tap_until = 0.
        self.reason, self.error = "starting", ""
        self.window, self.vision = {}, {}
        self.empty_camps = {}
        self.merchant_paid_day = -1
        self.danger = self.night_warned = self.blood_warned = False
        self.after_night = False
        self.day_since = 0.
        self.last_tick = time.monotonic()

    def ledger_snapshot(self):
        return self.replay_ledger(self.event_ledger)

    @staticmethod
    def replay_ledger(entries):
        """Fold live entries or their JSON snapshots without running game actions."""
        counts = {key: 0 for key, _, _ in _EVENTS.values()}
        recent = []
        counts["failed"] = 0
        for entry in entries:
            result = entry.result if isinstance(entry, LedgerEntry) else entry["result"]
            event = result["evidence"].get("event")
            if result["status"] == "failed":
                counts["failed"] += 1
            elif event in _EVENTS:
                key, label, _ = _EVENTS[event]
                counts[key] += 1
                recent.append(label)
        return dict(counts, recent_done=recent[-6:])

    def budget(self):
        d = self.directive
        return dict(steps=max(0, d.get("budget_steps", 0)-self.steps),
                    sec=max(0., self.goal_start+d.get("budget_sec", 0)-time.monotonic()),
                    spend=max(0, d.get("max_spend", 0)-d.get("spent_on_goal", 0)-self.reserved_spend))

    def snapshot(self):
        obs = Observation(frame_id=self.frame_id, ts=self.frame_ts,
                          scene=self.vision.get("sky", ""), facts=self.vision.copy(),
                          anchors={"ground_coin_dir": self.vision.get("ground_coin_dir")})
        return dict(obs.facts, frame_id=obs.frame_id, ts=obs.ts, version=obs.version)

    def begin(self, action, amount, owner=False):
        cost = int(action in ("pay_coins", "drop_coin"))
        self.pending_action = dict(action_id=uuid4().hex, before=self.snapshot(), cost=cost,
                                   action=action, amount=amount, owner=owner)
        if not owner:
            self.reserved_spend += cost
            self.steps += 1

    def verify(self):
        p = self.pending_action
        if not p or self.frame_id <= p.get("released", math.inf):
            return
        before, after = p["before"], self.vision
        changed = (after.get("delta") or 0) >= 1.8 or any(
            before.get(k) != after.get(k) for k in ("coin_prompt", "has_coins", "ground_coin_dir"))
        before_gold = before.get("gold_ratio")
        after_gold = after.get("gold_ratio")
        if p["cost"]:
            # Camera motion alone cannot confirm a payment.
            prompt_gone = before.get("coin_prompt") and after.get("coin_prompt") is False
            pouch_changed = before.get("has_coins") and after.get("has_coins") is False
            pouch_appeared = (not before.get("has_coins")) and after.get("has_coins") is True
            drop_thresh = 0.0004 if p["action"] == "drop_coin" else 0.0008
            gold_dropped = (isinstance(before_gold, (int, float)) and isinstance(after_gold, (int, float))
                            and before_gold >= 0.004 and (before_gold - after_gold) >= drop_thresh)
            if not (prompt_gone or pouch_changed or pouch_appeared or gold_dropped):
                self.resolve("UNCERTAIN")
                return
        ground_collected = (before.get("ground_coin_dir") in ("center", p["action"].split("_")[-1])
                            and "ground_coin_dir" in after and not after["ground_coin_dir"])
        pouch_gained = ((not before.get("has_coins") and after.get("has_coins") is True)
                        or (isinstance(before_gold, (int, float)) and isinstance(after_gold, (int, float))
                            and (after_gold - before_gold) >= 0.0012))
        collected = (self.directive.get("focus") == "collect_coins" and p["action"] in _MOVES
                     and (ground_collected or pouch_gained))
        self.resolve("" if changed or p["action"] in ("wait", "hold") else "NO_PROGRESS",
                     "collect_coins" if collected else "")

    def resolve(self, reason="", event=""):
        d = self.directive
        p, self.pending_action = self.pending_action, None
        p = p or dict(action_id=uuid4().hex, before=self.snapshot(), action="decision",
                      amount=0, cost=0, owner=False)
        name, owner = p["action"], p["owner"]
        goal = "owner" if owner else d.get("goal_id", "")
        if owner:
            event = ""
        if not reason and p["cost"] and not owner:
            self.reserved_spend = max(0, self.reserved_spend - p["cost"])
            d["spent_on_goal"] += p["cost"]
            event = d["focus"]
        result = ActionResult(action_id=p["action_id"], goal_id=goal, reason=reason,
                              status="failed" if reason else "confirmed",
                              evidence=dict(event=event, reserved=self.reserved_spend),
                              cost=0 if reason else p["cost"])
        self.seq += 1
        self.event_ledger.append(LedgerEntry(
            seq=self.seq, ts=time.time(), goal_id=goal, action_id=p["action_id"],
            before=p["before"], after=self.snapshot(), result=asdict(result),
            action=dict(name=name, amount=p["amount"], focus=d.get("focus"),
                        goal="主人指令" if owner else d.get("goal", "")),
            frame_hash=self.vision.get("frame_hash", "")))
        if reason:
            self.last_fail_reason = reason
            self.keyframe_due = True
            self.keyboard.release()
            self.plan_steps.clear()
            self.step_until = self.tap_until = self.next_step = 0.
            self.settling = False
            for tracker in self.trackers:
                tracker.intent = "hold"
                tracker.burst_until = 0.
            self.brain.epoch += 1
            if reason == "NO_PROGRESS":
                self.no_progress += 1
                if name == self.last_stuck:
                    self.blocked_actions.add(name)
                self.last_stuck = name
            else:
                self.last_stuck = ""
            if not owner:
                if (d.get("focus") == "recruit" and d.get("spent_on_goal", 0) == 0
                        and reason in ("TARGET_NOT_VISIBLE", "BUDGET_EXCEEDED", "NO_PROGRESS")):
                    now_m = time.monotonic()
                    px = self.trackers[0].position.x
                    marked = False
                    for cx in (self.save.get("camps") or ()):
                        if isinstance(cx, (int, float)) and px is not None and abs(cx - px) <= 6.5:
                            self.empty_camps[round(cx, 1)] = now_m + 90.0
                            marked = True
                    if not marked and reason == "TARGET_NOT_VISIBLE":
                        for cx in (self.save.get("camps") or ()):
                            if isinstance(cx, (int, float)):
                                self.empty_camps[round(cx, 1)] = now_m + 60.0
                self.strategy.completed = False
                self.strategy.failed = True
                self.brain.next_at = 0.
                if reason != "NO_PROGRESS" or self.no_progress >= 3:
                    self.strategy.replace = True
                    if goal and goal not in self.failed_goals:
                        self.failed_goals.append(goal)
                    if len(self.failed_goals) >= 3:
                        self.stalled = self.holding = True
                        self.set_mission("hold")
                        self.say("这边有点卡住了，主人帮我看一眼？", "stalled")
                self.strategy.request()
        elif not owner:
            self.last_stuck = ""
            if event:
                self.failed_goals.clear()
                if event == "pay_merchant":
                    day_val = self.save.get("day")
                    self.merchant_paid_day = int(day_val) if isinstance(day_val, (int, float)) else 0
                if event == "collect_coins" or not self.budget()["spend"]:
                    self.strategy.completed = True
                    self.strategy.request()
            else:
                self.brain.next_at = min(self.brain.next_at, time.monotonic() + 0.4)

    def context(self):
        ctx = {k: self.save.get(k) for k in ("land", "day", "castle_x", "walls", "portals", "camps", "beggars", "shops")}
        now_m = time.monotonic()
        raw_camps = [x for x in (ctx.get("camps") or ()) if isinstance(x, (int, float))]
        if raw_camps:
            ctx["camps"] = [x for x in raw_camps if now_m >= self.empty_camps.get(round(x, 1), 0.)]
            empty = [x for x in raw_camps if now_m < self.empty_camps.get(round(x, 1), 0.)]
            if empty:
                ctx["empty_camps"] = empty
        shops = ctx.get("shops") or {}
        day_val = self.save.get("day")
        cur_day = int(day_val) if isinstance(day_val, (int, float)) else 0
        if "merchant" in shops:
            ctx["merchant_available"] = (self.merchant_paid_day != cur_day)
        ctx.update(screen=self.screen_name, mission=self.mission, estimated_x=self.trackers[0].position.x,
                   sky=self.vision.get("sky"), coin_prompt=self.vision.get("coin_prompt"),
                   pouch_ui=self.vision.get("pouch_ui") or ("visible_gold" if self.vision.get("has_coins")
                                                         else "hidden_may_have_coins"),
                   directive=deepcopy(self.directive), ledger=self.ledger_snapshot())
        return ctx

    def allowed_steps(self, steps):
        d = self.directive
        if not d:
            return steps
        focus = d["focus"]
        facility = _EVENTS.get(focus, ("", "", ""))[2]
        blocked = any(item in (focus, facility) or facility in item for item in d["avoid"])
        budget = self.budget()["spend"]
        allowed = []
        for action, amount in steps:
            if action in ("drop_coin", "pay_coins"):
                if blocked or budget <= 0 or (action == "drop_coin") != (focus == "recruit"):
                    continue
                allowed.append((action, 1 if action == "drop_coin" else amount))
                break  # Observe the result before paying again.
            allowed.append((action, amount))
        return allowed

    def say(self, text, event, silent=False):
        from . import real_game, voice_hub
        now = time.monotonic()
        settings = getattr(self.engine, "_real_game_state", self.config)
        if event == "vision":
            if now - self.last_speech < (15 if settings["speech_mode"] == "chatty" else 45):
                return
            self.last_speech = now
        if event in ("warning", "brake", "pause"):
            if now - self.last_alert < (18 if settings["speech_mode"] == "chatty" else 50):
                return
            self.last_alert = now
        cid = self.config["dealer_cid"]
        text = text[:20]
        self.chat.append(dict(ts=time.time(), role="pet", character_id=cid, text=text, event=event))
        if silent or not settings["voice_enabled"] or getattr(self.engine, "_real_game_shutdown", False):
            return

        def speak():
            try:
                voice_hub.speak_for_scene(self.engine, real_game._BOT_KEYS[cid], text,
                                          emotion="neutral", scene="real_game", play_local=True)
            except Exception:
                _LOG.debug("Kingdom speech unavailable", exc_info=True)
        threading.Thread(target=speak, daemon=True).start()

    def set_mission(self, mission):
        if mission in ("explore_east", "explore_west") and mission != self.mission:
            for i, tracker in enumerate(self.trackers):
                tracker.direction = (1 if mission == "explore_east" else -1) * (-1 if i else 1)
        self.mission = mission

    def set_autonomous(self, value):
        with self.lock:
            if value != self.autonomous:
                self.autonomous = value
                self.brake(self.reason, interrupt=True)
                self.set_mission("patrol_kingdom")
                self.holding = False
                self.brain.next_at = 0.
                self.wake.set()

    def receive(self, text, source):
        match = parse_fast_command(text)
        with self.lock:
            if self.done.is_set():
                raise ValueError("王国共玩已结束")
            self.chat.append(dict(ts=time.time(), role="owner", text=text, source=source))
            action = match["action"] if match else None
            if action and self.pending_command and self.pending_command[0] == action:
                self.pending_command = (action, time.monotonic())
                return match
            if self.reason in ("disabled", "black", "stopped"):
                return match
            if self.danger and action not in (None, "hold", "retreat", "pay_coins", "drop_coin", "mount_ability"):
                self.say("天色危险，先守城。", "reply", silent=True)
                return match
            if action in ("pay_coins", "drop_coin", "mount_ability") and time.monotonic() - self.last_tap < .5:
                return match
            self.brain.next_at = 0.
            if not action:
                self.brain.epoch += 1
                if self.visual_plan:
                    self.plan_steps.clear()
                    self.settling = False
                self.strategy.request(text)
                return None
            if self.stalled:
                self.stalled = False
                self.failed_goals.clear()
                self.strategy.request()
            self.pending_command = None
            self.brake(self.reason, interrupt=True)
            self.wake.set()
            if action in _COMMAND_MISSION:
                self.set_mission(_COMMAND_MISSION[action])
            self.last_command = text
            self.holding = action == "hold"
            if action in _TASK_COMMANDS:
                if action == "task_recruit":
                    self.empty_camps.clear()
                self.autonomous = True
                if self.reason:
                    self.pending_command = (action, time.monotonic())
                    self.say("等你切回来，" + _REPLIES[action], "reply", silent=True)
                    return match
                self._apply_task_command(action)
                self.say(_REPLIES[action], "reply", silent=True)
                return match
            if not self.holding:
                if self.reason:
                    self.pending_command = (action, time.monotonic())
                    self.say("等你切回来，" + _REPLIES[action], "reply", silent=True)
                    return match
                self.commands.append((action, time.monotonic()))
            self.say(_REPLIES[action], "reply", silent=True)
        return match

    def _apply_task_command(self, action):
        spec = _TASK_COMMANDS[action]
        self.autonomous = True
        self.holding = False
        self.stalled = False
        self.failed_goals.clear()
        self.strategy.completed = self.strategy.failed = self.strategy.replace = False
        self.strategy.epoch += 1
        self.strategy.next_at = time.monotonic() + 24.
        self.strategy.install(_directive(spec))
        self.thought = "收到主人指派：" + spec["goal"]
        self.wake.set()

    def update_position(self, now):
        for tracker in self.trackers:
            tracker.integrate(self.keyboard.held_keys, now - self.last_tick)
        self.last_tick = now

    def brake(self, reason, *, interrupt=False):
        self.update_position(time.monotonic())
        self.keyboard.release()
        if self.pending_action:
            self.resolve("UNCERTAIN")
        self.commands.clear()
        self.visual_plan = False
        if self.strategy.worker and self.strategy.worker.is_alive():
            self.strategy.request()
        if interrupt or reason in ("black", "disabled", "stopped", "esc"):
            self.strategy.messages.clear()
            self.brain.messages.clear()
        self.reset_probe()
        if reason in ("focus", "paused") and not interrupt:
            if self.reason != reason:
                self.brain.focus_epoch += 1
        else:
            self.brain.epoch += 1
            if self.observation in (_OBSERVING, "正在观察上屏…", "正在观察下屏…"):
                self.observation = ""
        self.plan_steps.clear()
        self.settling = False
        self.step_until = self.next_step = 0.
        if reason:
            self.frame = self.vision_frame = None
        if reason in ("black", "disabled", "stopped", "esc"):
            self.pending_command = None
        self.tap_until = 0.
        for tracker in self.trackers:
            tracker.intent = "hold"
            tracker.burst_until = 0.
            if reason == "manual":
                tracker.position.x = None
        if reason != self.reason and reason in ("paused", "black"):
            self.say("画面暂停，先停手。", "pause")
        self.reason = reason

    def observe(self, vision):
        self.frame_id += 1
        self.frame_ts = time.time()
        sky = vision.get("sky")
        if sky == "dusk" and self.after_night:
            # Warm orange sky immediately following night is morning sunrise (dawn), not evening dusk!
            vision = dict(vision, sky="day")
            sky = "day"
        changed_sky = (self.vision.get("sky") and sky and self.vision["sky"] != sky)
        self.vision = vision
        if (vision.get("delta") or 0) >= 4:
            self.brain.next_at = 0.
        if changed_sky:
            self.keyframe_due = True
            self.strategy.request()
        if vision["black"] or vision["paused"]:
            self.brake("black" if vision["black"] else "paused")
            return
        self.reason = ""
        # Calibrate live monarch X coordinate from Castle campfire pixel anchor (~20 px per world unit at W=640).
        fire_x, fire_dark = vision.get("campfire_x"), vision.get("campfire_dark") or 0.
        castle_x = self.save.get("castle_x")
        if fire_x is not None and castle_x is not None:
            est_x = round(castle_x + (W / 2.0 - fire_x) / 20.0, 2)
            pos = self.trackers[0].position
            near_known = pos.x is not None and pos.uncertainty < 4.0 and abs(est_x - pos.x) <= 12.0
            strong_castle = fire_dark >= 0.70 and (pos.x is None or abs(est_x - pos.x) <= 18.0)
            if near_known or strong_castle:
                pos.x = est_x
                pos.uncertainty = 0.4
        self.verify()
        now_m = time.monotonic()
        if sky == "day":
            self.danger = self.night_warned = self.blood_warned = False
            if not self.day_since:
                self.day_since = now_m
            elif self.after_night and now_m - self.day_since >= 25.0:
                self.after_night = False
        elif sky == "blood_moon" and not self.blood_warned:
            self.brake("")
            self.danger = self.night_warned = self.blood_warned = self.after_night = True
            self.day_since = 0.
            for tracker in self.trackers:
                tracker.intent = "retreat"
            self.say("血月来了，回城！", "blood_moon")
            self.last_alert = now_m
        elif sky in ("dusk", "night"):
            if sky == "night":
                self.after_night = True
                self.day_since = 0.
            if not self.night_warned:
                self.brake("")
                self.night_warned = True
                for tracker in self.trackers:
                    tracker.intent = "retreat"
                self.say("天快黑了，回城。", "warning")

    def reset_probe(self):
        self.probe_start = self.probe_key = self.probe_pair = None
        self.votes = 0

    def check_screen(self, now, pair, partner_at=-math.inf):
        """Two independent frame intervals during one uninterrupted movement."""
        if self.calibrated:
            return
        moving = self.keyboard.held_keys.intersection(self.trackers[0].keys[:2])
        key = next(iter(moving), None)
        if not key or key != self.probe_key or partner_at >= self.probe_start:
            self.reset_probe()
            if key and now > partner_at + .45:
                self.probe_key, self.probe_start, self.probe_pair = key, now, pair
            return
        if now - self.probe_start < .45:
            return
        deltas = []
        for frame, old in zip(pair, self.probe_pair):
            sample = frame[1::68]
            if max(sample) < 32 or max(old[1::68]) < 32:
                self.reset_probe()
                return
            deltas.append(sum(abs(a-b) for a, b in zip(sample, old[1::68])) / len(sample))
        top, bottom = deltas
        current, other = (top, bottom) if self.half_slot == "top" else (bottom, top)
        self.probe_start, self.probe_pair = now, pair
        vote = 1 if other > current * 2 + 3 else -1 if current > other * 2 + 3 else 0
        self.votes = self.votes + vote if self.votes * vote > 0 else vote
        if abs(self.votes) < 2:
            return
        self.calibrated = True
        if self.votes > 0:
            self.brake("", interrupt=True)
            self.half_slot, self.screen_name, self.save_seat = (
                ("bottom", "下屏", "p2") if self.half_slot == "top" else ("top", "上屏", "p1"))
            self.pet_seat = self.half_slot + "_" + self.binding
            self.trackers[0] = Tracker(self.save, self.save_seat, keys=self.trackers[0].keys)
            self.brain.history.clear()
            self.brain.next_at = 0.
            self.observation = ""
            self.frame = self.vision_frame = None
            self.say(f"我刚确认自己在{self.screen_name}啦。", "calibration", silent=True)
        self.reset_probe()

    def drive(self, now):
        self.update_position(now)
        if self.reason or self.done.is_set():
            return
        if self.pending_command and not self.commands:
            action, queued = self.pending_command
            self.pending_command = None
            if now - queued <= 30:
                self.commands.append((action, now))
        if self.commands:
            self.visual_plan = False
            action, queued = self.commands.pop()
            if now - queued > .5:
                return
            self.holding = False
            if action in _TASK_COMMANDS:
                self._apply_task_command(action)
                return
            if action == "retreat":
                for tracker in self.trackers:
                    tracker.intent = "retreat"
            elif action in ("pay_coins", "drop_coin", "mount_ability"):
                self.plan_steps.append((action, 1.2 if action == "pay_coins" else 1))
            elif action != "resume_patrol":
                self.plan_steps.append((action.replace("patrol_", "walk_"),
                                        2. if action.startswith("sprint") else 3.5))

        if self.stalled:
            self.keyboard.release()
            return
        if (self.autonomous and not self.holding and self.directive and not self.strategy.failed
                and not (self.plan_steps and not self.visual_plan)
                and not self.strategy.completed and not self.strategy.messages
                and not (self.pending_action and self.pending_action["owner"])
                and not self.budget()["sec"]):
            self.resolve("BUDGET_EXCEEDED")
            return
        self.brain.tick(now, self.frame)
        if self.tap_until:
            if now < self.tap_until:
                return
            self.keyboard.release()
            self.tap_until = 0.
        if self.step_until and now >= self.step_until:
            self.keyboard.release()
            for tracker in self.trackers:
                tracker.intent = "hold"
                tracker.burst_until = 0.
            self.step_until = 0.
            self.next_step = now + .15
            self.settling = bool(self.plan_steps and self.plan_steps[0][0] in ("drop_coin", "pay_coins"))
        if self.pending_action and not self.step_until:
            self.pending_action.setdefault("released", self.frame_id)
            return
        if not self.step_until and self.plan_steps:
            if self.visual_plan and (not self.budget()["steps"] or not self.budget()["sec"]):
                self.resolve("BUDGET_EXCEEDED")
                return
            action, amount = self.plan_steps[0]
            if action in ("pay_coins", "drop_coin") and not self.settling:
                self.keyboard.release()
                self.settling = True
                self.next_step = max(self.next_step, now + .12)
                for tracker in self.trackers:
                    tracker.intent = "hold"
                    tracker.burst_until = 0.
            if now < self.next_step:
                self.keyboard.release()
                return
            self.plan_steps.popleft()
            self.begin(action, amount, owner=not self.visual_plan)
            self.settling = False
            if action in ("pay_coins", "drop_coin", "mount_ability"):
                self.keyboard.set_keys({self.tap_up if action == "mount_ability" else self.tap_down})
                self.last_tap = now
                self.tap_until = now + (amount if action == "pay_coins" else .070)
                if action == "drop_coin" and amount > 1:
                    self.plan_steps.appendleft((action, amount - 1))
                    self.next_step = now + .28
                    self.settling = True
                else:
                    self.step_until = self.tap_until
                return
            self.step_until = now + amount
            for i, tracker in enumerate(self.trackers):
                if action in _MOVES:
                    tracker.direction = (-1 if action.endswith("_left") else 1) * (-1 if i else 1)
                    tracker.intent = action.replace("walk_", "patrol_")
                    tracker.burst_until = self.step_until
                else:
                    tracker.intent = "hold"
                    tracker.burst_until = 0.

        keys, braking = set(), False
        for tracker in self.trackers:
            planned, unsafe = tracker.plan(now)
            keys.update(planned)
            braking |= unsafe
        if braking:
            if self.pending_action:
                self.resolve("BLOCKED")
            self.plan_steps.clear()
            self.step_until = 0.
            keys.clear()
            self.say("前面是传送门，先退一点。", "brake")
        self.keyboard.set_keys(keys)

    def refresh_save(self):
        path = Path(os.getenv("USERPROFILE") or Path.home()) / _SAVE
        try:
            if path.stat().st_mtime == self.save.get("mtime"):
                return
        except OSError:
            return
        snapshot = read_save_snapshot(path)
        if snapshot["mtime"] is None:
            return
        with self.lock:
            old_day = self.save.get("day")
            new_day = snapshot.get("day")
            self.save = snapshot
            if (isinstance(old_day, (int, float)) and isinstance(new_day, (int, float))
                    and int(new_day) > int(old_day)):
                # New-day morning bell autosave: clear night flags & respawned empty camps immediately!
                self.danger = self.night_warned = self.blood_warned = False
                self.after_night = True
                self.day_since = time.monotonic()
                self.empty_camps.clear()
                self.strategy.request()
            for i in range(len(self.trackers)):
                old = self.trackers[i]
                seat_key = "p2" if (self.dual and i) else self.save_seat
                tracker = Tracker(snapshot, seat_key, keys=old.keys)
                tracker.direction, tracker.intent = old.direction, old.intent
                tracker.burst_until = old.burst_until
                self.trackers[i] = tracker

    def loop(self, capture, physical):
        foreground = physical.user.GetForegroundWindow
        foreground.restype = wt.HWND
        pair = previous = None
        next_frame = next_save = 0.
        while not self.done.is_set():
            self.wake.clear()
            now = time.monotonic()
            reason = physical()
            if reason == "esc":
                return
            if not reason and _disabled():
                reason = "disabled"
            if not reason and self.window and foreground() != self.window["hwnd"]:
                reason = "focus"
            if reason:
                with self.lock:
                    self.brake(reason)
                previous = None
                next_frame = 0.
                if reason == "focus":
                    self.window = {}
                self.wake.wait(.05 if reason != "focus" else .25)
                continue

            if now >= next_frame and not self.tap_until:
                window = _window()
                self.window = window
                if (not window["foreground"] or window["iconic"] or
                        window["width"] < W or window["height"] < H * 2):
                    with self.lock:
                        self.brake("focus")
                    previous = None
                    self.wake.wait(.25)
                    continue
                pair = None
                if not self.calibrated and callable(getattr(type(capture), "capture_pair", None)):
                    pair = capture.capture_pair(window)
                    frame = pair[int(self.half_slot == "bottom")]
                else:
                    frame = capture(window, self.half_slot)
                vision = analyze_frame(frame, previous, half_slot=self.half_slot)
                vframe = capture.capture_vision(self.half_slot) if callable(getattr(capture, "capture_vision", None)) else None
                previous = frame
                with self.lock:
                    self.observe(vision)
                    if not self.reason:
                        self.frame = frame
                        self.vision_frame = vframe
                next_frame = now + .5

            with self.lock:
                if self.done.is_set():
                    return
                reason = physical()
                if reason == "esc":
                    return
                if reason or foreground() != self.window.get("hwnd"):
                    self.brake(reason or "focus")
                    next_frame = 0.
                    continue
                if pair is not None and not self.reason:
                    self.check_screen(time.monotonic(), pair, physical.partner_at)
                    if self.frame is None:
                        previous = None
                        next_frame = 0.
                        continue
                self.strategy.tick(time.monotonic())
                self.drive(time.monotonic())
                if pair is not None and not self.reason:
                    if not self.probe_key or self.probe_key not in self.keyboard.held_keys:
                        self.check_screen(time.monotonic(), pair, physical.partner_at)
                    pair = None
                moving = bool(self.keyboard.held_keys)
                if moving:
                    next_frame = min(next_frame, now + 1/6)
                delay = .01 if moving else .04
                deadline = self.tap_until
                if deadline > now:
                    delay = min(delay, max(0., deadline - time.monotonic()))
            if now >= next_save and not self.tap_until:
                self.refresh_save()
                next_save = now + 2.
            self.wake.wait(delay)

    def finish(self):
        from . import real_game
        snapshot = self.save
        details = "，".join(f"{label}{snapshot[k]}" for k, label in (("land", "岛屿"), ("day", "天数"))
                           if snapshot.get(k) is not None)
        partner = "室友" if self.dual else "主人"
        match = dict(game_id=real_game.KINGDOM, ts=time.time(), dealer_cid=self.config["dealer_cid"],
                     player_cid=self.config["player_cid"] if self.dual else None,
                     summary=f"和{partner}共玩《王国：两位君主》" + ("，" + details if details else "") + "。")
        for cid in (match["dealer_cid"], match["player_cid"]):
            if cid:
                real_game._remember_match(self.engine, match, cid)

    def run(self):
        physical = capture = None
        try:
            physical = _Physical(self.dual, pet_seat=self.pet_seat)
            capture = Capture()
            with self.lock:
                self.say(f"我来守{self.screen_name}。", "start")
            self.loop(capture, physical)
        except Exception as exc:
            self.error = str(exc)
            _LOG.exception("Kingdom controller stopped")
        finally:
            self.done.set()
            for cleanup in (self.keyboard.release, physical and physical.close, capture and capture.close):
                if cleanup:
                    try:
                        cleanup()
                    except Exception:
                        _LOG.exception("Kingdom cleanup failed")
            with self.lock:
                self.reason = "stopped"
                if capture:
                    self.say("今天先守到这里。", "end")
                    threading.Thread(target=self.finish, daemon=True).start()

    def state(self):
        with self.lock:
            return dict(running=not self.done.is_set(), mode=self.mode, reason=self.reason,
                        autonomous=self.autonomous, pet_seat=self.pet_seat, screen=self.half_slot,
                        mission=self.mission, observation=self.observation,
                        thought=self.thought, goal=self.directive.get("goal", ""),
                        focus=self.directive.get("focus", ""), avoid=list(self.directive.get("avoid", [])),
                        ledger=self.ledger_snapshot(), recent_events=[asdict(e) for e in list(self.event_ledger)[-8:]],
                        stalled=self.stalled, last_fail_reason=self.last_fail_reason,
                        goal_completed=self.strategy.completed, holding=self.holding,
                        budget_left=self.budget(), reserved_spend=self.reserved_spend,
                        last_brain_role=self.last_brain_role, last_hand_role=self.last_hand_role,
                        error=self.error, window_online=bool(self.window.get("hwnd")),
                        window=self.window.copy(), vision=self.vision.copy(), save=deepcopy(self.save),
                        position=asdict(self.trackers[0].position),
                        intent=("pay_coins" if self.tap_down in self.keyboard.held_keys and
                                self.tap_until - self.last_tap > .1 else self.trackers[0].intent),
                        held_keys=sorted(self.keyboard.held_keys), chat=deepcopy(list(self.chat)))


def probe(engine):
    exe, window = find_exe(), _window()
    engine._kingdom_snapshot = read_save_snapshot()
    return dict(exe=str(exe), installed=exe.is_file(), window=window,
                window_online=bool(window["hwnd"]), save=engine._kingdom_snapshot,
                input_enabled=os.name == "nt" and not _disabled())


def is_active(engine):
    session = getattr(engine, "_kingdom_session", None)
    return session is not None and not session.done.is_set()


is_running = is_active


def get_state(engine):
    session = getattr(engine, "_kingdom_session", None)
    if session:
        state = session.state()
        if state["running"]:
            return state
    else:
        state = dict(running=False, chat=[], vision={}, reason="idle", error="", held_keys=[],
                     intent="hold", position=asdict(Position(None)))
    if getattr(engine, "_kingdom_snapshot", None) is not None:
        state["save"] = engine._kingdom_snapshot
    cfg = getattr(engine, "_real_game_state", {}) or {}
    pet_seat = cfg.get("kingdom_seat", "bottom_hjk")
    if pet_seat not in _SEATS:
        pet_seat = "bottom_hjk"
    state.update(autonomous=cfg.get("autonomous", True), pet_seat=pet_seat,
                 screen=pet_seat.split("_")[0], observation="")
    window = _window()
    state.update(window=window, window_online=bool(window["hwnd"]))
    return state


def start(engine, mode=None, **options):
    from . import real_game
    with real_game._LOCK:
        old = getattr(engine, "_kingdom_session", None)
        if old and old.thread.is_alive():
            raise ValueError("王国共玩正在运行或退出")
        if getattr(engine, "_real_game_shutdown", False) or real_game._auto_active(engine):
            raise ValueError("当前不能启动王国共玩")
        config = deepcopy(real_game._state(engine))
        if mode is not None:
            options["match_mode"] = mode
        real_game._configure(config, dict(options, active_game=real_game.KINGDOM))
        session = Session(engine, config, read_save_snapshot())
        real_game._save(engine, config)
        engine._real_game_state = config
        engine._kingdom_snapshot = None
        engine._kingdom_session = session
        session.thread.start()
    return session.state()


def stop(engine):
    session = getattr(engine, "_kingdom_session", None)
    if session:
        session.done.set()
        session.wake.set()
        if session.thread is not threading.current_thread():
            session.thread.join(timeout=2)
        session.keyboard.release()
    return get_state(engine)


def shutdown(engine):
    if getattr(engine, "_kingdom_session", None):
        stop(engine)


def receive_owner_message(engine, text, source="text"):
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 200:
        raise ValueError("请发送 1 到 200 字的王国指令")
    if not is_active(engine):
        raise ValueError("请先开始王国共玩")
    return engine._kingdom_session.receive(text.strip(), source)


def launch_game(engine):
    exe = find_exe()
    if not exe.is_file():
        raise ValueError("未找到王国：两位君主")
    if not _window()["hwnd"]:
        subprocess.Popen([str(exe)], cwd=str(exe.parent))
    return get_state(engine)


def handle_action(engine, data):
    action = data["action"].removeprefix("kingdom_")
    if action == "clear_chat":
        session = getattr(engine, "_kingdom_session", None)
        if session:
            with session.lock:
                session.chat.clear()
        return
    if action == "start":
        return start(engine, **{k: data[k] for k in ("mode", "match_mode", "speech_mode", "dealer_cid",
                                                     "player_cid", "voice_enabled", "autonomous",
                                                     "kingdom_seat") if k in data})
    if action in ("command", "owner_chat", *_REPLIES):
        command = action if action in _REPLIES else data.get("command") or data.get("text")
        return receive_owner_message(engine, command, data.get("source", "text"))
    routes = {"stop": stop, "launch": launch_game, "launch_game": launch_game,
              "probe": probe, "state": get_state}
    if action not in routes:
        raise ValueError("未知王国操作")
    return routes[action](engine)
