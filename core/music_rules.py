
import math


def choose(tracks, prefs, mood, hour, last):
    """按偏好、情绪和时段推荐一首；没有有效候选时返回空串。"""
    if not isinstance(tracks, list) or not isinstance(prefs, dict):
        return ""

    target = {"calm": 0.25, "bright": 0.8, "neutral": 0.5}.get(mood, 0.5)
    if isinstance(hour, int) and not isinstance(hour, bool):
        if 6 <= hour < 10:
            target += 0.1
        elif 22 <= hour or hour < 6:
            target -= 0.1
    target = max(0.0, min(1.0, target))

    best_id, best_score = "", -math.inf
    for track in tracks:
        if not isinstance(track, dict):
            continue
        track_id, energy = track.get("id"), track.get("energy")
        if not isinstance(track_id, str) or not track_id:
            continue
        if isinstance(energy, bool) or not isinstance(energy, (int, float)):
            continue
        energy = float(energy)
        if not math.isfinite(energy) or not 0.0 <= energy <= 1.0:
            continue

        pref = prefs.get(track_id, 0)
        if isinstance(pref, bool) or not isinstance(pref, (int, float)):
            pref = 0
        pref = max(-5.0, min(5.0, float(pref)))
        if not math.isfinite(pref):
            pref = 0.0

        score = pref - 2.0 * abs(energy - target)
        if track_id == last:
            score -= 3.0
        if score > best_score:
            best_id, best_score = track_id, score
    return best_id


def increment(dt, previous, current):
    """返回可计入秒数；无可靠连续播放证据时返回 0。"""
    if isinstance(dt, bool) or not isinstance(dt, (int, float)):
        return 0.0
    dt = float(dt)
    if not math.isfinite(dt) or not 0.0 < dt <= 5.0:
        return 0.0
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return 0.0
    if previous.get("playing") is not True or current.get("playing") is not True:
        return 0.0
    if not previous.get("id") or previous.get("id") != current.get("id"):
        return 0.0

    p0, p1 = previous.get("position"), current.get("position")
    if any(isinstance(p, bool) or not isinstance(p, (int, float)) for p in (p0, p1)):
        return 0.0
    p0, p1 = float(p0), float(p1)
    if not math.isfinite(p0) or not math.isfinite(p1) or p0 < 0 or p1 < 0:
        return 0.0

    progress = p1 - p0
    if progress <= 0 or abs(progress - dt) > min(.65, dt * .45):
        return 0.0
    return min(dt, progress)


def meter_delta(previous, current):
    import math

    try:
        if not isinstance(previous, dict) or not isinstance(current, dict):
            return 0

        for sample in (previous, current):
            if sample.get("signal") is not True:
                return 0

            track_id = sample["id"]
            if not isinstance(track_id, str) or not track_id:
                return 0

            pid = sample["pid"]
            if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
                return 0

            sampled = sample["sampled"]
            if isinstance(sampled, bool) or not isinstance(sampled, (int, float)):
                return 0
            if not math.isfinite(sampled):
                return 0

        if previous["id"] != current["id"]:
            return 0
        if previous["pid"] != current["pid"]:
            return 0

        delta = current["sampled"] - previous["sampled"]
        return delta if 0.8 <= delta <= 2.8 else 0
    except (KeyError, TypeError, OverflowError):
        return 0
