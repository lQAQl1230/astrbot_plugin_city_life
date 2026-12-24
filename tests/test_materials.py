import unittest
from unittest.mock import patch
from core import materials as m, trip_desk
from core.digital import device
import test_album


class Bridge(unittest.TestCase):
    add,get=test_album.Album.add,test_album.Album.get

    def setUp(self):
        test_album.Album.setUp(self)
        self.clock=patch("core.materials.now_in_tz",return_value=self.now)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        for cid in ("a","b"):
            device(self.e,cid,self.now,"enable")
            key="digital:v1:"+cid
            st=self.e.storage.get_setting(key)
            st["shelf"]=[dict(id="same",kind="web",day=self.day,title="成都的小猫",topic="cat",
                              url="https://zh.wikipedia.org/wiki/cat",at=int(self.now.timestamp()))]
            self.e.storage.set_setting(key,st)

    def items_for(self,source="shelf",cid="a",page=0):
        return m.browse(self.e,dict(source=source,character_id=cid,page=page))["items"]

    def pick(self,row,use="write",cid="a"):
        return device(self.e,cid,self.now,"material_pick",topic=dict(row,use=use))

    def test_cross_role(self):
        item=self.items_for()[0]
        self.assertNotEqual(item["id"],self.items_for(cid="b")[0]["id"])
        with self.assertRaises(ValueError):
            self.pick(item,cid="b")

    def test_notes_private(self):
        device(self.e,"a",self.now,"note_add",topic="私人特征词")
        note=self.items_for("notes")[0]
        self.assertNotIn("私人特征词",str(self.items_for()+self.items_for("computer")+self.items_for("notes","b")))
        self.assertNotIn("id",note)
        with self.assertRaises(ValueError):
            self.pick(note)
        key=device(self.e,"a",self.now)["pocket"]["notes"][0]["id"]
        device(self.e,"a",self.now,"note_delete",topic=key)
        self.assertFalse(self.items_for("notes"))

    def test_shelf_remove(self):
        item=self.items_for()[0]
        refs=self.pick(item)["material_refs"]
        self.assertNotIn("成都",str(refs))
        self.assertNotIn("https",str(refs))
        self.pick(item,"trip")
        self.assertFalse(device(self.e,"a",self.now,"unsave",topic="same")["material_refs"])
        with self.assertRaises(ValueError):
            self.pick(item)

    def test_trip(self):
        self.pick(self.items_for()[0],"trip")
        info=trip_desk.browse(self.e,"a",self.now)
        self.assertIn("成都",[r["name"] for r in info["rows"]])
        self.assertFalse(self.e.storage.list_travel_trips("a"))
        self.assertFalse(device(self.e,"a",self.now,"material_drop",topic={"use":"trip"})["material_refs"])

    def test_photo(self):
        path=self.add()
        self.get()
        row=self.items_for("photos")[0]
        self.assertNotIn(str(path.parent),str(row))
        self.pick(row)
        with self.assertRaises(ValueError):
            self.pick(row,"trip")
        path.unlink()
        self.assertFalse(self.items_for("photos"))
        self.assertIsNone(m.take(self.e,"a",self.e.storage.get_setting("digital:v1:a"),"write"))

    def test_write_return(self):
        from datetime import timedelta
        self.pick(self.items_for()[0])
        device(self.e,"a",self.now,"column_on")
        with patch("core.column.Random.random",return_value=0):
            device(self.e,"a",self.now,"tick")
        for t in (110,210):
            device(self.e,"a",self.now+timedelta(seconds=t),"tick")
        self.assertEqual(self.items_for("computer")[0]["title"],"矮墙上的猫")
        self.assertFalse(self.items_for("computer","b"))
        device(self.e,"a",self.now+timedelta(seconds=220),"column_reset")
        self.assertFalse(self.items_for("computer"))

    def test_invalid(self):
        for data in [dict(source="notes",character_id="ghost"),dict(source="mail",character_id="a"),
                     dict(source="notes",character_id="a",page=True)]:
            with self.assertRaises(ValueError):
                m.browse(self.e,data)

    def test_forget(self):
        self.pick(self.items_for()[0])
        self.assertFalse(device(self.e,"a",self.now,"forget")["material_refs"])

