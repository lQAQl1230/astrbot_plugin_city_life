"""Count only observed device time. The caller owns the enclosing transaction."""


def checkpoint(state, task, stamp, *, cap=120, day=None, now=None):
    elapsed=stamp-task["checkpoint"]
    if elapsed>420 or (now is not None and day!=now.date().isoformat()):
        state["task"]=None
        return 0
    if elapsed<=0:
        return 0
    task["checkpoint"]=stamp
    return min(cap,elapsed)
