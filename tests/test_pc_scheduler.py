import unittest
from dataclasses import replace
from copy import deepcopy
from core import pc_scheduler as pc
from core.pc_clock import checkpoint
import test_pc_games as games


class Registry(unittest.TestCase):
    def test_duplicate(self):
        for item in [pc.REGISTRY[0],replace(pc.REGISTRY[0],marker="other"),
                     replace(pc.REGISTRY[0],marker="other",choices=("another",))]:
            with self.assertRaises(ValueError):
                pc.validate((*pc.REGISTRY,item))

    def test_no_phone_claim(self):
        with self.assertRaises(ValueError):
            pc.validate([replace(pc.REGISTRY[0],choices=("rest",))])

    def test_multi_owner(self):
        state={"task":{"game":"beat","mix":True},"studio":{"progress":10}}
        self.assertEqual(pc.advance(state,"a",100,None),(False,None))
        self.assertIsNone(state["task"])
        self.assertEqual(state["studio"]["progress"],10)

    def test_interrupted_media(self):
        self.assertTrue(pc.conflict(dict(planning=["a","b"],token="reader")))
        self.assertFalse(pc.conflict(dict(game="garden",joint="party")))
        self.assertFalse(pc.conflict(dict(token="reader",video=True)))

    def test_timer(self):
        task=dict(checkpoint=50)
        state=dict(task=task)
        self.assertEqual(checkpoint(state,task,250),120)
        self.assertEqual(checkpoint(state,task,250),0)
        self.assertEqual(checkpoint(state,task,220),0)
        self.assertEqual(checkpoint(state,task,671),0)
        self.assertIsNone(state["task"])


class Apps(unittest.TestCase):
    make,call,plan=games.Gaming.make,games.Gaming.call,games.Gaming.plan
    setUp=games.Gaming.setUp

    def test_probe_is_read_only(self):
        for action in ("mix_on","column_on","trip_desk_on"):
            self.call(action)
        state=self.e.storage.get_setting("digital:v1:a")
        state["interests"]="游戏"
        trial=dict(started_at=10,ends_at=610,block_key="test")
        before=deepcopy((state,trial))
        self.assertEqual(pc.options(self.e,"a",state,self.now,trial),["trip","write","mix","game"])
        self.assertEqual(before,(state,trial))

    def test_only_chosen_app(self):
        for action in ("mix_on","column_on","trip_desk_on"):
            self.call(action)
        state=self.e.storage.get_setting("digital:v1:a")
        task=dict(started_at=10,ends_at=610,block_key="test")
        pc.begin(self.e,"a",state,task,self.now,"write",None,None)
        self.assertEqual(pc.owner(task).marker,"column")
        pc.begin(self.e,"a",state,task,self.now,"mix",None,None)
        self.assertNotIn("mix",task)
        self.assertNotIn("day",state["studio"])

    def test_forget(self):
        for action in ("mix_on","column_on","trip_desk_on"):
            self.call(action)
        self.call("forget")
        state=self.e.storage.get_setting("digital:v1:a")
        for key in ("studio","column","trip_desk"):
            self.assertNotIn(key,state)

