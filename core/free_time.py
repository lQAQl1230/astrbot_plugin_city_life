
import re
from .models import parse_iso_dt


def parse_free(value, start: int, end: int) -> tuple[int, int] | None:
    if type(start) is not int or type(end) is not int:
        return None
    if not 0 <= start < end <= 24 * 60:
        return None
    if not isinstance(value, dict) or value.keys() != {"start", "end"}:
        return None

    minutes = []
    for field in ("start", "end"):
        time = value[field]
        if not isinstance(time, str) or not re.fullmatch(
            r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", time
        ):
            return None
        minutes.append(int(time[:2]) * 60 + int(time[3:]))

    free_start, free_end = minutes
    if not max(start, 7 * 60) <= free_start <= free_end - 5:
        return None
    if free_end > min(end, 23 * 60):
        return None
    return free_start, free_end

# Protect appointments even when the draft calls them leisure.
PROTECTED = ("睡", "午休", "打盹", "吃饭", "早餐", "午餐", "晚餐", "早饭", "午饭",
             "晚饭", "用餐", "做饭", "洗澡", "洗漱", "上班", "下班", "工作", "加班",
             "通勤", "赶车", "出发", "旅途", "旅行", "旅游", "出差", "赶路", "乘车",
             "约会", "见面", "邀约", "赴约", "聚会", "会面", "约好", "会议", "开会",
             "就医", "看病", "吃药", "生病", "养病", "照顾", "康复", "健康休息",
             "训练", "练功", "练习", "复习", "考试", "上课", "演出")


def bounds(b, tz="Asia/Shanghai"):
    if (not b.free_time or b.block_kind!="leisure" or b.status in ("completed","cancelled")
            or b.meetup_id or b.meetup_note or b.job_id or b.trip_id or b.is_highlight
            or b.activity_cost or any(w in b.base_activity() for w in PROTECTED)
            or b._free_origin != (b.start_at,b.end_at,b.poi_id,b.base_activity())):
        return None
    start = parse_iso_dt(b.start_at,tz)
    end = parse_iso_dt(b.end_at,tz)
    if start.date()!=end.date() or start.utcoffset()!=end.utcoffset():
        return None
    minute = start.hour*60+start.minute+int(bool(start.second or start.microsecond))
    parsed = parse_free(b.free_time,minute,end.hour*60+end.minute)
    if parsed:
        return tuple(start.replace(hour=m//60,minute=m%60,second=0,microsecond=0) for m in parsed)
    return None


def overlaps(plan,b,span,tz):
    return any(other is not b and other.status!="cancelled"
               and parse_iso_dt(other.start_at,tz)<span[1]
               and parse_iso_dt(other.end_at,tz)>span[0] for other in plan.blocks)

