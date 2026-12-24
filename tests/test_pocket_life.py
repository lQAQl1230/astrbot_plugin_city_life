import unittest
from concurrent.futures import ThreadPoolExecutor
from core.digital import device
import test_invites as fixture

class Mail(unittest.TestCase):
    make=fixture.Party.make
    plan=fixture.Party.plan
    do=fixture.Party.do
    key=fixture.Party.key
    send=fixture.Party.send
    setUp=fixture.Party.setUp

    def box(self,k):
        return self.do(k)["pocket"]

    def enable(self,ids="ab"):
        for k in ids:
            self.do(k,"mail_mode",True)

    def test_private(self):
        old=self.do("a")["version"]
        note=self.do("a","note_add","<b>PRIVATE</b>")["pocket"]["notes"][0]
        self.assertNotIn("PRIVATE",str(self.do("b")))
        with self.assertRaises(ValueError):self.do("b","note_delete",note["id"])
        with self.assertRaises(ValueError):device(self.e,"a",self.now,"note_add",old,topic="stale")
        self.assertEqual(self.box("a")["notes"],[note])
        self.do("a","note_delete",note["id"])
        self.assertFalse(self.box("a")["notes"])
        with self.assertRaises(ValueError):self.do("a","note_add","字"*241)

    def test_screen(self):
        token=self.send()
        for k in "bcd":
            box=self.box(k)
            self.assertEqual(box["unread"],1)
            self.assertIn("客厅电视",box["messages"][0]["text"])
            self.do(k,"party_watch",token)
        self.assertEqual(self.box("a")["unread"],3)
        self.assertEqual(len(self.box("a")["messages"]),6)
        self.e.reader.launch.assert_not_called()

    def test_chat(self):
        self.enable()
        self.do("a","note_add","PRIVATE")
        self.do("a","tick")
        self.do("b","tick")
        self.assertEqual(len(self.box("a")["messages"]),2)
        reply,first=self.box("a")["messages"]
        self.assertEqual(reply["reply_to"],first["id"])
        self.assertNotIn("PRIVATE",str(self.box("b")))
        self.assertEqual(self.box("a")["unread"],1)
        self.assertFalse(self.box("c")["messages"])
        self.e.reader.launch.assert_not_called()
        self.e.reader.shutdown()
        self.e=self.make()
        self.addCleanup(self.e.reader.shutdown)
        for k in "ab":self.do(k,"tick",t=30)
        self.assertEqual(len(self.box("a")["messages"]),2)
        msg=next(m for m in self.box("a")["messages"] if m["to"]=="a")
        with self.assertRaises(ValueError):self.do("b","mail_read",msg["id"])
        self.do("a","mail_read",msg["id"])
        self.assertEqual(self.box("a")["unread"],0)

    def test_busy(self):
        self.enable()
        self.plan("b","上班工作")
        self.do("a","tick")
        self.assertFalse(self.box("b")["messages"])

    def test_opt_out(self):
        self.enable("a")
        self.do("a","tick")
        self.assertFalse(self.box("b")["messages"])
        self.do("a","disable")
        self.assertFalse(self.do("a","enable")["pocket"]["enabled"])

    def test_concurrent(self):
        self.enable("abcd")
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda k:self.do(k,"tick"),"abcd"*3))
        all_rows=[]
        for k in "abcd":
            rows=self.box(k)["messages"]
            self.assertEqual(sum(x["sender"]==k for x in rows),1)
            self.assertTrue(all(k in (x["to"],x["sender"]) for x in rows))
            all_rows.extend(rows)
        self.assertEqual(len(set(x["id"] for x in all_rows)),4)
        self.assertEqual(len(all_rows),8)

    def test_quiet(self):
        self.enable()
        with self.e.storage._connect(immediate=True) as db:
            db.execute("INSERT OR REPLACE INTO home_zone_states(character_id,door_state) VALUES ('b','dnd')")
        self.do("a","tick")
        self.do("b","tick")
        self.assertFalse(self.box("a")["messages"])
        self.assertFalse(self.box("b")["messages"])

    def test_week(self):
        from datetime import timedelta
        self.enable("abcd")
        for k in "abcd":
            self.do(k,"note_add","PRIVATE-"+k)
        for day in range(7):
            if day:
                self.now+=timedelta(days=1)
                for k in "abcd":self.plan(k)
            for k in "abcd":
                for t in (0,10,60):self.do(k,"tick",t=t)
        total=0
        for k in "abcd":
            box=self.box(k)
            sent=[m for m in box["messages"] if m["sender"]==k]
            self.assertEqual(len(sent),7)
            self.assertEqual(len({m["id"] for m in sent}),7)
            self.assertNotIn("PRIVATE",str(box["messages"]))
            self.assertEqual([n["text"] for n in box["notes"]],["PRIVATE-"+k])
            total+=len(box["messages"])
        self.assertEqual(total,56)
        self.e.reader.launch.assert_not_called()
