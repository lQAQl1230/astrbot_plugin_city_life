import asyncio
import threading
import uuid
from collections import OrderedDict
from copy import deepcopy


class PlanJobs:
    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = OrderedDict()
        self._active = None

    def start(self, loop, factory):
        with self._lock:
            if self._active is not None:
                job = self._jobs[self._active]
                return {"job_id": self._active, "status": "running", "busy": True}

            job_id = uuid.uuid4().hex
            job = {"job_id": job_id, "status": "running", "progress": {}}
            self._jobs[job_id] = job
            self._active = job_id
            while len(self._jobs) > 8:
                self._jobs.popitem(last=False)

        def report(cid, stage):
            with self._lock:
                if self._active == job_id and job["status"] == "running":
                    job["progress"] = deepcopy({"cid": cid, "stage": stage})

        def finish(status, **fields):
            with self._lock:
                job.update(status=status, **fields)
                if self._active == job_id:
                    self._active = None

        async def run():
            try:
                result = await factory(report)
            except (Exception, asyncio.CancelledError) as exc:
                finish("failed", error=type(exc).__name__)
            else:
                finish("completed", result=result)

        coroutine = run()
        try:
            asyncio.run_coroutine_threadsafe(coroutine, loop)
        except Exception as exc:
            coroutine.close()
            finish("failed", error=type(exc).__name__)

        with self._lock:
            return {"job_id": job_id, "status": job["status"]}

    def get(self, job_id):
        with self._lock:
            return deepcopy(self._jobs.get(job_id))
