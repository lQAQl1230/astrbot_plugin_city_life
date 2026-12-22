from datetime import timedelta
import unittest
from unittest.mock import patch
import test_day_ideas as base
from core import life_ideas as life, shelf, funds
from core.digital import device


class VideoIdeas(unittest.TestCase):
    make,plan,call,wait=base.Ideas.make,base.Ideas.plan,base.Ideas.call,base.Ideas.wait
    block,save,hints=base.Ideas.block,base.Ideas.save,base.Ideas.hints

    def setUp(self):
        base.Ideas.setUp(self)
        self.call("forget")
        st=self.store.get_setting(self.key)
        st.update(video_record=dict(at=self.now.timestamp(),key="BV1ouUWzPED9?p=1",last=[[0,12]],
                                    category="ocean",title="PRIVATE",note="SECRET"))
        self.store.set_setting(self.key,st)
        self.vid=self.call("save_video")["shelf"]["items"][0]["id"]
        self.call("ideas_on")

    def test_local_only(self):
        self.call("online")
        before=self.store.load_plan("a",self.day).to_dict()
        money=self.store.get_setting("daily_life:a",{})
        self.assertEqual(self.hints(),[life.ACTIONS["ocean"]["travel"]])
        with patch.object(self.e.reader,"prepare",side_effect=AssertionError):
            out=device(self.e,"a",self.t,"tick")
        self.assertIn("观鲸",out["status"])
        self.assertFalse(out["shelf"]["share_ideas"])
        self.assertFalse(out["attempts"])
        self.assertNotIn("optional_inspiration",funds.decision(self.e,"a",self.t))
        self.assertEqual(before,self.store.load_plan("a",self.day).to_dict())
        self.assertEqual(money,self.store.get_setting("daily_life:a",{}))
        self.assertEqual(self.hints(self.t),[])

    def test_revoke(self):
        self.call("share_on")
        device(self.e,"a",self.t,"tick")
        info=funds.decision(self.e,"a",self.t)
        self.assertEqual(info["optional_inspiration"],"旅行储蓄")
        for raw in ("PRIVATE","SECRET","BV1ou","观鲸"):
            self.assertNotIn(raw,str(info))
        device(self.e,"a",self.t,"share_off")
        self.assertNotIn("optional_inspiration",funds.decision(self.e,"a",self.t))

    def test_paused_or_deleted(self):
        self.call("share_on")
        device(self.e,"a",self.t,"tick")
        saved=self.store.get_setting(self.key)
        self.assertIsNone(life.advice(saved,self.t+timedelta(days=1)))
        for action,arg in (("unsave",self.vid),("rest_topic","ocean"),("ideas_off",None),
                           ("forget",None),("disable",None)):
            self.store.set_setting(self.key,saved)
            out=device(self.e,"a",self.t,action,topic=arg)
            self.assertNotIn("观鲸",out["status"])
            self.assertIsNone(life.advice(self.store.get_setting(self.key),self.t))

    def test_gate(self):
        self.call("ideas_off")
        self.assertFalse(self.hints())
        with self.assertRaises(ValueError):
            self.call("share_on")
        self.call("ideas_on")
        self.call("share_on")
        self.call("disable")
        self.assertFalse(self.call("enable")["shelf"]["share_ideas"])

    def test_growth(self):
        state=self.store.get_setting(self.key)
        state["interests"]="穿搭"
        b=state["shelf"][0]
        b["at"]-=shelf.DAY*2
        b["returns"]=[self.now.timestamp()-shelf.DAY,self.now.timestamp()]
        self.store.set_setting(self.key,state)
        self.assertEqual(self.hints(),[life.ACTIONS["ocean"]["outfit"]])
        state["interests"]="不喜欢穿搭，讨厌旅行"
        self.store.set_setting(self.key,state)
        self.assertEqual(self.hints(),[life.ACTIONS["ocean"]["practice"]])

    def test_no_stale_video(self):
        state=self.store.get_setting(self.key)
        b=state["shelf"][0]
        old=dict(b,at=b["at"]-2*shelf.DAY)
        state["shelf"]=[old,dict(b,kind="web")]
        self.store.set_setting(self.key,state)
        self.assertNotIn("观鲸",str(self.hints()))
        self.assertFalse(self.hints(cid="b"))

    def test_coverage(self):
        self.assertEqual(set(life.ACTIONS),set(shelf.QUERIES))
        self.assertEqual(set.union(*(set(opts) for opts in life.ACTIONS.values())),set(life.LABEL))
        for bad in (0,False,None,float("nan"),float("inf")):
            self.assertIsNone(life.choose(["travel"],set(),None,bad))
        self.assertEqual(life.choose(["food","travel"],set(),"food",2),"travel")

    def test_priority(self):
        self.call("online")
        device(self.e,"a",self.now,"topic",topic="moon")
        self.assertFalse(self.hints())
        with patch.object(self.e.reader,"prepare") as prepare:
            device(self.e,"a",self.t,"tick")
            prepare.assert_called_once()
        self.assertNotIn("life_hint",self.store.get_setting(self.key))

    def test_video_queue(self):
        device(self.e,"a",self.now,"video_once",topic="BV1ouUWzPED9")
        self.assertFalse(self.hints())
        with patch.object(self.e.reader,"prepare") as prepare:
            device(self.e,"a",self.t,"tick")
            prepare.assert_called_once()
        self.assertNotIn("life_hint",self.store.get_setting(self.key))

    def test_rotate(self):
        state=self.store.get_setting(self.key)
        state.update(interests="旅行，不喜欢穿搭",life_hint=dict(topic="ocean",
                     kind="travel",repeat=2,at=self.now.timestamp()))
        state["shelf"].append(dict(state["shelf"][0],id="other"))
        self.store.set_setting(self.key,state)
        self.assertEqual(self.hints(),[life.ACTIONS["ocean"]["practice"]])
        self.assertIn("轮廓",device(self.e,"a",self.t,"tick")["status"])
        self.assertEqual(self.store.get_setting(self.key)["life_hint"]["repeat"],1)
