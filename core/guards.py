"""Four hard schedule guards and 15-minute pre-meetup consistency check."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from .map_importer import estimate_travel_minutes
from .models import (
    COMMITMENT_BLOCK_KINDS,
    DEFAULT_MAX_DAILY_REPLANS,
    DEFAULT_MAX_REJECT_ROUNDS,
    DEFAULT_MEETUP_PRECHECK_MINUTES,
    CharacterProfile,
    CityMap,
    DailyPlan,
    PlanBlock,
    SharedMeetup,
    parse_iso_dt,
)


def clamp_character_profile(profile: CharacterProfile) -> CharacterProfile:
    """Hard Guard #1: Clamp self-filled routine bounds to prevent absurd hours."""
    profile.wake_hour = max(5, min(12, int(profile.wake_hour)))
    profile.sleep_hour = max(19, min(24, int(profile.sleep_hour)))
    if profile.sleep_hour - profile.wake_hour < 8:
        profile.sleep_hour = min(24, profile.wake_hour + 12)
    profile.outing_willingness = max(0.1, min(0.95, float(profile.outing_willingness)))
    profile.max_daily_outings = max(1, min(4, int(profile.max_daily_outings)))
    return profile


def validate_and_repair_plan(
    plan: DailyPlan,
    profile: CharacterProfile,
    city_map: CityMap,
    tz_name: str = "Asia/Shanghai",
) -> tuple[DailyPlan, list[str]]:
    """Hard Guard #1 & #2: Validate routine bounds and anti-teleport travel times.

    Repairs minor gaps by inserting transition/adjustment notes or rejecting invalid leaps.
    Returns (plan, warnings).
    """
    profile = clamp_character_profile(profile)
    warnings: list[str] = []
    if not plan.blocks:
        return plan, ["剧本为空"]

    sorted_blocks = sorted(plan.blocks, key=lambda b: parse_iso_dt(b.start_at, tz_name))
    repaired: list[PlanBlock] = []
    outing_count = 0
    home_poi = next((p for p in city_map.pois if p.category == "home"), None)
    tz = parse_iso_dt(f"{plan.date}T00:00:00", tz_name).tzinfo
    day_wake = datetime.combine(date.fromisoformat(plan.date), time(profile.wake_hour), tzinfo=tz)
    day_sleep = datetime.combine(date.fromisoformat(plan.date), time.min, tzinfo=tz) + timedelta(hours=profile.sleep_hour)

    for block in sorted_blocks:
        if block.status == "cancelled" or block.block_kind in COMMITMENT_BLOCK_KINDS:
            repaired.append(block)
            continue
        start_dt = parse_iso_dt(block.start_at, tz_name)
        end_dt = parse_iso_dt(block.end_at, tz_name)
        if end_dt <= start_dt:
            end_dt = start_dt + timedelta(minutes=55)
            block.end_at = end_dt.isoformat()
            warnings.append(f"{block.block_id} 结束时间异常，已修正为 55 分钟区间")

        # Hard Guard #1: Enforce wake/sleep bounds
        if start_dt < day_wake:
            warnings.append(f"{block.poi_name} 安排过早（早于起床时间 {profile.wake_hour}:00），已跳过")
            continue
        if end_dt > day_sleep:
            if home_poi and block.poi_id != home_poi.poi_id:
                warnings.append(f"{block.poi_name} 晚于休息时间 {profile.sleep_hour}:30，改为在家休息")
                block.poi_id = home_poi.poi_id
                block.poi_name = home_poi.name
                block.is_indoor = True
                block.activity = "回家洗漱准备休息"

        # Limit outdoor outings per day
        if not block.is_indoor:
            outing_count += 1
            if outing_count > profile.max_daily_outings and home_poi:
                warnings.append(
                    f"当日外出超过上限 {profile.max_daily_outings} 次，将 {block.poi_name} 改为在家歇息"
                )
                block.poi_id = home_poi.poi_id
                block.poi_name = home_poi.name
                block.is_indoor = True
                block.activity = "在家整理杂物、歇息恢复精力"

        # Hard Guard #2: Anti-teleport check vs previous active/planned block
        prev_active = next((b for b in reversed(repaired) if b.status != "cancelled"), None)
        if prev_active is not None:
            prev = prev_active
            prev_end = parse_iso_dt(prev.end_at, tz_name)
            prev_poi = city_map.get_poi(prev.poi_id)
            curr_poi = city_map.get_poi(block.poi_id)
            if prev_poi and curr_poi and prev_poi.poi_id != curr_poi.poi_id:
                from .transport import plan_trip
                trip = plan_trip(city_map, prev_poi, curr_poi, "clear", float("inf"))
                if trip is None:
                    block.poi_id, block.poi_name = prev_poi.poi_id, prev_poi.name
                    block.is_indoor = prev_poi.is_indoor
                    block.activity = f"远处暂时无法到达，留在{prev_poi.name}附近"
                    warnings.append("目的地超出交通范围，已回选当前片区")
                    needed_min = 0
                else:
                    for key, value in trip.items():
                        setattr(block, key, value)
                    needed_min = trip["travel_minutes"]
                gap_min = int((start_dt - prev_end).total_seconds() // 60)
                if gap_min < needed_min:
                    # Shift start_at forward to respect real commute time
                    new_start = prev_end + timedelta(minutes=needed_min)
                    duration = max(timedelta(minutes=35), end_dt - start_dt)
                    new_end = new_start + duration
                    warnings.append(
                        f"从 {prev.poi_name} 到 {block.poi_name} 至少需 {needed_min} 分钟通勤，"
                        f"已顺延至 {new_start.strftime('%H:%M')} 防瞬移"
                    )
                    block.start_at = new_start.isoformat()
                    block.end_at = new_end.isoformat()
                    start_dt, end_dt = new_start, new_end
                    if start_dt < day_wake or end_dt > day_sleep:
                        if home_poi:
                            block.poi_id = home_poi.poi_id
                            block.poi_name = home_poi.name
                            block.is_indoor = True
                            block.activity = "回家休息并重新安排作息"
                            block.start_at = max(start_dt, day_wake).isoformat()
                            block.end_at = min(end_dt, day_sleep).isoformat()

        # Same-location blocks cannot overlap after any repair.
        if repaired:
            prev_same = repaired[-1]
            prev_end = parse_iso_dt(prev_same.end_at, tz_name)
            if prev_same.poi_id == block.poi_id and start_dt < prev_end:
                duration = max(timedelta(minutes=35), end_dt - start_dt)
                block.start_at = prev_end.isoformat()
                block.end_at = min(prev_end + duration, day_sleep).isoformat()
                warnings.append(f"{block.poi_name} 与上一段同地点重叠，已顺延")

        repaired.append(block)

    plan.blocks = repaired
    return plan, warnings


def check_reject_allowed(plan: DailyPlan, max_rounds: int = DEFAULT_MAX_REJECT_ROUNDS) -> tuple[bool, str]:
    """Hard Guard #3: Allow at most 2 rejection rounds per daily script."""
    if plan.locked:
        return False, "今日剧本已锁定，不能再驳回"
    if plan.reject_round >= max_rounds:
        return False, f"已达到最大驳回轮次（{max_rounds} 轮），剧本已自动定稿"
    return True, "ok"


def check_replan_allowed(plan: DailyPlan, max_replans: int = DEFAULT_MAX_DAILY_REPLANS) -> tuple[bool, str]:
    """Hard Guard #4: Cap daytime schedule rewrites at 2-3 times per day."""
    if plan.replan_count >= max_replans:
        return False, f"今日日程改写已达上限（{max_replans} 次），不可再大改"
    return True, "ok"


def precheck_meetup_before_start(
    meetup: SharedMeetup,
    plans_by_char: dict[str, DailyPlan],
    now: datetime,
    tz_name: str = "Asia/Shanghai",
    window_minutes: int = DEFAULT_MEETUP_PRECHECK_MINUTES,
) -> tuple[SharedMeetup, dict[str, str]]:
    """Run the 15-minute pre-meetup verification and produce natural human excuses on mismatch.

    Returns (updated_meetup, per_character_notes).
    """
    notes: dict[str, str] = {}
    if meetup.status in {"cancelled", "adjusted"}:
        return meetup, notes

    start_dt = parse_iso_dt(meetup.start_at, tz_name)
    delta_min = (start_dt - now).total_seconds() / 60.0
    if delta_min > window_minutes or delta_min < -5:
        return meetup, notes

    absent_chars: list[str] = []
    present_chars: list[str] = []
    common_start = start_dt
    common_end = parse_iso_dt(meetup.end_at, tz_name)
    for cid in meetup.participants:
        plan = plans_by_char.get(cid)
        if not plan:
            absent_chars.append(cid)
            continue
        windows = [
            (parse_iso_dt(b.start_at, tz_name), parse_iso_dt(b.end_at, tz_name))
            for b in plan.blocks
            if b.meetup_id == meetup.meetup_id
            and b.status not in {"cancelled", "modified", "completed"}
            and b.poi_id == meetup.poi_id
            and parse_iso_dt(b.start_at, tz_name) < parse_iso_dt(meetup.end_at, tz_name)
            and parse_iso_dt(b.end_at, tz_name) > start_dt
        ]
        matched = bool(windows)
        if matched:
            block_start, block_end = max(windows, key=lambda item: item[0])
            common_start = max(common_start, block_start)
            common_end = min(common_end, block_end)
            matched = common_start < common_end
        if matched:
            present_chars.append(cid)
        else:
            absent_chars.append(cid)

    meetup.prechecked_at = now.isoformat()
    if not absent_chars:
        meetup.status = "confirmed"
        return meetup, notes

    # At least one participant changed plans -> cancel cleanly with natural excuse ("说人话")
    meetup.status = "cancelled"
    absent_label = "、".join(absent_chars)
    meetup.cancel_reason = f"{absent_label} 行程临时变动，未能按原计划前往 {meetup.poi_name}"
    for cid in present_chars:
        notes[cid] = (
            f"原本约好去{meetup.poi_name}碰面，刚才{absent_label}临时有事改去别处/在家歇着了，"
            "你不用白跑一趟或傻等，自己在这边自在安排接下来的时间就行。"
        )
        plan = plans_by_char.get(cid)
        if plan:
            for b in plan.blocks:
                if b.meetup_id == meetup.meetup_id:
                    b.meetup_id = None
                    b.meetup_note = notes[cid]
                    b.activity = (
                        f"独自在{meetup.poi_name}逛逛"
                        f"（原本约好的{absent_label}临时有事没来成）"
                    )
    return meetup, notes
