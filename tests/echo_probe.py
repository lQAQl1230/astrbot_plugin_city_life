"""Observe complete local echo requests without contacting a running plugin."""
from threading import Thread
from unittest.mock import call, patch

from core import digital_echo


class EchoProbe:
    def __init__(self, case, engine, cid):
        self.case, self.engine, self.cid = case, engine, cid
        engine.social_cid = cid
        engine.emotion_engine_url = "http://localhost"
        self.workers = []
        self.local = case.enterContext(patch.object(
            digital_echo.video_feedback, "_local", return_value=dict(enabled=True, character_id=cid)))
        case.enterContext(patch.object(digital_echo, "Thread", side_effect=self._worker))
        case.addCleanup(self.join)

    def _worker(self, **kwargs):
        worker = Thread(**kwargs)
        self.workers.append(worker)
        return worker

    def join(self):
        for worker in self.workers:
            worker.join(5)
            self.case.assertFalse(worker.is_alive())

    def enable(self, enabled):
        self.engine.storage.set_setting("digital:v1:" + self.cid, dict(enabled=True, digital_echo=enabled))

    def assert_silent(self):
        self.case.assertFalse(self.workers)
        self.local.assert_not_called()

    def assert_only(self, event, reason):
        self.join()
        base = self.engine.emotion_engine_url
        suffix = "?character_id=" + self.cid
        self.case.assertEqual(self.local.call_args_list, [
            call(base, "/mood_prompt_hint" + suffix),
            call(base, "/actions/life_event" + suffix,
                 dict(character_id=self.cid, event_type=event, reason=reason, memory_note=reason,
                      deltas=[dict(axis="valence", dir="up", tier="low")])),
        ])
