from copy import deepcopy
import unittest
import test_pc_games as fixture
from core.digital import device
from core import pc_portable as port, pc_games


class Transfer(unittest.TestCase):
    call,make,plan,setUp = fixture.Gaming.call,fixture.Gaming.make,fixture.Gaming.plan,fixture.Gaming.setUp

    def payload(self):
        self.call("pc_off")
        before=self.call()["pc"]["portable"]
        data=deepcopy(before)
        data["favorite"]="beat"
        data["saves"]["beat"].update(rounds=12,wins=5,best=99)
        return dict(before=before,data=data)

    def apply(self,body,action="pc_import"):
        return device(self.e,"a",self.now,action,topic=body)["pc"]

    def test_exchange(self):
        body=self.payload()
        out=self.apply(body)
        self.assertEqual(out["portable"],body["data"])
        self.assertTrue(out["canUndo"])
        self.assertFalse(out["enabled"] or out["link"])
        with self.assertRaises(ValueError):
            self.apply(body)
        self.assertEqual(device(self.e,"b",self.now)["pc"]["portable"],body["before"])
        undo=self.apply(dict(before=out["portable"]),"pc_undo")
        self.assertFalse(undo["canUndo"])
        self.assertEqual(undo["portable"],body["before"])

    def test_invalid(self):
        body=self.payload()
        for bad in ({"wins":13},{"best":101},{"rounds":-1},{"wins":True},{"rounds":1000001},{"extra":0}):
            payload=deepcopy(body)
            payload["data"]["saves"]["beat"].update(bad)
            with self.assertRaises(ValueError):
                self.apply(payload)
        body["data"]["online"]=True
        with self.assertRaises(ValueError):
            self.apply(body)
        self.assertEqual(self.call()["pc"]["portable"],body["before"])

    def test_busy(self):
        body=self.payload()
        self.call("pc_on")
        with self.assertRaises(ValueError):
            self.apply(body)
        state={"pc":{"enabled":False,"saves":{"beat":{"progress":25}}}}
        with self.assertRaises(ValueError):
            pc_games.update(state,"pc_import",body,1)

    def test_keep_state(self):
        body=self.payload()
        state={"enabled":True,"pc":{"enabled":False,"starts":2,"history":[{"key":"garden"}]}}
        pc_games.update(state,"pc_import",body,1)
        self.assertEqual(state["pc"]["starts"],2)
        self.assertEqual(len(state["pc"]["history"]),1)
        self.assertEqual(state["pc"]["saves"]["beat"]["progress"],0)
        pc_games.update(state,"pc_on",None,2)
        pc_games.update(state,"pc_auto","garden",3)
        self.assertNotIn("rollback",state["pc"])
