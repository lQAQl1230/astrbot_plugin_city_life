"""根据本地时间决定是否启动渲染。"""

from dataclasses import dataclass
from datetime import datetime, time
import re


@dataclass(frozen=True)
class RenderSchedulePolicy:
    render_window_start: str = "always"
    render_window_end: str = "always"
    allow_auto_render_on_missing: bool = False

    def __post_init__(self):
        if not isinstance(self.allow_auto_render_on_missing, bool):
            raise ValueError("allow_auto_render_on_missing 必须是布尔值")
        if self.render_window_start == self.render_window_end == "always":
            return
        for value in (self.render_window_start, self.render_window_end):
            if not isinstance(value, str) or not re.fullmatch(r"\d{2}:\d{2}", value):
                raise ValueError("渲染时段须使用 HH:MM，或两端均使用 always")
            try:
                time.fromisoformat(value)
            except ValueError as exc:
                raise ValueError("渲染时段时间无效") from exc
        if self.render_window_start == self.render_window_end:
            raise ValueError("渲染时段起止时间不能相同，请使用 always")


def decide_render_action(now: datetime, has_images_for_today: bool,
                         policy: RenderSchedulePolicy) -> str:
    """返回 render、use_existing 或 skip_use_fallback。"""
    if has_images_for_today:
        return "use_existing"
    if policy.render_window_start == "always":
        return "render"
    current = now.time().replace(tzinfo=None)
    start = time.fromisoformat(policy.render_window_start)
    end = time.fromisoformat(policy.render_window_end)
    in_window = start <= current < end if start < end else current >= start or current < end
    if in_window or policy.allow_auto_render_on_missing:
        return "render"
    return "skip_use_fallback"
