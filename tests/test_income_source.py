import unittest
import tempfile
from core.engine import CityLifeEngine

class IncomeSource(unittest.TestCase):
    def test_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = CityLifeEngine(tmp, enable_desktop_toast=False).storage
            initial = db.get_economy("a")["wallet"]["balance"]
            rows = [("allowance","daily:a:1","每日零花钱"),("allowance","allowance:a:2","主人赠予"),
                    ("weekly_wage","3","工作薪资"),("gig_wage","4","兼职与副业"),
                    ("unexpected_event","5","意外收入"),("allowance","daily:b:1",""),
                    ("loan","6",""),("allowance","legacy","")]
            for kind,key,label in rows:
                db.transact("a",20,kind,key,"原始备注")
            db.transact("a",-5,"unexpected_event","7","原始备注")
            db.transact("a",20,"allowance","allowance:a:2")
            data = db.get_economy("a")
            self.assertEqual(data["wallet"]["balance"],initial + 155)
            self.assertEqual([r["income_source"] for r in reversed(data["ledger_entries"])],
                             [r[2] for r in rows]+[""])
            self.assertTrue(all(r["note"]=="原始备注" for r in data["ledger_entries"]))
