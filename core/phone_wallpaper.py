"""Role-specific wallpaper storage under the City Life data directory."""

import hashlib
import os
import stat
import tempfile
from pathlib import Path
from threading import RLock

MAX_WALLPAPER_BYTES = 6 * 1024 * 1024
IMAGE_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    *(prefix + digit for prefix in ("COM", "LPT") for digit in "0123456789¹²³"),
}
_lock = RLock()


def detect_image_type(raw: bytes) -> tuple[str, str]:
    if not 0 < len(raw) <= MAX_WALLPAPER_BYTES:
        raise ValueError("Invalid wallpaper size")
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    elif raw.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif (len(raw) >= 20 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
          and raw[12:16] in (b"VP8 ", b"VP8L", b"VP8X")
          and int.from_bytes(raw[4:8], "little") == len(raw) - 8):
        ext = "webp"
    else:
        raise ValueError("Unsupported wallpaper format")
    return ext, IMAGE_TYPES[ext]


def _check_path(path: Path, *, directory: bool = False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if reparse or not expected(info.st_mode) or (not directory and info.st_nlink != 1):
        raise ValueError("Unsafe wallpaper path")
    return info


def safe_wallpaper_path(data_dir, cid, ext, *, subdir="wallpapers") -> Path:
    if type(subdir) is not str or subdir not in {"wallpapers", "pc_wallpapers", "tv_wallpapers"}:
        raise ValueError("Invalid wallpaper bucket")
    if (not isinstance(cid, str) or not cid or cid != cid.strip() or cid.endswith(".")
            or ".." in cid or any(char in '<>:"/\\|?*' or ord(char) < 32 for char in cid)
            or cid.split(".", 1)[0].rstrip().upper() in _RESERVED_NAMES):
        raise ValueError("Invalid character ID")
    if ext not in IMAGE_TYPES:
        raise ValueError("Invalid wallpaper extension")
    base = Path(data_dir).absolute()
    _check_path(base, directory=True)
    root = base / subdir
    _check_path(root, directory=True)
    # Stable filenames also distinguish IDs that differ only in case on Windows.
    target = root / (hashlib.sha256(cid.encode("utf-8")).hexdigest() + "." + ext)
    _check_path(target)
    return target


def get_wallpaper(data_dir, cid, *, subdir="wallpapers") -> tuple[bytes, str] | None:
    with _lock:
        for ext, mime in IMAGE_TYPES.items():
            target = safe_wallpaper_path(data_dir, cid, ext, subdir=subdir)
            info = _check_path(target)
            if info is None:
                continue
            fd = os.open(target, os.O_RDONLY | getattr(os, "O_BINARY", 0)
                         | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as stream:
                opened = os.fstat(stream.fileno())
                if (not os.path.samestat(info, opened) or opened.st_nlink != 1
                        or not 0 < opened.st_size <= MAX_WALLPAPER_BYTES):
                    raise ValueError("Unsafe wallpaper file")
                raw = stream.read(MAX_WALLPAPER_BYTES + 1)
            if detect_image_type(raw) != (ext, mime):
                raise ValueError("Wallpaper format mismatch")
            return raw, mime
    return None


def save_wallpaper(data_dir, cid, raw, *, subdir="wallpapers") -> None:
    ext, _ = detect_image_type(raw)
    with _lock:
        target = safe_wallpaper_path(data_dir, cid, ext, subdir=subdir)
        old = [safe_wallpaper_path(data_dir, cid, other, subdir=subdir)
               for other in IMAGE_TYPES if other != ext]
        target.parent.mkdir(parents=True, exist_ok=True)
        safe_wallpaper_path(data_dir, cid, ext, subdir=subdir)
        part = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False) as stream:
                part = Path(stream.name)
                stream.write(raw)
            _check_path(part)
            safe_wallpaper_path(data_dir, cid, ext, subdir=subdir)
            part.replace(target)
        finally:
            if part is not None:
                part.unlink(missing_ok=True)
        for previous in old:
            previous.unlink(missing_ok=True)


def delete_wallpaper(data_dir, cid, *, subdir="wallpapers") -> None:
    with _lock:
        paths = [safe_wallpaper_path(data_dir, cid, ext, subdir=subdir)
                 for ext in IMAGE_TYPES]
        for target in paths:
            target.unlink(missing_ok=True)
