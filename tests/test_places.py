"""Regression coverage for private places and v2 HTTP."""
import io
from contextlib import closing
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from core.storage import CityLifeStorage
from core.place_service import PlaceService, strip_photo
from core.engine import CityLifeEngine
from core.server import CityLifeHTTPServer


class PlacesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / 'city.sqlite3'
        self.storage = CityLifeStorage(self.db)
        self.service = PlaceService(self.storage, self.root)

    def jpeg(self):
        try:
            from PIL import Image
        except ImportError:
            return b'\xff\xd8\xff\xe1\x00\x08Exif\x00\x00\xff\xd9'
        out = io.BytesIO()
        image = Image.new('RGB', (2, 2))
        exif = Image.Exif()
        exif[270] = 'private location'
        image.save(out, format='JPEG', exif=exif)
        return out.getvalue()

    def legacy(self, payload):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute('DROP TABLE place_photos')
            conn.execute('DROP TABLE places')
            conn.execute("UPDATE meta SET value='2' WHERE key='schema_version'")
            conn.execute('INSERT INTO city_maps VALUES (?,?,?)', ('old', json.dumps(payload), 'now'))
            conn.commit()

    def test_migration_two_starts(self):
        self.legacy({'pois': [{'poi_id': 'home', 'name': 'Home'}]})
        for _ in range(2):
            storage = CityLifeStorage(self.db)
            places = PlaceService(storage, self.root).list_places()
            self.assertEqual(len(places), 1)
            self.assertIsNone(places[0]['lat'])
            self.assertEqual(places[0]['map_id'], 'old')

    def test_migration_failure_rolls_back(self):
        self.legacy({'pois': [{'poi_id': 'a', 'name': 'A'}, {'poi_id': 'broken'}]})
        with self.assertRaises(KeyError):
            CityLifeStorage(self.db)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '2')
            self.assertIsNone(conn.execute("SELECT name FROM sqlite_master WHERE name='places'").fetchone())

    def test_restart_photo_and_delete(self):
        place = self.service.create_place(name='Home', kind='resident', lat=30.1, lon=120.2, crs='GCJ02', source='manual')
        photo = self.service.add_photo(place['id'], self.jpeg())
        service = PlaceService(CityLifeStorage(self.db), self.root)
        self.assertEqual(service.get_place(place['id'])['crs'], 'GCJ02')
        self.assertTrue(service.get_photo_file(place['id'], photo['id']).is_file())
        service.delete_place(place['id'])
        self.assertEqual(list(service.photo_dir.iterdir()), [])
        with self.storage._connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM place_photos').fetchone()[0], 0)

    def test_exif_and_validation(self):
        clean, _, _ = strip_photo(self.jpeg())
        self.assertNotIn(b'Exif', clean)
        for raw in (b'bad', b'x' * (10 * 1024 * 1024 + 1)):
            with self.assertRaises(ValueError):
                strip_photo(raw)
        for i in range(12):
            self.service.create_place(name=str(i), kind='resident')
        with self.assertRaises(ValueError):
            self.service.create_place(name='13', kind='resident')
        self.service.create_place(name='Temp')

    def test_delete_compensates(self):
        place = self.service.create_place(name='Home')
        photo = self.service.add_photo(place['id'], self.jpeg())
        target = self.service.get_photo_file(place['id'], photo['id'])
        with patch.object(Path, 'unlink', side_effect=OSError('locked')):
            with self.assertRaises(OSError):
                self.service.delete_place(place['id'])
        self.assertTrue(target.exists())
        self.assertEqual(len(self.service.list_photos(place['id'])), 1)

    def test_http_identity_diagnose_and_crud(self):
        engine = CityLifeEngine(data_dir=self.root / 'engine')
        server = CityLifeHTTPServer(engine, port=0)
        server.start()
        self.addCleanup(server.stop)
        base = 'http://127.0.0.1:' + str(server.port)
        def request(path, method='GET', data=None, identity=None):
            headers = {'Content-Type': 'application/json'}
            if identity:
                headers['X-CityLife-Server-Id'] = identity
            req = Request(base + '/api/v2/' + path, data=json.dumps(data).encode() if data is not None else None, headers=headers, method=method)
            with urlopen(req, timeout=5) as response:
                return json.load(response)
        diagnosis = request('health/diagnose')
        self.assertTrue(diagnosis['ok'])
        self.assertEqual(diagnosis['data']['server_id'], server.server_id)
        with self.assertRaises(HTTPError) as raised:
            request('places', 'POST', {'name': 'Park'})
        self.assertEqual(raised.exception.code, 409)
        raised.exception.close()
        place = request('places', 'POST', {'name': 'Park'}, server.server_id)['data']
        for method in ('PATCH', 'DELETE'):
            with self.assertRaises(HTTPError) as raised:
                request('places/' + place['id'], method, {} if method == 'PATCH' else None, 'other-instance')
            self.assertEqual(raised.exception.code, 409)
            raised.exception.close()
        request('places/' + place['id'], 'PATCH', {'name': 'New park'}, server.server_id)
        request('places/' + place['id'], 'DELETE', identity=server.server_id)
        self.assertEqual(request('places')['data'], [])


if __name__ == '__main__':
    unittest.main()
