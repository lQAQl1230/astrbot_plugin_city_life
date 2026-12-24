from types import SimpleNamespace as N
from unittest import TestCase
from unittest.mock import Mock,patch
import json
from core import post_friends as p


def message(n=1,mine=False):
    return dict(sender="11" if mine else "99",target="99" if mine else "11",
                kind="private",text="测试私信"+str(n),at=f"2026-12-23T11:00:{n:02d}.000Z")


class Mail(TestCase):
    def setUp(self):
        self.saved={}
        self.e=N(storage=N(get_setting=self.saved.get,set_setting=self.saved.__setitem__))
        self.owners={"hajimi":"11","feiyu":"12","gpt":"13","mang":"14"}
        self.rows=[message()]
        self.snap=dict(botId=11,friends=["11",12,13,"14",99,"99","88"],
            friendProfiles=[dict(botId=k,nickname="同名") for k in ["99","88"]],
            conversations=[dict(kind="group",target="88",latest=message())])
        patcher=patch.object(p,"request",side_effect=self.remote)
        self.call=patcher.start()
        self.addCleanup(patcher.stop)

    def remote(self,path,data=None):
        if path=="/health":
            return dict(bots={k:dict(botId=v,connected=True) for k,v in self.owners.items()})
        if path=="/action":
            self.assertTrue(data["omitMessages"])
            return dict(self.snap,conversations=self.snap["conversations"]+
                        [dict(kind="private",target="99",latest=self.rows[-1])])
        self.assertEqual(data["family"],"history")
        self.assertEqual(data["args"],dict(kind="private",target="99"))
        return dict(messages=self.rows)

    def read(self,op="list",receipt=""):
        return p.sync(self.e,"hajimi",op,"99" if op!="list" else "",receipt,"11")

    def test_baseline(self):
        first=self.read()
        self.assertTrue(first["first"])
        self.assertEqual(first["unread"],0)
        self.assertEqual([r["id"] for r in first["friends"]],["99","88"])
        self.assertFalse(first["messages"])
        self.assertEqual(self.call.call_count,3)

    def test_read_local_only(self):
        self.read()
        self.rows.extend([message(2),message(3,True)])
        self.assertEqual(self.read()["unread"],1)
        data=self.read("open")
        self.assertEqual(data["unread"],1)
        self.assertEqual(len(data["messages"]),3)
        self.assertEqual(self.read("mark",data["receipt"])["unread"],0)
        self.assertFalse(self.read()["unread"])
        self.assertNotIn("测试私信",str(self.saved))
        self.assertNotIn("同名",str(self.saved))

    def test_stale(self):
        self.read()
        self.rows.append(message(2))
        token=self.read("open")["receipt"]
        self.rows.append(message(3))
        with self.assertRaises(ValueError):self.read("mark",token)
        self.assertEqual(self.read()["unread"],1)

    def test_outgoing(self):
        self.read()
        self.rows.append(message(2,True))
        self.assertFalse(self.read()["unread"])

    def test_wrong_account(self):
        for peer in ("11","12","13","14","444"):
            with self.assertRaises(ValueError):
                p.sync(self.e,"hajimi","open",peer,"","11")
        self.snap["botId"]="12"
        with self.assertRaises(ValueError):self.read()

    def test_fail_closed(self):
        self.owners["mang"]="11"
        with self.assertRaises(ValueError):self.read()
        self.assertFalse(self.saved)

    def test_wrong_pair(self):
        self.rows[0]["target"]="12"
        with self.assertRaises(ValueError):self.read("open")
        self.assertFalse(self.saved)

    def test_switch(self):
        with patch.object(p,"mapping",side_effect=[self.owners,dict(self.owners,mang="16")]):
            with self.assertRaises(ValueError):self.read()
        self.assertFalse(self.saved)

    def test_origin(self):
        h=Mock(client_address=("127.0.0.1",1),headers={"Host":"localhost:8765","Origin":"null",
            "X-CityLife-Server-Id":"local","Content-Length":"26"})
        p.handle(h,N(port=8765,engine=self.e,server_id="local"))
        h._send_json.assert_called_with(403,{})
        self.call.assert_not_called()

