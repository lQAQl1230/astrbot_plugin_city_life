"""Read cached city data only. All times refer to one city-local instant."""
from .models import get_tz, now_in_tz, parse_iso_dt


def snapshot(engine, cid, now=None):
    if not cid or not engine.storage.load_profile(cid):
        raise ValueError("unknown character")
    zone = get_tz(engine.tz_name)
    curr = now if now is not None else now_in_tz(engine.tz_name)
    if isinstance(curr, str):
        curr = parse_iso_dt(curr, engine.tz_name)
    curr = curr.astimezone(zone) if curr.tzinfo else curr.replace(tzinfo=zone)
    today = curr.date().isoformat()
    weather = engine.storage.load_weather(today)
    plan = engine.storage.load_plan(cid, today)
    current = upcoming = next_start = None
    for block in plan.blocks if plan else ():
        if block.status == "cancelled":
            continue
        start = parse_iso_dt(block.start_at, engine.tz_name)
        if start <= curr < parse_iso_dt(block.end_at, engine.tz_name):
            current = block
        elif start > curr and (next_start is None or start < next_start):
            upcoming, next_start = block, start

    def remaining(target):
        return max(0, int((target - curr).total_seconds() // 60))

    bus = curr.replace(hour=23, minute=0, second=0, microsecond=0)
    return dict(as_of=curr.isoformat(), date=today,
                weather=weather.to_dict() if weather else {"status": "天气未同步"},
                current_block=current.to_dict() if current else None,
                next_block=upcoming.to_dict() if upcoming else None,
                next_in_minutes=remaining(next_start) if upcoming else None,
                last_bus_at=bus.isoformat(), last_bus_passed=curr >= bus,
                last_bus_in_minutes=remaining(bus),
                last_bus_label="已过末班车" if curr >= bus else "末班车")
