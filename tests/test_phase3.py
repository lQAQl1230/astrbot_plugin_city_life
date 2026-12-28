"""Exercise map endpoints through the loopback server without external calls."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

from core.engine import CityLifeEngine
from core.server import CityLifeHTTPServer


class Phase3Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.engine = CityLifeEngine(data_dir=self.root)
        self.fetch = Mock()
        self.server = CityLifeHTTPServer(self.engine, port=0, fetcher=self.fetch)
        self.server.start()
        self.addCleanup(self.server.stop)

    def request(self, path, data=None, status=200, identity=True, origin="null", method=None):
        headers = {"Content-Type": "application/json", "Origin": origin}
        if identity:
            headers["X-CityLife-Server-Id"] = self.server.server_id
        url = f"http://127.0.0.1:{self.server.port}" + (path if path == "/settings" else "/api/v2/" + path)
        req = Request(url, None if data is None else json.dumps(data).encode(), headers, method=method)
        try:
            response = urlopen(req, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            body = json.load(response)
            self.assertEqual(response.status, status, body)
        if path == "/settings":
            return body
        self.assertEqual(set(body), {"ok", "data", "error", "request_id"})
        self.assertTrue(body["request_id"])
        self.assertEqual(body["ok"], status < 400)
        return body["data"] if body["ok"] else body["error"]

    def test_config_and_redaction(self):
        self.engine.ensure_default_city_map("test", 10, 20)
        config = self.request("map/client-config")
        self.assertEqual(config["center"], dict(lat=10, lon=20))
        self.assertTrue(config["blur_public_coords"])
        self.assertFalse(config["allow_cloud_ref_photo"] or config["onboarding_done"])
        self.assertEqual(config["home_radius_m"], 500)
        keys = dict(amap_web_key="web-secret", amap_js_key="js-secret",
                    amap_js_security_code="security-secret", baidu_ak="baidu-secret")
        for body in (self.request("/settings", keys), self.request("/settings")):
            self.assertNotIn("-secret", json.dumps(body))
        config = self.request("map/client-config")
        self.assertNotIn("web-secret", json.dumps(config))
        self.assertTrue(config["has_amap_js"] and config["has_baidu_ak"])
        for key in keys.keys() - {"amap_web_key"}:
            self.assertEqual(config[key], keys[key])
        self.request("map/client-config", status=403, origin="https://example.org")

    def test_identity(self):
        for path in ("map/reverse-geocode", "places/1/capture-streetview", "onboarding/complete"):
            self.request(path, {}, 409, identity=False)
        self.fetch.assert_not_called()

    def test_reverse(self):
        path = "map/reverse-geocode"
        point = dict(lat=31.2, lon=121.4)
        fallback = self.request(path, point)
        self.assertEqual(fallback, dict(name="坐标点 (31.2000, 121.4000)", address="",
                                        district="", city="", source="fallback"))
        self.fetch.assert_not_called()
        self.engine.update_panel_settings(dict(amap_web_key="web", amap_js_key="browser"))
        geo = dict(formatted_address="上海市徐汇区", pois=[dict(name="书店")],
                   addressComponent=dict(district="徐汇区", city=[], province="上海市"))
        self.fetch.return_value = json.dumps(dict(status="1", regeocode=geo)).encode()
        self.assertEqual(self.request(path, point), dict(name="书店", source="amap",
                         city="上海市", district="徐汇区", address="上海市徐汇区"))
        self.assertEqual(self.fetch.call_args.kwargs["timeout"], 5)
        self.assertEqual(parse_qs(urlsplit(self.fetch.call_args.args[0]).query)["key"], ["web"])
        self.fetch.side_effect = TimeoutError
        self.assertEqual(self.request(path, point), fallback)
        self.request(path, dict(lat=91, lon=0), 400)

    def test_capture_errors(self):
        self.request("places/missing/capture-streetview", {}, 404)
        place = self.server.places.create_place(name="家")
        path = f"places/{place['id']}/capture-streetview"
        self.request(path, {}, 400)
        self.server.places.update_place(place["id"], lat=0, lon=0)
        self.assertEqual(self.request(path, {}, 400), "请先在设置中填写百度地图 AK，或直接手动上传实景照片")
        self.fetch.assert_not_called()
        self.engine.update_panel_settings(dict(baidu_ak="test"))
        self.fetch.return_value = b'{"status":1}'
        self.request(path, {}, 502)
        self.assertEqual(self.server.places.list_photos(place["id"]), [])

    def test_capture(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Photo sanitization requires Pillow")
        out = io.BytesIO()
        exif = Image.Exif()
        exif[270] = "private location"
        Image.new("RGB", (3, 3)).save(out, format="JPEG", exif=exif)
        self.fetch.return_value = out.getvalue()
        self.engine.update_panel_settings(dict(baidu_ak="test"))
        place = self.server.places.create_place(name="家", lat=30, lon=120, scene_prompt="old")
        result = self.request(f"places/{place['id']}/capture-streetview", method="POST")
        params = parse_qs(urlsplit(self.fetch.call_args.args[0]).query)
        self.assertEqual(params["location"], ["120.0,30.0"])
        self.assertEqual(params["coordtype"], ["wgs84ll"])
        self.assertEqual(params["pitch"], ["10"])
        photo = self.root / "place_photos" / result["photo"]["filename"]
        self.assertNotIn(b"Exif", photo.read_bytes())
        self.assertNotIn(b"private location", photo.read_bytes())
        self.assertNotIn(result["scene_prompt"], ("", "old"))
        self.assertEqual(self.server.places.get_place(place["id"])["scene_prompt"], result["scene_prompt"])

    def test_onboarding(self):
        self.server.places.create_place(name="工作室", kind="resident", lat=1, lon=2)
        path = "onboarding/complete"
        self.request(path, dict(home_name="家", allow_cloud_ref_photo="false"), 400)
        self.assertFalse(self.engine.get_panel_settings()["onboarding_done"])
        data = dict(home_name="家", lat=31, lon=120, home_radius_m=800, allow_cloud_ref_photo=True,
                    blur_public_coords=False, amap_js_key="js", amap_js_security_code="code", baidu_ak="ak")
        home = self.request(path, data)["home"]
        self.assertEqual(home["kind"], "resident")
        self.assertEqual(home["radius_m"], 800)
        self.assertEqual(self.request(path, dict(data, lat=32))["home"]["id"], home["id"])
        self.assertEqual(len(self.server.places.list_places()), 2)
        config = self.request("map/client-config")
        self.assertTrue(config["onboarding_done"])
        self.assertEqual(config["center"], dict(lat=32, lon=120))
        for key in data.keys() - {"home_name", "lat", "lon"}:
            self.assertEqual(config[key], data[key])

    def test_onboarding_rollback(self):
        for index in range(12):
            self.server.places.create_place(name=str(index), kind="resident")
        self.request("onboarding/complete", dict(home_name="家", allow_cloud_ref_photo=True), 400)
        config = self.request("map/client-config")
        self.assertFalse(config["allow_cloud_ref_photo"] or config["onboarding_done"])
        self.assertTrue(self.request("onboarding/complete", method="POST")["onboarding_done"])
