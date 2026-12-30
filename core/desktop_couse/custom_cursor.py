"""Safe custom cursor image loader (converts PNG/JPG/BMP/ICO to premultiplied BGRA).

Uses Windows built-in System.Drawing once at save time so the runtime Broker stays
100% zero-third-party-pip and under 30MB RAM.
"""

from __future__ import annotations

import base64
from pathlib import Path
import struct
import subprocess
import tempfile

from .config import CUSTOM_CURSOR_PATH, MAX_CUSTOM_CURSOR_BYTES

MAGIC_HEADER = b"CL59BGRA"


def detect_image_magic(raw: bytes) -> str | None:
    if len(raw) < 12:
        return None
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if raw.startswith(b"BM"):
        return "bmp"
    if raw.startswith(b"\x00\x00\x01\x00"):
        return "ico"
    return None


def encode_rgba_blob(width: int, height: int, hotspot: tuple[int, int], bgra: bytes) -> bytes:
    if len(bgra) != width * height * 4:
        raise ValueError("BGRA buffer size mismatch")
    hx, hy = int(hotspot[0]), int(hotspot[1])
    return MAGIC_HEADER + struct.pack("<HHHH", int(width), int(height), hx, hy) + bgra


def decode_rgba_blob(blob: bytes) -> tuple[int, int, tuple[int, int], bytes] | None:
    if not blob or len(blob) < 16 or not blob.startswith(MAGIC_HEADER):
        return None
    w, h, hx, hy = struct.unpack("<HHHH", blob[8:16])
    if not (16 <= w <= 96 and 16 <= h <= 96):
        return None
    data = blob[16:]
    if len(data) != w * h * 4:
        return None
    return w, h, (hx, hy), data


def load_custom_cursor(path: Path = CUSTOM_CURSOR_PATH) -> tuple[int, int, tuple[int, int], bytes] | None:
    p = Path(path)
    if not p.is_file():
        return None
    try:
        return decode_rgba_blob(p.read_bytes())
    except OSError:
        return None


def save_custom_cursor_bytes(
    raw: bytes,
    *,
    target_size: int = 36,
    hotspot: tuple[int, int] = (4, 4),
    out_path: Path = CUSTOM_CURSOR_PATH,
) -> dict:
    """Validate and convert an uploaded cursor image into a compact premultiplied BGRA file."""
    if not raw or len(raw) > MAX_CUSTOM_CURSOR_BYTES:
        raise ValueError("自定义光标图片不能为空且不能超过 512 KB")
    fmt = detect_image_magic(raw)
    if not fmt:
        raise ValueError("仅支持 PNG / JPG / BMP / ICO 格式图片")

    size = max(24, min(64, int(target_size)))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / f"src.{fmt}"
        dst = Path(tmp) / "out.raw"
        src.write_bytes(raw)
        ps_code = (
            "Add-Type -AssemblyName System.Drawing; "
            f"$img = [System.Drawing.Image]::FromFile('{str(src)}'); "
            f"$bmp = New-Object System.Drawing.Bitmap({size}, {size}, [System.Drawing.Imaging.PixelFormat]::Format32bppPArgb); "
            "$g = [System.Drawing.Graphics]::FromImage($bmp); "
            "$g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality; "
            "$g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic; "
            "$g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::Half; "
            "$g.Clear([System.Drawing.Color]::Transparent); "
            "$ia = New-Object System.Drawing.Imaging.ImageAttributes; "
            "$ia.SetWrapMode([System.Drawing.Drawing2D.WrapMode]::TileFlipXY); "
            f"$scale = [Math]::Min({size} / [double]$img.Width, {size} / [double]$img.Height); "
            "$dw = [int][Math]::Max(1, [Math]::Round($img.Width * $scale)); "
            "$dh = [int][Math]::Max(1, [Math]::Round($img.Height * $scale)); "
            "$destRect = New-Object System.Drawing.Rectangle(0, 0, $dw, $dh); "
            "$g.DrawImage($img, $destRect, 0, 0, $img.Width, $img.Height, [System.Drawing.GraphicsUnit]::Pixel, $ia); "
            "$ia.Dispose(); $g.Dispose(); $img.Dispose(); "
            f"$rect = New-Object System.Drawing.Rectangle(0, 0, {size}, {size}); "
            "$data = $bmp.LockBits($rect, [System.Drawing.Imaging.ImageLockMode]::ReadOnly, [System.Drawing.Imaging.PixelFormat]::Format32bppPArgb); "
            f"$bytes = New-Object byte[] ({size} * {size} * 4); "
            "[System.Runtime.InteropServices.Marshal]::Copy($data.Scan0, $bytes, 0, $bytes.Length); "
            "$bmp.UnlockBits($data); $bmp.Dispose(); "
            f"[System.IO.File]::WriteAllBytes('{str(dst)}', $bytes);"
        )
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps_code],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if proc.returncode != 0 or not dst.is_file():
            raise ValueError("图片解析失败，请确认图片未损坏")
        bgra = dst.read_bytes()

    hx = min(max(0, int(hotspot[0])), size - 1)
    hy = min(max(0, int(hotspot[1])), size - 1)
    blob = encode_rgba_blob(size, size, (hx, hy), bgra)
    out_path.write_bytes(blob)
    return {"ok": True, "size": size, "format": fmt, "bytes": len(blob)}


def save_custom_cursor_base64(
    encoded: str,
    *,
    target_size: int = 36,
    hotspot: tuple[int, int] = (4, 4),
    out_path: Path = CUSTOM_CURSOR_PATH,
) -> dict:
    s = (encoded or "").strip()
    if "," in s and s.lower().startswith("data:image/"):
        s = s.split(",", 1)[1]
    if len(s) > MAX_CUSTOM_CURSOR_BYTES * 2:
        raise ValueError("图片数据超过 512 KB 限制")
    try:
        raw = base64.b64decode(s, validate=True)
    except Exception as exc:
        raise ValueError("无效的 Base64 图片数据") from exc
    return save_custom_cursor_bytes(raw, target_size=target_size, hotspot=hotspot, out_path=out_path)


def clear_custom_cursor(path: Path = CUSTOM_CURSOR_PATH) -> bool:
    p = Path(path)
    if p.exists():
        p.unlink(missing_ok=True)
        return True
    return False
