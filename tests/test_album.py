import json,unittest
from pathlib import Path
from datetime import timedelta
from unittest.mock import patch
from core.album import browse
from core import pocket,pocket_threads
import test_digital

class Album(unittest.TestCase):
    def setUp(self):
        f=test_digital.Offline()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.e=f.e
        self.addCleanup(self.e.reader.shutdown)
        self.day=str(f.now.date())
        self.now=f.now
        self.folder=self.e.comfy.cache_dir/self.day/"a"
        self.folder.mkdir(parents=True,exist_ok=True)
        clock=patch("core.album.now_in_tz",return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.rows=[]
    def add(self,name="cover.png",**kw):
        p=self.folder/name
        p.write_bytes(b'test placeholder')
        item=dict(block_id="one",poi_id="home",start_at=self.now.isoformat(),mood="平静",valid=True,image_path=str(p))
        item.update(kw)
        self.rows.append(item)
        return p
    def get(self,**kw):
        (self.folder/"manifest.json").write_text(json.dumps(self.rows),encoding="utf8")
        return browse(self.e,{"character_id":"a",**kw})
    def test_roles(self):
        self.add()
        self.assertEqual(self.get()["total"],1)
        self.assertEqual(self.get(character_id="b")["total"],0)
        with self.assertRaises(ValueError):self.get(character_id="ghost")
        with self.assertRaises(ValueError):self.get(day="../")
        with self.assertRaises(ValueError):self.get(day="2026-12-21")
        with self.assertRaises(ValueError):self.get(page=-1)
        with self.assertRaises(ValueError):self.get(file="cover.png")
    def test_validity(self):
        p=self.add()
        self.add('invalid.png',valid=False)
        self.add('later.png',start_at=(self.now+timedelta(minutes=5)).isoformat())
        self.add('broken.png',start_at="broken")
        self.add("place.png",image_path=str(self.folder.parent/"b"/"b.png"))
        self.add('ignore.txt')
        self.rows.extend([self.rows[0],42,{},None])
        self.assertEqual(self.get()["total"],1)
        p.unlink()
        self.assertEqual(self.get()["total"],0)
    def test_day(self):
        self.add()
        self.add("trip.png",block_id="travel:trip:day:visit")
        self.assertEqual(self.get(travel=True)["total"],1)
        self.assertEqual(self.get(day="2026-12-19")["total"],0)
        self.assertEqual(self.get()["total"],2)
        self.assertNotIn(str(self.folder),str(self.get()))
    def test_records(self):
        self.add()
        with self.e.storage._connect(immediate=True) as db:
            pocket.action(db,'a','note_add','笔记 A',self.now.timestamp())
            pocket.action(db,'a','note_add','yesterday',self.now.timestamp()-86400)
            pocket.action(db,'b','note_add','private B',self.now.timestamp())
            pocket_threads.remember(db,'a','b','test','共同观影',self.now.timestamp())
        self.e.storage.set_setting("digital:v1:a",dict(film_enabled=True,film_entries=[dict(title='故事',at=self.now.timestamp(),memo="secret")]))
        g=self.get()['groups'][0]
        self.assertEqual(g['notes'],['笔记 A'])
        self.assertEqual(g['films'],['故事'])
        self.assertNotIn('secret',str(g))
        self.assertEqual(g['moments'][0]['kind'],'共同观影')
        self.assertEqual(g['photos'][0]['poi_name'],'小窝')
    def test_pages(self):
        for i in range(15):self.add(str(i)+".png")
        a,b=self.get(),self.get(page=1)
        self.assertEqual(a['total'],15)
        self.assertEqual(len(a['groups'][0]['photos']),12)
        self.assertEqual(len(b['groups'][0]['photos']),3)
    def test_old_day(self):
        self.folder=self.folder.parents[1]/"2026-10-01"/"a"
        self.folder.mkdir(parents=True)
        self.add(start_at='2026-10-01T10:00:00')
        self.assertFalse(self.get()["total"])
        self.assertEqual(self.get(day='2026-10-01')['total'],1)
    def test_damage(self):
        (self.folder/"manifest.json").write_text('[bad',encoding="utf8")
        self.assertFalse(browse(self.e,dict(character_id='a'))["total"])

