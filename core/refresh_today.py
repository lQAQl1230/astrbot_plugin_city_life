"""Refresh only the remaining part of an existing local-day schedule."""
from datetime import timedelta
from .models import COMMITMENT_BLOCK_KINDS, parse_iso_dt
from .transit import compute_transit_state


def cutoff(blocks, now, parse):
    ends = [parse(b.end_at) for b in blocks
            if b.status not in {"cancelled","completed"}
            and parse(b.start_at) <= now < parse(b.end_at)]
    return max([now, *ends])


def preserve(engine, old, plan, now, city_map):
    def parse(value):
        return parse_iso_dt(value, engine.tz_name)

    ordered = sorted(old.blocks, key=lambda b: parse(b.start_at))
    boundary = cutoff(ordered, now, parse)
    usable = [b for b in ordered if b.status != "cancelled"]
    if boundary == now and len(usable)>1:
        transit = compute_transit_state(usable, city_map, engine.character_modes(plan.character_id), now)
        if transit and transit.in_transit:
            destination = next((b for b in usable if parse(b.start_at)>now), None)
            if destination:
                boundary = max(boundary,parse(destination.end_at))
    # Never invent an activity that started before the refresh was committed.
    if boundary == now:
        boundary = now.replace(second=0,microsecond=0)+timedelta(minutes=1)
    locked = [b for b in ordered if parse(b.start_at)<boundary or b.status=="completed"
              or b.meetup_id or b.block_kind in COMMITMENT_BLOCK_KINDS]
    ids = {b.block_id for b in locked}
    reserved = [(parse(b.start_at),parse(b.end_at)) for b in locked
                if b.status!="cancelled" and parse(b.end_at)>boundary]
    used = set(ids)
    future = []
    for b in sorted(plan.blocks,key=lambda b:parse(b.start_at)):
        start,end = parse(b.start_at),parse(b.end_at)
        if end<=boundary or b.status in {"completed","cancelled"}:
            continue
        if b.block_kind in COMMITMENT_BLOCK_KINDS or b.meetup_id:
            if start<boundary or b.block_id in ids:
                continue
        start=max(start,boundary)
        for a,z in reserved:
            if a<=start<z:
                start=z
            elif start<a<end:
                end=a
        if start>=end:
            continue
        if start!=parse(b.start_at):
            b.start_at=start.isoformat()
        if end!=parse(b.end_at):
            b.end_at=end.isoformat()
        while b.block_id in used:
            b.block_id += "_next"
        used.add(b.block_id)
        future.append(b)
    if not future:
        # Empty or stale model drafts cannot erase an existing evening schedule.
        locked=ordered
        ids={b.block_id for b in locked}
    plan.blocks=sorted(locked+future,key=lambda b:parse(b.start_at))
    plan.replan_count=old.replan_count
    plan.replan_reasons=list(old.replan_reasons)
    return boundary,ids
