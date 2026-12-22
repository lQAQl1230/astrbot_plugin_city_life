"""Private, persistent real-world places and reference photographs."""
from __future__ import annotations

import io
from pathlib import Path
from uuid import uuid4

from .models import Place

MAX_PHOTO_BYTES = 10 * 1024 * 1024


def strip_photo(raw):
    if not raw or len(raw) > MAX_PHOTO_BYTES:
        raise ValueError("Photo must contain at most 10 MB")
    if raw.startswith(b'\xff\xd8\xff'):
        mime, extension = 'image/jpeg', '.jpg'
    elif raw.startswith(b'\x89PNG\r\n\x1a\n'):
        mime, extension = 'image/png', '.png'
    elif raw[:4] == b'RIFF' and raw[8:12] == b'WEBP':
        mime, extension = 'image/webp', '.webp'
    else:
        raise ValueError("Expected JPEG, PNG or WEBP")
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise ValueError("Pillow is required to sanitize photos") from exc
    try:
        fmt = {'image/jpeg': 'JPEG', 'image/png': 'PNG', 'image/webp': 'WEBP'}[mime]
        with Image.open(io.BytesIO(raw), formats=[fmt]) as image:
            if image.width * image.height > 25_000_000:
                raise ValueError("Image dimensions exceed limit")
            oriented = ImageOps.exif_transpose(image)
            clean = oriented.convert('RGB' if fmt == 'JPEG' else 'RGBA')
            clean.info.clear()
            output = io.BytesIO()
            clean.save(output, format=fmt)
            result = output.getvalue()
    except Exception as exc:
        raise ValueError('Invalid image') from exc
    if len(result) > MAX_PHOTO_BYTES:
        raise ValueError('Sanitized photo exceeds 10 MB')
    return result, mime, extension


class PlaceService:
    def __init__(self, storage, data_dir):
        self.storage = storage
        self.photo_dir = Path(data_dir).resolve() / 'place_photos'
        self.photo_dir.mkdir(parents=True, exist_ok=True)

    def list_places(self):
        with self.storage._connect() as conn:
            return [dict(row) for row in conn.execute('SELECT * FROM places ORDER BY created_at,id')]

    def get_place(self, place_id):
        with self.storage._connect() as conn:
            return self._place(conn, place_id)

    def _place(self, conn, place_id):
        row = conn.execute('SELECT * FROM places WHERE id=?', (place_id,)).fetchone()
        if row is None:
            raise KeyError('Place not found')
        return dict(row)

    def _validate(self, place):
        if not isinstance(place['name'], str) or not place['name'].strip():
            raise ValueError('Place name is required')
        if place['kind'] not in ('resident', 'temp'):
            raise ValueError('Invalid place kind')
        if place['privacy_level'] != 'private':
            raise ValueError('Places must be private')
        for key in ('map_id', 'poi_id', 'scene_prompt', 'crs', 'source'):
            if not isinstance(place[key], str):
                raise ValueError('Invalid ' + key)
        if (place['lat'] is None) != (place['lon'] is None):
            raise ValueError('Coordinates must be paired')
        for key, limit in (('lat', 90), ('lon', 180), ('radius_m', None)):
            value = place[key]
            if value is None and key != 'radius_m':
                continue
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not -1e308 <= value <= 1e308:
                raise ValueError('Invalid ' + key)
            if limit and abs(value) > limit or key == 'radius_m' and value <= 0:
                raise ValueError('Invalid ' + key)

    def _save(self, conn, place):
        self._validate(place)
        if place['kind'] == 'resident':
            count = conn.execute("SELECT COUNT(*) FROM places WHERE kind='resident' AND id<>?", (place['id'],)).fetchone()[0]
            if count >= 12:
                raise ValueError('At most 12 resident places are allowed')
        columns = list(place)
        conn.execute('INSERT INTO places (' + ','.join(columns) + ') VALUES (' + ','.join('?' for _ in columns) + ') ON CONFLICT(id) DO UPDATE SET ' + ','.join(key + '=excluded.' + key for key in columns if key != 'id'), list(place.values()))
        return place

    def create_place(self, data=None, **kwargs):
        values = dict(data or {}, **kwargs)
        allowed = set(Place.__dataclass_fields__) - {'id', 'created_at', 'updated_at'}
        if values.keys() - allowed:
            raise ValueError('Unknown place fields')
        stamp = self.storage._now()
        place = Place(id=uuid4().hex, name='', kind='temp', created_at=stamp, updated_at=stamp).to_dict()
        place.update(values)
        with self.storage._connect(immediate=True) as conn:
            return self._save(conn, place)

    def update_place(self, place_id, data=None, **kwargs):
        values = dict(data or {}, **kwargs)
        if values.keys() - (set(Place.__dataclass_fields__) - {'id', 'created_at', 'updated_at'}):
            raise ValueError('Unknown place fields')
        with self.storage._connect(immediate=True) as conn:
            place = self._place(conn, place_id)
            place.update(values, updated_at=self.storage._now())
            return self._save(conn, place)

    def upsert_home(self, conn, name, coords, radius):
        row = conn.execute(
            "SELECT * FROM places WHERE kind='resident' AND name=? ORDER BY created_at,id LIMIT 1",
            (name,),
        ).fetchone()
        stamp = self.storage._now()
        place = dict(row) if row else Place(
            id=uuid4().hex, name=name, kind="resident", created_at=stamp
        ).to_dict()
        place.update(coords, radius_m=radius, updated_at=stamp)
        return self._save(conn, place)

    def block_place(self, block):
        if block.get("place_id"):
            return self.get_place(block["place_id"])
        if block.get("poi_id"):
            with self.storage._connect() as db:
                row = db.execute("SELECT * FROM places WHERE map_id=? AND poi_id=?",
                                 (block.get("map_id") or "default", block["poi_id"])).fetchone()
                if row:
                    return dict(row)
        return None

    def latest_reference(self, place_id):
        for photo in reversed(self.list_photos(place_id)):
            try:
                return photo["id"], self.get_photo_file(place_id, photo["id"])
            except KeyError:
                continue
        return None, None

    def list_photos(self, place_id):
        with self.storage._connect() as conn:
            self._place(conn, place_id)
            return [dict(row) for row in conn.execute('SELECT * FROM place_photos WHERE place_id=? ORDER BY created_at,id', (place_id,))]

    def _path(self, filename):
        path = (self.photo_dir / filename).resolve()
        if path.parent != self.photo_dir:
            raise ValueError('Invalid photo path')
        return path

    def add_photo(self, place_id, raw):
        raw, mime, extension = strip_photo(raw)
        photo_id = uuid4().hex
        filename = photo_id + extension
        target = self._path(filename)
        try:
            with self.storage._connect(immediate=True) as conn:
                self._place(conn, place_id)
                target.write_bytes(raw)
                photo = dict(id=photo_id, place_id=place_id, filename=filename, mime_type=mime, size_bytes=len(raw), created_at=self.storage._now())
                conn.execute('INSERT INTO place_photos VALUES (?,?,?,?,?,?)', list(photo.values()))
            return photo
        except Exception:
            target.unlink(missing_ok=True)
            raise

    def get_photo_file(self, place_id, photo_id):
        with self.storage._connect() as conn:
            row = conn.execute('SELECT * FROM place_photos WHERE place_id=? AND id=?', (place_id, photo_id)).fetchone()
            if row is None:
                raise KeyError('Photo not found')
            path = self._path(row['filename'])
            if not path.is_file():
                raise KeyError('Photo file missing')
            return path

    def _delete(self, place_id, photo_id=None):
        staged = []
        try:
            with self.storage._connect(immediate=True) as conn:
                self._place(conn, place_id)
                sql = 'SELECT * FROM place_photos WHERE place_id=?'
                args = [place_id]
                if photo_id is not None:
                    sql += ' AND id=?'
                    args.append(photo_id)
                photos = conn.execute(sql, args).fetchall()
                if photo_id is not None and not photos:
                    raise KeyError('Photo not found')
                # Retain bytes until commit so any filesystem or database failure can restore files.
                for photo in photos:
                    path = self._path(photo['filename'])
                    if path.exists():
                        raw = path.read_bytes()
                        path.unlink()
                        staged.append((path, raw))
                if photo_id is None:
                    conn.execute('DELETE FROM places WHERE id=?', (place_id,))
                else:
                    conn.execute('DELETE FROM place_photos WHERE place_id=? AND id=?', args)
        except Exception:
            for path, raw in staged:
                path.write_bytes(raw)
            raise

    def delete_place(self, place_id):
        self._delete(place_id)

    def delete_photo(self, place_id, photo_id):
        self._delete(place_id, photo_id)
