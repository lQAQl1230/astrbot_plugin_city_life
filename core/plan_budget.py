"""Bound planning calls independently of the chat model. No prompt logging."""
import asyncio
import time
from functools import wraps
from .models import now_in_tz

try:
    from astrbot.api import logger as log
except ImportError:
    class _NullLogger:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None
    log = _NullLogger()


def exclusive_plans(method):
    @wraps(method)
    async def run(self, character_ids, target_date=None, *args, **kwargs):
        day = target_date or now_in_tz(self.tz_name).date().isoformat()
        unique = list(dict.fromkeys(character_ids))
        keys = {(day, cid) for cid in unique}
        with self._mutation_thread_lock:
            if not hasattr(self, "_plans_inflight"):
                self._plans_inflight = set()
            if self._plans_inflight.intersection(keys):
                raise ValueError("同一伙伴当天的剧本正在生成或审阅，请稍后查看")
            self._plans_inflight.update(keys)
        try:
            return await method(self, unique, day, *args, **kwargs)
        finally:
            with self._mutation_thread_lock:
                self._plans_inflight.difference_update(keys)
    return run


class PlanBudget:
    # Charge model waiting time only. Weather, other pets and local actions
    # must not consume this character's allowance.
    LIMITS = {"巡检": 20., "生成": 50., "审阅": 24., "改稿": 45.}

    def __init__(self, total=105.):
        self.total = total
        self.spent = {}
        self.stats = {}

    def bind(self, cid, phase, fn):
        if fn is None:
            return None

        async def call(prompt):
            history = self.stats.setdefault(cid, [])
            stage = phase
            if phase == "审阅" and any(s["stage"] == phase for s in history):
                stage = "改稿"
            remaining = self.total - self.spent.get(cid, 0.)
            cap = min(self.LIMITS[stage], remaining)
            if cap <= 0.05:
                raise TimeoutError("本次剧本模型等待额度已用完")
            # A timed out phase must not start another identical request.
            if any(s["stage"] == stage and s["result"] == "timeout" for s in history):
                raise TimeoutError("本阶段已超时")
            started = time.monotonic()
            status = "error"
            try:
                response = await asyncio.wait_for(fn(prompt), timeout=cap)
                status = "ok" if response and response.strip() else "empty"
                return response
            except TimeoutError:
                status = "timeout"
                raise
            except asyncio.CancelledError:
                status = "cancelled"
                raise
            finally:
                elapsed = time.monotonic() - started
                self.spent[cid] = self.spent.get(cid, 0.) + elapsed
                history.append({"stage": stage, "result": status, "ms": round(elapsed * 1000)})
                log.info("City plan %s %s %s %.1fs", cid, stage, status, elapsed)
        return call
