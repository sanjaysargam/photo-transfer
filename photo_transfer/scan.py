"""Find every photo and video in a Takeout export and record it (deduplicated) in the state DB."""

from __future__ import annotations

import fnmatch
import hashlib
import os
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable

from photo_transfer import sidecar
from photo_transfer.sources import Entry, iter_entries, open_location, read_location
from photo_transfer.state import Store

PHOTO_EXT = {
    ".jpg", ".jpeg", ".jpe", ".png", ".gif", ".heic", ".heif", ".webp", ".bmp", ".tif", ".tiff",
    ".avif", ".ico", ".dng", ".raw", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2",
    ".orf", ".rw2", ".raf", ".pef", ".srw", ".3fr", ".erf", ".kdc", ".mrw", ".x3f",
}
VIDEO_EXT = {
    ".mp4", ".m4v", ".mov", ".qt", ".3gp", ".3g2", ".avi", ".mkv", ".mts", ".m2ts", ".m2t", ".ts",
    ".wmv", ".asf", ".mpg", ".mpeg", ".mod", ".tod", ".webm", ".flv", ".divx", ".mmv",
}

# Google Photos upload limits.
MAX_PHOTO_BYTES = 200 * 1024**2
MAX_VIDEO_BYTES = 20 * 1024**3


def kind(filename: str) -> str | None:
    ext = os.path.splitext(filename)[1].lower()
    if ext in PHOTO_EXT:
        return "photo"
    if ext in VIDEO_EXT:
        return "video"
    return None


def too_big(filename: str, size: int) -> str | None:
    k = kind(filename)
    if k == "photo" and size > MAX_PHOTO_BYTES:
        return f"photo larger than Google's 200 MB limit ({size / 1024**2:.0f} MB)"
    if k == "video" and size > MAX_VIDEO_BYTES:
        return f"video larger than Google's 20 GB limit ({size / 1024**3:.1f} GB)"
    if size == 0:
        return "empty file"
    return None


def sha256_of(location: str) -> str:
    h = hashlib.sha256()
    with open_location(location) as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class ScanResult:
    media_found: int = 0
    new_items: int = 0
    duplicates: int = 0
    already_scanned: int = 0
    excluded: int = 0
    with_date: int = 0
    other_files: dict[str, int] = field(default_factory=lambda: defaultdict(int))


def scan(
    inputs: list[str],
    store: Store,
    *,
    skip_edited: bool = False,
    exclude: list[str] | None = None,
    on_total: Callable[[int, int], None] | None = None,
    on_file: Callable[[Entry], None] | None = None,
) -> ScanResult:
    result = ScanResult()
    exclude = exclude or []
    sidecars: dict[str, list[Entry]] = defaultdict(list)
    media: list[Entry] = []

    for e in iter_entries(inputs):
        lower = e.name.lower()
        if lower.endswith(".json"):
            sidecars[e.directory].append(e)
        elif kind(e.name):
            media.append(e)
        else:
            result.other_files[os.path.splitext(lower)[1] or "(no extension)"] += 1

    if on_total:
        on_total(len(media), sum(m.size for m in media))

    for e in media:
        result.media_found += 1
        try:
            if any(fnmatch.fnmatch(e.path, pat) for pat in exclude) or (
                skip_edited and sidecar.is_edited(e.name)
            ):
                result.excluded += 1
                continue
            if store.is_seen(e.location):
                result.already_scanned += 1
                continue

            taken = None
            candidates = sidecars.get(e.directory, [])
            match = sidecar.find_sidecar(e.name, [c.name for c in candidates])
            if match:
                sc = next(c for c in candidates if c.name == match)
                taken = sidecar.taken_time(read_location(sc.location))
            if taken:
                result.with_date += 1

            digest = sha256_of(e.location)
            if store.add(digest, e.name, e.location, e.size, taken):
                result.new_items += 1
                reason = too_big(e.name, e.size)
                if reason:
                    store.skip(digest, reason)
            else:
                result.duplicates += 1
        finally:
            if on_file:
                on_file(e)
    return result
