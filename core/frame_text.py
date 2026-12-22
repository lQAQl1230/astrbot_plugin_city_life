"""Optional offline OCR on the lower center of a decoded video frame only."""
import asyncio
import io
import re
from PIL import Image


def subtitle(lines):
    """Accept a single caption or two adjacent rows of similar size."""
    if len(lines) == 1:
        return lines[0][2]
    if len(lines) == 2:
        (y, h, first), (y2, h2, second) = sorted(lines)
        if (0.65*h <= y2-y <= 2*h and 0.7*h <= h2 <= 1.4*h
                and first != second and len(first)+len(second) <= 64):
            return first + " " + second
    return ""


async def read_lower_band(raw):
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat
    from winrt.windows.storage.streams import DataWriter
    engine = OcrEngine.try_create_from_language(Language("zh-Hans-CN"))
    if not engine:
        return ""
    with Image.open(io.BytesIO(raw)) as img:
        if img.width > 1600 or img.height > 960:
            return ""
        rgba = img.convert("RGBA")
        writer = DataWriter()
        writer.write_bytes(rgba.tobytes("raw","BGRA"))
        bitmap = SoftwareBitmap.create_copy_from_buffer(
            writer.detach_buffer(),BitmapPixelFormat.BGRA8,img.width,img.height)
        try:
            result = await engine.recognize_async(bitmap)
            lines = []
            for line in result.lines:
                words = list(line.words)
                if not words:
                    continue
                boxes = [w.bounding_rect for w in words]
                left = min(b.x for b in boxes)
                right = max(b.x+b.width for b in boxes)
                text = re.sub(r"\s+","",line.text)
                if (abs((left+right)/2-img.width/2) < img.width*.13 and
                        max(b.height for b in boxes) >= max(16, img.width*.016)
                        and 4 <= len(text) <= 46 and re.search("[一-鿿]",text)):
                    lines.append((min(b.y for b in boxes), max(b.height for b in boxes), text))
            return subtitle(lines)
        finally:
            bitmap.close()
            writer.close()


def detect(raw):
    # Playwright is already running an event loop on the caller's thread.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(asyncio.wait_for(read_lower_band(raw),2))).result()
