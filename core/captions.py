import math
import unicodedata
from bisect import bisect_right


def select_captions(cues, ranges):
    def valid_time(value):
        if type(value) is int:
            return value >= 0
        return type(value) is float and math.isfinite(value) and value >= 0

    intervals = sorted(
        (start, end)
        for start, end in ranges
        if valid_time(start) and valid_time(end) and start < end
    )

    # 只有重叠或首尾相接的播放区间可以合并。
    starts = []
    ends = []
    for start, end in intervals:
        if ends and start <= ends[-1]:
            ends[-1] = max(ends[-1], end)
        else:
            starts.append(start)
            ends.append(end)

    if not starts:
        return []

    candidates = []
    for cue in cues:
        if not isinstance(cue, dict):
            continue

        start = cue.get("from")
        end = cue.get("to")
        content = cue.get("content")
        if not valid_time(start) or not valid_time(end) or start >= end:
            continue
        if not isinstance(content, str) or len(content) > 4096:
            continue

        index = bisect_right(starts, start) - 1
        if index < 0 or end > ends[index]:
            continue

        cleaned = "".join(
            " " if char.isspace() else char
            for char in content
            if char.isspace()
            or unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
        )
        cleaned = " ".join(cleaned.split())
        if cleaned and len(cleaned) <= 360:
            candidates.append((start, end, cleaned))

    candidates.sort(key=lambda cue: (cue[0], cue[1]))
    selected = []
    seen = set()
    remaining = 360

    for start, end, content in candidates:
        if content in seen or len(content) > remaining:
            continue
        selected.append({"from": start, "to": end, "content": content})
        seen.add(content)
        remaining -= len(content)
        if len(selected) == 8 or remaining == 0:
            break

    return selected