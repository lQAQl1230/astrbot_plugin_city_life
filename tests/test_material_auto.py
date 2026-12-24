import unittest
from datetime import timedelta
from unittest.mock import patch
from core import materials
from core.digital import device
import test_materials


class Selection(unittest.TestCase):
    setUp=test_materials.Bridge.setUp
    add,get=test_materials.Bridge.add,test_materials.Bridge.get
    pick,items_for=test_materials.Bridge.pick,test_materials.Bridge.items_for

    def state(self,interests="动物"):
        device(self.e,"a",self.now,"material_auto",topic=True)
        device(self.e,"a",self.now,"interests",topic=interests)
        return self.e.storage.get_setting("digital:v1:a")

    def test_default_and_manual(self):
        s=self.e.storage.get_setting("digital:v1:a")
        self.assertIsNone(materials.take(self.e,"a",s,"write",self.now))
        self.pick(self.items_for()[0])
        s=self.state("不喜欢动物")
        with patch("core.materials.suggest",side_effect=AssertionError):
            self.assertEqual(materials.take(self.e,"a",s,"write",self.now)["topic"],"cat")
        self.assertIsNone(materials.take(self.e,"a",s,"write",self.now))

    def test_limit(self):
        s=self.state("猫 旅行")
        self.assertTrue(materials.take(self.e,"a",s,"write",self.now))
        self.assertIsNone(materials.take(self.e,"a",s,"write",self.now+timedelta(days=6)))
        self.assertEqual(materials.city(materials.take(self.e,"a",s,"trip",self.now)),"chengdu")
        self.assertTrue(materials.take(self.e,"a",s,"write",self.now+timedelta(days=7)))
        self.assertNotIn("成都",str(s["material_recent"]))

    def test_photo(self):
        self.add()
        self.get()
        s=self.state("摄影")
        with patch("core.pocket._load",side_effect=AssertionError):
            r=materials.take(self.e,"a",s,"write",self.now)
        self.assertEqual(r["kind"],"photo")
        self.assertNotIn("/media",str(s["material_recent"]))

    def test_end_to_end(self):
        self.state()
        device(self.e,"a",self.now,"column_on")
        with patch("core.column.Random.random",return_value=0):
            device(self.e,"a",self.now,"tick")
        for t in (110,210):
            r=device(self.e,"a",self.now+timedelta(seconds=t),"tick")
        self.assertEqual(r["column"]["pending"]["title"],"矮墙上的猫")
        self.assertNotIn("成都",str(r["column"]))
        self.assertFalse(device(self.e,"b",self.now)["material_auto"])
        self.assertFalse(device(self.e,"a",self.now+timedelta(seconds=220),"disable")["material_auto"])
        self.assertNotIn("material_recent",self.e.storage.get_setting("digital:v1:a"))

    def test_rest(self):
        s=self.state()
        s["rest_until"]={"cat":self.now.timestamp()+3600}
        self.assertIsNone(materials.take(self.e,"a",s,"write",self.now))

    def test_travel(self):
        self.state("成都 旅行")
        device(self.e,"a",self.now,"trip_desk_on")
        with patch("core.trip_desk.Random.random",return_value=0):
            device(self.e,"a",self.now,"tick")
        for t in (110,210):
            device(self.e,"a",self.now+timedelta(seconds=t),"tick")
        s=self.e.storage.get_setting("digital:v1:a")
        self.assertIn("chengdu",s["trip_desk"]["places"])
        self.assertTrue(s["material_recent"]["trip"])
        self.assertFalse(self.e.storage.list_travel_trips("a"))

