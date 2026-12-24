from collections import Counter
from random import Random
from datetime import date,timedelta
import unittest
import test_column_ai as w
import test_column as col
from core import portfolio as p, materials


class Portfolio(unittest.TestCase):
    def test_rank(self):
        choices=Counter(p.select({"window":"窗","street":"街"},"文学",{},Random(i))[0] for i in range(200))
        self.assertGreater(choices["book"],140)
        self.assertGreater(choices["street"],0)
        for i in range(30):
            key,_=p.select({"window":"窗","street":"街"},"不喜欢文学",dict(preferences=["book"],entries=[dict(scene="window")]),Random(i))
            self.assertEqual(key,"street")

    def test_evidence(self):
        log={}
        row=dict(autonomous=False,scene="rain",skill="动作",ai_edit=True)
        p.learn(log,row)
        self.assertFalse(log)
        row.update(ai=True)
        p.learn(log,row)
        self.assertNotIn("preferences",log)
        row.update(autonomous=True,original="窗外月光",applied="方法一",applied_skill="动作",evidence="无关")
        p.learn(log,row)
        self.assertNotIn("techniques",log)
        row["evidence"]="月光"
        for _ in range(15):
            p.learn(log,row)
        self.assertEqual(len(log["preferences"]),12)
        self.assertEqual(len(log["techniques"]),12)
        log.update(practice=15,method="方法二",method_skill="颜色")
        self.assertEqual(p.lesson(log),("动作","方法一"))
        log["practice"]=16
        self.assertEqual(p.lesson(log),("颜色","方法二"))


class Local(unittest.TestCase):
    setUp=col.Column.setUp
    make,call,plan=col.Column.make,col.Column.call,col.Column.plan
    finish,begin,later=col.Column.finish,col.Column.begin,col.Column.later

    def browse(self,cid="a",page=0):
        return materials.browse(self.e,dict(source="portfolio",character_id=cid,page=page))

    def test_library(self):
        for i in range(8):
            self.finish()
            self.later()
        self.assertEqual(self.browse()["total"],4)
        self.assertEqual(self.call()["column"]["growth"]["topics"],[])
        self.assertEqual(len(self.call()["column"]["entries"]),3)
        self.assertEqual(self.browse("b")["total"],0)
        self.call("column_off")
        self.assertEqual(self.browse()["total"],4)
        self.call("column_reset")
        self.assertEqual(self.browse()["total"],0)

    def test_legacy_and_limit(self):
        def item(i):
            return dict(edited=str(date(2026,1,1)+timedelta(days=i)),title=str(i))
        old=dict(entries=[item(i) for i in range(3)])
        with self.e.storage._connect(immediate=True) as db:
            for i in range(3,125):
                log=dict(entries=[item(i)])
                p.save(db,"a",old,log)
                if i==3:self.assertEqual(log["archived"],4)
                old=log
        self.assertEqual(self.browse()["total"],120)
        self.assertEqual(self.browse(page=9)["items"][-1]["title"],"5")
        self.assertEqual(self.browse(page=10)["items"],[])
        self.call("forget")
        self.assertFalse(self.browse()["total"])


class Cloud(unittest.TestCase):
    setUp,enable,later=w.Workshop.setUp,w.Workshop.enable,w.Workshop.later
    work,stored,wait=w.Workshop.work,w.Workshop.stored,w.Workshop.wait

    def test_archived_ai(self):
        self.enable()
        self.work(w.FIRST)
        self.later()
        self.work(w.EDIT,"study")
        self.later()
        self.work(w.NEXT)
        self.later()
        log=self.work(dict(w.EDIT,before="最后一个音",after="站牌涂成了金色"),"study")
        self.assertEqual(log["archived"],2)
        self.assertEqual(log["techniques"],["色彩"])
        self.assertEqual(len(log["preferences"]),2)
        self.assertEqual(self.call()["column"]["growth"]["total"],2)

