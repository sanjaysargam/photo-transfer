"""Put the Takeout "photo taken" date into JPEGs that have no EXIF date.

Google Photos dates a photo by its EXIF data. Takeout often keeps the real date only in the
.json sidecar (screenshots, WhatsApp/downloaded images, scans). Without this, those photos would
appear in the destination account on the day they were uploaded.

Only JPEGs are changed, only in memory (your Takeout files are never modified), and only when
the photo has no EXIF date of its own. Videos and other formats are uploaded unchanged.
"""

from __future__ import annotations

import io
from datetime import datetime, timezone

import piexif


def needs_date(data: bytes) -> bool:
    if not data.startswith(b"\xff\xd8"):
        return False
    try:
        exif = piexif.load(data)
    except Exception:
        return False
    return not (
        exif.get("Exif", {}).get(piexif.ExifIFD.DateTimeOriginal)
        or exif.get("0th", {}).get(piexif.ImageIFD.DateTime)
    )


def add_date(data: bytes, taken: int) -> bytes:
    """Return `data` with EXIF date tags set to `taken` (unix seconds, UTC). On any problem,
    return `data` unchanged."""
    if not taken or not needs_date(data):
        return data
    try:
        exif = piexif.load(data)
        stamp = datetime.fromtimestamp(taken, tz=timezone.utc).strftime("%Y:%m:%d %H:%M:%S").encode()
        exif.setdefault("0th", {})[piexif.ImageIFD.DateTime] = stamp
        ifd = exif.setdefault("Exif", {})
        ifd[piexif.ExifIFD.DateTimeOriginal] = stamp
        ifd[piexif.ExifIFD.DateTimeDigitized] = stamp
        ifd[piexif.ExifIFD.OffsetTime] = b"+00:00"
        ifd[piexif.ExifIFD.OffsetTimeOriginal] = b"+00:00"
        ifd[piexif.ExifIFD.OffsetTimeDigitized] = b"+00:00"
        exif.pop("thumbnail", None)
        exif["1st"] = {}
        out = io.BytesIO()
        piexif.insert(piexif.dump(exif), data, out)
        return out.getvalue()
    except Exception:
        return data
