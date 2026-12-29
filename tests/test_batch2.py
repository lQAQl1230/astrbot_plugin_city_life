import asyncio
from contextlib import nullcontext
from datetime import datetime
import json
import sqlite3
import sys
from threading import Lock
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from core import app_presence, creator_studio, digital_echo, draw_studio, video_feedback
from core.client import EngineGateway
from tests.test_owner_observer_v2 import load_plugin


SID = "a" * 32


@pytest.fixture
def plugin():
    p = object.__new__(load_plugin())
    p.config = {}
    p.engine = None
    p.tz_name = "Asia/Shanghai"
    p.gateway = Mock()
    p.gateway.sticker_state.return_value = dict(
        settings=dict(real_qq_send_mode="both", real_qq_send_prob=1),
        items=[dict(id=SID, category="笑")])
    p._sticker_component = Mock()
    return p


class Event:
    __slots__ = ("send",)

    def __init__(self):
        self.send = AsyncMock()

    def chain_result(self, chain):
        return chain

    def get_platform_name(self):
        return "aiocqhttp"

    def get_result(self):
        raise AssertionError("already sent")


def test_sent_despite_stats_failure_and_no_repeat(plugin, monkeypatch):
    event = Event()
    plugin.gateway.sticker_mark_used.side_effect = TimeoutError
    result = asyncio.run(plugin.city_life_send_sticker(event, sticker_id=SID))
    assert json.loads(result)["ok"]
    event.send.assert_awaited_once()
    read = Mock(return_value=NS(chain=[]))
    monkeypatch.setattr(Event, "get_result", read)
    asyncio.run(plugin.city_sticker_decorate(event))
    read.assert_not_called()
    result = asyncio.run(plugin.city_life_send_sticker(Event(), sticker_id=SID))
    assert json.loads(result)["error"] == "cooldown"
    plugin._sticker_component.assert_called_once()
    assert not hasattr(plugin, "_last_sticker_at")


def test_send_failure_and_concurrency(plugin):
    event = Event()
    event.send.side_effect = OSError
    assert not json.loads(asyncio.run(plugin.city_life_send_sticker(event, sticker_id=SID)))["ok"]

    async def race():
        return await asyncio.gather(*(plugin.city_life_send_sticker(Event(), sticker_id=SID)
                                      for _ in range(2)))
    assert sum(json.loads(r)["ok"] for r in asyncio.run(race())) == 1


def test_cache(tmp_path, monkeypatch):
    gw = EngineGateway(remote_url="http://localhost")
    response = MagicMock()
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: nullcontext(response))
    response.headers = {"Content-Type": "text/html"}
    def fetch():
        return gw.sticker_file_path("gpt", SID, tmp_path)
    with pytest.raises(ValueError):
        fetch()
    response.read.assert_not_called()
    response.headers = {"Content-Type": "image/jpeg; charset=binary"}
    response.read.side_effect = lambda n: bytes(n)
    with pytest.raises(ValueError):
        fetch()
    response.read.assert_called_once_with(12 * 1024**2 + 1)
    response.read.side_effect = None
    response.read.return_value = b"old"
    dest = fetch()
    response.read.return_value = b"new"
    def fail(src, target):
        assert target == dest and dest.read_bytes() == b"old"
        raise OSError
    monkeypatch.setattr("core.client.os.replace", fail)
    with pytest.raises(OSError):
        fetch()
    assert list(tmp_path.iterdir()) == [dest] and dest.read_bytes() == b"old"


def test_context_independent(plugin, monkeypatch):
    plugin.gateway.get_state = AsyncMock(side_effect=TimeoutError)
    plugin._is_owner_private_event = lambda e: False
    event = Mock()
    event.get_message_str.return_value = "视频"
    req = NS(extra_user_content_parts=[])
    parts = MagicMock()
    monkeypatch.setitem(sys.modules, "astrbot.core.agent.message", parts)
    monkeypatch.setitem(sys.modules, "tests.core.video_feedback", video_feedback)
    hint = Mock(return_value="回忆内容")
    monkeypatch.setattr(video_feedback, "chat_hint", hint)
    warn = plugin._context_warning.__globals__["logger"].warning
    for _ in range(2):
        asyncio.run(plugin.inject_city_life_context(event, req))
    assert warn.call_count == 1
    note = parts.TextPart.call_args.kwargs["text"]
    assert "回忆内容" in note and "手机表情包" in note


@pytest.mark.parametrize("name", ["GPT", "改名"])
def test_gpt(name):
    pets = [dict(cid="hajimi", name="龙娘", free=True), dict(cid="gpt", name=name, free=True)]
    s = dict(category="creative", active_sec=600, source="manual")
    cfg = dict(enabled=True, auto_peek=True, min_receipt_min=1, emotion_link=False)
    now = datetime.now()
    app_presence._maybe_peek({}, s, now, cfg, pets, False)
    assert s["peek"]["name"] == name and "茶给你温着" in s["peek"]["line"]
    app_presence._finish(None, s, now, cfg, pets, False)
    engine = NS(storage=NS(load_profile=lambda cid: NS(display_name=name)))
    assert draw_studio._character_label("builtin:gpt", engine) == name
    assert s["companion_cid"] == "gpt" and "喝口水" in s["summary"]


@pytest.mark.parametrize("status", ["情绪接口未就绪", "情绪中枢关闭", "角色未匹配", "已取消", "未确认，不重试"])
def test_echo(status, monkeypatch):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
    storage = NS(_connect=lambda **kw: db, get_setting=lambda *a: dict(enabled=status != "已取消"))
    engine = NS(storage=storage, social_cid="hajimi", emotion_engine_url="host",
                _mutation_thread_lock=Lock(), _local_peer_views={})
    if status != "情绪接口未就绪":
        engine._local_peer_views["gpt"] = NS(social_cid="gpt", emotion_engine_url="peer")
    rpc = Mock(side_effect=[dict(enabled=status != "情绪中枢关闭",
                                 character_id="other" if status == "角色未匹配" else "gpt"), TimeoutError()])
    monkeypatch.setattr(video_feedback, "_local", rpc)
    def reserve(kind="drawing"):
        return digital_echo.reserve(db, "gpt", dict(enabled=True), kind, "source", datetime.now())
    job = reserve()
    assert digital_echo.deliver(engine, job) == status
    assert all(c.args[0] == "peer" for c in rpc.call_args_list)
    if status == "未确认，不重试":
        assert rpc.call_count == 2 and reserve() is None
    else:
        assert rpc.call_count <= 1
        assert job[2] not in digital_echo.read(db, "gpt")["seen"]
        assert reserve("creator") and reserve() == job
    db.close()


@pytest.mark.parametrize("creator", [True, False])
def test_render_lock(creator, monkeypatch):
    lock = Lock()
    engine = NS(comfy=NS(_render_lock=lock), tz_name="Asia/Shanghai",
                _shutdown_event=NS(is_set=lambda: False))
    held = []
    def local(*args):
        held.append(lock.locked())
        raise OSError
    def cloud(*args):
        held.append(lock.locked())
        return b"ok"
    for key, fn in dict(_options=lambda *a: ["comfy", "cloud"], _local=local, _cloud=cloud,
                        _png=lambda raw, ratio: raw, _publish=lambda *a: a[-1]).items():
        monkeypatch.setattr(draw_studio, key, fn)
    monkeypatch.setattr(creator_studio, "config", lambda e: {})
    monkeypatch.setattr(creator_studio, "_check_run", lambda *a: None)
    task = dict(by_pet=False, backend="auto", ratio="1:1", style="", mood="")
    if creator:
        creator_studio._render(engine, "gpt", task, dict(visual_prompt="sky"), "auto", False)
    else:
        draw_studio._run(engine, task)
    assert held == [True, False]
