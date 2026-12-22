import math


def merge(ranges):
    intervals = []
    for item in ranges:
        try:
            start, end = item
            start, end = float(start), float(end)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(start) and math.isfinite(end) and end > start >= 0:
            intervals.append((start, end))

    intervals.sort()
    result = []
    for start, end in intervals:
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


class Tracker:
    def __init__(self):
        self.ranges = []
        self._t = None
        self._pos = None
        self._epoch = None

    def feed(self, t, pos, valid, epoch):
        try:
            t, pos = float(t), float(pos)
        except (TypeError, ValueError, OverflowError):
            self._t = self._pos = None
            self._epoch = epoch
            return self.ranges

        if not math.isfinite(t) or not math.isfinite(pos) or pos < 0:
            self._t = self._pos = None
            self._epoch = epoch
            return self.ranges

        if not valid:
            self._t = self._pos = None
            self._epoch = epoch
            return self.ranges

        if epoch != self._epoch:
            self._t, self._pos, self._epoch = t, pos, epoch
            return self.ranges

        if self._t is None:
            self._t, self._pos = t, pos
            return self.ranges

        dt = t - self._t
        dp = pos - self._pos

        if dt <= 0:
            self._t, self._pos = t, pos
            return self.ranges

        if dt > 1.5 or dp < 0 or abs(dp - dt) > 0.22:
            self._t, self._pos = t, pos
            return self.ranges

        if dt >= 0.25 and dp > 0:
            self.ranges = merge((*self.ranges, (self._pos, pos)))
            self._t, self._pos = t, pos

        return self.ranges
