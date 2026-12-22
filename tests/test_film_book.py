import unittest
import test_pc_games as fx
from core.digital import device,video_result
from core import film_book as film

class Film(unittest.TestCase):
    call,make,plan,setUp = fx.Gaming.call,fx.Gaming.make,fx.Gaming.plan,fx.Gaming.setUp
    def test_old_and_limits(self):
        self.assertEqual(self.call()["film"]["daily"],2)
        self.call("journal_on")
        for mode,total in film.CAP.items():
            data=device(self.e,"a",self.now,"video_profile",topic=mode)
            self.assertEqual(data["film"]["daily"],total)
            self.assertTrue(data["film"]["enabled"])
        with self.assertRaises(ValueError):
            device(self.e,"a",self.now,"video_profile",topic="unlimited")

    def test_sim(self):
        for i in range(4):
            state={"film_enabled":i!=3,"attempts":2,"enabled":True}
            for day in range(30):
                film.update(state,"video_profile",list(film.CAP)[day%3])
                self.assertEqual(state["attempts"],2)
                for n in range(8):
                    video_result(state,{"video":f"BV000000000{i}?p={day*8+n+1}"},{"ranges":[[0,7]] if n else []},day*86400+n)
                    film.remember(state,day*86400+n)
                if day==0 and i!=3:
                    film.update(state,"journal_star",state["film_entries"][-1])
            rows=film.view(state)["entries"]
            self.assertEqual(len(rows),100 if i!=3 else 0)
            if rows:
                self.assertTrue(rows[-1]["favorite"])
                self.assertTrue(all(x["key"].startswith(f"BV000000000{i}") for x in rows))
                with self.assertRaises(ValueError):
                    film.update(state,"journal_edit",dict(key=rows[0]["key"],rating=15,memo=""))
                film.update(state,"journal_edit",dict(key=rows[0]["key"],rating=8,memo="test"))
                self.assertEqual(state["film_entries"][0]["rating"],8)
                film.update(state,"forget",None)
                self.assertEqual(film.view(state)["entries"],[])
