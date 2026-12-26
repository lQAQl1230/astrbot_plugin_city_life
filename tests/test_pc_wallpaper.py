import base64
import json
import tempfile
import unittest
from pathlib import Path

from core import phone_wallpaper as wallpaper
from tests import test_phone_wallpaper as phone

PC = "pc_wallpapers"


class PCWallpaperFiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)

    def test_device_isolation(self):
        for first, second in (("wallpapers", PC), (PC, "wallpapers")):
            with self.subTest(first=first):
                wallpaper.save_wallpaper(self.base, "a", phone.PNG, subdir=first)
                wallpaper.save_wallpaper(self.base, "a", phone.JPEG, subdir=second)
                self.assertEqual(wallpaper.get_wallpaper(self.base, "a", subdir=first),
                                 (phone.PNG, "image/png"))
                wallpaper.delete_wallpaper(self.base, "a", subdir=second)
                self.assertIsNone(wallpaper.get_wallpaper(self.base, "a", subdir=second))
                self.assertEqual(wallpaper.get_wallpaper(self.base, "a", subdir=first),
                                 (phone.PNG, "image/png"))
                wallpaper.delete_wallpaper(self.base, "a", subdir=first)

    def test_invalid_bucket(self):
        for bucket in ("", "../wallpapers", "pc_wallpapers/", "WALLPAPERS", None, []):
            for operation, args in (
                (wallpaper.safe_wallpaper_path, ("png",)),
                (wallpaper.get_wallpaper, ()),
                (wallpaper.save_wallpaper, (phone.PNG,)),
                (wallpaper.delete_wallpaper, ()),
            ):
                with self.subTest(bucket=bucket, operation=operation.__name__):
                    with self.assertRaisesRegex(ValueError, "^Invalid wallpaper bucket$"):
                        operation(self.base, "a", *args, subdir=bucket)


class PCWallpaperHTTP(phone.WallpaperHTTP):
    """Run the complete phone HTTP contract against the PC endpoint as well."""

    def setUp(self):
        super().setUp()
        self.url = f"http://127.0.0.1:{self.server.port}/api/v2/pc/wallpaper"

    def request(self, *args, **kwargs):
        raw, headers = super().request(*args, **kwargs)
        if headers.get_content_type() == "application/json":
            self.assertIs(json.loads(raw)["ok"], kwargs.get("status", 200) == 200)
        return raw, headers

    def test_pc_route_uses_separate_storage(self):
        base = self.server.engine.data_dir
        wallpaper.save_wallpaper(base, "a", phone.PNG)
        self.assertEqual(self.meta("a"), {"has_wallpaper": False})
        self.post("set", base64=base64.b64encode(phone.JPEG).decode())
        self.assertEqual(self.request("?character_id=a")[0], phone.JPEG)
        self.assertEqual(wallpaper.get_wallpaper(base, "a", subdir=PC),
                         (phone.JPEG, "image/jpeg"))
        self.post("reset")
        self.assertEqual(wallpaper.get_wallpaper(base, "a"), (phone.PNG, "image/png"))

    def test_reject_oversize(self):
        image = phone.PNG.ljust(wallpaper.MAX_WALLPAPER_BYTES + 1, b"x")
        self.post("set", 400, base64=base64.b64encode(image).decode())
        self.assertEqual(self.meta("a"), {"has_wallpaper": False})


if __name__ == "__main__":
    unittest.main()
