"""Exercise the actual request hook without initializing an AstrBot instance."""
import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import docstring_parser
import pytest

from core import tavern, tool_policy, trpg
from core.client import EngineGateway
from core.engine import CityLifeEngine
from tests.test_owner_observer_v2 import load_plugin


CORE = {"city_life_" + name for name in (
    "get_today_schedule", "adjust_today_schedule", "record_highlight",
    "send_life_photo", "deliver_gift",
)}
TRPG = {"city_life_trpg_author", "city_life_trpg_invite"}
TAVERN = {"city_life_tavern_author", "city_life_tavern_invite"}
OWNER = "city_life_update_owner_state"
STICKER = "city_life_send_sticker"
REVIEW = "city_life_review_tomorrow_plan"
BANK = "city_life_bank_action"
CAREER = "city_life_career_action"
TRAVEL = "city_life_travel_action"


def registered_tools():
    # AstrBot register_llm_tool reads Args with docstring_parser. All parameters
    # here already use JSON Schema types, so no Python type aliases are needed.
    source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
    tools = []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        for dec in fn.decorator_list:
            if not isinstance(dec, ast.Call) or getattr(dec.func, "attr", "") != "llm_tool":
                continue
            name = next(k.value.value for k in dec.keywords if k.arg == "name")
            doc = docstring_parser.parse(ast.get_docstring(fn, clean=False))
            props = {p.arg_name: dict(type=p.type_name, description=p.description) for p in doc.params}
            assert list(props) == [arg.arg for arg in fn.args.args[2:]], name
            assert all(p["type"] in ("string", "boolean", "number") for p in props.values())
            tools.append(NS(name=name, description=doc.description.strip(),
                            parameters=dict(type="object", properties=props)))
    assert len(tools) == len(tool_policy.ALL_TOOLS) == 17
    assert {t.name for t in tools} == tool_policy.ALL_TOOLS
    return tools


def schema_bytes(tool_set):
    schema = [dict(type="function", function=vars(t)) for t in sorted(tool_set.tools, key=lambda t: t.name)]
    return len(json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


@pytest.fixture
def plugin():
    p = object.__new__(load_plugin())
    p.config = {"owner_user_ids": ["owner"]}
    p.engine = None
    p.tz_name = "Asia/Shanghai"
    p.gateway = NS(get_state=AsyncMock(return_value={}), sticker_state=Mock(return_value={}))
    return p


def event(text, owner=False, private=True):
    return NS(get_message_str=lambda: text, is_admin=lambda: False,
              get_sender_id=lambda: "owner" if owner else "guest", is_private_chat=lambda: private)


def mounted(plugin, text="你好", *, owner=False, private=True, source=None):
    req = NS(func_tool=source or NS(tools=registered_tools()))
    asyncio.run(plugin.inject_city_life_context(event(text, owner, private), req))
    return {tool.name for tool in req.func_tool.tools}


def test_daily_schema_and_foreign_tools(plugin):
    full = NS(tools=registered_tools())
    req = NS(func_tool=full)
    asyncio.run(plugin.inject_city_life_context(event("晚上好"), req))
    assert {t.name for t in req.func_tool.tools} == CORE == tool_policy.CORE_TOOLS
    before, after = schema_bytes(full), schema_bytes(req.func_tool)
    print(f"OpenAI UTF-8 {before} -> {after} bytes ({1 - after / before:.2%} smaller)")
    assert after <= before * 0.35
    plugin.gateway.get_state.assert_awaited_once_with("hajimi")
    plugin.gateway.sticker_state.assert_called_once_with("hajimi")

    foreign = [NS(name="other_search"), NS(name="city_life_extra"), NS(name="other_calendar", active=False)]
    full.tools[1:1] = foreign
    req = NS(func_tool=full)
    asyncio.run(plugin.inject_city_life_context(event("早安", private=False), req))
    expected = [t for t in full.tools if t.name in CORE or t in foreign]
    assert req.func_tool.tools == expected
    assert all(a is b for a, b in zip(req.func_tool.tools, expected))


def test_owner_private_and_observation(plugin):
    assert mounted(plugin, owner=True, private=False) == CORE
    assert mounted(plugin, owner=True) == CORE | TRPG | TAVERN | {OWNER}
    plugin.config["enable_owner_observation"] = False
    assert mounted(plugin, owner=True) == CORE | TRPG | TAVERN
    plugin.config["enable_owner_observation"] = True
    plugin.gateway.get_state.return_value = {"tool_context": {"enable_owner_observation": False}}
    assert mounted(plugin, owner=True) == CORE | TRPG | TAVERN


@pytest.mark.parametrize("mode,total,expected", [
    ("off", 2, False), ("prob", 1, False), ("both", 0, False),
    ("free", 1, True), ("both", 2, True),
])
def test_sticker_stock(plugin, mode, total, expected):
    plugin.gateway.sticker_state.return_value = dict(settings=dict(real_qq_send_mode=mode), total=total)
    assert mounted(plugin) == CORE | ({STICKER} if expected else set())


@pytest.mark.parametrize("keywords,extra", [
    (("跑团", "TrPg", "模组", "KP", "骰子"), TRPG),
    (("酒馆", "角色卡", "演戏", "剧场"), TAVERN),
    (("银行", "借款", "还款", "存款"), {BANK}),
    (("工作", "面试", "兼职", "梦想"), {CAREER}),
    (("旅行", "出游", "车票", "机票"), {TRAVEL}),
])
def test_intents(plugin, keywords, extra):
    for word in keywords:
        assert mounted(plugin, "聊聊" + word) == CORE | extra


def test_missing_or_malformed_remote_state(plugin):
    plugin.gateway.get_state.side_effect = TimeoutError
    plugin.gateway.sticker_state.side_effect = TimeoutError
    assert mounted(plugin, "backpack") == CORE
    assert mounted(plugin, "你来当kp吧") == CORE | TRPG
    plugin.gateway.get_state.side_effect = None
    plugin.gateway.get_state.return_value = {"tool_context": "invalid"}
    assert mounted(plugin, "买机票") == CORE | {TRAVEL}


@pytest.mark.parametrize("state,extra", [
    (dict(career_state=dict(loan=dict(debt=15))), {BANK}),
    (dict(active_block=dict(block_kind="work")), {CAREER}),
    (dict(active_block=dict(block_kind="part_time")), {CAREER}),
    (dict(career_state=dict(travel=dict(active_trip=dict(status="visiting")))), {TRAVEL}),
    (dict(active_block=dict(block_kind="travel")), {TRAVEL}),
    (dict(career_state=dict(career=dict(job_id="office"), loan=dict(debt=0)),
          trpg=dict(recent_stories=["判定"]), context_note="工作、银行和旅行"), set()),
])
def test_business_state_and_autonomy(plugin, state, extra):
    plugin.gateway.get_state.return_value = state
    assert mounted(plugin) == CORE | extra
    plugin.config["enable_ai_autonomy"] = False
    assert mounted(plugin, "去银行兼职再旅行") == CORE
    plugin.config["enable_ai_autonomy"] = True
    state["tool_context"] = {"enable_ai_autonomy": False}
    assert mounted(plugin, "借款工作买车票") == CORE


def test_review_only_on_main(plugin):
    plugin.gateway.get_state.return_value = dict(tomorrow_plan=dict(locked=False))
    assert mounted(plugin, "明天的计划") == CORE
    plugin.engine = NS(daily_enabled=False)
    assert mounted(plugin) == CORE | {REVIEW}
    plugin.gateway.get_state.return_value["tomorrow_plan"]["locked"] = True
    assert mounted(plugin) == CORE
    for word in ("明天", "明日", "计划", "日程"):
        assert mounted(plugin, word) == CORE | {REVIEW}


def test_real_game_flags_and_panel(plugin, tmp_path):
    engine = CityLifeEngine(tmp_path, enable_desktop_toast=False)
    plugin.engine = engine
    plugin.gateway = EngineGateway(engine=engine)
    db = engine.storage
    session = trpg.create_session(db, "power_outage", ["hajimi"])
    invite = tavern.create_invite(db, "owner", ["hajimi"], "cyber_bartender")
    assert mounted(plugin) == CORE | TRPG | TAVERN
    plugin.config["character_id"] = "mang"
    assert mounted(plugin) == CORE
    plugin.config["character_id"] = "hajimi"
    trpg.finish_session(db, session["session_id"])
    tavern.respond_invite(db, invite["invite_id"], "hajimi", False)
    assert mounted(plugin) == CORE
    engine.update_panel_settings({"tool_mount_mode": "all"})
    assert mounted(plugin) == tool_policy.ALL_TOOLS - tool_policy.VOICE_TOOLS
    engine.update_panel_settings({"tool_mount_mode": "slim"})
    assert mounted(plugin) == CORE


def test_all_and_disabled_tools(plugin):
    plugin.config["tool_mount_mode"] = "all"
    assert mounted(plugin) == tool_policy.ALL_TOOLS - tool_policy.VOICE_TOOLS
    source = NS(tools=[t for t in registered_tools() if t.name not in {TRAVEL, "city_life_deliver_gift"}])
    next(t for t in source.tools if t.name == BANK).active = False
    assert mounted(plugin, "旅行还款", source=source) == tool_policy.ALL_TOOLS - tool_policy.VOICE_TOOLS - {
        TRAVEL, BANK, "city_life_deliver_gift",
    }
    assert len(source.tools) == 15
    plugin.config.clear()
    assert mounted(plugin, "旅行还款", source=source) == CORE - {"city_life_deliver_gift"}


def test_concurrent_requests_sharing_registry(plugin):
    registry = NS(tools=registered_tools())
    original = list(registry.tools)
    first, second = NS(func_tool=registry), NS(func_tool=registry)

    async def both():
        await asyncio.gather(plugin.inject_city_life_context(event("跑团"), first),
                             plugin.inject_city_life_context(event("旅行"), second))

    asyncio.run(both())
    assert {t.name for t in first.func_tool.tools} == CORE | TRPG
    assert {t.name for t in second.func_tool.tools} == CORE | {TRAVEL}
    assert registry.tools == original
    assert plugin.gateway.get_state.await_count == plugin.gateway.sticker_state.call_count == 2
