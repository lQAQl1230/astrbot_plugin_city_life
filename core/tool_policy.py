"""请求级工具策略。只计算允许显示的名称，不注册工具或改变执行权限。"""

from __future__ import annotations

import re
from copy import copy


CORE_TOOLS = frozenset({
    "city_life_get_today_schedule", "city_life_adjust_today_schedule",
    "city_life_record_highlight", "city_life_send_life_photo", "city_life_deliver_gift",
})
TRPG_TOOLS = frozenset({"city_life_trpg_author", "city_life_trpg_invite"})
TAVERN_TOOLS = frozenset({"city_life_tavern_author", "city_life_tavern_invite"})
VOICE_TOOLS = frozenset({"city_life_voice_control", "city_life_speak_voice"})
DYNAMIC_TOOLS = VOICE_TOOLS | TRPG_TOOLS | TAVERN_TOOLS | {
    "city_life_update_owner_state", "city_life_send_sticker", "city_life_review_tomorrow_plan",
    "city_life_bank_action", "city_life_career_action", "city_life_travel_action",
}
ALL_TOOLS = CORE_TOOLS | DYNAMIC_TOOLS
_TRPG_HINT = re.compile(r"(?<![a-z])(?:trpg|kp)(?![a-z])")


def _mapping(value):
    """旧远端缺失或格式异常的状态片段不参与触发。"""
    return value if isinstance(value, dict) else {}


def sticker_available(album: dict) -> bool:
    # 嵌入引擎直接返回完整 items，远程接口还提供未过滤的 total。
    album = _mapping(album)
    total = album.get("total")
    if "total" not in album and isinstance(album.get("items"), list):
        total = len(album["items"])
    mode = _mapping(album.get("settings")).get("real_qq_send_mode")
    return mode in ("free", "both") and type(total) is int and total > 0


def allowed_tools(message: str, *, owner_private: bool, embedded: bool, state: dict,
                  album: dict, config: dict) -> frozenset[str]:
    """复用本轮状态。旧主实例缺少 tool_context 时仍可按本机配置和消息筛选。"""
    state = _mapping(state)
    context = _mapping(state.get("tool_context"))
    voice = VOICE_TOOLS if context.get("voice_tools_enabled") is True else frozenset()
    if context.get("tool_mount_mode", config.get("tool_mount_mode")) == "all":
        return (ALL_TOOLS - VOICE_TOOLS) | voice

    text = message.casefold()

    def mentions(*words):
        return any(word in text for word in words)

    allowed = set(CORE_TOOLS | voice)
    if (owner_private and config.get("enable_owner_observation", True) is True
            and context.get("enable_owner_observation", True) is True):
        allowed.add("city_life_update_owner_state")
    if sticker_available(album):
        allowed.add("city_life_send_sticker")
    tomorrow = _mapping(state.get("tomorrow_plan"))
    if embedded and ((tomorrow and not tomorrow.get("locked")) or mentions("明日", "明天", "计划", "日程")):
        allowed.add("city_life_review_tomorrow_plan")
    if (owner_private or context.get("trpg_active") is True
            or mentions("跑团", "模组", "骰子") or _TRPG_HINT.search(text)):
        allowed.update(TRPG_TOOLS)
    if owner_private or context.get("tavern_pending") is True or mentions("酒馆", "角色卡", "演戏", "剧场"):
        allowed.update(TAVERN_TOOLS)

    # 远程调用还受本机执行开关约束，嵌入模式以面板实时设置为准。
    autonomy = config.get("enable_ai_autonomy", True)
    if context.get("enable_ai_autonomy", autonomy) is True and (embedded or autonomy is True):
        panel = _mapping(state.get("career_state"))
        kind = _mapping(state.get("active_block")).get("block_kind")
        debt = _mapping(panel.get("loan")).get("debt")
        trip = _mapping(panel.get("travel")).get("active_trip")
        if mentions("银行", "借款", "还款", "存款") or (isinstance(debt, (int, float)) and debt > 0):
            allowed.add("city_life_bank_action")
        if mentions("工作", "面试", "兼职", "梦想") or kind in ("work", "part_time"):
            allowed.add("city_life_career_action")
        if mentions("旅行", "出游", "车票", "机票") or kind == "travel" or trip:
            allowed.add("city_life_travel_action")
    return frozenset(allowed)


def filter_tool_set(tool_set, allowed):
    """只复制请求容器和列表，保留原工具实例、顺序和其他插件的全部工具。"""
    tools = getattr(tool_set, "tools", None)
    if not isinstance(tools, list):
        return tool_set
    result = copy(tool_set)
    result.tools = [
        tool for tool in tools
        if getattr(tool, "name", None) not in ALL_TOOLS or (tool.name in allowed and getattr(tool, "active", True))
    ]
    return result
