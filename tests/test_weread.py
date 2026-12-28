import unittest
from unittest.mock import Mock,patch
from core import weread as w

class Shelf(unittest.TestCase):
    def setUp(self):
        self.e=Mock()
        self.get=self.e.storage.get_setting
        self.get.return_value=dict(enabled=True,online=True)
        self.key="fixture-123"
        self.row=dict(secret=0,title="山河",author="作者",readerLink="https://weread.qq.com/web/reader/abcdef?x=9")
    def call(self):
        return w.lookup(self.e,dict(op="wxShelf",cid="a",key=self.key))
    def test_projection(self):
        rows=[self.row,dict(title="隐藏"),dict(self.row,secret=1),dict(self.row,title=self.key)]
        self.assertEqual(w.project(dict(data=dict(books=rows)),self.key)["rows"],[dict(site="wx",title="山河",author="作者",url=self.row["readerLink"].split("?")[0])])
    def test_bad_link(self):
        row=dict(self.row,readerLink="https://weread.qq.com.evil.org/web/reader/abcdef",author="a"+chr(10)+"b")
        result=w.project(dict(books=[row]),self.key)["rows"][0]
        self.assertNotIn("url",result)
        self.assertEqual(result["author"],"ab")
    def test_limit(self):
        self.assertEqual(len(w.project(dict(books=[self.row]*81),self.key)["rows"]),50)
    def test_errors(self):
        for payload in [dict(errcode=9,msg=self.key),{},dict(books=None)]:
            with patch.object(w,"fetch",return_value=payload):
                result=self.call()
                self.assertIn("error",result)
                self.assertNotIn(self.key,str(result))
    def test_offline(self):
        self.get.return_value={}
        with patch.object(w,"fetch") as f:
            self.assertEqual(self.call()["error"],"offline")
            f.assert_not_called()
    def test_cancel(self):
        self.get.side_effect=[self.get.return_value,{}]
        with patch.object(w,"fetch",return_value=dict(books=[self.row])):
            self.assertEqual(self.call(),dict(error="offline"))
        self.e.storage.set_setting.assert_not_called()
    def test_redirect(self):
        with patch.object(w.http.client,"HTTPSConnection") as h:
            conn=h.return_value
            conn.getresponse.return_value.status=302
            self.assertEqual(self.call(),dict(error="unavailable"))
            conn.request.assert_called_once()
            conn.close.assert_called_once()
    def test_header(self):
        self.key+=chr(13)
        with patch.object(w,"fetch") as f:
            self.assertEqual(self.call()["error"],"invalid")
            f.assert_not_called()
