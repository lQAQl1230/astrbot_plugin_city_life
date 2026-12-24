import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from core import phone_wallpaper as wallpaper
from core.engine import CityLifeEngine
from core.server import CityLifeHTTPServer

PNG = b"\x89PNG\r\n\x1a\nfixture"
JPEG = b"\xff\xd8\xff\xe0fixture"
WEBP = b"RIFF\x0c\x00\x00\x00WEBPVP8L\x00\x00\x00\x00"


class WallpaperFiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)

    def test_magic_and_size(self):
        for image, ext in ((PNG, "png"), (JPEG, "jpg"), (WEBP, "webp")):
            self.assertEqual(wallpaper.detect_image_type(image), (ext, wallpaper.IMAGE_TYPES[ext]))
        for image in (b"", b"<svg/>", b"<html>", b"plain text", b"GIF89a", b"RIFFxxxxWEBP",
                      PNG + b"x" * wallpaper.MAX_WALLPAPER_BYTES):
            with self.subTest(image=image[:12]), self.assertRaises(ValueError):
                wallpaper.save_wallpaper(self.base, "a", image)

    def test_path_and_hard_links(self):
        for cid in ("../a", "a/b", "a\\b", "a..b", "NUL.png", "COM²", "LPT9", "a:stream", "x."):
            with self.subTest(cid=cid), self.assertRaises(ValueError):
                wallpaper.safe_wallpaper_path(self.base, cid, "png")
        with self.assertRaises(ValueError):
            wallpaper.safe_wallpaper_path(self.base, "a", "../png")
        outside = self.base / "outside.png"
        outside.write_bytes(PNG)
        target = wallpaper.safe_wallpaper_path(self.base, "a", "png")
        target.parent.mkdir()
        os.link(outside, target)
        for operation in (wallpaper.get_wallpaper, wallpaper.delete_wallpaper):
            with self.assertRaises(ValueError):
                operation(self.base, "a")
        with self.assertRaises(ValueError):
            wallpaper.save_wallpaper(self.base, "a", JPEG)
        self.assertEqual(outside.read_bytes(), PNG)

    def test_role_isolation_and_replacement(self):
        wallpaper.save_wallpaper(self.base, "a", PNG)
        wallpaper.save_wallpaper(self.base, "A", PNG)
        first = wallpaper.safe_wallpaper_path(self.base, "a", "png")
        wallpaper.save_wallpaper(self.base, "a", JPEG)
        self.assertFalse(first.exists())
        self.assertEqual(list(first.parent.glob("*.part")), [])
        self.assertEqual(wallpaper.get_wallpaper(self.base, "a"), (JPEG, "image/jpeg"))
        self.assertEqual(wallpaper.get_wallpaper(self.base, "A"), (PNG, "image/png"))
        wallpaper.delete_wallpaper(self.base, "a")
        self.assertIsNone(wallpaper.get_wallpaper(self.base, "a"))
        self.assertEqual(wallpaper.get_wallpaper(self.base, "A"), (PNG, "image/png"))


class WallpaperHTTP(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        engine = CityLifeEngine(data_dir=Path(folder.name), enable_desktop_toast=False)
        for cid in ("a", "b"):
            engine.get_or_create_profile(cid, cid)
        self.server = CityLifeHTTPServer(engine, port=0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.url = f"http://127.0.0.1:{self.server.port}/api/v2/phone/wallpaper"
        self.opener = build_opener(ProxyHandler({}))

    def request(self, query="", *, data=None, status=200, **headers):
        payload = None if data is None else json.dumps(data).encode()
        request = Request(self.url + query, payload, headers)
        try:
            response = self.opener.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            self.assertEqual(response.status, status)
            return response.read(), response.headers

    def post(self, action, status=200, **fields):
        headers = {"X-CityLife-Server-Id": self.server.server_id, "Content-Type": "application/json"}
        raw, _ = self.request(data=dict(character_id="a", action=action, **fields),
                              status=status, **headers)
        return json.loads(raw).get("data")

    def meta(self, cid):
        raw, _ = self.request(f"?character_id={cid}&meta=1")
        return json.loads(raw)["data"]

    def test_upload_read_meta_reset(self):
        self.assertEqual(self.meta("a"), {"has_wallpaper": False})
        self.request("?character_id=a", status=404)
        for image, mime in ((PNG, "image/png"), (JPEG, "image/jpeg"), (WEBP, "image/webp")):
            self.assertEqual(self.post("set", base64=base64.b64encode(image).decode()),
                             {"has_wallpaper": True})
            self.assertEqual(self.meta("a"), {"has_wallpaper": True})
            raw, headers = self.request("?character_id=a&v=123456789")
            self.assertEqual(raw, image)
            self.assertEqual(headers["Content-Type"], mime)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.meta("b"), {"has_wallpaper": False})
        self.request("?character_id=b", status=404)
        self.assertEqual(self.post("reset"), {"has_wallpaper": False})
        self.assertEqual(self.meta("a"), {"has_wallpaper": False})
        self.request("?character_id=a", status=404)

    def test_reject_invalid_and_nonlocal_requests(self):
        for encoded in ("bad!", "eA==", "eB==", base64.b64encode(PNG).decode() + "\n"):
            self.post("set", 400, base64=encoded)
        self.request("?character_id=a&meta=2", status=400)
        self.request("?character_id=a&v=invalid", status=400)
        self.request("?character_id=a&character_id=b", status=400)
        self.request("?character_id=missing", status=400)
        self.request("?character_id=a", Origin="https://untrusted.invalid", status=403)
        self.request("?character_id=a", Host="untrusted.invalid", status=403)
        self.request(data={"character_id": "a", "action": "reset"}, status=409)


if __name__ == "__main__":
    unittest.main()
